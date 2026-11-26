"""A banished secondary defender only cancels its own unpaid ray damage."""
from copy import deepcopy

import pytest

from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_death_save_service import turn_token
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_scorching_ray_enemy_shield_counter_receipts_196 import prepare_ray_battle
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_absent_sequential_shield_target_cancels_only_its_current_ray(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch):
    session, caster, combat, headers, _, observer = shield_battle
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
                                              monkeypatch, 'dash', ready=False)
    await prepare_ray_battle(db_session, shield_battle, adjacent=False, can_counter=True, shield_slots=1)
    enemies = deepcopy(session.game_state['enemies'])
    defender = enemies[1]
    defender.update(name='Second Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        conditions=[], ability_scores=deepcopy(enemies[0]['ability_scores']), known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': 1}, derived={'ac': 15, 'hp_max': 100})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': defender['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 8}}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[14, 10, 9], damage=[2, 3, 4, 5, 1, 6])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': 'sequential'})
    await request(client, 'away-197-ready', url + '/ready-action', headers, ready)
    for turn in (1, 2):
        ended = await request(client, f'away-197-end-{turn}', url + '/end-turn', headers,
                              await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    opening = await request(client, 'away-197-original-ai', url + '/ai-turn', headers, ai)
    assert opening['entity_positions']['target'] == {'x': 7, 'y': 5}
    release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
    released = await request(client, 'away-197-first-ray', url + '/reaction', headers, release)
    prompt = released['reaction_prompt']
    assert prompt['ray_progress'] == {'current': 2, 'total': 3}
    first, = prompt['ray_results']
    assert first['target_id'] == 'target' and first['damage'] == 5
    selection = pick_ray(caster, combat, prompt, 'ray_target', 'backup')
    stage = await request(client, 'away-197-second-target', url + '/reaction', headers, selection)
    assert stage['pending_counterspell'] and stage['reaction_prompt']['caster_id'] == 'backup'

    # Install an already-concentrated effect through the real banishment lifecycle.
    for entity in (session, combat, observer):
        await db_session.refresh(entity)
    assert session.game_state['enemies'][1]['spell_slots'] == {'1st': 0}
    observer.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=observer.id,
        target_ids=['backup'], spell_level=4, cast_id='saved-secondary-banishment-197')
    await db_session.commit()
    assert 'backup' not in combat.entity_positions and is_banished(session.game_state['enemies'][1])
    decline = counter_choice(observer, combat, stage['reaction_prompt'], 'decline')
    third_stage = await request(client, 'away-197-decline', url + '/reaction', headers, decline)
    assert third_stage['pending_movement'] and not third_stage['pending_counterspell']
    third = third_stage['reaction_prompt']
    assert third['trigger'] == 'ray_target_choice' and third['ray_progress'] == {'current': 3, 'total': 3}
    assert 'backup' not in {option['target_id'] for option in third['options']}
    prior, cancelled = third['ray_results']
    assert prior == first and cancelled['target_id'] == 'backup' and cancelled['damage'] == 0
    assert cancelled['attack_roll']['d20'] == 10 and cancelled['dice_detail']['cancelled']
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    finish = pick_ray(caster, combat, third, 'decline')
    done = await request(client, 'away-197-stop-third', url + '/reaction', headers, finish)
    assert not done['pending_movement']
    final = await request(client, 'away-197-final-ai', url + '/ai-turn', headers, ai)
    result, = final['ready_action_results']
    assert result['damage'] == 5 and result['dice_detail']['rays'] == [prior, cancelled]
    for entity in (session, caster, observer):
        await db_session.refresh(entity)
    assert {enemy['id']: enemy['hp_current'] for enemy in session.game_state['enemies']} == {'target': 95, 'backup': 100}
    assert session.game_state['enemies'][1]['spell_slots'] == {'1st': 0}
    assert observer.spell_slots == {'3rd': 1} and caster.spell_slots == {'2nd': 1}
    assert final['entity_positions']['target'] == {'x': 6, 'y': 5} and planner.await_count == 1
    assert await request(client, 'away-197-exact-final-ai', url + '/ai-turn', headers, ai) == final
    assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
