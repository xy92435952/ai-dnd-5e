"""A paid player defense keeps the later NPC defense on the same maneuver drag."""
from copy import deepcopy
from uuid import uuid4

import pytest

from api.combat.schemas import ReadyActionRequest
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, hit_to_movement, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_maneuver_drag_ready_spell_enemy_shield_receipts_206 import (
    FIRST, FIRST_TARGET, LAST, LAST_TARGET, ROUTE, WEAPON_DICE, move_result, prepare_casters,
)
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_thunderwave_ready_scorching_ray_shield_receipts_204 import receipt_for, reaction_origin
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
async def test_maneuver_drag_held_area_keeps_later_npc_defense_after_a_paid_player_defense(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice):
    session, combat, hero, carrier, headers, attack, calls = maneuver_battle
    holder, observer, observer_headers = await prepare_casters(db_session, maneuver_battle,
        'Fireball', 3, sequential=False, has_shield=False, multiplayer=True, dual=False)
    holder.spell_slots, holder.equipment = {'3rd': 1}, {'gear': ['Component Pouch']}
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(known_spells=[], prepared_spells=[])
    enemies[1].update(known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st': 1})
    enemies[2].update(known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'], spell_slots={'1st': 1})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, holder.id: {'x': 3, 'y': 2},
        observer.id: {'x': 19, 'y': 8}, 'third': {'x': 12, 'y': 6}}
    current_carrier_order = combat.current_turn_index
    ward = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    ward.char_class, ward.subclass, ward.level = 'Wizard', None, 5
    scores = dict(str=10, dex=10, con=14, int=16, wis=10, cha=10)
    ward.ability_scores, ward.derived = scores, calc_derived('Wizard', 5, scores)
    ward.equipment, ward.class_resources = {}, {}
    ward.known_spells = ward.prepared_spells = ['Absorb Elements']
    ward.spell_slots = {'1st': 1}
    combat.turn_order = [*combat.turn_order[:current_carrier_order - 1],
        {'character_id': ward.id, 'name': ward.name, 'is_player': True},
        *combat.turn_order[current_carrier_order - 1:]]
    combat.current_turn_index = current_carrier_order + 1
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 6, 'y': 8}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'

    async def native(label, route='', body=None, *, auth=headers, status=200):
        return await request(client, f'between-defenders-{label}', url + route, auth, body, status=status)

    pool = [1, 2, 3, 4, 4, 3, 2, 5]
    final_draws = [*WEAPON_DICE, (20, 4), (20, 17), (20, 5), (20, 11), *((6, value) for value in pool)]
    rng, draws = recorded_dice
    rng(d20=[19, 1, 19, 4, 17, 5, 11], damage=[3, 3, 3, *pool])
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': 'target'})
    grabbed = await native('original-grapple', '/grapple-shove', grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    assert draws == WEAPON_DICE[:2]
    await native('carrier-ends', '/end-turn', await combat_turn_intent(session.id))
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': 'target', 'trigger': 'target_moves', 'spell_name': 'Fireball', 'spell_level': 3,
        'aoe_center': '9_6'})
    declared = await native('original-ready', '/ready-action', declaration)
    assert declared['turn_state']['action_used'] and not declared['turn_state']['reaction_used']
    held_end = await native('holder-ends', '/end-turn', await combat_turn_intent(session.id))
    assert held_end['next_turn_index'] == 0
    await db_session.refresh(combat)
    fixture = session, combat, hero, carrier, headers, {**attack, 'expected_turn_token': turn_token(combat)}, calls
    _, damage, move, primary = await hit_to_movement(client, fixture)
    assert primary['total_damage'] == 12 and primary['damage_roll']['rolls'] == [3, 3] and draws == WEAPON_DICE
    preview = await native('original-route-preview', '/reaction-move-preview', move)
    assert preview['cost_ft'] == 10 and preview['budget_ft'] == 15
    moved = await native('original-maneuver-move', '/reaction', move)
    prompt = moved['reaction_prompt']
    assert moved['pending_movement'] and prompt['trigger'] == 'readied_spell'
    assert (prompt['movement_owner_id'], prompt['target_id'], prompt['reactor_character_id']) == (
        carrier.id, 'target', holder.id)
    assert draws == WEAPON_DICE
    await db_session.refresh(combat)
    actual_frame = movement_frame(combat, carrier.id, 0)
    assert actual_frame['phase'] == 'ready' and actual_frame['source']['kind'] == 'maneuver'
    release = ready_choice(holder, combat, prompt, 'ready_spell')
    stage = await native('original-ready-release', '/reaction', release)

    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(holder)
    await db_session.refresh(hero)
    current = {entry['id']: entry for entry in session.game_state['enemies']}
    rows = [(f"ready:{declaration['request_id']}", holder.id,
             ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
            (f"damage:{damage['pending_attack_id']}", hero.id, damage),
            reaction_origin(move, carrier.id)]
    rows.append(reaction_origin(release, holder.id))
    actual_fingerprints = {key: receipt_for(session, combat, key, actor, payload) for key, actor, payload in rows}
    capture('between-defenders-actual-readied-area', {
        'hp': {identity: current[identity]['hp_current'] for identity in ('target', 'backup', 'third')},
        'slot': current['backup']['spell_slots'], 'original_weapon_damage': primary['total_damage'],
        'carrier': carrier.id, 'dragged_target': 'target', 'defender': 'backup',
        'positions': {identity: combat.entity_positions[identity] for identity in (carrier.id, 'target', 'backup')},
        'dice': draws, 'fingerprints': actual_fingerprints,
        'pending_counterspell': bool(stage.get('pending_counterspell')),
    })
    assert draws == final_draws and holder.spell_slots == {'3rd': 0} and holder.concentration is None
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert stage.get('pending_counterspell') and stage.get('pending_movement') and stage.get('pending_defense'), stage
    assert stage.get('reaction_prompt') is None
    assert [current[identity]['hp_current'] for identity in ('target', 'backup', 'third')] == [88, 100, 100]
    assert current['backup']['spell_slots'] == {'1st': 0}
    assert combat.entity_positions[carrier.id] == FIRST and combat.entity_positions['target'] == FIRST_TARGET
    window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    context = window.cast_state
    assert window.caster_id == 'backup' and context['movement_family'] == 'maneuver_drag'
    assert context['movement_owner_id'] == carrier.id and context['ready_target_id'] == 'target'
    assert context['maneuver_move_receipt'] == f"reaction:{move['pending_reaction_id']}"
    assert context['damage_key'] == 'area_damage'
    pending = context['parent_frame']['context']['pending']
    area = pending['area_sequence']
    assert area['phase'] == 'defenses' and area['targets'] == ['target', 'backup', ward.id, 'third'] and area['index'] == 1
    assert not area['results'] and area['shared_damage']['dice']['base_roll']['rolls'] == pool
    assert pending['area_damage']['save_result']['d20'] == 17
    assert {row['key']: combat_command_fingerprint(row['payload'])
            for row in context['movement_receipts']} == actual_fingerprints
    waiting_parent = await native('exact-original-damage-waiting', '/damage-roll', damage)
    assert waiting_parent['total_damage'] == 12 and waiting_parent['pending_counterspell']
    host = await native('host-waiting-board')
    assert 'pending_spell_reaction' not in host['turn_states'][observer.id]
    guest = await native('guest-waiting-board', auth=observer_headers)
    prompt = guest['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == 'backup' and prompt['reactor_character_id'] == observer.id
    answer = counter_choice(observer, combat, prompt, 'decline')
    await native('host-forbidden-choice', '/reaction', answer, status=403)
    closed = await native('original-defender-choice', '/reaction', answer, auth=observer_headers)
    assert closed.get('pending_movement') and not closed.get('pending_counterspell'), closed
    host = await native('followup-host-visible')
    current_prompt = host['turn_states'][ward.id]['pending_attack_reaction']
    assert current_prompt['reactor_character_id'] == ward.id
    assert current_prompt['trigger'] == 'incoming_attack' and current_prompt['resolution_stage'] == 'before_damage'
    assert current_prompt['available_reactions'][0]['type'] == 'absorb_elements'
    replay_waiting = await native('followup-original-damage-replay', '/damage-roll', damage)
    assert replay_waiting['pending_movement'] and replay_waiting['pending_defense'] and replay_waiting['pending_save']
    assert not replay_waiting.get('pending_counterspell')
    assert replay_waiting['reaction_prompt']['pending_reaction_id'] == current_prompt['pending_reaction_id']
    assert replay_waiting['reaction_prompt']['reactor_character_id'] == ward.id
    assert closed.get('reaction_prompt') is None
    damage_choice = {'character_id': ward.id, 'combat_id': combat.id,
        'reaction_type': 'absorb_elements', 'pending_reaction_id': current_prompt['pending_reaction_id'],
        'target_id': current_prompt['target_id'], 'spell_slot_level': 1}
    await native('guest-forbidden-party-choice', '/reaction', damage_choice, auth=observer_headers, status=403)
    after_party = await native('host-pays-party-defense', '/reaction', damage_choice)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    current_enemies = {enemy['id']: enemy for enemy in session.game_state['enemies']}
    capture('host-paid-between-two-npcs', {
        'paid': ward.spell_slots, 'character_hp': ward.hp_current,
        'npc_hp': [current_enemies[identity]['hp_current'] for identity in ('target', 'backup', 'third')],
        'npc_slots': current_enemies['third']['spell_slots'], 'carrier': combat.entity_positions[carrier.id],
        'lineage': list(read_gameplay_state(session).adjudication.instant_counter_windows),
        'dice': draws,
    })
    assert after_party.get('pending_movement') and after_party.get('pending_counterspell'), after_party
    assert after_party.get('pending_defense') and after_party.get('reaction_prompt') is None
    new_window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
    assert new_window.caster_id == 'third' and new_window.cast_state['movement_owner_id'] == carrier.id
    assert ward.hp_current == 100 and ward.spell_slots == {'1st': 0}
    assert [current_enemies[identity]['hp_current'] for identity in ('target', 'backup', 'third')] == [88, 100, 100]
    assert current_enemies['third']['spell_slots'] == {'1st': 0}
    prior_key, prior_actor, prior_payload = reaction_origin(damage_choice, ward.id)
    assert receipt_for(session, combat, prior_key, prior_actor, prior_payload)
    assert {'key': prior_key, 'actor_id': prior_actor, 'payload': prior_payload} in new_window.cast_state['movement_receipts']
    next_board = await native('guest-board-third-defense', auth=observer_headers)
    third_prompt = next_board['turn_states'][observer.id]['pending_spell_reaction']
    assert third_prompt['caster_id'] == 'third'
    third = counter_choice(observer, combat, third_prompt, 'decline')
    finished = await native('guest-declines-third-defense', '/reaction', third, auth=observer_headers)
    assert not finished.get('pending_movement')
    await db_session.refresh(ward)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 0}

    final_move = await native('final-original-move', '/reaction', move)
    final_damage = await native('final-original-damage', '/damage-roll', damage)
    assert final_damage['total_damage'] == primary['total_damage'] and final_damage['damage_roll'] == primary['damage_roll']
    result = move_result(final_move)
    assert result['path'] == ROUTE and result['cost_ft'] == 10
    ready, = result['ready_action_results']
    assert ready['dice_detail']['base_roll']['rolls'] == pool and ready['target_id'] == 'target'
    assert [(row['target_id'], row['save']['d20'], row['damage']) for row in ready['target_results']] == [
        ('target', 4, 24), ('backup', 17, 6), (ward.id, 5, 12), ('third', 11, 12)]
    effects = ready['dice_detail']['enemy_absorptions']
    assert [(effect['reactor_id'], effect['original_damage'], effect['reduced_damage'], effect['counterspelled'])
            for effect in effects] == [('backup', 12, 6, False), ('third', 24, 12, False)]
    first_replay = await native('exact-first-npc-choice', '/reaction', answer, auth=observer_headers)
    party_replay = await native('exact-party-payment', '/reaction', damage_choice)
    assert not first_replay.get('pending_movement') and not party_replay.get('pending_movement')
    assert await native('exact-third-npc-choice', '/reaction', third, auth=observer_headers) == finished
    assert await native('exact-terminal-move', '/reaction', move) == final_move
    assert await native('exact-terminal-damage', '/damage-roll', damage) == final_damage
    resumed_release = await native('exact-terminal-release', '/reaction', release)
    assert not resumed_release.get('pending_counterspell') and not resumed_release.get('pending_movement')
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(observer)
    final = {entry['id']: entry for entry in session.game_state['enemies']}
    assert [final[key]['hp_current'] for key in ('target', 'backup', 'third')] == [64, 94, 88]
    assert grapple_sources(final['target']['condition_durations']) == [carrier.id]
    assert combat.entity_positions[carrier.id] == LAST and combat.entity_positions['target'] == LAST_TARGET
    assert observer.spell_slots == {'3rd': 1} and draws == final_draws
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
