"""Arrival Ready damage -> paid Rebuke counter -> the same return command."""
import asyncio
from copy import deepcopy

import pytest

from services.combat_banishment_return_hazard_service import _events
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import PENDING_MOVE
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_return_hazards import (
    turn_hazard_battle, hazard_battle, refresh,  # noqa: F401
)
from tests.integration.test_banishment_return_ready import prepare
from tests.integration.test_banishment_return_commands import setup
from tests.integration.test_movement_defense_counterspell import arm_counters
from tests.integration.test_long_casting_counterspell import choice, prompt, react
from tests.integration.test_indomitable_hazards import choice as hit_choice

pytestmark = pytest.mark.integration


async def begin(client, db, battle, dice, *, root='turn', start=True, character=False):
    s, hero, ward, combat, headers, url = battle
    if root == 'turn':
        url, headers, command = await prepare(db, battle)
        endpoint = '/end-turn'
    else:
        url, headers, endpoint, command = await setup(db, battle, 'end' if root == 'end' else 'concentration', 'ready')
    ward.known_spells = ['Hellish Rebuke']
    ward.spell_slots = {'1st': 2, '4th': 1}
    ward.derived = {**ward.derived, 'ac': 10, 'spell_save_dc': 17}
    ward.equipment = {}
    if not character:
        ready = {**combat.turn_states[hero.id]['ready_action'], 'actor_id': 'enemy', 'actor_name': 'Watcher'}
        combat.turn_states = {**combat.turn_states, hero.id: {'movement_used': 2}, 'enemy': {'ready_action': ready}}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 2, 'y': 2}}
    await db.commit()
    dice(d20=[18], damage=[3])
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200, first.text
    if character:
        await react(client, s, headers, hit_choice(hero, combat, first.json()['reaction_prompt'], 'ready_attack', target_id=ward.id))
    await refresh(db, battle)
    incoming = combat.turn_states[ward.id]['pending_attack_reaction']
    assert incoming['resolution_stage'] == 'after_damage'
    before_hp = ward.hp_current
    peer = await arm_counters(db, s, combat, ward)
    cast = hit_choice(ward, combat, incoming, 'hellish_rebuke', spell_slot_level=4)
    if start:
        result = await react(client, s, headers, cast)
        assert result['pending_counterspell'], result
        if result['reaction_prompt']['caster_id'] == ward.id:
            await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    return endpoint, command, cast, peer, before_hp


