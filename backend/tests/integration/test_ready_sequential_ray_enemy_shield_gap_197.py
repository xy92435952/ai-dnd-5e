"""A chosen second Ready ray must let its own eligible NPC Shield before damage."""
from copy import deepcopy

import pytest

from api.combat.schemas import ReactionRequest
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_grid_service import chebyshev_distance
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_hit_service import FRAME
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_ray_target_choice import choice as pick_ray
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request, saved
from tests.integration.test_ready_scorching_ray_enemy_shield_counter_receipts_196 import prepare_ray_battle
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [
    pytest.param(1, id='separate-npc-has-shield-slot'), pytest.param(0, id='separate-npc-exhausted-control'),
])
async def test_second_ready_ray_gives_its_actual_npc_target_a_shield_window(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, slot):
    session, caster, combat, headers, _, observer = shield_battle
    label = f'sequential-second-slot-{slot}'
    url, _, planner = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch,
        'dash', ready=False)
    await prepare_ray_battle(db_session, shield_battle, adjacent=False, can_counter=True, shield_slots=1)
    enemies = deepcopy(session.game_state['enemies'])
    defender = enemies[1]
    defender.update(name='Second Shield wizard', char_class='Wizard', level=5, equipment={}, class_resources={},
        conditions=[], ability_scores=deepcopy(enemies[0]['ability_scores']), known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': slot}, derived={'ac': 15, 'hp_max': 100})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, {'character_id': 'backup', 'name': defender['name'], 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 9, 'y': 8}}
    await db_session.commit()
    assert chebyshev_distance(combat.entity_positions[caster.id], combat.entity_positions['backup']) == 4
    assert chebyshev_distance(combat.entity_positions[observer.id], combat.entity_positions['backup']) == 9

    rng, rolls = recorded_dice
    rng(d20=[14, 10, 9], damage=[2, 3, 4, 5, 1, 6])
    ready = await combat_turn_intent(session.id, {'entity_id': caster.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'ray_targeting': 'sequential'})
    declared = await request(client, f'{label}-ready', url + '/ready-action', headers, ready)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    for turn in (1, 2):
        ended = await request(client, f'{label}-end-{turn}', url + '/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == turn
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    assert ai['expected_turn_token'] == '1:2:target'
    opening = await request(client, f'{label}-original-ai', url + '/ai-turn', headers, ai)
    assert opening['reaction_prompt']['trigger'] == 'readied_spell' and not rolls
    assert opening['entity_positions']['target'] == {'x': 7, 'y': 5}
    release = ready_choice(caster, combat, opening['reaction_prompt'], 'ready_spell')
    released = await request(client, f'{label}-release-first-ray', url + '/reaction', headers, release)
    prompt = released['reaction_prompt']
    assert released['pending_movement'] and prompt['trigger'] == 'ray_target_choice'
    assert prompt['ray_progress'] == {'current': 2, 'total': 3}
    assert 'backup' in {row['target_id'] for row in prompt['options']}
    before = await saved(db_session, session, combat, caster, observer)
    mover = movement_frame(combat, 'target', 0)
    frame = before['turns'][caster.id][FRAME]
    ray = frame['context']['pending']['ray_sequence']
    first, = ray['results']
    first_move_id = mover['request']['request_id']
    assert ray['index'] == 1 and ray['targets'] == ['target'] * 3
    assert mover['request']['entity_id'] == frame['ready_action']['_movement_owner_id'] == 'target'
    assert first['target_id'] == 'target' and first['attack_roll']['attack_total'] == 20 and first['damage'] == 5
    assert before['enemy']['hp_current'] == 95 and before['enemy']['spell_slots'] == {'1st': 1}
    assert before['game_state']['enemies'][1]['hp_current'] == 100 and caster.concentration is None
    assert before['attacker_slots'] == {'2nd': 1} and before['turns'][caster.id]['reaction_used']
    assert rolls == [(20, 14), (6, 2), (6, 3)]
    expected_offer = ('1st', 1) if slot else None
    assert enemy_shield_payment_choice(session, combat, before['game_state']['enemies'][1],
        {'d20': 10, 'hit': True, 'target_ac': 15, 'attack_total': 16}) == expected_offer

    selection = pick_ray(caster, combat, prompt, 'ray_target', 'backup')
    stage = await request(client, f'{label}-real-second-target-choice', url + '/reaction', headers, selection)
    after = await saved(db_session, session, combat, caster, observer)
    current_move = movement_frame(combat, 'target', 0)
    current_frame = after['turns'][caster.id][FRAME]
    current_ray = current_frame['context']['pending']['ray_sequence']
    choice_key = f"reaction:{selection['pending_reaction_id']}"
    choice_receipt = combat_receipt(session, choice_key)
    choice_payload = reaction_command_payload(ReactionRequest(**selection))
    assert choice_receipt.actor_character_id == caster.id and choice_receipt.combat_id == combat.id
    assert choice_receipt.fingerprint == combat_command_fingerprint(choice_payload)
    assert current_move['request']['request_id'] == first_move_id and current_move['request']['entity_id'] == 'target'
    assert current_frame['ready_action']['_movement_owner_id'] == 'target'
    assert current_ray['targets'] == ['target', 'backup', 'target'] and current_ray['results'][0] == first
    backup = after['game_state']['enemies'][1]
    actual_prompt = stage.get('reaction_prompt') or {}
    facts = {'current_ray_index': current_ray['index'], 'chosen_targets': current_ray['targets'],
        'completed_rays': current_ray['results'], 'second_attack': current_frame['context']['pending'].get('attack_roll'),
        'current_prompt': {key: actual_prompt.get(key) for key in ('trigger', 'ray_progress', 'caster_id')},
        'positions': {identity: after['positions'][identity] for identity in ('target', 'backup')},
        'hp': {'target': after['enemy']['hp_current'], 'backup': backup['hp_current']},
        'npc_slots': {'target': after['enemy']['spell_slots'], 'backup': backup['spell_slots']},
        'backup_payment_choice': expected_offer, 'caster_slots': after['attacker_slots'],
        'observer_slots': after['ally_slots'], 'original_movement_request': first_move_id,
        'movement_owner': current_move['request']['entity_id'], 'turn_token': ai['expected_turn_token'],
        'selection_receipt_key': choice_key, 'selection_fingerprint': choice_receipt.fingerprint,
        'pending_counterspell': stage.get('pending_counterspell', False),
        'pending_movement': stage.get('pending_movement', False), 'dice': rolls}
    capture(f'{label}-observed', facts)
    assert facts['pending_movement'] and after['turn_index'] == 2 and planner.await_count == 1
    assert facts['positions'] == {'target': {'x': 7, 'y': 5}, 'backup': {'x': 9, 'y': 8}}
    if slot:
        assert facts['pending_counterspell'], facts
        assert facts['hp'] == {'target': 95, 'backup': 100}
        assert facts['npc_slots'] == {'target': {'1st': 1}, 'backup': {'1st': 0}}
        assert current_ray['index'] == 1 and len(current_ray['results']) == 1
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10)]
    else:
        assert not facts['pending_counterspell'] and facts['hp'] == {'target': 95, 'backup': 91}
        assert actual_prompt['trigger'] == 'ray_target_choice' and actual_prompt['ray_progress'] == {'current': 3, 'total': 3}
        assert [(row['target_id'], row['damage']) for row in current_ray['results']] == [('target', 5), ('backup', 9)]
        second = current_ray['results'][1]['attack_roll']
        assert (second['d20'], second['attack_total'], second['target_ac'], second['hit']) == (10, 16, 15, True)
        assert rolls == [(20, 14), (6, 2), (6, 3), (20, 10), (6, 4), (6, 5)]
        stopped = await request(client, f'{label}-original-stop', url + '/reaction', headers,
            pick_ray(caster, combat, actual_prompt, 'decline'))
        assert not stopped.get('pending_movement')
        final = await request(client, f'{label}-original-ai-finish', url + '/ai-turn', headers, ai)
        assert final['entity_positions']['target'] == {'x': 6, 'y': 5} and final['next_turn_index'] == 3
