"""An unopposed enemy Shield blocks a genuine readied single spell immediately."""
from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from services.ray_of_frost_service import sources
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('available', [True, False], ids=['shield', 'exhausted'])
async def test_readied_frost_keeps_original_roll_when_enemy_shield_is_unopposed(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, available):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'ordinary-frost-immediate-{int(available)}'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores, caster.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
    caster.class_resources, caster.equipment, caster.spell_slots = {}, {}, {}
    caster.known_spells, caster.prepared_spells, caster.cantrips = [], [], ['Ray of Frost']
    observer.known_spells, observer.prepared_spells, observer.spell_slots = [], [], {}
    set_character_control(session, observer, user_id=session.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Unopposed Shield Wizard', char_class='Wizard', level=5, ability_scores=scores,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': int(available)},
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None)
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[10], damage=[3, 4])
    declaration = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Ray of Frost', 'spell_level': 0})
    original_ready = await request(client, f'{label}-ready', url+'/ready-action', headers, declaration)
    assert original_ready['turn_state']['action_used'] and not rolls
    for index in (1, 2):
        ended = await request(client, f'{label}-end-{index}', url+'/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    first = await request(client, f'{label}-ai-move', url+'/ai-turn', headers, ai)
    assert first['pending_movement'] and first['reaction_prompt']['trigger'] == 'readied_spell'
    assert first['entity_positions'][enemy_id] == {'x': 7, 'y': 5} and not rolls
    release = ready_choice(caster, combat, first['reaction_prompt'], 'ready_spell')
    stage = await request(client, f'{label}-real-release', url+'/reaction', headers, release)
    assert not stage.get('pending_movement') and not stage.get('pending_counterspell')
    assert await request(client, f'{label}-same-release', url+'/reaction', headers, release) == stage
    for row in (session, combat, caster):
        await db_session.refresh(row)
    enemy = session.game_state['enemies'][0]
    final, = stage['movement_result']['ready_action_results']
    attack = final['attack_result']
    capture(f'{label}-observed', {'hp': enemy['hp_current'], 'slots': enemy['spell_slots'],
        'actual_attack': attack, 'actual_damage': final['damage'], 'real_shield': final.get('reaction_effect'),
        'frost_sources': sources(enemy), 'position': combat.entity_positions[enemy_id], 'dice': rolls.copy()})
    assert enemy['spell_slots'] == {'1st': 0} and enemy['hp_current'] == (100 if available else 93)
    assert bool(combat.turn_states[enemy_id]['reaction_used']) is available
    assert combat.entity_positions[enemy_id] == {'x': 6, 'y': 5} and combat.turn_states[enemy_id]['movement_used'] == 2
    assert caster.concentration is None and combat.turn_states[caster.id]['reaction_used'] and not caster.spell_slots
    assert attack['d20'] == 10 and attack['attack_total'] == 16
    assert attack['hit'] is not available and attack['target_ac'] == (20 if available else 15)
    assert final['damage'] == (0 if available else 7)
    assert bool(sources(enemy)) is not available
    assert rolls == [(20, 10)] + ([] if available else [(8, 3), (8, 4)])
    assert not read_gameplay_state(session).adjudication.instant_counter_windows and planner.await_count == 1
    if available:
        assert final['reaction_effect']['hit_blocked'] and final['reaction_effect']['source'] == 'enemy_ready_spell'
    assert await request(client, f'{label}-same-ready', url+'/ready-action', headers, declaration) == original_ready
