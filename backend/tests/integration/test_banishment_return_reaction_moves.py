"""Maneuvering movement preserves its weapon parent across actual returns."""
from copy import deepcopy
from uuid import uuid4
import asyncio
import importlib

import pytest

from models import Character
from services.combat_banishment_service import begin_banishment
from services.combat_ready_action_service import build_ready_attack_payload
from services.character_control_service import set_character_control
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle, hit_to_movement  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def setup(client, db, battle, *, mode='opportunity', concentration=False, position=None, defer_hit=False,
        before_banishment=None):
    session, combat, hero, ally, headers, _, _ = battle
    ally.level, ally.subclass = 13, 'Champion'
    ally.ability_scores = {key: 10 for key in ('str', 'dex', 'con', 'int', 'wis', 'cha')}
    ally.derived = {**calc_derived('Fighter', 13, ally.ability_scores), 'hp_max': 30, 'ac': 14}
    ally.class_resources = {'indomitable_remaining': int(concentration)}
    ally.concentration = 'Banishment'
    set_character_control(session, ally, user_id=hero.user_id)
    passenger = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id,
        name='Return passenger', char_class='Fighter', race='Human', level=13, hp_current=60,
        is_player=True, ability_scores=deepcopy(ally.ability_scores), derived={**ally.derived, 'hp_max': 60},
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db.add(passenger)
    guard = {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'conditions': [],
        'derived': {'ac': 10, 'hp_max': 100, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_type': 'slashing'}}
    session.game_state = {**session.game_state, 'companion_ids': [ally.id, passenger.id],
        'enemies': [*session.game_state['enemies'], guard]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True},
        {'character_id': passenger.id, 'is_player': True}]
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 4 if mode == 'ready' else 6, 'y': 7 if mode == 'ready' else 6},
        passenger.id: position or {'x': 10, 'y': 8}}
    position = combat.entity_positions[passenger.id]
    combat.grid_data = {f'{position["x"]}_{position["y"]}': {'type': 'hazard', 'label': 'Return fire', 'damage_dice': '1d6',
        'damage_type': 'fire', 'save_ability': 'dex', 'save_dc': 12, 'no_damage_on_save': True}}
    combat.turn_states = {**combat.turn_states, 'guard': {'reaction_used': mode == 'hazard'}}
    if mode == 'ready':
        combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': build_ready_attack_payload(
            actor_id='guard', actor_name='Guard', target_id=ally.id, target_name=ally.name, is_ranged=False)}}
    if mode == 'hazard':
        combat.grid_data = {**combat.grid_data, '4_6': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db.flush()
    if before_banishment:
        await before_banishment(passenger)
    await begin_banishment(db, session=session, combat=combat, caster_id=ally.id,
        target_ids=[passenger.id], spell_level=4, cast_id='reaction-move-return')
    await db.commit()
    if defer_hit:
        return f'/game/combat/{session.id}', passenger
    url, damage, request, initial = await hit_to_movement(client, battle)
    for entity in (session, combat, hero, ally):
        await db.refresh(entity)
    return url, damage, request, initial, passenger


@pytest.mark.parametrize('mode', ['opportunity', 'ready', 'hazard'])
@pytest.mark.parametrize('concentration', [False, True])
async def test_paid_reaction_route_resumes_after_returns(client, db_session, maneuver_battle,
        combat_server_dice, mode, concentration):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, request, initial, passenger = await setup(client, db_session, maneuver_battle,
        mode=mode, concentration=concentration)
    combat_server_dice(d20=[1, 1] if mode == 'hazard' else [15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/reaction', headers=headers, json=request)
    assert first.status_code == 200, first.text
    current, earlier = first.json(), []
    if concentration:
        answer = choice(ally, combat, current['reaction_prompt'], 'decline')
        earlier.append(answer)
        reply = await client.post(url+'/reaction', headers=headers, json=answer)
        assert reply.status_code == 200, reply.text
        current = reply.json()
    assert current['reaction_prompt']['reactor_character_id'] == passenger.id, current
    assert current['return_reaction_movement'] and current['pending_movement']
    assert 'return_checkpoint' not in str(current)
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert combat.entity_positions[ally.id] == {'x': 5 if mode == 'opportunity' else 4, 'y': 6}
    assert combat.turn_states[ally.id]['movement_used'] == 25 and combat.turn_states[ally.id]['reaction_used']
    assert ally.hp_current == 24 and ally.concentration is None
    answer = choice(passenger, combat, current['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=answer)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    effect = done.json()['reaction_movement_result']
    assert effect['to'] == {'x': 3, 'y': 6} and effect['distance_ft'] == effect['cost_ft'] == 10
    replay = await client.post(url+'/reaction', headers=headers, json=request)
    assert replay.status_code == 200 and replay.json()['reaction_effect'] == effect, replay.text
    root = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert root.status_code == 200 and not root.json()['pending_movement'], root.text
    assert root.json()['damage'] == initial['damage']
    for command in [*earlier, answer]:
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['reaction_movement_result'] == effect, replay.text
    for entity in (hero, ally, passenger, combat):
        await db_session.refresh(entity)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert ally.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ally.id]['movement_used'] == 25


@pytest.mark.parametrize('stage', ['move', 'concentration', 'return'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_reaction_return_fault_recovery(client, db_session, maneuver_battle, combat_server_dice,
        monkeypatch, stage, after_commit):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, initial, passenger = await setup(client, db_session, maneuver_battle, concentration=True)
    async def request(phase, payload, d20=(), dice=()):
        module = importlib.import_module('services.combat_maneuvering_service' if phase == 'move' else
            'services.combat_reaction_move_continuation_service' if phase == 'concentration' else 'services.state_revision_service')
        commit = module.commit_revisioned
        async def fail(db, session, **kwargs):
            if after_commit:
                await commit(db, session, **kwargs)
            raise RuntimeError('reaction return commit fault')
        combat_server_dice(d20=list(d20), damage=list(dice))
        if phase == stage:
            monkeypatch.setattr(module, 'commit_revisioned', fail)
            with pytest.raises(RuntimeError, match='reaction return commit fault'):
                await client.post(url+'/reaction', headers=headers, json=payload)
            monkeypatch.setattr(module, 'commit_revisioned', commit)
            if not after_commit:
                combat_server_dice(d20=list(d20), damage=list(dice))
        replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=payload) for _ in range(2)))
        assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
        assert replies[0].json() == replies[1].json()
        return replies[0].json()
    first = await request('move', move, [15, 1], [6])
    concentration = choice(ally, combat, first['reaction_prompt'], 'decline')
    first = await request('concentration', concentration, [1], [5])
    hazard = choice(passenger, combat, first['reaction_prompt'], 'decline')
    final = await request('return', hazard)
    assert not final['pending_movement'] and final['reaction_movement_result']['distance_ft'] == 10
    for command in (move, concentration, hazard):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    root = (await client.post(url+'/damage-roll', headers=headers, json=damage)).json()
    assert not root['pending_movement'] and root['damage'] == initial['damage']
    for entity in (hero, ally, passenger, combat):
        await db_session.refresh(entity)
    assert hero.class_resources['superiority_dice_remaining'] == 2 and ally.hp_current == 24 and passenger.hp_current == 55
    assert combat.turn_states[ally.id]['movement_used'] == 25


async def test_return_ready_shield_retains_reaction_move_parent(client, db_session, maneuver_battle, combat_server_dice):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, initial, passenger = await setup(client, db_session, maneuver_battle, position={'x': 5, 'y': 4})
    passenger.known_spells, passenger.spell_slots = ['Shield'], {'1st': 1}
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'reaction_used': False,
        'ready_action': build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
            target_id=passenger.id, target_name=passenger.name, is_ranged=False)}}
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/reaction', headers=headers, json=move)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    ready = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert ready.status_code == 200, ready.text
    launch = {**choice(hero, combat, ready.json()['reaction_prompt'], 'ready_attack'), 'target_id': passenger.id}
    combat_server_dice(d20=[10], damage=[4])
    hit = await client.post(url+'/reaction', headers=headers, json=launch)
    assert hit.status_code == 200 and hit.json()['pending_movement'], hit.text
    shield = {**choice(passenger, combat, hit.json()['reaction_prompt'], 'shield'), 'target_id': hero.id}
    done = await client.post(url+'/reaction', headers=headers, json=shield)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    effect = done.json()['reaction_movement_result']
    assert effect['distance_ft'] == 10 and effect['to'] == {'x': 3, 'y': 6}
    for command in (hazard, launch, shield):
        replay = await client.post(url+'/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and replay.json()['reaction_movement_result'] == effect, replay.text
    await db_session.refresh(passenger)
    assert passenger.hp_current == 55 and passenger.spell_slots['1st'] == 0


@pytest.mark.parametrize('objective', [False, True])
async def test_terminal_reaction_route_drains_returns_before_cleanup(client, db_session, maneuver_battle,
        combat_server_dice, objective):
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, initial, passenger = await setup(client, db_session, maneuver_battle)
    combat.turn_states = {**combat.turn_states, 'guard': {'reaction_used': True}}
    # End Banishment at the terminal step. A live cast survives combat exit.
    combat.grid_data = {**combat.grid_data, '3_6': {'type': 'hazard', 'label': 'Exit fire',
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    if objective:
        combat.grid_data = {**combat.grid_data, '_authored_objective': {'scene_id': 'reaction-return',
            'participant_ids': [ally.id], 'reward_content': {'key_rewards': ['20 gp']},
            'definition': {'id': 'reach', 'title': '抵达出口', 'kind': 'reach_zone', 'cells': [{'x': 3, 'y': 6}],
                'resolution': 'automatic', 'reward_ids': ['loot_gold_0']}}}
    else:
        session.game_state = {**session.game_state, 'enemies': [{**e, 'hp_current': 0} for e in session.game_state['enemies']]}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[5, 5])
    first = await client.post(url+'/reaction', headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    await db_session.refresh(session)
    await db_session.refresh(ally)
    assert ally.concentration is None and ally.hp_current == 25
    assert session.combat_active and not session.game_state.get('last_encounter_result')
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == ('objective_success' if objective else 'victory')
    for endpoint, payload in (('/damage-roll', damage), ('/reaction', move), ('/reaction', hazard)):
        replay = await client.post(url+endpoint, headers=headers, json=payload)
        assert replay.status_code == 200 and replay.json()['combat_over'], replay.text


async def test_attack_arrival_then_reaction_arrival_refresh_all_previous_receipts(client, db_session,
        maneuver_battle, combat_server_dice):
    session, combat, hero, ally, headers, body, _ = maneuver_battle
    url, passenger = await setup(client, db_session, maneuver_battle, defer_hit=True)
    first_passenger = Character(id=str(uuid4()), user_id=hero.user_id, session_id=session.id, name='First arrival',
        char_class='Fighter', race='Human', level=13, hp_current=60, is_player=True,
        ability_scores=deepcopy(passenger.ability_scores), derived=deepcopy(passenger.derived),
        class_resources={'indomitable_remaining': 2, 'native_plane': 'astral'})
    db_session.add(first_passenger)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id, passenger.id, first_passenger.id],
        'enemies': [{**e, 'concentration': 'Banishment'} if e['id'] == 'target' else e for e in session.game_state['enemies']]}
    combat.entity_positions = {**combat.entity_positions, first_passenger.id: {'x': 11, 'y': 8}}
    combat.turn_order = [*combat.turn_order, {'character_id': first_passenger.id, 'is_player': True}]
    combat.grid_data = {**combat.grid_data, '11_8': deepcopy(combat.grid_data['10_8'])}
    await db_session.flush()
    await begin_banishment(db_session, session=session, combat=combat, caster_id='target',
        target_ids=[first_passenger.id], spell_level=4, cast_id='first-attack-return')
    await db_session.commit()
    combat_server_dice(d20=[15, 1, 1], damage=[3, 3, 3, 5])
    hit = await client.post(url+'/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    maneuver = {**choice(hero, combat, hit.json()['reaction_prompt'], 'maneuvering_attack'), 'target_id': ally.id}
    assert (await client.post(url+'/reaction', headers=headers, json=maneuver)).status_code == 200
    damage = {'pending_attack_id': hit.json()['pending_attack_id']}
    first = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == first_passenger.id, first.text
    hazard1 = choice(first_passenger, combat, first.json()['reaction_prompt'], 'decline')
    granted = await client.post(url+'/reaction', headers=headers, json=hazard1)
    assert granted.status_code == 200 and granted.json()['pending_movement'], granted.text
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ally.id]['pending_maneuver_move']
    move = {**choice(ally, combat, prompt, 'maneuver_move'), 'target_id': 'target',
        'maneuver_move_path': [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]}
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    second = await client.post(url+'/reaction', headers=headers, json=move)
    assert second.status_code == 200 and second.json()['pending_movement'], second.text
    hazard2 = choice(passenger, combat, second.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard2)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    for endpoint, command in (('/damage-roll', damage), *[('/reaction', c) for c in (hazard1, move, hazard2)]):
        replay = await client.post(url+endpoint, headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        hazards = replay.json()['banishment_return']['hazards']
        assert [h['target_id'] for h in hazards] == [first_passenger.id, passenger.id], replay.text
        assert replay.json().get('reaction_movement_result', {}).get('distance_ft', 10) == 10


async def test_reaction_return_control_handoff_and_private_projections(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, _, passenger = await setup(client, db_session, maneuver_battle)
    guest = User(id=str(uuid4()), username=f'reaction-return-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=now), SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    passenger.is_player = False
    set_character_control(session, passenger, user_id=hero.user_id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    first = await client.post(url+'/reaction', headers=headers, json=move)
    assert first.status_code == 200, first.text
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    assert (await client.post(url+'/reaction', headers=guest_headers, json=hazard)).status_code == 403
    await db_session.refresh(session)
    set_character_control(session, passenger, user_id=guest.id)
    set_character_control(session, ally, user_id=guest.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers, json=move)).status_code == 403
    current_owner = await client.post(url+'/reaction', headers=guest_headers, json=move)
    assert current_owner.status_code == 200 and current_owner.json()['reaction_prompt']['reactor_character_id'] == passenger.id, current_owner.text
    hidden = await client.post(url+'/damage-roll', headers=headers, json=damage)
    assert hidden.status_code == 200 and hidden.json()['reaction_prompt'] is None and hidden.json()['pending_movement'], hidden.text
    def visible_prompts(value):
        if isinstance(value, list):
            return [p for item in value for p in visible_prompts(item)]
        if not isinstance(value, dict):
            return []
        return [p for key, child in value.items() for p in
            ([child] if key == 'reaction_prompt' and child else visible_prompts(child))]
    assert not visible_prompts(hidden.json())
    for call in sent.await_args_list:
        if call.args[1] == guest.id:
            assert not visible_prompts(call.args[2])
    assert (await client.post(url+'/reaction', headers=headers, json=hazard)).status_code == 403
    done = await client.post(url+'/reaction', headers=guest_headers, json=hazard)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    packets = [call.args[2] for call in sent.await_args_list]
    assert packets
    for value in [first.json(), current_owner.json(), hidden.json(), done.json(), *packets]:
        assert all(key not in str(value) for key in ('return_checkpoint', 'return_parent_command_id',
            '_movement_return_after', '_banishment_return_command', 'movement_receipts', 'protected_target_id'))


async def test_ai_attack_maneuver_waits_for_reaction_return_before_resuming(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    from services.combat_death_save_service import turn_token
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, passenger = await setup(client, db_session, maneuver_battle, defer_hit=True)
    set_character_control(session, hero, user_id=None)
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': 'target', 'reason': 'fixed',
        '_planned': True, 'attack_maneuver': 'maneuvering', 'maneuver_target_id': ally.id})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    await db_session.commit()
    body = {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}
    combat_server_dice(d20=[15], damage=[3])
    attack = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert attack.status_code == 200 and attack.json()['pending_movement'], attack.text
    move = {**choice(ally, combat, attack.json()['reaction_prompt'], 'maneuver_move'), 'target_id': 'target',
        'maneuver_move_path': [{'x': 4, 'y': 6}, {'x': 3, 'y': 6}]}
    combat_server_dice(d20=[15, 1, 1], damage=[6, 5])
    waiting = await client.post(url+'/reaction', headers=headers, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert not waiting.json().get('ai_turn_resumable')
    damage_wait = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert damage_wait.status_code == 200 and 'return_checkpoint' not in damage_wait.text, damage_wait.text
    receipt = damage_wait.json()
    assert receipt['pending_movement'] and not receipt.get('ai_turn_resumable')
    assert receipt['damage'] == attack.json()['damage'] and receipt['attack_result'] == attack.json()['attack_result']
    assert decision.await_count == 1
    hazard = choice(passenger, combat, waiting.json()['reaction_prompt'], 'decline')
    result = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert result.status_code == 200 and result.json()['ai_turn_resumable'], result.text
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url+'/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and not final.json().get('pending_movement'), final.text
    assert decision.await_count == 1
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_banished_reaction_mover_returns_its_passenger_then_stops(client, db_session, maneuver_battle,
        combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services import rule_support_service as support
    original = support.spell_support
    monkeypatch.setattr(support, 'spell_support', lambda name, spell:
        support.support_entry('simplified', 'B06b test fixture only', combat_mode='action')
        if spell.get('name_en') == 'Banishment' else original(name, spell))
    session, combat, hero, ally, headers, _, _ = maneuver_battle
    url, damage, move, _, passenger = await setup(client, db_session, maneuver_battle, mode='ready')
    name = '驱逐术'
    session.game_state = {**session.game_state, 'enemies': [
        {**e, 'level': 9, 'known_spells': [name], 'spell_slots': {'4th': 0},
            'concentration': build_ready_spell_concentration_name(name),
            'derived': {**e['derived'], 'spell_save_dc': 15}} if e['id'] == 'guard' else e
        for e in session.game_state['enemies']]}
    ready = build_ready_spell_payload(actor_id='guard', actor_name='Guard', target_id=ally.id,
        target_name=ally.name, spell_name=name, spell_level=4, slot_already_consumed=True,
        slot_key='4th', slots_remaining=0)
    ready['character_level'] = 9
    combat.turn_states = {**combat.turn_states, 'guard': {'ready_action': ready, 'action_used': True}}
    await db_session.commit()
    combat_server_dice(d20=[1, 1], damage=[5])
    first = await client.post(url+'/reaction', headers=headers, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt']['reactor_character_id'] == passenger.id
    hazard = choice(passenger, combat, first.json()['reaction_prompt'], 'decline')
    done = await client.post(url+'/reaction', headers=headers, json=hazard)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    effect = done.json()['reaction_movement_result']
    assert effect['distance_ft'] == effect['cost_ft'] == 5 and effect['to'] is None and effect['stop_reason'] == 'banished'
    await db_session.refresh(combat)
    await db_session.refresh(ally)
    assert ally.id not in combat.entity_positions and ally.hp_current == 30
    for endpoint, payload in (('/reaction', move), ('/reaction', hazard), ('/damage-roll', damage)):
        replay = await client.post(url+endpoint, headers=headers, json=payload)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
