"""Ice Storm transaction and current-operator contracts on isolated file SQLite."""
from copy import deepcopy
from datetime import datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api.auth import create_token
from database import Base
from models import Character, CombatState, GameLog, Session, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_ice_storm_terrain_service import SOURCE_KEY
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import ice_battle, assert_public  # noqa: F401

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def engine(tmp_path):
    """Real file survives disposing/reopening the request connection pool."""
    value = create_async_engine('sqlite+aiosqlite:///'+(tmp_path/'receipt.db').as_posix())
    async with value.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield value
    finally:
        await value.dispose()


async def durable_rows(engine, session_id):
    result = {}
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        for model in (Session, Character, CombatState, GameLog):
            table = model.__table__
            condition = table.c.id == session_id if model is Session else table.c.session_id == session_id
            rows = await db.execute(select(table).where(condition).order_by(table.c.id))
            result[table.name] = deepcopy([dict(row) for row in rows.mappings()])
    return result


async def persisted(engine, sid, cid, wid, combat_id):
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        session = await db.get(Session, sid)
        caster = await db.get(Character, cid)
        ward = await db.get(Character, wid)
        combat = await db.get(CombatState, combat_id)
        return deepcopy({'game': session.game_state, 'slots': caster.spell_slots,
            'ward_hp': ward.hp_current, 'ward_resources': ward.class_resources,
            'turns': combat.turn_states, 'receipts': {
                key: value.model_dump(mode='json') for key, value in
                read_gameplay_state(session).adjudication.combat_commands.items()}})


@pytest.mark.parametrize('fault_stage', ['before_commit', 'after_commit'])
async def test_mixed_damage_slot_hail_and_receipt_are_atomic_and_recover_from_disk(
        client, db_session, engine, ice_battle, combat_server_dice, monkeypatch, fault_stage):
    session, caster, combat, headers, body, ward = ice_battle
    sid, cid, wid, bid = session.id, caster.id, ward.id, combat.id
    ward.derived = {**ward.derived, 'resistances': ['cold']}
    await db_session.commit()
    combat_server_dice(d20=[20, 1, 20, 1], damage=[2])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{sid}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    pending_id = prepared.json()['pending_spell_id']
    command = {'pending_spell_id': pending_id}
    key = 'spell-confirm:'+pending_id
    before = await durable_rows(engine, sid)
    original_commit = AsyncSession.commit
    staged_responses = []

    async def commit_fault(request_db):
        current = await request_db.get(Session, sid)
        current_caster = await request_db.get(Character, cid)
        current_ward = await request_db.get(Character, wid)
        receipt = read_gameplay_state(current).adjudication.combat_commands[key]
        response = deepcopy(receipt.response)
        assert current_caster.spell_slots == {'4th': 1, '5th': 1}
        assert current_ward.hp_current == 96
        assert current.game_state['enemies'][0]['hp_current'] == 88
        assert {row['target_id']: row['damage'] for row in response['target_results']} == {wid: 4, 'target': 12}
        hail, = current.game_state[SOURCE_KEY]['applications'].values()
        assert hail['active'] and hail['caster_id'] == cid and '10_5' in hail['cells']
        assert_public(response)
        staged_responses.append(response)
        await request_db.flush()
        if fault_stage == 'after_commit':
            await original_commit(request_db)
        raise RuntimeError('C152 mixed final commit fault')

    with monkeypatch.context() as fault:
        fault.setattr(AsyncSession, 'commit', commit_fault)
        with pytest.raises(RuntimeError, match='C152 mixed final commit fault'):
            await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert len(staged_responses) == 1 and rolls.call_count == 8
    await engine.dispose()
    saved = await persisted(engine, sid, cid, wid, bid)
    if fault_stage == 'before_commit':
        assert await durable_rows(engine, sid) == before
        assert saved['slots'] == {'4th': 2, '5th': 1} and saved['ward_hp'] == 100
        assert SOURCE_KEY not in saved['game'] and key not in saved['receipts']
        assert saved['turns'][cid]['pending_spell']['pending_spell_id'] == pending_id
        assert not saved['turns'][cid].get('action_used')
        # Uncommitted rolls were not durable facts. A retry legitimately draws
        # again; successful commits and original receipts never do.
    else:
        assert key in saved['receipts'] and saved['ward_hp'] == 96
        assert len(saved['game'][SOURCE_KEY]['applications']) == 1
    final = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert final.status_code == 200, final.text
    assert_public(final.json())
    # The HTTP schema adds its declared defaults to the internal receipt. A
    # rolled-back log never became durable, so only that branch gets a new ID.
    for field, value in staged_responses[0].items():
        if fault_stage == 'before_commit' and field == 'log_id':
            continue
        assert final.json()[field] == value, field
    saved = await persisted(engine, sid, cid, wid, bid)
    assert saved['slots'] == {'4th': 1, '5th': 1} and saved['ward_hp'] == 96
    assert saved['game']['enemies'][0]['hp_current'] == 88
    assert len(saved['game'][SOURCE_KEY]['applications']) == 1
    assert key in saved['receipts'] and not saved['turns'][cid].get('pending_spell')
    expected_draws = 16 if fault_stage == 'before_commit' else 8
    assert rolls.call_count == expected_draws
    after = await durable_rows(engine, sid)
    await engine.dispose()
    for path in (url, f'/game/sessions/{sid}'):
        response = await client.get(path, headers=headers)
        assert response.status_code == 200, response.text
        assert_public(response.json())
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == final.json(), replay.text
    assert await durable_rows(engine, sid) == after
    assert rolls.call_count == expected_draws


