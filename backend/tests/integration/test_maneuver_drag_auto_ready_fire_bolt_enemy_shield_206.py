"""The real carrier movement owns an automatic Ready and its Shield continuation."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, hit_to_movement, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_maneuver_drag_enemy_shield_counter_receipts_192 import summary
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('decision', ['immediate', 'decline', 'counterspell'])
async def test_delegated_fire_bolt_on_maneuver_drag_preserves_carrier_and_paid_damage(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, decision):
    session, combat, hero, carrier, headers, attack, calls = maneuver_battle
    watching, countered = decision != 'immediate', decision == 'counterspell'
    url = f'/game/combat/{session.id}'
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
    set_character_control(session, carrier, user_id=hero.user_id)
    carrier.derived = {**carrier.derived, 'base_speed': 60}
    carrier.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    enemy = enemies[0]
    enemy_id = enemy['id']
    enemy.update(char_class='Wizard', level=5, ability_scores=scores, known_spells=['Shield'],
        prepared_spells=['Shield'], spell_slots={'1st': 1}, conditions=[], condition_durations={}, concentration=None,
        equipment={}, class_resources={}, size='Medium')
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order[:2], {'character_id': observer.id, 'name': observer.name},
        combat.turn_order[2], {'character_id': holder.id, 'name': holder.name, 'is_player': True}]
    combat.current_turn_index = 3
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states[carrier.id], 'action_used': False}}
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 6, 'y': 6},
        observer.id: {'x': 15, 'y': 18}, holder.id: {'x': 7, 'y': 5}}
    combat.grid_data = {}
    await db_session.commit()

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 19, 10], damage=[3, 3, 3, 3, 4])
    paid_rolls = [(20, 19), (20, 1), (20, 19), (6, 3), (6, 3), (10, 3), (20, 10)]
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': enemy_id})
    grabbed = await request(client, f'{decision}-real-grapple', url+'/grapple-shove', headers, grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    assert (await request(client, f'{decision}-end-carrier-turn', url+'/end-turn', headers,
        await combat_turn_intent(session.id)))['next_turn_index'] == 4
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': enemy_id, 'trigger': 'target_moves', 'spell_name': 'Fire Bolt', 'spell_level': 0})
    announced = await request(client, f'{decision}-real-declaration', url+'/ready-action', headers, declaration)
    assert announced['turn_state']['action_used'] and not announced['turn_state']['reaction_used']
    assert (await request(client, f'{decision}-end-holder-turn', url+'/end-turn', headers,
        await combat_turn_intent(session.id)))['next_turn_index'] == 0
    controlled = await request(client, f'{decision}-real-controller', f'/game/sessions/{session.id}/characters/{holder.id}/controller',
        headers, {'kind': 'ai', 'policy': 'assist'})
    assert controlled['controller']['kind'] == 'ai'
    await db_session.refresh(combat)
    fixture = session, combat, hero, carrier, headers, {**attack, 'expected_turn_token': turn_token(combat)}, calls
    _, damage, move, main = await hit_to_movement(client, fixture)
    assert main['total_damage'] == 12
    first = await request(client, f'{decision}-real-carrier-move', url+'/reaction', headers, move)
    opening = await summary(db_session, maneuver_battle, observer, holder, enemy_id, rolls)
    await db_session.refresh(holder)
    assert holder.concentration is None and opening['ready_reaction_used'] and opening['carrier_reaction_used']
    assert not combat.turn_states[holder.id].get('pending_ready_trigger')
    capture(f'{decision}-auto-observed', {**opening, 'pending_counterspell': first.get('pending_counterspell')})
    assert opening['hp'] == 88 and opening['enemy_slots'] == {'1st': 0} and rolls == paid_rolls

    if watching:
        assert first['pending_counterspell'] and first['pending_movement']
        assert opening['carrier_position'] == {'x': 4, 'y': 6} and opening['enemy_position'] == {'x': 5, 'y': 6}
        ready = combat.turn_states[holder.id][FRAME]['ready_action']
        assert ready['_ready_automatic_release'] is True and '_ready_release_origin' not in ready
        assert ready['_movement_owner_id'] == carrier.id and ready['target_id'] == enemy_id
        frame = movement_frame(combat, carrier.id, 0)
        assert frame['ready_triggers'][frame['ready_trigger_index']]['target_id'] == enemy_id
        assert await request(client, f'{decision}-waiting-move-replay', url+'/reaction', headers, move) == first
        board = await request(client, f'{decision}-saved-counter-prompt', url, headers)
        prompt = board['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == enemy_id
        response = counter_choice(observer, combat, prompt, decision)
        child = await request(client, f'{decision}-actual-counter-response', url+'/reaction', headers, response)
        assert child['reaction_effect']['counterspelled'] is countered
        assert not child.get('pending_counterspell') and not child.get('pending_movement')
        assert await request(client, f'{decision}-exact-child', url+'/reaction', headers, response) == child
    else:
        assert not first.get('pending_counterspell') and not first.get('pending_movement')

    final = await request(client, f'{decision}-final-move', url+'/reaction', headers, move)
    assert await request(client, f'{decision}-exact-final-move', url+'/reaction', headers, move) == final
    final_damage = await request(client, f'{decision}-final-damage', url+'/damage-roll', headers, damage)
    assert await request(client, f'{decision}-exact-final-damage', url+'/damage-roll', headers, damage) == final_damage
    assert final_damage['total_damage'] == 12
    route = final.get('reaction_movement_result') or final['reaction_effect']
    assert route['cost_ft'] == route['distance_ft'] == 10
    bolt, = route['ready_action_results']
    assert bolt['damage'] == (7 if countered else 0) and bolt['attack_result']['d20'] == 10
    settled = await summary(db_session, maneuver_battle, observer, holder, enemy_id, rolls)
    assert settled['carrier_position'] == {'x': 3, 'y': 6} and settled['enemy_position'] == {'x': 4, 'y': 6}
    assert settled['hp'] == (81 if countered else 88) and settled['grapple_sources'] == [carrier.id]
    assert settled['superiority_dice'] == 2 and settled['attacks_made'] == 1
    assert settled['counter_slots'] == ({'3rd': int(not countered)} if watching else {})
    assert movement_frame(combat, carrier.id, 0) is None and rolls == paid_rolls + ([(10, 3), (10, 4)] if countered else [])
    assert not any(key.startswith('reaction:ready-trigger:') and row.actor_character_id == holder.id
        for key, row in read_gameplay_state(session).adjudication.combat_commands.items())
