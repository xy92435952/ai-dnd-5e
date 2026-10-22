"""Actual HTTP child defenses restore every level of a prepared movement chain."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from tests.ready_trigger_helpers import post_with_ready_release

from models import Character
from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_turn_state_service import DEFAULT_TURN_STATE
from services.combat_ready_action_service import build_ready_move_payload
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_reaction_move_defenses import prepare, answer, add_opportunity_enemy
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


def arm_move(combat, actor, target, destination):
    state = deepcopy(combat.turn_states.get(actor.id) or {})
    state.pop('pending_maneuver_move', None)
    state.update(reaction_used=False, action_used=True,
        ready_action=build_ready_move_payload(actor_id=actor.id, actor_name=actor.name,
            target_id=target.id, target_name=target.name, move_from=combat.entity_positions[actor.id],
            move_to=destination, move_distance=2))
    combat.turn_states = {**combat.turn_states, actor.id: state}


async def setup_chain(client, db, fixture, *, root_kind='normal', caster_kind='enemy', missile=True, reenter=False):
    session, combat, hero, carrier, headers, _, _ = fixture
    url, damage, maneuver, ward, caster = await prepare(client, db, fixture,
        caster_kind=caster_kind, missile=missile)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 19, 'y': 11}}
    combat.turn_states = {**combat.turn_states, hero.id: {**DEFAULT_TURN_STATE, **combat.turn_states[hero.id]}}
    root_actor, ready_actor, path = hero, carrier, [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]
    if root_kind == 'maneuver':
        root_actor = carrier
        ready_actor = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
            name='Prepared carrier', race='Human', char_class='Fighter', level=1, is_player=False,
            hp_current=30, ability_scores=deepcopy(carrier.ability_scores),
            derived={'hp_max': 30, 'ac': 15, 'base_speed': 60}, conditions=[], class_resources={})
        db.add(ready_actor)
        session.game_state = {**session.game_state,
            'companion_ids': [*session.game_state['companion_ids'], ready_actor.id]}
        combat.turn_order = [*combat.turn_order, {'character_id': ready_actor.id, 'name': ready_actor.name}]
        combat.entity_positions = {**combat.entity_positions, ready_actor.id: {'x': 9, 'y': 6}, ward.id: {'x': 9, 'y': 7}}
        ward.condition_durations = {'grappled': {'source_id': ready_actor.id}}
        path = [{'x': 8, 'y': 6}, {'x': 7, 'y': 6}]
        root_body, endpoint = maneuver, '/reaction'
    else:
        root_body = {'entity_id': hero.id, 'to_x': 5, 'to_y': 3, 'request_id': str(uuid4()),
            'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}'}
        endpoint = '/move'
    arm_move(combat, ready_actor, root_actor, path[-1])
    if reenter:
        # A moves normally, B readies movement on A, A readies movement on B.
        # A's deepest and outer frames must coexist until the passenger defends.
        ward.condition_durations = {'grappled': {'source_id': hero.id}}
        combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 5}}
        arm_move(combat, hero, carrier, {'x': 5, 'y': 2})
    await db.commit()
    return url, root_body, endpoint, ward, caster, ready_actor, path, damage


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
@pytest.mark.parametrize('caster_kind', ['enemy', 'character'])
@pytest.mark.parametrize('missile', [True, False])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_ready_move_defense_restores_root_and_replays(client, db_session, maneuver_battle,
        combat_server_dice, root_kind, caster_kind, missile, kind):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, ready_actor, path, damage = await setup_chain(
        client, db_session, maneuver_battle, root_kind=root_kind, caster_kind=caster_kind, missile=missile)
    combat_server_dice(d20=[10], damage=[3])
    response = await client.post(url + endpoint, headers=headers, json=body)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting['pending_movement']
    assert PENDING_MOVE not in str(waiting) and 'outer_frames' not in str(waiting)
    assert (await client.post(url + endpoint, headers=headers, json=body)).json() == waiting
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    reply = answer(combat, ward, prompt, kind)
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=reply) for _ in range(2)))
    assert all(item.status_code == 200 for item in responses), [item.text for item in responses]
    result = responses[0].json()
    assert result == responses[1].json()
    assert not result['pending_movement']
    root = result['movement_result' if root_kind == 'normal' else 'reaction_movement_result']
    child = root['ready_action_results'][0]
    assert child['actor_id'] == ready_actor.id and child['path'] == path
    assert child['cost_ft'] == 10 and child['budget_ft'] == 30
    assert not child['pending_movement'] and not child.get('reaction_prompt')
    assert len(child['ready_action_results']) == 1
    replay = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not replay['pending_movement']
    assert replay['entity_positions'] == result['entity_positions']
    assert PENDING_MOVE not in str(result) and 'outer_frames' not in str(result)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 100 - (0 if kind == 'shield' else 12 if missile else 6)
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    assert combat.turn_states[ready_actor.id]['reaction_used']
    assert combat.turn_states[carrier.id]['movement_used'] == 25
    if root_kind == 'normal':
        assert result['entity_positions'][hero.id] == {'x': 5, 'y': 3}
        assert combat.turn_states[hero.id]['movement_used'] == 2
    else:
        assert result['entity_positions'][carrier.id] == {'x': 3, 'y': 6}
        assert not (await client.post(url + '/damage-roll', headers=headers, json=damage)).json()['pending_movement']


async def test_same_actor_nested_frame_does_not_overwrite_outer_move(client, db_session, maneuver_battle, combat_server_dice, monkeypatch):
    _, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, _, _, _, _ = await setup_chain(client, db_session, maneuver_battle, reenter=True)
    combat.grid_data = {'6_2': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'}}
    await db_session.commit()
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    combat_server_dice(d20=[10], damage=[3])
    pending = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert pending.status_code == 200, pending.text
    assert pending.json()['pending_movement']
    await db_session.refresh(combat)
    frame = combat.turn_states[hero.id][PENDING_MOVE]
    assert frame['depth'] == 2 and len(frame['outer_frames']) == 1
    assert frame['outer_frames'][0].get('depth', 0) == 0
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    resolved = await client.post(url + '/reaction', headers=headers, json=answer(combat, ward, prompt))
    assert resolved.status_code == 200, resolved.text
    result = resolved.json()
    assert not result['pending_movement']
    assert result['entity_positions'][hero.id] == {'x': 5, 'y': 2}
    assert result['entity_positions'][carrier.id] == {'x': 3, 'y': 6}
    assert result['movement_result']['movement']['movement_stop']['reason'] == 'displaced'
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['movement_used'] == 2
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    assert PENDING_MOVE not in str(result) and 'outer_frames' not in str(result)
    await db_session.refresh(ward)
    assert ward.hp_current == 98  # Outer movement must not reapply the nested route's last hazard.


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
async def test_next_child_defense_keeps_chain_and_updates_earlier_receipts(client, db_session,
        maneuver_battle, combat_server_dice, root_kind, monkeypatch):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, _, _, _ = await setup_chain(client, db_session,
        maneuver_battle, root_kind=root_kind)
    if root_kind == 'normal':
        combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 5, 'y': 3}}
        body.update(to_y=5)
        held = deepcopy(combat.turn_states[carrier.id])
        held['ready_action']['trigger_match'] = 'enters_reach'
        combat.turn_states = {**combat.turn_states, carrier.id: held}
        combat.grid_data = {'5_4': {'terrain': 'hazard', 'damage_dice': '1d4', 'damage_type': 'fire'}}
        monkeypatch.setattr('services.combat_hazard_service.roll_dice', lambda _: {'total': 2, 'rolls': [2]})
    enemy = deepcopy(next(e for e in session.game_state['enemies'] if e['id'] == caster))
    enemy['id'] = 'second-prepared-mage'
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 1, 'y': 2}}
    combat.turn_order = [*combat.turn_order, {'character_id': enemy['id'], 'is_enemy': True}]
    held = deepcopy(combat.turn_states[caster])
    held['ready_action']['actor_id'] = enemy['id']
    combat.turn_states = {**combat.turn_states, enemy['id']: held}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    start = await client.post(url + endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    first = answer(combat, ward, start.json()['reaction_prompt'], 'decline')
    next_choice = await client.post(url + '/reaction', headers=headers, json=first)
    assert next_choice.status_code == 200, next_choice.text
    assert next_choice.json()['pending_movement']
    if root_kind == 'normal':
        moved = next_choice.json()['movement_result']
        assert len(moved['hazard_results']) == 1 and moved['movement_cost'] == 2
    assert PENDING_MOVE not in str(next_choice.json())
    assert (await client.post(url + '/reaction', headers=headers, json=first)).json() == next_choice.json()
    second = answer(combat, ward, next_choice.json()['reaction_prompt'])
    done = await client.post(url + '/reaction', headers=headers, json=second)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    earlier = (await client.post(url + '/reaction', headers=headers, json=first)).json()
    assert not earlier['pending_movement'] and earlier['entity_positions'] == done.json()['entity_positions']
    root = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not root['pending_movement']
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 2}


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('stage', ['start', 'child'])
async def test_ready_chain_commit_failure_is_recoverable(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, root_kind, after_commit, stage):
    from api.combat import movement
    from services import combat_maneuvering_service, combat_reaction_move_continuation_service, state_revision_service
    _, combat, _, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, _, _, _, _ = await setup_chain(client, db_session,
        maneuver_battle, root_kind=root_kind)
    combat_server_dice(d20=[10], damage=[3])
    if stage == 'child':
        start = await client.post(url + endpoint, headers=headers, json=body)
        assert start.status_code == 200, start.text
        body = answer(combat, ward, start.json()['reaction_prompt'], 'decline')
        endpoint = '/reaction'
        module = combat_reaction_move_continuation_service
    else:
        module = movement if root_kind == 'normal' else combat_maneuvering_service
    commit = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('nested ready commit fault')
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='nested ready commit fault'):
        await client.post(url + endpoint, headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', commit)
    recovered = await client.post(url + endpoint, headers=headers, json=body)
    assert recovered.status_code == 200, recovered.text
    if stage == 'start':
        recovered = await client.post(url + '/reaction', headers=headers,
            json=answer(combat, ward, recovered.json()['reaction_prompt'], 'decline'))
    assert recovered.status_code == 200 and not recovered.json()['pending_movement'], recovered.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 3}
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
@pytest.mark.parametrize('handoff', [False, True])
async def test_ready_chain_guest_defense_and_control_transfer(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch, root_kind, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, _, host, _, _ = maneuver_battle
    url, body, endpoint, ward, _, _, _, _ = await setup_chain(client, db_session,
        maneuver_battle, root_kind=root_kind)
    guest = User(id=str(uuid4()), username='ready-passenger', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    ward.user_id, ward.is_player = guest.id, True
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    waiting = await client.post(url + endpoint, headers=host, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert 'pending_attack_reaction' not in str(waiting.json()) and waiting.json().get('reaction_prompt') is None
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert PENDING_MOVE not in str(snapshot) and 'pending_ready_spell_hit' not in str(snapshot)
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    reply = answer(combat, ward, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=reply)).status_code == 403
    assert (await client.post(url + endpoint, headers=guest_headers, json=body)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all(PENDING_MOVE not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == hero.user_id)
    operator = guest_headers
    if handoff:
        await db_session.refresh(session)
        set_character_control(session, ward, user_id=hero.user_id)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=guest_headers, json=reply)).status_code == 403
        operator = host
    done = await client.post(url + '/reaction', headers=operator, json=reply)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert (await client.post(url + '/reaction', headers=operator, json=reply)).json() == done.json()
    assert not (await client.post(url + endpoint, headers=host, json=body)).json()['pending_movement']


async def test_nested_protection_then_passenger_defense_keeps_original_attack_dice(client, db_session,
        maneuver_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    _, combat, guard, carrier, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, _, _, _, _ = await setup_chain(client, db_session, maneuver_battle)
    body.update(to_x=3, to_y=5)
    await add_opportunity_enemy(db_session, maneuver_battle)
    guard.fighting_style = 'Protection'
    guard.equipment = {'shield': {'name': 'Shield', 'equipped': True}}
    guard.derived = calc_derived('Fighter', 10, guard.ability_scores, 'Battle Master', fighting_style='Protection')
    combat.turn_states = {**combat.turn_states, guard.id: {**combat.turn_states[guard.id], 'reaction_used': False}}
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[3])
    start = await client.post(url + endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    prompt = start.json()['reaction_prompt']
    assert prompt['trigger'] == 'ally_attack_declared' and prompt['protected_id'] == carrier.id
    guard_choice = answer(combat, guard, prompt, 'protection')
    protected = await client.post(url + '/reaction', headers=headers, json=guard_choice)
    assert protected.status_code == 200 and protected.json()['pending_movement'], protected.text
    assert protected.json()['dice_roll']['result'] == 1 and protected.json()['dice_roll']['count'] == 2
    shield = answer(combat, ward, protected.json()['reaction_prompt'])
    done = await client.post(url + '/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    replay = (await client.post(url + '/reaction', headers=headers, json=guard_choice)).json()
    assert not replay['pending_movement']
    assert replay['movement_result'] == done.json()['movement_result']
    await db_session.refresh(carrier)
    assert carrier.hp_current == 30


async def test_ready_mover_indomitable_after_opportunity_keeps_parent_move(client, db_session,
        maneuver_battle, combat_server_dice):
    from services.dnd_rules import calc_derived
    from services.character_control_service import set_character_control
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url, body, endpoint, _, source, _, _, _ = await setup_chain(client, db_session, maneuver_battle)
    await add_opportunity_enemy(db_session, maneuver_battle)
    carrier.level, carrier.subclass, carrier.concentration = 9, 'Champion', 'Bless'
    carrier.derived = {**calc_derived('Fighter', 9, carrier.ability_scores, 'Champion'), 'base_speed': 60, 'hp_max': 30}
    carrier.class_resources = {'indomitable_remaining': 1}
    set_character_control(session, carrier, user_id=session.user_id)
    combat.turn_states = {**combat.turn_states, source: {}}
    await db_session.commit()
    combat_server_dice(d20=[18, 1], damage=[3])
    waiting = await post_with_ready_release(client, url, endpoint, headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw' and prompt['reactor_character_id'] == carrier.id
    combat_server_dice(d20=[20], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=answer(combat, carrier, prompt, 'indomitable'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert done.json()['entity_positions'][hero.id] == {'x': 5, 'y': 3}
    assert done.json()['entity_positions'][carrier.id] == {'x': 3, 'y': 6}
    await db_session.refresh(carrier)
    assert carrier.class_resources['indomitable_remaining'] == 0 and carrier.concentration == 'Bless'


async def test_resumed_outer_move_can_pause_again_and_refresh_inner_receipt(client, db_session,
        maneuver_battle, combat_server_dice):
    _, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, _, _, _, _ = await setup_chain(client, db_session, maneuver_battle)
    enemy = await add_opportunity_enemy(db_session, maneuver_battle)
    combat.entity_positions = {**combat.entity_positions, enemy['id']: {'x': 6, 'y': 4}}
    body.update(to_y=2)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['parry']}
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'reaction_used': False}}
    await db_session.commit()
    combat_server_dice(d20=[18], damage=[3])
    start = await client.post(url + endpoint, headers=headers, json=body)
    assert start.status_code == 200, start.text
    shield = answer(combat, ward, start.json()['reaction_prompt'])
    after_child = await client.post(url + '/reaction', headers=headers, json=shield)
    assert after_child.status_code == 200 and after_child.json()['pending_movement'], after_child.text
    assert after_child.json()['reaction_prompt']['reactor_character_id'] == hero.id
    done = await client.post(url + '/reaction', headers=headers,
        json=answer(combat, hero, after_child.json()['reaction_prompt'], 'parry'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    earlier = (await client.post(url + '/reaction', headers=headers, json=shield)).json()
    assert not earlier['pending_movement']
    assert earlier['entity_positions'] == done.json()['entity_positions']
    assert earlier['combat']['entity_positions'] == done.json()['entity_positions']
    assert earlier['movement_result']['combat']['entity_positions'] == done.json()['entity_positions']


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
async def test_ai_parent_keeps_saved_decision_after_nested_ready_defense(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, action):
    from tests.integration.test_ai_ready_spell_movement import setup_ai_move, private_paths
    session, _, combat, headers, _, mover = shield_battle
    url, request, source, decision = await setup_ai_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, caster_kind='enemy', missile=True)
    for item in (session, combat, mover):
        await db_session.refresh(item)
    carrier = Character(id=str(uuid4()), session_id=session.id, user_id=mover.user_id,
        name='Ready AI carrier', race='Human', char_class='Fighter', level=1, is_player=False,
        hp_current=30, ability_scores=deepcopy(mover.ability_scores),
        derived={'hp_max': 30, 'ac': 15, 'base_speed': 60}, conditions=[], class_resources={})
    ward = Character(id=str(uuid4()), session_id=session.id, user_id=mover.user_id,
        name='Ready AI passenger', race='Human', char_class='Wizard', level=5, is_player=False,
        hp_current=100, ability_scores=deepcopy(mover.ability_scores),
        derived={'hp_max': 100, 'ac': 15, 'base_speed': 30}, conditions=['grappled'],
        condition_durations={'grappled': {'source_id': carrier.id}}, known_spells=['Shield'],
        spell_slots={'1st': 3}, equipment={}, class_resources={})
    db_session.add_all([carrier, ward])
    session.game_state = {**session.game_state,
        'companion_ids': [*session.game_state['companion_ids'], carrier.id, ward.id]}
    combat.turn_order = [*combat.turn_order, *[{'character_id': actor.id, 'name': actor.name} for actor in (carrier, ward)]]
    combat.entity_positions = {**combat.entity_positions, carrier.id: {'x': 10, 'y': 7}, ward.id: {'x': 10, 'y': 8}}
    held = deepcopy(combat.turn_states[source])
    held['ready_action'].update(target_id=ward.id, target_name=ward.name)
    combat.turn_states = {**combat.turn_states, source: held}
    arm_move(combat, carrier, mover, {'x': 8, 'y': 7})
    if action != 'attack':
        decision.return_value = {'action_type': action, 'target_id': 'target', 'reason': 'fixed',
            '_planned': True, '_destination': {'x': 6, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    start = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert start.status_code == 200 and start.json()['pending_movement'], start.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    resolved = await client.post(url + '/reaction', headers=headers, json=answer(combat, ward, prompt))
    assert resolved.status_code == 200 and not resolved.json()['pending_movement'], resolved.text
    await db_session.refresh(combat)
    assert combat.turn_states[mover.id]['ai_attack_continuation']['movement']['completed']
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    assert decision.await_count == 1
    assert not private_paths(done.json()) and PENDING_MOVE not in str(done.json())
    assert done.json()['entity_positions'][carrier.id] == {'x': 8, 'y': 7}
    await db_session.refresh(ward)
    assert ward.hp_current == 100 and ward.spell_slots == {'1st': 2}
