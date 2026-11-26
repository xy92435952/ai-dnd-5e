"""A real controller handoff can release a second held spell inside a paid linked push."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import MoveRequest
from services.character_control_service import set_character_control
from services.gameplay_domain import read_gameplay_state
from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.combat_fall_move_service import authored_drop_at
from services.combat_movement_frame_service import movement_frame
from services.combat_pushing_service import plan_push
from services.dnd_rules import calc_derived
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
@pytest.mark.parametrize('mode', ['immediate', 'counterspell', 'exhausted'])
async def test_linked_ready_weapon_push_automatically_releases_a_second_held_spell(
        client, db_session, shield_battle, combat_turn_intent, recorded_dice, monkeypatch, mode):
    session, fighter, combat, headers, _, observer = shield_battle
    label = f'linked-auto-ready-push-fire-{mode}'
    watching = mode == 'counterspell'
    slot = int(mode != 'exhausted')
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
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if watching else []
    observer.cantrips, observer.spell_slots = [], {'3rd': 1} if watching else {}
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
    controlled = await request(client, f'{label}-true-controller',
        f'/game/sessions/{session.id}/characters/{holder.id}/controller', headers, {'kind': 'ai', 'policy': 'assist'})
    assert controlled['controller']['kind'] == 'ai'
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
    assert await request(client, f'{label}-exact-push-first', url+'/reaction', headers, chosen) == pushed
    for record in (session, combat, fighter, holder):
        await db_session.refresh(record)
    enemy = session.game_state['enemies'][0]
    capture(f'{label}-observed', {'hp': enemy['hp_current'], 'slots': enemy['spell_slots'],
        'position': combat.entity_positions[enemy_id], 'rolls': rolls.copy(),
        'pending_counterspell': bool(pushed.get('pending_counterspell'))})
    paid_dice = [(20, 19), (8, 3), (20, 1), (8, 5), (20, 10)]
    assert enemy['spell_slots'] == {'1st': 0}
    assert holder.concentration is None and combat.turn_states[holder.id]['reaction_used']
    assert not combat.turn_states[holder.id].get('pending_ready_trigger')
    assert not any(key.startswith('reaction:ready-trigger:') and receipt.actor_character_id == holder.id
        for key, receipt in read_gameplay_state(session).adjudication.combat_commands.items())
    assert combat.entity_positions[enemy_id] == pushed_cell and combat.turn_states[enemy_id]['movement_used'] == 1
    assert fighter.class_resources['superiority_dice_remaining'] == 2 and combat.turn_states[fighter.id]['reaction_used']
    if watching:
        assert pushed['pending_counterspell'] and pushed['pending_movement'] and pushed['pending_defense']
        assert enemy['hp_current'] == 89 and rolls == paid_dice
        pending = combat.turn_states[holder.id][FRAME]['ready_action']
        assert pending['_ready_automatic_release'] and '_ready_release_origin' not in pending
        frame = movement_frame(combat, enemy_id, 1)
        assert frame['source']['kind'] == 'movement_hit' and frame['progress']['result']['distance_ft'] == 5
        counter = counter_choice(observer, combat, pushed['reaction_prompt'], 'counterspell', spell_slot_level=3)
        done = await request(client, f'{label}-counter', url+'/reaction', headers, counter)
        assert done['reaction_effect']['counterspelled'] and not done.get('pending_movement')
        assert await request(client, f'{label}-exact-counter', url+'/reaction', headers, counter) == done
    else:
        assert not pushed.get('pending_counterspell') and not pushed.get('pending_movement')

    final = await request(client, f'{label}-terminal-push', url+'/reaction', headers, chosen)
    assert await request(client, f'{label}-exact-terminal-push', url+'/reaction', headers, chosen) == final
    assert await request(client, f'{label}-exact-held-fire', url+'/ready-action', headers, spell_intent) == held_spell
    for record in (session, combat, observer):
        await db_session.refresh(record)
    hit = mode != 'immediate'
    assert session.game_state['enemies'][0]['hp_current'] == (82 if hit else 89)
    assert rolls == paid_dice + ([(10, 3), (10, 4)] if hit else [])
    assert not movement_frame(combat, enemy_id, 1)
    row, = final['movement_result']['ready_action_results']
    bolt, = row['maneuver_effect']['ready_action_results']
    assert row['damage'] == 11 and row['maneuver_effect']['distance_ft'] == 5
    assert bolt['attack_result']['d20'] == 10 and bolt['damage'] == (7 if hit else 0)
    assert observer.spell_slots == ({'3rd': 0} if watching else {}) and decision.await_count == 1