@pytest.mark.parametrize('root', ['turn', 'command'])
@pytest.mark.parametrize('reply', ['counterspell', 'decline'])
async def test_arrival_finishes_once_after_rebuke_counter(client, db_session, turn_hazard_battle,
        combat_server_dice, root, reply):
    s, hero, ward, combat, headers, url = turn_hazard_battle
    endpoint, command, cast, peer, before_hp = await begin(client, db_session,
        turn_hazard_battle, combat_server_dice, root=root)
    await refresh(db_session, turn_hazard_battle)
    token = turn_token(combat)
    assert ward.hp_current == before_hp < 60 and ward.spell_slots == {'1st': 2, '4th': 0}
    assert _events(combat)[0]['status'] != 'complete'
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert window.cast_state['movement_chain']['arrival']['event']['target_id'] == ward.id
    assert bool(window.cast_state['movement_chain']['arrival'].get('command')) is (root == 'command')
    combat_server_dice(d20=[1] if reply == 'counterspell' else [20], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), reply,
        spell_slot_level=4 if reply == 'counterspell' else None)
    responses = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=counter) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    done = responses[0].json()
    assert not done['pending_counterspell'] and not done['pending_movement'] and not done['reaction_prompt'], done
    assert done['reaction_effect']['damage_dealt'] == (20 if reply == 'counterspell' else 0)
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == before_hp and ward.spell_slots == {'1st': 2, '4th': 0}
    assert turn_token(combat) == token and _events(combat)[0]['status'] == 'complete'
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 2}
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert not combat.turn_states[ward.id].get('movement_used')
    assert not any(state.get(PENDING_MOVE) for state in combat.turn_states.values())
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert s.game_state['enemies'][0]['hp_current'] == (80 if reply == 'counterspell' else 100)
    for path, body in [(endpoint, command), ('/reaction', cast), ('/reaction', counter)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
        assert not replay.json().get('pending_counterspell')


@pytest.mark.parametrize('root', ['turn', 'command'])
@pytest.mark.parametrize('phase', ['cast', 'counter'])
@pytest.mark.parametrize('fault', ['effect', 'before_commit', 'after_commit'])
async def test_arrival_faults_keep_single_payment_and_contact(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, root, phase, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    from services import rebuke_counterspell_service as rules
    s, _, ward, combat, headers, url = turn_hazard_battle
    endpoint, command, cast, peer, hp = await begin(client, db_session, turn_hazard_battle,
        combat_server_dice, root=root, start=phase != 'cast')
    body = cast if phase == 'cast' else choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    method = 'continue_cast' if phase == 'cast' else 'resolve_paid_enemy_rebuke'
    real, commit = getattr(rules, method), AsyncSession.commit
    async def fail_effect(*args, **kwargs):
        await real(*args, **kwargs)
        raise RuntimeError('arrival rebuke fault')
    async def fail_commit(self):
        if fault == 'after_commit': await commit(self)
        raise RuntimeError('arrival rebuke fault')
    monkeypatch.setattr(rules, method, fail_effect if fault == 'effect' else real)
    monkeypatch.setattr(AsyncSession, 'commit', fail_commit if fault != 'effect' else commit)
    combat_server_dice(d20=[1], damage=[4])
    with pytest.raises(RuntimeError, match='arrival rebuke fault'):
        await react(client, s, headers, body)
    monkeypatch.setattr(rules, method, real)
    monkeypatch.setattr(AsyncSession, 'commit', commit)
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == hp
    assert ward.spell_slots['4th'] == int(phase == 'cast' and fault != 'after_commit')
    assert s.game_state['enemies'][0]['hp_current'] == (80 if phase == 'counter' and fault == 'after_commit' else 100)
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, body)
    if phase == 'cast':
        await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
        done = await react(client, s, headers, choice(peer, combat,
            await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert not done['reaction_prompt'] and done['reaction_effect']['damage_dealt'] == 20
    replay = await client.post(url+endpoint, headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text
    await refresh(db_session, turn_hazard_battle)
    assert _events(combat)[0]['status'] == 'complete' and ward.hp_current == hp


@pytest.mark.parametrize('change', ['event_id', 'candidate', 'position', 'command_id', 'command_payload', 'command_effect'])
async def test_replaced_arrival_or_command_is_not_resumed(client, db_session, turn_hazard_battle,
        combat_server_dice, change):
    from services.combat_banishment_service import LEDGER_KEY
    from services.combat_banishment_return_command_service import FRAME
    s, _, ward, combat, headers, _ = turn_hazard_battle
    _, _, cast, peer, hp = await begin(client, db_session, turn_hazard_battle,
        combat_server_dice, root='command')
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    await refresh(db_session, turn_hazard_battle)
    grid = deepcopy(combat.grid_data)
    event = grid[LEDGER_KEY]['casts']['command-return']['targets'][ward.id]['return_event']
    if change == 'event_id': event['id'] = 'replacement-event'
    elif change == 'candidate': event['ready_candidates'][0]['actor_position']['x'] += 1
    elif change == 'position': combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 8}}
    elif change == 'command_id': grid[FRAME]['id'] = 'replacement-command'
    elif change == 'command_payload': grid[FRAME]['payload']['request_id'] = 'replacement-request'
    else: grid[FRAME]['response']['narration'] = 'replacement effect'
    combat.grid_data = grid
    await db_session.commit()
    expected = deepcopy(combat.grid_data)
    rejected = await client.post(f'/game/combat/{s.id}/reaction', headers=headers, json=counter)
    assert rejected.status_code == 409
    done = await react(client, s, headers, {**counter, 'reaction_type': 'decline', 'spell_slot_level': None})
    assert done['reaction_effect']['cancelled'] and done['reaction_effect']['damage_dealt'] == 0
    await refresh(db_session, turn_hazard_battle)
    assert combat.grid_data == expected and ward.hp_current == hp
    assert ward.spell_slots['4th'] == 0
    await db_session.refresh(peer)
    assert peer.spell_slots['4th'] == 1
    assert s.game_state['enemies'][0]['hp_current'] == 100
    assert not read_gameplay_state(s).adjudication.instant_counter_windows
    assert (await react(client, s, headers, cast))['reaction_effect']['cancelled']


@pytest.mark.parametrize('root', ['turn', 'command'])
@pytest.mark.parametrize('never', [False, True])
async def test_ai_counter_takeover_completes_original_arrival(client, db_session, turn_hazard_battle,
        combat_server_dice, root, never):
    from services.character_control_service import set_character_control, reconcile_control_change
    s, _, _, combat, headers, url = turn_hazard_battle
    endpoint, command, cast, peer, _ = await begin(client, db_session, turn_hazard_battle, combat_server_dice, root=root)
    for obj in (s, combat, peer): await db_session.refresh(obj)
    if never: peer.class_resources = {'counterspell_policy': 'never'}
    set_character_control(s, peer, user_id=None)
    combat_server_dice(d20=[20 if never else 1], damage=[4])
    assert await reconcile_control_change(db_session, s)
    await db_session.commit()
    done = await react(client, s, headers, cast)
    assert not done['reaction_prompt'] and done['reaction_effect']['damage_dealt'] == (0 if never else 20)
    assert not (await client.post(url+endpoint, headers=headers, json=command)).json()['reaction_prompt']


@pytest.mark.parametrize('save_choice', ['indomitable', 'decline'])
async def test_arrival_character_attacker_save_resumes_original_return(client, db_session,
        turn_hazard_battle, combat_server_dice, save_choice):
    s, hero, ward, combat, headers, url = turn_hazard_battle
    endpoint, command, cast, peer, hp = await begin(client, db_session, turn_hazard_battle,
        combat_server_dice, character=True)
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    waiting = await react(client, s, headers, counter)
    assert waiting['pending_save'] and waiting['reaction_prompt']['reactor_character_id'] == hero.id
    assert waiting['reaction_prompt']['trigger'] == 'failed_saving_throw'
    combat_server_dice(d20=[20], damage=[4])
    done = await react(client, s, headers, hit_choice(hero, combat, waiting['reaction_prompt'], save_choice))
    assert not done['reaction_prompt'] and not done['pending_save']
    await refresh(db_session, turn_hazard_battle)
    assert hero.hp_current == (50 if save_choice == 'indomitable' else 40)
    assert hero.class_resources['indomitable_remaining'] == (1 if save_choice == 'indomitable' else 2)
    assert ward.hp_current == hp and ward.spell_slots['4th'] == 0
    assert _events(combat)[0]['status'] == 'complete'
    assert combat.turn_states[hero.id]['reaction_used']
    for path, body in [(endpoint, command), ('/reaction', cast), ('/reaction', counter)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'] and not replay.json()['pending_save'], replay.text


async def test_manual_end_waits_until_arrival_rebuke_finishes(client, db_session, turn_hazard_battle, combat_server_dice):
    from sqlalchemy import select
    from models import CombatState
    s, _, ward, combat, headers, url = turn_hazard_battle
    endpoint, command, cast, peer, hp = await begin(client, db_session, turn_hazard_battle, combat_server_dice, root='end')
    await db_session.refresh(s)
    assert s.combat_active
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, headers, choice(peer, combat,
        await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4))
    assert done['combat_over'] and done['reaction_effect']['damage_dealt'] == 20
    await db_session.refresh(s)
    await db_session.refresh(ward)
    assert not s.combat_active and ward.hp_current == hp
    assert (await db_session.execute(select(CombatState).where(CombatState.session_id == s.id))).scalar_one_or_none() is None
    for path, body in [(endpoint, command), ('/reaction', cast)]:
        replay = await client.post(url+path, headers=headers, json=body)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text


async def test_return_ready_move_dragged_target_rebuke_completes_arrival(client, db_session,
        turn_hazard_battle, combat_server_dice):
    from services.combat_ready_action_service import build_ready_attack_payload
    s, hero, ward, combat, headers, url = turn_hazard_battle
    _, _, command = await prepare(db_session, turn_hazard_battle, action='move')
    first = await client.post(url+'/end-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['reaction_prompt']['trigger'] == 'readied_move', first.text
    release = hit_choice(hero, combat, first.json()['reaction_prompt'], 'ready_move', target_id=ward.id)
    await refresh(db_session, turn_hazard_battle)
    ward.conditions = ['grappled']
    ward.condition_durations = {'grappled': {'source_id': hero.id}}
    ward.known_spells, ward.spell_slots, ward.equipment = ['Hellish Rebuke'], {'4th': 1}, {}
    ward.derived = {**ward.derived, 'ac': 10, 'spell_save_dc': 17}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 3, 'y': 2}}
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': build_ready_attack_payload(
        actor_id='enemy', actor_name='Watcher', target_id=ward.id, target_name=ward.name, is_ranged=False)}}
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[3])
    released = await react(client, s, headers, release)
    assert released.get('reaction_prompt') and released['reaction_prompt']['resolution_stage'] == 'after_damage', released
    peer = await arm_counters(db_session, s, combat, ward)
    hp = ward.hp_current
    cast = hit_choice(ward, combat, combat.turn_states[ward.id]['pending_attack_reaction'], 'hellish_rebuke', spell_slot_level=4)
    waiting = await react(client, s, headers, cast)
    assert waiting['pending_counterspell']
    await db_session.refresh(s)
    window = next(iter(read_gameplay_state(s).adjudication.instant_counter_windows.values()))
    assert len(window.cast_state['movement_chain']['frames']) == 2
    await react(client, s, headers, choice(peer, combat, await prompt(client, s, peer, headers), 'decline'))
    combat_server_dice(d20=[1], damage=[4])
    counter = choice(peer, combat, await prompt(client, s, peer, headers), 'counterspell', spell_slot_level=4)
    done = await react(client, s, headers, counter)
    assert not done['reaction_prompt'] and done['reaction_effect']['damage_dealt'] == 20
    await refresh(db_session, turn_hazard_battle)
    assert ward.hp_current == hp and ward.spell_slots['4th'] == 0
    assert _events(combat)[0]['status'] == 'complete'
    assert combat.entity_positions[hero.id] == {'x': 2, 'y': 1}
    assert combat.entity_positions[ward.id] == {'x': 2, 'y': 2}
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert not any(state.get(PENDING_MOVE) for state in combat.turn_states.values())
    for endpoint, body in [('/end-turn', command), *[('/reaction', b) for b in (release, cast, counter)]]:
        replay = await client.post(url+endpoint, headers=headers, json=body)
        assert replay.status_code == 200 and not replay.json()['reaction_prompt'], replay.text


