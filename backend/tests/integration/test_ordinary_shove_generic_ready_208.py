"""Ordinary Shove still triggers a real held attack, move, or delegated spell."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ('attack', 'attack-shield', 'move', 'delegated-fire', 'delegated-fire-counter'))
async def test_ordinary_shove_triggers_real_generic_ready_actions(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, mode):
    session, combat, hero, shover, headers, _, _ = maneuver_battle
    label = f'ordinary-shove-generic-{mode}'
    url = f'/game/combat/{session.id}'
    delegated = mode.startswith('delegated')
    watching = mode == 'delegated-fire-counter'
    shielded = delegated or mode == 'attack-shield'
    attacking = mode.startswith('attack')
    action = 'attack' if attacking else 'spell' if delegated else 'move'
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4())) if watching else None
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    if delegated:
        for character in filter(None, (holder, observer)):
            character.char_class, character.subclass, character.level = 'Wizard', None, 5
            character.ability_scores, character.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
            character.equipment, character.class_resources = {}, {}
        holder.known_spells, holder.prepared_spells, holder.cantrips, holder.spell_slots = [], [], ['Fire Bolt'], {}
    if observer:
        observer.known_spells = observer.prepared_spells = ['Counterspell']
        observer.spell_slots = {'3rd': 1}
    set_character_control(session, shover, user_id=hero.user_id)
    shover.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Shoved Shield Wizard', char_class='Wizard', level=5, ability_scores=scores,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': int(shielded)}, conditions=[],
        condition_durations={}, concentration=None, equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [{'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == shover.id),
        *[row for row in combat.turn_order if row['character_id'] != shover.id],
        *([{'character_id': observer.id, 'name': observer.name, 'is_enemy': False}] if observer else [])]
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: {'x': 4, 'y': 3}, shover.id: {'x': 7, 'y': 6},
        enemy_id: {'x': 8, 'y': 6}, holder.id: {'x': 10 if attacking else 11, 'y': 5},
        **({observer.id: {'x': 15, 'y': 18}} if observer else {})}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10], damage=[3, 4])
    extras = {'spell_name': 'Fire Bolt', 'spell_level': 0} if delegated else (
        {'move_to_x': 11, 'move_to_y': 6} if action == 'move' else {})
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': action,
        'target_id': enemy_id, 'trigger': 'target_moves', **extras})
    held = await request(client, f'{label}-ready', url+'/ready-action', headers, declaration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    ended = await request(client, f'{label}-end-holder', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    if delegated:
        controlled = await request(client, f'{label}-controller',
            f'/game/sessions/{session.id}/characters/{holder.id}/controller', headers, {'kind': 'ai', 'policy': 'assist'})
        assert controlled['controller']['kind'] == 'ai'
    shove = await combat_turn_intent(session.id, {'action_type': 'shove', 'shove_type': 'push', 'target_id': enemy_id})
    first = await request(client, f'{label}-shove', url+'/grapple-shove', headers, shove)
    assert first['target_state']['position'] == {'x': 9, 'y': 6}
    assert await request(client, f'{label}-exact-shove', url+'/grapple-shove', headers, shove) == first
    if not delegated:
        assert first.get('pending_movement') and first['reaction_prompt']['trigger'] == f'readied_{action}'
        assert rolls == [(20, 19), (20, 1)]
        release = ready_choice(holder, combat, first['reaction_prompt'], f'ready_{action}')
        response = await request(client, f'{label}-actual-release', url+'/reaction', headers, release)
        assert await request(client, f'{label}-exact-release', url+'/reaction', headers, release) == response
    elif watching:
        assert first.get('pending_movement') and first['pending_counterspell'] and first['pending_defense']
        await db_session.refresh(combat)
        await db_session.refresh(session)
        window = combat.turn_states[holder.id][FRAME]
        assert window['ready_action']['_ready_automatic_release'] is True
        assert '_ready_release_origin' not in window['ready_action']
        assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 0}
        assert rolls == [(20, 19), (20, 1), (20, 10)]
        counter = counter_choice(observer, combat, first['reaction_prompt'], 'counterspell', spell_slot_level=3)
        response = await request(client, f'{label}-counter', url+'/reaction', headers, counter)
        assert response['reaction_effect']['counterspelled']
        assert await request(client, f'{label}-exact-counter', url+'/reaction', headers, counter) == response
    else:
        assert first.get('ready_action_results') and not first.get('pending_movement')

    final = await request(client, f'{label}-terminal-shove', url+'/grapple-shove', headers, shove)
    assert await request(client, f'{label}-exact-terminal-shove', url+'/grapple-shove', headers, shove) == final
    assert await request(client, f'{label}-exact-ready', url+'/ready-action', headers, declaration) == held
    await db_session.refresh(combat)
    await db_session.refresh(session)
    enemy = session.game_state['enemies'][0]
    capture(f'{label}-observed', {'hp': enemy['hp_current'], 'slots': enemy['spell_slots'], 'rolls': rolls.copy(),
        'positions': combat.entity_positions, 'ready_result': final.get('ready_action_results')})
    assert final['attacker_roll'] == first['attacker_roll'] and final['target_roll'] == first['target_roll']
    assert final['turn_state']['attacks_made'] == 1 and not final['turn_state']['reaction_used']
    assert not final['pending_movement'] and not final['pending_counterspell'] and movement_frame(combat, enemy_id, 0) is None
    assert combat.entity_positions[enemy_id] == {'x': 9, 'y': 6}
    assert combat.turn_states[holder.id]['reaction_used'] and not combat.turn_states.get(enemy_id, {}).get('movement_used', 0)
    outcome, = final['ready_action_results']
    assert outcome['action_type'] == action
    if action == 'move':
        assert outcome['to'] == combat.entity_positions[holder.id] == {'x': 11, 'y': 6}
        assert rolls == [(20, 19), (20, 1)] and enemy['hp_current'] == 100
    elif shielded and not watching:
        assert outcome['attack_result']['target_ac'] == 20 and outcome['damage'] == 0
        assert outcome['reaction_effect']['hit_blocked'] and enemy['hp_current'] == 100
        # Readied weapons already reserve their damage die before the defense window (batch 189).
        assert rolls == [(20, 19), (20, 1), (20, 10)] + ([(8, 3)] if attacking else [])
    else:
        assert outcome['attack_result']['hit'] and outcome['damage'] > 0
        assert enemy['hp_current'] == 100 - outcome['damage']
        assert rolls[2] == (20, 10) and rolls[3][1] == 3
    assert enemy['spell_slots'] == {'1st': 0}
    if delegated:
        assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == holder.id
            for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
