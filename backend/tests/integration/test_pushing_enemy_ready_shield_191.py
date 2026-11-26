"""Native paid Pushing Attack enters a square that triggers a readied weapon."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_pushing_indomitable_hazards import battle, pushing_battle, trip_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.parametrize('controlled', ['human', 'ai'])
async def test_completed_original_push_pauses_for_enemy_shield_on_readied_weapon(
        client, db_session, pushing_battle, combat_turn_intent, recorded_dice, controlled):
    session, combat, hero, counter, headers, url, attack_body = pushing_battle
    enemies = deepcopy(session.game_state['enemies'])
    wizard = enemies[0]
    wizard.update(name='Pushed wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        ability_scores={'str': 10, 'dex': 10, 'con': 10, 'int': 16, 'wis': 10, 'cha': 10},
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': 1}, size='Medium',
        conditions=[], condition_durations={})
    wizard['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    source = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    counter.char_class, counter.level = 'Wizard', 5
    counter.derived = calc_derived('Wizard', 5, counter.ability_scores)
    counter.known_spells = counter.prepared_spells = ['Counterspell']
    counter.spell_slots, counter.equipment = {'3rd': 1}, {}
    combat.entity_positions = {**combat.entity_positions, wizard['id']: {'x': 5, 'y': 6},
        counter.id: {'x': 8, 'y': 7}, source.id: {'x': 6, 'y': 7}}
    combat.grid_data = {}
    combat.turn_order = [*combat.turn_order, {'character_id': source.id, 'name': source.name, 'is_player': True}]
    combat.current_turn_index = len(combat.turn_order) - 1
    await db_session.commit()

    declare = {'entity_id': source.id, 'action_type': 'attack', 'target_id': wizard['id'],
        'trigger': 'target_moves', 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    prepared = await request(client, f'{controlled}-prepared', url + '/ready-action', headers, declare)
    assert prepared['turn_state']['action_used'] and not prepared['turn_state']['reaction_used']
    ended = await request(client, f'{controlled}-end-source-turn', url + '/end-turn', headers,
        await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 0
    if controlled == 'ai':
        control_path = f'/game/sessions/{session.id}/characters/{source.id}/controller'
        switched = await request(client, 'ai-real-control-handoff', control_path, headers,
            {'kind': 'ai', 'policy': 'assist'})
        assert switched['controller']['kind'] == 'ai'
    await db_session.refresh(combat)

    set_dice, rolls = recorded_dice
    set_dice(d20=[19, 1, 10], damage=[3] * 4)
    armed = await request(client, f'{controlled}-active-hit', url + '/attack-roll', headers,
        {**attack_body, 'target_id': wizard['id'], 'expected_turn_token': turn_token(combat)})
    assert armed['pending_maneuver'], armed
    maneuver = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': wizard['id'], 'maneuver_distance_ft': 15,
        'pending_reaction_id': armed['reaction_prompt']['pending_reaction_id']}
    selected = await request(client, f'{controlled}-push-failed-save', url + '/reaction', headers, maneuver)
    assert selected['maneuver']['save_result']['d20'] == 1, selected
    root_cmd = {'pending_attack_id': armed['pending_attack_id']}
    root = await request(client, f'{controlled}-original-damage', url + '/damage-roll', headers, root_cmd)
    if controlled == 'human':
        assert root['pending_pushing'] and root['pending_movement']
        assert root['reaction_prompt']['trigger'] == 'readied_attack'
        root_hp = 100 - root['total_damage']
        await db_session.refresh(session)
        assert session.game_state['enemies'][0]['hp_current'] == root_hp
        assert (await request(client, f'{controlled}-wait-damage-repeat', url + '/damage-roll', headers, root_cmd)) == root
        release = ready_choice(source, combat, root['reaction_prompt'])
        child = await request(client, f'{controlled}-original-ready-release', url + '/reaction', headers, release)
    else:
        root_hp = 100 - root['total_damage']
        child = root
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    stored = session.game_state['enemies'][0]
    current = await request(client, f'{controlled}-damage-after-ready', url + '/damage-roll', headers, root_cmd)
    ready, = current['maneuver_effect']['ready_action_results']
    assert ready['attack_result']['d20'] == 10 and ready['attack_result']['attack_total'] == 17
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[hero.id]['attacks_made'] == 1
    assert rolls == [(20, 19), (20, 1), (6, 3), (6, 3), (10, 3), (20, 10), (8, 3)], rolls
    assert child.get('pending_counterspell') and child.get('pending_pushing') and child.get('pending_movement'), {
        'root_weapon_damage': root['total_damage'], 'ready_attack': ready['attack_result'],
        'ready_damage': ready.get('damage'), 'pushed_wizard_hp': stored['hp_current'], 'root_hp': root_hp,
        'wizard_slots': stored['spell_slots'], 'distance_ft': current['maneuver_effect']['distance_ft'],
        'position': combat.entity_positions['target'], 'rolls': rolls}
    assert stored['hp_current'] == root_hp and stored['spell_slots'] == {'1st': 0}
    assert combat.entity_positions['target'] == {'x': 5, 'y': 7}