async def test_saved_human_save_handoff_uses_current_operator_before_completed_receipt(
        client, db_session, engine, ice_battle, combat_server_dice, monkeypatch):
    from services.room_group_service import ensure_multiplayer_state
    session, caster, combat, host, body, ward = ice_battle
    sid, cid, wid, bid = session.id, caster.id, ward.id, combat.id
    guest = User(id=str(uuid4()), username='c152-receipt-'+uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id, ward.is_player = guest.id, True
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100, 'resistances': ['cold']}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, caster, user_id=caster.user_id)
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=sid, user_id=caster.user_id, character_id=cid,
            role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=sid, user_id=guest.id, character_id=wid,
            role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    await ensure_multiplayer_state(db_session, sid)
    combat_server_dice(d20=[1, 20, 1], damage=[2])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{sid}'
    prepared = await client.post(url+'/spell-roll', headers=host, json=body)
    assert prepared.status_code == 200, prepared.text
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=host, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert_public(waiting.json())
    before = await durable_rows(engine, sid)
    await engine.dispose()
    snapshot = await client.get(url, headers=guest_headers)
    assert snapshot.status_code == 200, snapshot.text
    assert_public(snapshot.json())
    prompt = snapshot.json()['turn_states'][wid]['pending_indomitable']
    answer = {'character_id': wid, 'combat_id': bid, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id']}
    for headers in (host, guest_headers):
        for path in (url, f'/game/sessions/{sid}'):
            public = await client.get(path, headers=headers)
            assert public.status_code == 200, public.text
            assert_public(public.json())
    assert (await client.post(url+'/reaction', headers=host, json=answer)).status_code == 403
    assert (await client.post(url+'/spell-confirm', headers=guest_headers, json=command)).status_code == 403
    assert await durable_rows(engine, sid) == before and rolls.call_count == 1
    controller = f'/game/sessions/{sid}/characters/{wid}/controller'
    handoff = await client.post(controller, headers=guest_headers, json={'kind': 'ai', 'policy': 'assist'})
    assert handoff.status_code == 200, handoff.text
    changed = await durable_rows(engine, sid)
    await engine.dispose()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    assert await durable_rows(engine, sid) == changed and rolls.call_count == 1
    final = await client.post(url+'/reaction', headers=host, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert_public(final.json())
    completed = await client.post(url+'/spell-confirm', headers=host, json=command)
    assert completed.status_code == 200 and not completed.json().get('pending_save'), completed.text
    assert_public(completed.json())
    rows = {row['target_id']: row for row in completed.json()['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {wid: 4, 'target': 12}
    assert rows[wid]['save']['dc'] == 16 and rows[wid]['save']['success']
    saved = await persisted(engine, sid, cid, wid, bid)
    assert saved['slots'] == {'4th': 1, '5th': 1} and saved['ward_hp'] == 96
    assert saved['ward_resources']['indomitable_remaining'] == 1
    assert len(saved['game'][SOURCE_KEY]['applications']) == 1
    assert rolls.call_count == 9
    final_rows = await durable_rows(engine, sid)
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    replay = await client.post(url+'/reaction', headers=host, json=answer)
    assert replay.status_code == 200 and replay.json() == final.json(), replay.text
    assert await durable_rows(engine, sid) == final_rows
    reclaimed = await client.post(controller, headers=guest_headers, json={'kind': 'human'})
    assert reclaimed.status_code == 200, reclaimed.text
    final_rows = await durable_rows(engine, sid)
    assert (await client.post(url+'/reaction', headers=host, json=answer)).status_code == 403
    replay = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert replay.status_code == 200 and replay.json() == final.json(), replay.text
    assert_public(replay.json())
    assert await durable_rows(engine, sid) == final_rows and rolls.call_count == 9
