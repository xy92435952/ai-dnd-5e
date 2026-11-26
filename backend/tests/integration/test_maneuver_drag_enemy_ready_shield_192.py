"""Native Grapple -> Maneuvering Attack -> carried enemy triggers Ready."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import grapple_sources
from services.dnd_rules import calc_derived
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, hit_to_movement, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('control', ['human', 'ai'])
async def test_native_reaction_movement_drag_waits_for_enemy_shield(client, db_session, maneuver_battle,
        combat_turn_intent, recorded_dice, control):
    session, combat, hero, carrier, headers, attack, calls = maneuver_battle
    url = f'/game/combat/{session.id}'
    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    observer = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Counter observer',
        race='Human', char_class='Wizard', level=5, hp_current=30, ability_scores=scores,
        derived=calc_derived('Wizard', 5, scores), known_spells=['Counterspell'],
        prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, equipment={}, is_player=False)
    db_session.add(observer)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], observer.id]}
    set_character_control(session, carrier, user_id=hero.user_id)
    set_character_control(session, observer, user_id=hero.user_id)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    carrier.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, ability_scores=scores, known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': 1}, conditions=[], condition_durations={},
        equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order[:2], {'character_id': observer.id, 'name': observer.name},
        combat.turn_order[2], {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = 3
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 6, 'y': 6},
        observer.id: {'x': 8, 'y': 7}, source.id: {'x': 5, 'y': 7}}
    combat.grid_data = {}
    await db_session.commit()

    set_dice, rolls = recorded_dice
    set_dice(d20=[19, 1, 19, 10], damage=[3, 3, 3, 3])
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': enemy_id})
    grabbed = await request(client, f'{control}-original-grapple', url + '/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    await db_session.refresh(session)
    assert grapple_sources(session.game_state['enemies'][0]['condition_durations']) == [carrier.id]
    assert (await request(client, f'{control}-carrier-ends', url + '/end-turn', headers,
                          await combat_turn_intent(session.id)))['next_turn_index'] == 4
    declaration = await combat_turn_intent(session.id, {'entity_id': source.id, 'action_type': 'attack',
                                                       'target_id': enemy_id, 'trigger': 'target_moves'})
    ready = await request(client, f'{control}-original-ready', url + '/ready-action', headers, declaration)
    assert ready['turn_state']['action_used'] and not ready['turn_state']['reaction_used']
    assert (await request(client, f'{control}-ready-ends', url + '/end-turn', headers,
                          await combat_turn_intent(session.id)))['next_turn_index'] == 0
    if control == 'ai':
        switched = await request(client, 'ai-actual-handoff', f'/game/sessions/{session.id}/characters/{source.id}/controller',
                                 headers, {'kind': 'ai', 'policy': 'assist'})
        assert switched['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    fixture = session, combat, hero, carrier, headers, {**attack, 'expected_turn_token': turn_token(combat)}, calls
    _, damage, move, main = await hit_to_movement(client, fixture)
    capture(f'{control}-primary-damage', main, status=200, request=damage)
    assert main['total_damage'] == 12 and main['target_state']['hp_current'] == 88
    preview = await request(client, f'{control}-preview', url + '/reaction-move-preview', headers, move)
    assert preview['cost_ft'] == 10 and preview['budget_ft'] == 15
    moved = await request(client, f'{control}-original-maneuver-route', url + '/reaction', headers, move)
    released = moved
    if control == 'human':
        assert moved['pending_movement'] and moved['reaction_prompt']['trigger'] == 'readied_attack'
        assert moved['reaction_prompt']['movement_owner_id'] == carrier.id
        assert moved['reaction_prompt']['target_id'] == enemy_id
        assert moved['entity_positions'][carrier.id] == {'x': 4, 'y': 6}
        assert moved['entity_positions'][enemy_id] == {'x': 5, 'y': 6}
        assert (await request(client, 'human-replay-paid-first-step', url + '/reaction', headers, move)) == moved
        release = ready_choice(source, combat, moved['reaction_prompt'])
        released = await request(client, 'human-original-ready-release', url + '/reaction', headers, release)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    target = session.game_state['enemies'][0]
    movement = released.get('reaction_movement_result') or released['reaction_effect']
    (attack_result,) = movement['ready_action_results']
    assert attack_result['attack_result']['d20'] == 10 and attack_result['attack_result']['attack_total'] == 17
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1 and combat.turn_states[carrier.id]['reaction_used']
    assert rolls == [(20, 19), (20, 1), (20, 19), (6, 3), (6, 3), (10, 3), (20, 10), (8, 3)]
    facts = {'enemy_hp': target['hp_current'], 'enemy_slots': target['spell_slots'],
        'reaction_position': combat.entity_positions[carrier.id], 'enemy_position': combat.entity_positions[enemy_id],
        'ready_result': attack_result['attack_result'], 'ready_damage': attack_result.get('damage'),
        'movement_cost_ft': movement['cost_ft'], 'movement_distance_ft': movement['distance_ft'], 'dice': rolls}
    capture(f'{control}-observed', facts)
    assert released.get('pending_counterspell') and released['pending_movement'], facts
    assert target['hp_current'] == 88 and target['spell_slots'] == {'1st': 0}
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6}
    assert combat.entity_positions[enemy_id] == {'x': 5, 'y': 6}
