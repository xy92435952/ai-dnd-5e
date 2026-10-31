"""Real ORM/cleanup transactions; NOT acceptance of any long spell executor.

The completion adapters below are synthetic transaction probes. They do not
pretend to implement Identify/Mending or to authorize a player casting route.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
import pytest

from services.long_casting_service import (begin_long_casting, cancel_long_casting,
    credit_long_casting_action, finish_long_casting, reconcile_long_casting)
from services.gameplay_domain import read_gameplay_state, public_gameplay_state
from services.combat_concentration_effect_service import (set_concentration_with_cleanup,
    clear_concentration_effects_for_caster, track_concentration_condition)
from services.combat_concentration_end_service import end_concentration_for_character

pytestmark = pytest.mark.integration


async def start(db, session, caster, *, name='Identify', request_id=None):
    return await begin_long_casting(db, session, caster, {'name_en': name},
        request_id=request_id or str(uuid4()), spell_level=0 if name == 'Mending' else 1,
        target_ids=['private-test-object'])


def ledger(session, record):
    return read_gameplay_state(session).adjudication.long_castings[record.id]


def ready(session, caster, record):
    for interval in range(record.required_rounds):
        credit_long_casting_action(session, caster, record.id, interval_id=f'synthetic-paid-interval:{interval}')
    assert ledger(session, record).phase == 'ready'


async def test_start_credit_cancel_restart_and_private_reload(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    c.spell_slots, c.equipment = {'1st': 3}, {'gold': 8, 'gear': ['secret pearl']}
    costs = deepcopy((c.spell_slots, c.equipment))
    record = await start(db_session, s, c)
    assert ledger(s, record).action_credits == {}
    assert (c.spell_slots, c.equipment) == costs and c.concentration == record.concentration_name
    for interval in range(3):
        for _ in range(2):
            credit_long_casting_action(s, c, record.id, interval_id=str(interval))
    await db_session.commit()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert len(ledger(s, record).action_credits) == 3
    public = public_gameplay_state(s, viewer_character_id=c.id)
    assert 'long_castings' not in str(public) and 'private-test-object' not in str(public)
    same = await start(db_session, s, c, request_id=record.id)
    assert len(same.action_credits) == 3
    with pytest.raises(HTTPException, match='409'):
        await start(db_session, s, c)
    cancelled = cancel_long_casting(s, c, record.id)
    assert cancelled.phase == 'interrupted' and c.concentration is None
    assert (await start(db_session, s, c, request_id=record.id)).phase == 'interrupted'
    assert c.concentration is None and (c.spell_slots, c.equipment) == costs
    new = await start(db_session, s, c)
    assert new.id != record.id and new.action_credits == {}
    await clear_concentration_effects_for_caster(db_session, s, c.id, spell_name=record.concentration_name)
    assert ledger(s, new).phase == 'casting' and c.concentration == new.concentration_name


@pytest.mark.parametrize('cause', ['voluntary', 'replacement', 'incapacitated', 'legacy_clear', 'unscoped_cleanup'])
async def test_actual_concentration_end_paths_never_pay(db_session, sample_session, sample_character, cause):
    s, c = sample_session, sample_character
    c.spell_slots = {'1st': 2}
    record = await start(db_session, s, c)
    credit_long_casting_action(s, c, record.id, interval_id='one')
    if cause == 'voluntary':
        await end_concentration_for_character(db_session, s, c)
    elif cause == 'replacement':
        await set_concentration_with_cleanup(db_session, s, c, 'Bless')
    elif cause == 'incapacitated':
        from services.combat_concentration_service import break_concentration_if_incapacitated
        c.conditions = ['unconscious']
        log = break_concentration_if_incapacitated(c, s.id)
        assert log.dice_result['broke']
        await clear_concentration_effects_for_caster(db_session, s, c.id, spell_name=log.dice_result['spell_name'])
    elif cause == 'unscoped_cleanup':
        c.concentration = None
        await clear_concentration_effects_for_caster(db_session, s, c.id)
    else:
        c.concentration = None
        reconcile_long_casting(s, c, record.id)
    await db_session.commit()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert ledger(s, record).phase == 'interrupted' and c.spell_slots == {'1st': 2}
    assert c.concentration == ('Bless' if cause == 'replacement' else None)
    assert credit_long_casting_action(s, c, record.id, interval_id='late').phase == 'interrupted'


async def test_begin_clears_old_tracked_effects_and_same_request_cannot_change_identity(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    await set_concentration_with_cleanup(db_session, s, c, 'Web')
    enemy = {'id': 'e', 'conditions': ['restrained'], 'condition_durations': {'restrained': 10}}
    track_concentration_condition(enemy, 'restrained', caster_id=c.id, spell_name='Web', condition_preexisting=False)
    s.game_state = {**s.game_state, 'enemies': [enemy]}
    record = await start(db_session, s, c)
    assert s.game_state['enemies'][0]['conditions'] == []
    with pytest.raises(HTTPException):
        await start(db_session, s, c, name='Mending', request_id=record.id)
    assert c.concentration == record.concentration_name


@pytest.mark.parametrize('new_concentration', [False, True])
async def test_final_transaction_replays_after_reload_without_second_effect(db_session, sample_session, sample_character, new_concentration):
    s, c = sample_session, sample_character
    c.spell_slots = {'1st': 3}
    record = await start(db_session, s, c)
    ready(s, c, record)
    assert c.concentration == record.concentration_name and c.spell_slots['1st'] == 3
    with pytest.raises(HTTPException): credit_long_casting_action(s, c, record.id, interval_id='extra')
    calls = []
    async def probe(db, session, actor, cast):
        calls.append(cast.id)
        actor.spell_slots = {'1st': actor.spell_slots['1st'] - 1}
        if new_concentration:
            await set_concentration_with_cleanup(db, session, actor, 'Synthetic resulting effect')
        return {'probe': cast.id, 'paid': 1, 'private_target': cast.target_ids[0]}
    first = await finish_long_casting(db_session, s, c, record.id, resolve=probe)
    await db_session.commit()
    await db_session.refresh(s)
    await db_session.refresh(c)
    again = await finish_long_casting(db_session, s, c, record.id, resolve=probe)
    assert again == first and calls == [record.id] and c.spell_slots['1st'] == 2
    assert c.concentration == ('Synthetic resulting effect' if new_concentration else None)
    assert 'private_target' not in str(public_gameplay_state(s))
    assert (await start(db_session, s, c, request_id=record.id)).phase == 'completed'
    assert c.concentration == ('Synthetic resulting effect' if new_concentration else None)


@pytest.mark.parametrize('failure', ['before_pay', 'after_pay', 'after_effect', 'bad_receipt'])
async def test_failed_executor_restores_ready_hold_costs_and_effects(db_session, sample_session, sample_character, failure):
    s, c = sample_session, sample_character
    c.spell_slots = {'1st': 3}
    record = await start(db_session, s, c)
    ready(s, c, record)
    await db_session.commit()
    async def broken(db, session, actor, cast):
        if failure != 'before_pay': actor.spell_slots = {'1st': 2}
        if failure in {'after_effect', 'bad_receipt'}:
            await set_concentration_with_cleanup(db, session, actor, 'Synthetic failed effect')
        if failure == 'bad_receipt': return None
        raise ValueError('synthetic fault')
    with pytest.raises(ValueError): await finish_long_casting(db_session, s, c, record.id, resolve=broken)
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert ledger(s, record).phase == 'ready'
    assert c.spell_slots['1st'] == 3 and c.concentration == record.concentration_name
    assert ledger(s, record).receipt is None


@pytest.mark.parametrize('name,level,ritual', [('Magic Missile', 1, False), ('Mending', 1, False),
    ('Identify', 0, False), ('Identify', 1, True), ('Find Familiar', 1, True), ('Unknown', 1, False)])
async def test_no_ritual_inference_or_unknown_short_cadence(db_session, sample_session, sample_character, name, level, ritual):
    s, c = sample_session, sample_character
    before = deepcopy(s.game_state)
    with pytest.raises(HTTPException):
        await begin_long_casting(db_session, s, c, {'name_en': name}, request_id='invalid', spell_level=level, ritual=ritual)
    assert s.game_state == before and not c.concentration


async def test_time_alone_never_credits_and_unfinished_never_runs_executor(db_session, sample_session, sample_character):
    from services.world_state_service import advance_world_time
    s, c = sample_session, sample_character
    record = await start(db_session, s, c, name='Mending')
    advance_world_time(s, 60, source_action_id='synthetic-unrelated-travel')
    assert ledger(s, record).action_credits == {}
    async def forbidden(*args): raise AssertionError('an unfinished spell executed')
    with pytest.raises(HTTPException): await finish_long_casting(db_session, s, c, record.id, resolve=forbidden)
    cancel_long_casting(s, c, record.id)
    with pytest.raises(HTTPException): await finish_long_casting(db_session, s, c, record.id, resolve=forbidden)


async def test_incapacitated_ready_caster_cannot_complete(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    record = await start(db_session, s, c)
    ready(s, c, record)
    c.conditions = ['stunned']
    async def forbidden(*args): raise AssertionError('incapacitated caster executed')
    with pytest.raises(HTTPException): await finish_long_casting(db_session, s, c, record.id, resolve=forbidden)
    assert ledger(s, record).phase == 'interrupted' and c.concentration is None


@pytest.mark.parametrize('after_commit', [False, True])
async def test_begin_and_credit_transaction_failures_reload_without_extra_progress(db_session, sample_session, sample_character, after_commit):
    s, c = sample_session, sample_character
    request_id = str(uuid4())
    record = await start(db_session, s, c, request_id=request_id)
    credit_long_casting_action(s, c, record.id, interval_id='authoritative-interval')
    if after_commit: await db_session.commit()
    else: await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(c)
    if not after_commit:
        assert not read_gameplay_state(s).adjudication.long_castings and not c.concentration
    retried = await start(db_session, s, c, request_id=request_id)
    credit_long_casting_action(s, c, retried.id, interval_id='authoritative-interval')
    await db_session.commit()
    assert len(ledger(s, retried).action_credits) == 1
    assert c.concentration == retried.concentration_name


@pytest.mark.parametrize('change', ['key', 'duplicate_actor', 'sequence', 'premature_ready', 'terminal_receipt'])
async def test_corrupt_saved_ledger_fails_closed(db_session, sample_session, sample_character, change):
    s, c = sample_session, sample_character
    record = await start(db_session, s, c)
    state = deepcopy(s.game_state)
    records = state['gameplay']['adjudication']['long_castings']
    row = records[record.id]
    if change == 'key': row['id'] = 'another'
    elif change == 'duplicate_actor': records['another'] = {**row, 'id': 'another'}
    elif change == 'sequence': row['action_credits'] = {'one': 7}
    elif change == 'premature_ready': row['phase'] = 'ready'
    elif change == 'terminal_receipt': row['receipt'] = {'fake': True}
    s.game_state = state
    with pytest.raises(HTTPException, match='409'): read_gameplay_state(s)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_actual_end_http_fault_and_old_retry_cannot_cancel_new_attempt(client, db_session,
        sample_session, sample_character, sample_user, monkeypatch, after_commit):
    from api.auth import create_token
    from api.combat import concentration as endpoint
    s, c = sample_session, sample_character
    c.spell_slots = {'1st': 2}
    record = await start(db_session, s, c)
    await db_session.commit()
    url = f'/game/combat/{s.id}/concentration/end'
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    body = {'character_id': c.id, 'request_id': str(uuid4())}
    original = endpoint.commit_revisioned
    async def broken(db, session, **kwargs):
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('synthetic end response fault')
    monkeypatch.setattr(endpoint, 'commit_revisioned', broken)
    with pytest.raises(RuntimeError): await client.post(url, headers=headers, json=body)
    monkeypatch.setattr(endpoint, 'commit_revisioned', original)
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert (ledger(s, record).phase == 'interrupted') is after_commit
    done = await client.post(url, headers=headers, json=body)
    assert done.status_code == 200, done.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert ledger(s, record).phase == 'interrupted' and c.spell_slots['1st'] == 2
    new = await start(db_session, s, c)
    await db_session.commit()
    again = await client.post(url, headers=headers, json=body)
    assert again.json() == done.json()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert ledger(s, new).phase == 'casting' and c.concentration == new.concentration_name


async def test_actual_end_http_uses_current_controller_before_receipt_replay(client, db_session,
        sample_session, sample_character, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c = sample_session, sample_character
    guest = User(id=str(uuid4()), username='long-casting-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(s, c, user_id=guest.id)
    record = await start(db_session, s, c)
    await db_session.commit()
    def auth(user): return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}
    url, body = f'/game/combat/{s.id}/concentration/end', {'character_id': c.id, 'request_id': str(uuid4())}
    assert (await client.post(url, headers=auth(sample_user), json=body)).status_code == 403
    done = await client.post(url, headers=auth(guest), json=body)
    assert done.status_code == 200, done.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert ledger(s, record).phase == 'interrupted'
    set_character_control(s, c, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url, headers=auth(guest), json=body)).status_code == 403
    assert (await client.post(url, headers=auth(sample_user), json=body)).json() == done.json()


from tests.integration.test_active_concentration import (concentration_battle, decision, damage_battle,
    hit_battle, active_battle, protection_battle, incoming_battle, roll_damage)  # noqa: F401, E402


@pytest.mark.parametrize('choice', ['decline', 'indomitable'])
async def test_actual_damage_choice_ends_or_keeps_casting_once(client, db_session, concentration_battle,
        combat_server_dice, choice):
    import asyncio
    s, _, combat, headers, caster, _, _ = concentration_battle
    caster.spell_slots = {'1st': 2}
    record = await start(db_session, s, caster)
    credit_long_casting_action(s, caster, record.id, interval_id='before-injury')
    await db_session.commit()
    combat_server_dice(d20=[10, 1], damage=[8])
    waiting, request = await roll_damage(client, concentration_battle)
    assert waiting['pending_concentration']
    url = f'/game/combat/{s.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'long_castings' not in str(snapshot) and 'private-test-object' not in str(snapshot)
    prompt = snapshot['turn_states'][caster.id]['pending_indomitable']
    answer = decision(caster, combat, prompt, choice)
    await db_session.refresh(caster)
    hp = caster.hp_current
    combat_server_dice(d20=[20])
    responses = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(response.status_code == 200 for response in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await db_session.refresh(s)
    await db_session.refresh(caster)
    assert ledger(s, record).phase == ('casting' if choice == 'indomitable' else 'interrupted')
    assert len(ledger(s, record).action_credits) == 1 and caster.hp_current == hp
    assert caster.spell_slots['1st'] == 2
    assert caster.class_resources['indomitable_remaining'] == (0 if choice == 'indomitable' else 1)
    root = await client.post(url+'/damage-roll', headers=headers, json=request)
    assert root.status_code == 200 and not root.json()['pending_concentration']
    assert root.json()['concentration_check']['broke'] is (choice == 'decline')


async def test_finalization_under_real_campaign_lock_across_new_sessions(db_session, sample_session, sample_character):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from models import Session, Character
    from services.gameplay_lock import gameplay_session_lock
    s, c = sample_session, sample_character
    c.spell_slots = {'1st': 2}
    record = await start(db_session, s, c)
    ready(s, c, record)
    await db_session.commit()
    sid, cid = s.id, c.id
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    calls = []
    async def probe(db, session, caster, cast):
        calls.append(cast.id)
        caster.spell_slots = {'1st': caster.spell_slots['1st'] - 1}
        return {'probe': cast.id, 'once': True}
    async def command():
        async with gameplay_session_lock(sid):
            async with factory() as db:
                session, caster = await db.get(Session, sid), await db.get(Character, cid)
                result = await finish_long_casting(db, session, caster, record.id, resolve=probe)
                await db.commit()
                return result
    results = await asyncio.gather(command(), command())
    assert results[0] == results[1] and calls == [record.id]
    assert await command() == results[0]
    await db_session.refresh(c)
    assert c.spell_slots == {'1st': 1}


async def test_live_material_validation_in_executor_does_not_precharge_or_recharge(db_session, sample_session, sample_character):
    from services.spell_material_service import plan_spell_material, pay_spell_material
    from services.spell_service import spell_service
    s, c = sample_session, sample_character
    c.char_class, c.spell_slots = 'Wizard', {'1st': 2}
    c.equipment = {'gear': [], 'gold': 1000}
    record = await start(db_session, s, c)
    ready(s, c, record)
    await db_session.commit()
    async def probe(db, session, caster, cast):
        # This is a live material/slot probe, not Identify's identification effect.
        plan = plan_spell_material(caster, {'name_en': 'Identify', 'level': 1})
        slots, error = spell_service.consume_slot(caster.spell_slots, 1)
        assert not error
        caster.spell_slots = slots
        receipt = pay_spell_material(caster, plan)
        return {'probe_only': True, 'material_cost': receipt}
    with pytest.raises(HTTPException): await finish_long_casting(db_session, s, c, record.id, resolve=probe)
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert c.spell_slots == {'1st': 2} and ledger(s, record).phase == 'ready'
    c.equipment = {'gold': 1000, 'gear': [
        {'name': 'Pearl', 'material_kind': 'pearl', 'material_value_cp': 10000},
        {'name': 'Owl Feather'}]}
    first = await finish_long_casting(db_session, s, c, record.id, resolve=probe)
    await db_session.commit()
    assert c.spell_slots == {'1st': 1} and len(c.equipment['gear']) == 2
    c.equipment = {'gear': [], 'gold': 1000}
    assert await finish_long_casting(db_session, s, c, record.id, resolve=probe) == first
    assert c.spell_slots == {'1st': 1}


@pytest.mark.parametrize('retry_old_first', [False, True])
async def test_legacy_concentration_loss_does_not_trap_the_caster_in_an_active_record(db_session,
        sample_session, sample_character, retry_old_first):
    s, c = sample_session, sample_character
    record = await start(db_session, s, c)
    c.concentration = None
    await db_session.commit()
    await db_session.refresh(s)
    await db_session.refresh(c)
    if retry_old_first:
        replay = await start(db_session, s, c, request_id=record.id)
        assert replay.phase == 'interrupted' and c.concentration is None
    new = await start(db_session, s, c)
    assert ledger(s, record).phase == 'interrupted'
    assert ledger(s, new).phase == 'casting' and c.concentration == new.concentration_name
    assert (await start(db_session, s, c, request_id=record.id)).phase == 'interrupted'
    assert c.concentration == new.concentration_name
