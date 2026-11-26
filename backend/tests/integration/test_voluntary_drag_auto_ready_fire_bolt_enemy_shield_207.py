"""A public move can trigger a genuinely delegated held spell without a release command."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import MoveRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_evasive_service import move_command_payload
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('mode', ['immediate', 'counterspell', 'exhausted'])
async def test_voluntary_carrier_preserves_automatic_ready_fire_bolt(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, mode):
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    label = f'voluntary-auto-{mode}'
    url = f'/game/combat/{session.id}'
    watching = mode == 'counterspell'
    slot = int(mode != 'exhausted')
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    for character in (holder, observer):
        character.char_class, character.subclass, character.level = 'Wizard', None, 5
        character.ability_scores, character.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
        character.equipment, character.class_resources = {}, {}
    holder.known_spells, holder.prepared_spells, holder.cantrips, holder.spell_slots = [], [], ['Fire Bolt'], {}
    observer.known_spells = observer.prepared_spells = ['Counterspell'] if watching else []
    observer.spell_slots = {'3rd': 1} if watching else {}
    carrier.equipment = {}
    set_character_control(session, carrier, user_id=hero.user_id)
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(name='Dragged Shield Wizard', char_class='Wizard', level=5, ability_scores=scores,
        known_spells=['Shield'], prepared_spells=['Shield'], spell_slots={'1st': slot}, conditions=[],
        condition_durations={}, concentration=None, equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [{'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == carrier.id),
        *[row for row in combat.turn_order if row['character_id'] != carrier.id],
        {'character_id': observer.id, 'name': observer.name, 'is_enemy': False}]
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: {'x': 4, 'y': 3}, carrier.id: {'x': 8, 'y': 5}, enemy_id: {'x': 8, 'y': 6},
        holder.id: {'x': 10, 'y': 5}, observer.id: {'x': 15, 'y': 18}}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 10], damage=[3, 4])
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    held = await request(client, f'{label}-ready', url+'/ready-action', headers, declaration)
    assert held['turn_state']['action_used'] and not held['turn_state']['reaction_used'] and not rolls
    ended = await request(client, f'{label}-end-holder', url+'/end-turn', headers, await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    controlled = await request(client, f'{label}-controller', f'/game/sessions/{session.id}/characters/{holder.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert controlled['controller']['kind'] == 'ai'
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': enemy_id})
    grabbed = await request(client, f'{label}-grapple', url+'/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['applied'] and rolls == [(20, 19), (20, 1)]
    move = await combat_turn_intent(session.id, {'entity_id': carrier.id, 'to_x': 6, 'to_y': 5})
    # The existing public move fields remain optional. Compare the canonical receipt including nulls.
    move = {key: value for key, value in move.items() if key not in {'expected_turn_token', 'combat_id'}}
    opening = await request(client, f'{label}-move', url+'/move', headers, move)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(holder)
    enemy = session.game_state['enemies'][0]
    capture(f'{label}-opening', {'hp': enemy['hp_current'], 'enemy_slots': enemy['spell_slots'],
        'carrier': combat.entity_positions[carrier.id], 'dragged': combat.entity_positions[enemy_id],
        'pending_counterspell': bool(opening.get('pending_counterspell')), 'dice': rolls.copy()})
    assert enemy['spell_slots'] == {'1st': 0}
    assert holder.concentration is None and combat.turn_states[holder.id]['reaction_used']
    assert not combat.turn_states[holder.id].get('pending_ready_trigger')
    record = combat_receipt(session, f"move:{move['request_id']}")
    assert record.actor_character_id == carrier.id and record.combat_id == combat.id
    assert record.fingerprint == combat_command_fingerprint(move_command_payload(MoveRequest(**move)))
    assert await request(client, f'{label}-same-opening', url+'/move', headers, move) == opening
    if watching:
        assert opening['pending_counterspell'] and opening['pending_movement'] and opening['pending_defense']
        assert opening['movement_used'] == 2 and enemy['hp_current'] == 100
        assert combat.entity_positions[carrier.id] == {'x': 7, 'y': 5}
        assert combat.entity_positions[enemy_id] == {'x': 7, 'y': 6}
        assert rolls == [(20, 19), (20, 1), (20, 10)]
        frame = movement_frame(combat, carrier.id, 0)
        assert frame['request'] == MoveRequest(**move).model_dump()
        assert frame['segment_request']['to_x'] == 7
        ready = combat.turn_states[holder.id][FRAME]['ready_action']
        assert ready['_ready_automatic_release'] is True and '_ready_release_origin' not in ready
        prompt = opening['reaction_prompt']
        assert prompt['reactor_character_id'] == observer.id and prompt['caster_id'] == enemy_id
        counter = counter_choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
        result = await request(client, f'{label}-counter', url+'/reaction', headers, counter)
        assert result['reaction_effect']['counterspelled']
        assert await request(client, f'{label}-same-counter', url+'/reaction', headers, counter) == result

    final = await request(client, f'{label}-terminal-move', url+'/move', headers, move)
    assert await request(client, f'{label}-same-terminal', url+'/move', headers, move) == final
    assert await request(client, f'{label}-same-ready', url+'/ready-action', headers, declaration) == held
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(observer)
    enemy = session.game_state['enemies'][0]
    hit = mode != 'immediate'
    assert enemy['hp_current'] == (93 if hit else 100)
    assert final['movement_used'] == 4 and not final.get('pending_movement') and not final.get('pending_counterspell')
    assert not final.get('opportunity_attacks') and not combat.turn_states[carrier.id]['reaction_used']
    assert combat.entity_positions[carrier.id] == {'x': 6, 'y': 5} and combat.entity_positions[enemy_id] == {'x': 6, 'y': 6}
    assert grapple_sources(enemy['condition_durations']) == [carrier.id] and movement_frame(combat, carrier.id, 0) is None
    bolt, = final['ready_action_results']
    assert bolt['attack_result']['d20'] == 10 and bolt['attack_result']['target_ac'] == (15 if hit else 20)
    assert bolt['damage'] == (7 if hit else 0)
    assert rolls == [(20, 19), (20, 1), (20, 10)] + ([(10, 3), (10, 4)] if hit else [])
    assert observer.spell_slots == ({'3rd': 0} if watching else {})
    assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == holder.id
        for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
