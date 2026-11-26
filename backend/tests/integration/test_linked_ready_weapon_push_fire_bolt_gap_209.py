"""A paid readied weapon's Pushing Attack can trigger another held spell."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import MoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_fall_move_service import authored_drop_at
from services.combat_movement_frame_service import movement_frame
from services.combat_pushing_service import plan_push
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import resolve_counterspell_eligibility
from services.dnd_rules import calc_derived
from services.enemy_shield_service import enemy_shield_payment_choice
from tests.integration.test_ai_enemy_movement import setup_enemy_move
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_reaction_pushing import select as pushing_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['prepared-shield', 'exhausted-slot'])
async def test_linked_ready_weapon_push_allows_enemy_shield_against_second_held_spell(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, slot):
    session, fighter, combat, headers, _, observer = shield_battle
    label = f'linked-ready-push-fire-{slot}'
    url, _, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent,
        monkeypatch, 'dash', ready=False)
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    fighter_scores = {**scores, 'str': 16, 'con': 14}
    fighter.char_class, fighter.subclass, fighter.level = 'Fighter', 'Battle Master', 5
    fighter.ability_scores, fighter.derived = fighter_scores, calc_derived('Fighter', 5, fighter_scores, 'Battle Master')
    fighter.known_spells, fighter.prepared_spells, fighter.cantrips, fighter.spell_slots = [], [], [], {}
    fighter.class_resources = {'maneuvers_known': ['pushing'], 'superiority_dice_remaining': 3}
    fighter.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    for wizard in (holder, observer):
        wizard.char_class, wizard.subclass, wizard.level = 'Wizard', None, 5
        wizard.ability_scores, wizard.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        wizard.class_resources, wizard.equipment = {}, {}
        set_character_control(session, wizard, user_id=fighter.user_id)
    holder.known_spells, holder.prepared_spells, holder.cantrips, holder.spell_slots = [], [], ['Fire Bolt'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.cantrips, observer.spell_slots = [], {'3rd': 1}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Moving Shield Wizard', char_class='Wizard', level=5, ability_scores=scores, size='Medium',
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot},
        equipment={}, class_resources={}, conditions=[], condition_durations={}, concentration=None)
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [combat.turn_order[0], {'character_id': holder.id, 'name': holder.name, 'is_player': True},
        combat.turn_order[1], combat.turn_order[2]]
    combat.current_turn_index = 0
    initial, first_cell, pushed_cell = {'x': 8, 'y': 5}, {'x': 7, 'y': 4}, {'x': 8, 'y': 4}
    combat.entity_positions = {fighter.id: {'x': 6, 'y': 4}, holder.id: {'x': 6, 'y': 5},
        observer.id: {'x': 19, 'y': 5}, enemy_id: initial, 'backup': {'x': 18, 'y': 10}}
    combat.grid_data = {}
    assert authored_drop_at(combat, pushed_cell) is None
    await db_session.commit()

    set_dice, rolls = recorded_dice
    set_dice(d20=[19, 1, 10], damage=[3, 5, 3, 4])
    weapon_intent = await combat_turn_intent(session.id, {'entity_id': fighter.id, 'action_type': 'attack',
        'target_id': enemy_id, 'trigger': 'target_moves'})
    held_weapon = await request(client, f'{label}-held-weapon', url+'/ready-action', headers, weapon_intent)
    assert held_weapon['turn_state']['action_used'] and not held_weapon['turn_state']['reaction_used']
    ended = await request(client, f'{label}-end-fighter', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    spell_intent = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'trigger_match': 'leaves_reach',
        'spell_name': 'Fire Bolt', 'spell_level': 0})
    held_spell = await request(client, f'{label}-held-fire-bolt', url+'/ready-action', headers, spell_intent)
    assert held_spell['turn_state']['ready_action']['trigger_match'] == 'leaves_reach'
    for index in (2, 3):
        ended = await request(client, f'{label}-end-party-{index}', url+'/end-turn', headers,
            await combat_turn_intent(session.id))
        assert ended['next_turn_index'] == index
    await db_session.refresh(combat)
    ai = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    assert combat.turn_order[combat.current_turn_index]['character_id'] == enemy_id
    entered = await request(client, f'{label}-actual-ai-dash', url+'/ai-turn', headers, ai)
    prompt = entered['reaction_prompt']
    assert entered['pending_movement'] and prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == fighter.id
    assert prompt['target_id'] == enemy_id and not rolls and decision.await_count == 1
    await db_session.refresh(combat)
    assert combat.entity_positions[enemy_id] == first_cell and combat.turn_states[enemy_id]['movement_used'] == 1
    outer = movement_frame(combat, enemy_id, 0)
    actual_move = MoveRequest.model_validate(outer['request'])
    assert outer.get('kind') is None and outer['phase'] == 'ready' and actual_move.entity_id == enemy_id
    assert actual_move.combat_id == ai['combat_id'] and actual_move.expected_turn_token == ai['expected_turn_token']
    assert actual_move.request_id == combat.turn_states[enemy_id]['ai_attack_continuation']['movement']['request_id']

    weapon = ready_choice(fighter, combat, prompt, 'ready_attack')
    hit = await request(client, f'{label}-actual-weapon-release', url+'/reaction', headers, weapon)
    attack_prompt = hit['reaction_prompt']
    assert hit['pending_movement'] and attack_prompt['maneuver_stage'] == 'hit' and not hit.get('pending_counterspell')
    assert plan_push(combat, source_id=fighter.id, target_id=enemy_id, distance_ft=5)['to'] == pushed_cell
    chosen = pushing_choice(fighter, combat, attack_prompt, distance=5)
    pushed = await request(client, f'{label}-actual-pushing-choice', url+'/reaction', headers, chosen)
    fire_prompt = pushed['reaction_prompt']
    assert pushed['pending_movement'] and fire_prompt['trigger'] == 'readied_spell'
    assert fire_prompt['reactor_character_id'] == holder.id and fire_prompt['target_id'] == enemy_id
    for record in (session, combat, fighter, holder):
        await db_session.refresh(record)
    enemy_before_bolt = deepcopy(session.game_state['enemies'][0])
    outer, child = movement_frame(combat, enemy_id, 0), movement_frame(combat, enemy_id, 1)
    assert child['source']['kind'] == 'movement_hit' and child['phase'] == 'ready'
    assert child['pending']['attack_origin']['kind'] == 'movement_attack'
    assert child['source']['parent_owner_id'] == enemy_id and child['source']['parent_depth'] == 0
    assert child['progress']['result']['distance_ft'] == 5 and child['progress']['result']['save']['success'] is False
    assert child['progress']['position'] == combat.entity_positions[enemy_id] == pushed_cell
    assert outer['request'] == actual_move.model_dump() and outer['origin'] == pushed_cell
    assert combat.turn_states[enemy_id]['movement_used'] == 1 and holder.concentration
    assert fighter.class_resources['superiority_dice_remaining'] == 2 and combat.turn_states[fighter.id]['reaction_used']
    assert enemy_before_bolt['hp_current'] == 89 and enemy_before_bolt['spell_slots'] == {'1st': slot}
    paid_weapon_dice = [(20, 19), (8, 3), (20, 1), (8, 5)]
    assert rolls == paid_weapon_dice
    sight = resolve_counterspell_eligibility(reactor=observer, caster_id=enemy_id, combat=combat)
    caster_sight = resolve_counterspell_eligibility(reactor=observer, caster_id=holder.id, combat=combat)
    assert sight['distance_ft'] == 55 and sight['can_counterspell']
    assert caster_sight['distance_ft'] == 65 and not caster_sight['can_counterspell']
    shield_option = enemy_shield_payment_choice(session, combat, enemy_before_bolt,
        {'hit': True, 'd20': 10, 'attack_total': 16, 'target_ac': 15})
    assert shield_option == (('1st', 1) if slot else None)

    release = ready_choice(holder, combat, fire_prompt, 'ready_spell')
    answer = await request(client, f'{label}-actual-fire-release', url+'/reaction', headers, release)
    for record in (session, combat, fighter, holder):
        await db_session.refresh(record)
    origins = [(f'move:{actual_move.request_id}', enemy_id, move_command_payload(actual_move)),
        *[(f"ready:{body['request_id']}", body['entity_id'], ReadyActionRequest(**body).model_dump(exclude_none=True))
            for body in (weapon_intent, spell_intent)],
        *[(f"reaction:{body['pending_reaction_id']}", body['character_id'], reaction_command_payload(ReactionRequest(**body)))
            for body in (weapon, chosen, release)]]
    fingerprints = {}
    for key, actor, payload in origins:
        receipt = combat_receipt(session, key)
        assert receipt and receipt.actor_character_id == actor and receipt.combat_id == combat.id, key
        assert receipt.fingerprint == combat_command_fingerprint(payload), key
        fingerprints[key] = receipt.fingerprint
    replay = await client.post(url+'/ai-turn', headers=headers, json=ai)
    capture(f'{label}-exact-ai-replay', replay.json(), status=replay.status_code, request=ai)
    assert decision.await_count == 1
    enemy = session.game_state['enemies'][0]
    capture(f'{label}-observed', {'ai_request': ai, 'move_request': actual_move.model_dump(),
        'original_fingerprints': fingerprints, 'enemy_hp_before_bolt': enemy_before_bolt['hp_current'],
        'enemy_hp': enemy['hp_current'], 'enemy_slots': enemy['spell_slots'], 'position': combat.entity_positions[enemy_id],
        'movement_used': combat.turn_states[enemy_id]['movement_used'], 'push_source': child['source'],
        'shield_eligible': shield_option, 'pending_counterspell': bool(answer.get('pending_counterspell')),
        'pending_movement': bool(answer.get('pending_movement')), 'dice': rolls.copy(),
        'enemy_reaction_used': bool(combat.turn_states[enemy_id]['reaction_used']), 'ai_replay_status': replay.status_code})
    if slot:
        assert answer.get('pending_counterspell') and answer.get('pending_movement'), (
            'The genuinely linked push and paid Fire Bolt skipped legal enemy Shield.', enemy['hp_current'], enemy['spell_slots'])
        assert enemy['hp_current'] == 89 and enemy['spell_slots'] == {'1st': 0}
        assert combat.entity_positions[enemy_id] == pushed_cell and combat.turn_states[enemy_id]['movement_used'] == 1
        assert rolls == [*paid_weapon_dice, (20, 10)]
        declined = counter_choice(observer, combat, answer['reaction_prompt'], 'decline')
        response = await request(client, f'{label}-counter-decline', url+'/reaction', headers, declined)
        assert response['reaction_effect']['hit_blocked'] and not response.get('pending_movement')
    else:
        assert not answer.get('pending_counterspell') and not answer.get('pending_movement')
        assert enemy['hp_current'] == 82 and enemy['spell_slots'] == {'1st': 0}
        assert rolls == [*paid_weapon_dice, (20, 10), (10, 3), (10, 4)]
    assert await request(client, f'{label}-weapon-replay', url+'/ready-action', headers, weapon_intent) == held_weapon
    assert await request(client, f'{label}-spell-replay', url+'/ready-action', headers, spell_intent) == held_spell