async def test_return_counter_current_guest_owns_choice_and_receipts(client, db_session, turn_hazard_battle,
        combat_server_dice, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, _, ward, combat, headers, url = turn_hazard_battle
    endpoint, command, cast, peer, _ = await begin(client, db_session, turn_hazard_battle, combat_server_dice, root='command')
    pending = await prompt(client, s, peer, headers)
    for obj in (s, combat, peer, ward): await db_session.refresh(obj)
    guest = User(id=str(uuid4()), username='arrival-rebuke-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())])
    for actor in (peer, ward): set_character_control(s, actor, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    counter = choice(peer, combat, pending, 'counterspell', spell_slot_level=4)
    assert pending['pending_reaction_id'] not in (await client.get(url, headers=headers)).text
    for body in (cast, counter):
        assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    combat_server_dice(d20=[1], damage=[4])
    done = await react(client, s, guest_headers, counter)
    assert not done['reaction_prompt'] and done['reaction_effect']['damage_dealt'] == 20
    for body in (cast, counter):
        assert not (await react(client, s, guest_headers, body))['reaction_prompt']
        assert (await client.post(url+'/reaction', headers=headers, json=body)).status_code == 403
    assert not (await client.post(url+endpoint, headers=headers, json=command)).json()['reaction_prompt']
