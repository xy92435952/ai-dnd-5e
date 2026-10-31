"""A paid nonray Ready spell owns its injury reactions and original move."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare
from tests.integration.test_indomitable_hazards import choice
from tests.ready_trigger_helpers import post_with_ready_release
from tests.integration.test_banishment_return_hazards import turn_hazard_battle, hazard_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def start(client, db, battle, intent, dice, *, kind='character', missile=False):
    session, caster, combat, headers, _, ward = battle
    url, move, source = await prepare(client, db, battle, intent, caster_kind=kind, missile=missile)
    await db.refresh(caster)
    caster.class_resources = {'indomitable_remaining': 0}
    await db.refresh(ward)
    ward.known_spells = ['Hellish Rebuke']
    await db.commit()
    dice(d20=[15], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    assert first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['resolution_stage'] == 'after_damage' and 'ray_progress' not in prompt
    assert [o['type'] for o in prompt['options']] == ['hellish_rebuke']
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ray_after_origin' not in str(snapshot) and 'pending_ready_spell_hit' not in str(snapshot)
    assert snapshot['turn_states'][ward.id]['pending_attack_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
    return url, move, source, prompt


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('reaction', ['hellish_rebuke', 'decline'])
async def test_ready_injury_aftermath_resumes_original_move_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, missile, reaction):
    session, caster, combat, headers, _, ward = shield_battle
    caster_hp = caster.hp_current
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind, missile=missile)
    await db_session.refresh(ward)
    paid_hp = ward.hp_current
    assert paid_hp == 100 - (12 if missile else 6)
    answer = choice(ward, combat, prompt, reaction)
    combat_server_dice(d20=[1], damage=[3])
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    assert replies[0].json() == replies[1].json()
    done = replies[0].json()
    assert not done.get('pending_after_damage') and not done.get('pending_movement')
    assert (await client.post(url+'/move', headers=headers, json=move)).json() == done['movement_result']
    for obj in (caster, ward, combat, session):
        await db_session.refresh(obj)
    assert ward.hp_current == paid_hp and ward.spell_slots['1st'] == (2 if reaction == 'hellish_rebuke' else 3)
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    assert 'pending_ready_spell_hit' not in combat.turn_states[source]
    expected = 6 if reaction == 'hellish_rebuke' else 0
    assert (caster.hp_current if kind == 'character' else session.game_state['enemies'][0]['hp_current']) == (caster_hp if kind == 'character' else 100) - expected
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_return_hazard_finishes_before_ready_rebuke(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    from tests.integration.test_banishment_return_ready_damage import setup
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, passenger = await setup(client, db_session, shield_battle, combat_turn_intent,
        kind=kind, missile=True)
    ward.known_spells = ['Hellish Rebuke']
    caster.class_resources = {'indomitable_remaining': 0}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    concentration = choice(ward, combat, first.json()['reaction_prompt'], 'decline')
    returned = await client.post(url+'/reaction', headers=headers, json=concentration)
    assert returned.status_code == 200, returned.text
    assert returned.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    hazard = choice(passenger, combat, returned.json()['reaction_prompt'], 'decline')
    aftermath = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert aftermath.status_code == 200, aftermath.text
    p = aftermath.json()['reaction_prompt']
    assert p['reactor_character_id'] == ward.id and p['resolution_stage'] == 'after_damage'
    await db_session.refresh(ward)
    await db_session.refresh(passenger)
    assert ward.hp_current == 88 and passenger.hp_current == 57
    combat_server_dice(d20=[1], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, p, 'hellish_rebuke'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for req in (concentration, hazard):
        replay = await client.post(url+'/reaction', headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json().get('pending_movement')
        assert not replay.json().get('pending_after_damage') and not replay.json().get('pending_save'), replay.text
    root = (await client.post(url+'/move', headers=headers, json=move)).json()
    assert root == done.json()['movement_result']
    for obj in (ward, passenger, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 88 and passenger.hp_current == 57
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert combat.entity_positions[passenger.id] == {'x': 10, 'y': 5}


async def test_ready_rebuke_keeps_save_choice_and_each_receipt(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, missile=True)
    await db_session.refresh(caster)
    caster.class_resources = {'indomitable_remaining': 1}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rebuke = choice(ward, combat, prompt, 'hellish_rebuke')
    pending = await client.post(url+'/reaction', headers=headers, json=rebuke)
    assert pending.status_code == 200 and pending.json()['pending_after_damage'], pending.text
    snapshot = (await client.get(url, headers=headers)).json()
    save = snapshot['turn_states'][caster.id]['pending_indomitable']
    assert 'continuation' not in save and 'ray_after_origin' not in str(snapshot)
    await db_session.refresh(caster)
    await db_session.refresh(ward)
    assert caster.hp_current == 12 and ward.hp_current == 88 and ward.spell_slots['1st'] == 2
    combat_server_dice(d20=[20])
    answer = choice(caster, combat, save, 'indomitable')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json()['dice_roll']['result'] == 20
    for obj in (caster, ward):
        await db_session.refresh(obj)
    assert caster.hp_current == 9 and caster.class_resources['indomitable_remaining'] == 0
    assert ward.hp_current == 88 and ward.spell_slots['1st'] == 2
    for req in (rebuke, answer):
        replay = await client.post(url+'/reaction', headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json().get('pending_after_damage')
        assert not replay.json().get('pending_movement') and not replay.json().get('pending_save'), replay.text
        assert replay.json()['reaction_effect']['damage'] == 3

    root = (await client.post(url+'/move', headers=headers, json=move)).json()
    moved = done.json()['movement_result']
    # The move and the source's save have distinct character perspectives.
    assert {k: v for k, v in root.items() if k != 'combat'} == {k: v for k, v in moved.items() if k != 'combat'}
    assert root['combat']['entities'] == moved['combat']['entities']


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_ready_rebuke_commit_fault_replays_without_double_payment(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, after_commit, kind):
    from sqlalchemy.ext.asyncio import AsyncSession
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind, missile=True)
    answer = choice(ward, combat, prompt, 'hellish_rebuke')
    commit = AsyncSession.commit
    async def fail(db):
        # The counter adapter batches child revisions; inject at the actual
        # transaction boundary, including the committed-but-lost response.
        if after_commit:
            await commit(db)
        raise RuntimeError('Ready aftermath commit fault')
    monkeypatch.setattr(AsyncSession, 'commit', fail)
    combat_server_dice(d20=[1], damage=[3])
    with pytest.raises(RuntimeError, match='Ready aftermath commit fault'):
        await client.post(url+'/reaction', headers=headers, json=answer)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    for obj in (ward, caster, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 88 and ward.spell_slots['1st'] == (2 if after_commit else 3)
    assert (caster.hp_current if kind == 'character' else session.game_state['enemies'][0]['hp_current']) == (
        (6 if kind == 'character' else 94) if after_commit else (12 if kind == 'character' else 100))
    combat_server_dice(d20=[1], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for obj in (ward, caster, session):
        await db_session.refresh(obj)
    assert ward.hp_current == 88 and ward.spell_slots['1st'] == 2
    assert (caster.hp_current if kind == 'character' else session.game_state['enemies'][0]['hp_current']) == (6 if kind == 'character' else 94)
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()


@pytest.mark.parametrize('kind', ['character', 'enemy'])
async def test_rebuke_can_down_ready_source_without_losing_paid_injury(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, kind=kind)
    await db_session.refresh(caster)
    await db_session.refresh(session)
    if kind == 'character':
        caster.hp_current = 1
    else:
        enemies = deepcopy(session.game_state['enemies'])
        enemies[0]['hp_current'] = 1
        session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    answer = choice(ward, combat, prompt, 'hellish_rebuke')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    if kind == 'enemy':
        assert done.json()['combat_over'] and done.json()['outcome'] == 'victory'
    else:
        await db_session.refresh(caster)
        assert caster.hp_current == 0 and not done.json()['combat_over']
    await db_session.refresh(ward)
    assert ward.hp_current == 94 and ward.spell_slots['1st'] == 2
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).json() == done.json()
    assert (await client.post(url+'/move', headers=headers, json=move)).json() == done.json()['movement_result']


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
@pytest.mark.parametrize('absent', ['source', 'target'])
async def test_absent_ready_rebuke_closes_without_new_damage_or_cost(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, status, absent):
    from tests.integration.test_banishment_defense_recovery import mark_absent
    from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, missile=True)
    await mark_absent(db_session, session, combat, caster if absent == 'source' else ward, status)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    snapshot = (await client.get(url, headers=headers)).json()
    p = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert p['cancellation_reason'] == 'participant_absent' and p['options'] == []
    done = await client.post(url+'/reaction', headers=headers, json=choice(ward, combat, prompt, 'hellish_rebuke'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for obj in (caster, ward):
        await db_session.refresh(obj)
    assert caster.hp_current == 12 and ward.hp_current == 88 and ward.spell_slots['1st'] == 3
    assert not done.json()['pending_after_damage']


@pytest.mark.parametrize('changed', ['event', 'parent', 'turn'])
async def test_ready_aftermath_rejects_detached_identity_atomically(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, changed):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, missile=True)
    from services.combat_movement_frame_service import movement_frame, save_movement_frame
    await db_session.refresh(combat)
    original = deepcopy(combat.turn_states)
    if changed == 'parent':
        parent = deepcopy(movement_frame(combat, ward.id, 0))
        parent['ready_actions'][-1]['actor_id'] = 'wrong-source'
        save_movement_frame(combat, ward.id, parent)
    else:
        states = deepcopy(combat.turn_states)
        frame = states[source]['pending_ready_spell_hit']
        if changed == 'event':
            frame['context']['damage_concentration']['aftermath']['origin']['event_id'] = 'wrong-event'
        else:
            frame['turn_token'] = 'wrong-turn'
        combat.turn_states = states
    await db_session.commit()
    answer = choice(ward, combat, prompt, 'hellish_rebuke')
    combat_server_dice(d20=[1], damage=[3])
    bad = await client.post(url+'/reaction', headers=headers, json=answer)
    assert bad.status_code == 409, bad.text
    for obj in (ward, caster, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 88 and ward.spell_slots['1st'] == 3 and caster.hp_current == 12
    combat.turn_states = original
    await db_session.commit()
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text


async def test_ready_aftermath_follows_current_controller_http_and_ws(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source, prompt = await start(client, db_session, shield_battle, combat_turn_intent,
        combat_server_dice, missile=True)
    for obj in (session, ward):
        await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='ready-aftermath-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=caster.user_id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    mine = (await client.get(url, headers=guest_headers)).json()
    host = (await client.get(url, headers=headers)).json()
    assert mine['turn_states'][ward.id]['pending_attack_reaction']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert not host['turn_states'][ward.id].get('pending_attack_reaction')
    answer = choice(ward, combat, prompt, 'hellish_rebuke')
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    for obj in (session, ward):
        await db_session.refresh(obj)
    set_character_control(session, ward, user_id=caster.user_id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=guest_headers, json=answer)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[caster.user_id, guest.id]))
    combat_server_dice(d20=[1], damage=[3])
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert {call.args[1] for call in sent.await_args_list} == {caster.user_id, guest.id}
    for packet in packets:
        assert packet['combat_revision'] == done.json()['combat_revision']
        assert packet['combat']['entities'][ward.id]['hp_current'] == 88
        assert packet['combat']['entities'][caster.id]['hp_current'] == 6
        assert not packet.get('reaction_prompt')
    for data in [mine, host, done.json(), *packets]:
        for private in ('ray_after_origin', 'ray_rebuke_event', 'damage_concentration', 'completed_ready_result', 'pending_ready_spell_hit'):
            assert private not in str(data)


async def test_arrival_ready_aftermath_completes_original_end_turn(client, db_session,
        turn_hazard_battle, combat_server_dice):
    from tests.integration.test_banishment_return_ready import prepare as prepare_arrival, event
    session, hero, ward, combat, _, _ = turn_hazard_battle
    url, headers, command = await prepare_arrival(db_session, turn_hazard_battle, action='spell')
    ward.known_spells, ward.spell_slots = ['Hellish Rebuke'], {'1st': 2}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200, first.text
    release = choice(hero, combat, first.json()['reaction_prompt'], 'ready_spell')
    waiting = await client.post(url+'/reaction', headers=headers, json=release)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == ward.id and prompt['resolution_stage'] == 'after_damage'
    answer = choice(ward, combat, prompt, 'hellish_rebuke')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['reaction_prompt'], done.text
    assert not done.json().get('pending_after_damage') and not done.json().get('pending_movement')
    for obj in (hero, ward, combat):
        await db_session.refresh(obj)
    assert ward.hp_current == 48 and ward.spell_slots['1st'] == 1
    assert hero.hp_current == 54 and hero.spell_slots['1st'] == 2
    assert event(combat, ward)['status'] == 'complete'
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    for path, req in [('/end-turn', command), ('/reaction', release), ('/reaction', answer)]:
        replay = await client.post(url+path, headers=headers, json=req)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json().get('pending_after_damage')


@pytest.mark.parametrize('kind', ['character', 'enemy'])
@pytest.mark.parametrize('mode', ['miss', 'shield', 'decline-shield'])
async def test_ready_aftermath_only_follows_actual_injury(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, kind, mode):
    session, caster, combat, headers, _, ward = shield_battle
    url, move, source = await prepare(client, db_session, shield_battle, combat_turn_intent,
        caster_kind=kind, missile=mode != 'miss')
    await db_session.refresh(ward)
    ward.known_spells = ['Shield', 'Hellish Rebuke']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    first = await post_with_ready_release(client, url, '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    early = None
    if mode != 'miss':
        early = choice(ward, combat, first.json()['reaction_prompt'], 'decline' if mode == 'decline-shield' else 'shield')
        first = await client.post(url+'/reaction', headers=headers, json=early)
        assert first.status_code == 200, first.text
    if mode == 'decline-shield':
        assert first.json()['reaction_prompt']['resolution_stage'] == 'after_damage'
        first = await client.post(url+'/reaction', headers=headers,
            json=choice(ward, combat, first.json()['reaction_prompt'], 'decline'))
        assert first.status_code == 200, first.text
    assert not first.json()['pending_movement'] and not first.json().get('pending_after_damage')
    if early:
        old = await client.post(url+'/reaction', headers=headers, json=early)
        assert old.status_code == 200 and not old.json().get('pending_after_damage')
        assert not old.json().get('pending_save') and not old.json().get('pending_movement'), old.text
    await db_session.refresh(ward)
    assert ward.hp_current == (88 if mode == 'decline-shield' else 100)
    assert ward.spell_slots['1st'] == (2 if mode == 'shield' else 3)
