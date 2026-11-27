"""A real voluntary drag releases a held Ice Storm against a separate NPC defender."""
from copy import deepcopy
import os
from uuid import uuid4

import pytest

from api.combat.schemas import GrappleShoveRequest, MoveRequest, ReactionRequest, ReadyActionRequest
from services.character_control_service import set_character_control
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_evasive_service import move_command_payload
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_command_service import turn_command_key, turn_command_payload
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_banishment_pushing_aftermath import human_ready_source
from tests.integration.test_battle_master_maneuvering import battle, maneuver_battle, trip_battle  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import assert_public
from tests.integration.test_long_casting_counterspell import choice as counter_choice
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_ready_trigger_choice import choice as ready_choice
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


@pytest.mark.integration
@pytest.mark.parametrize('slot', [1, 0], ids=['eligible-decline', 'no-slot-control'])
async def test_voluntary_drag_preserves_genuine_move_and_each_area_target(
        client, db_session, maneuver_battle, combat_turn_intent, recorded_dice, monkeypatch, slot):
    if directory := os.environ.get('B225_EVIDENCE_DIR'):
        monkeypatch.setenv('C189_EVIDENCE_DIR', directory)
    session, combat, hero, carrier, headers, _, _ = maneuver_battle
    url = f'/game/combat/{session.id}'
    holder = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    observer = await human_ready_source(db_session, session, combat, identity=str(uuid4()))
    scores = {'str': 10, 'dex': 10, 'con': 12, 'int': 16, 'wis': 10, 'cha': 10}
    holder.char_class, holder.subclass, holder.level, holder.name = 'Wizard', None, 9, 'Ice Storm holder'
    holder.ability_scores, holder.derived = deepcopy(scores), calc_derived('Wizard', 9, scores)
    holder.known_spells = holder.prepared_spells = ['Ice Storm']
    holder.spell_slots, holder.equipment, holder.class_resources = {'4th': 1}, {'gear': ['Dust', 'Water']}, {}
    observer.char_class, observer.subclass, observer.level = 'Wizard', None, 5
    observer.ability_scores, observer.derived = deepcopy(scores), calc_derived('Wizard', 5, scores)
    observer.known_spells = observer.prepared_spells = ['Counterspell']
    observer.spell_slots, observer.equipment, observer.class_resources = {'3rd': 1}, {}, {}
    set_character_control(session, carrier, user_id=hero.user_id)
    carrier.equipment = {}
    enemies = deepcopy(session.game_state['enemies'])
    passenger = enemies[0]
    passenger_id = passenger['id']
    passenger.update(ability_scores=scores, size='Medium', class_resources={},
        conditions=[], condition_durations={}, concentration=None)
    enemies.append({**deepcopy(passenger), 'id': 'sentry', 'name': 'Cold sentry', 'char_class': 'Wizard',
        'level': 5, 'known_spells': ['Absorb Elements'], 'prepared_spells': ['Absorb Elements'],
        'spell_slots': {'1st': slot}, 'equipment': {}})
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [{'character_id': holder.id, 'name': holder.name, 'is_player': True},
        next(row for row in combat.turn_order if row['character_id'] == carrier.id),
        *[row for row in combat.turn_order if row['character_id'] != carrier.id],
        {'character_id': 'sentry', 'name': 'Cold sentry', 'is_enemy': True},
        {'character_id': observer.id, 'name': observer.name, 'is_enemy': False}]
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: {'x': 4, 'y': 3}, carrier.id: {'x': 8, 'y': 5},
        passenger_id: {'x': 8, 'y': 6}, 'sentry': {'x': 10, 'y': 9},
        holder.id: {'x': 10, 'y': 4}, observer.id: {'x': 15, 'y': 18}}
    combat.grid_data = {}
    await db_session.commit()

    async def native(label, route, payload):
        result = await request(client, f'voluntary-ice-{slot}-{label}', url + route, headers, payload)
        assert_public(result)
        return result

    rng, rolls = recorded_dice
    rng(d20=[19, 1, 20, 1], damage=[4, 4, 3, 3, 3, 3])
    grapple_dice = [(20, 19), (20, 1)]
    all_dice = [*grapple_dice, (20, 20), (20, 1), (8, 4), (8, 4), (6, 3), (6, 3), (6, 3), (6, 3)]
    declaration = await combat_turn_intent(session.id, {'entity_id': holder.id, 'action_type': 'spell',
        'target_id': passenger_id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': 'Ice Storm', 'spell_level': 4, 'aoe_center': '8_9'})
    held = await native('ready-declaration', '/ready-action', declaration)
    assert held['turn_state']['action_used'] and held['remaining_slots'] == {'4th': 0} and not rolls
    ended = await native('end-holder-turn', '/end-turn', await combat_turn_intent(session.id))
    assert ended['next_turn_index'] == 1
    grapple = await combat_turn_intent(session.id, {'action_type': 'grapple', 'target_id': passenger_id})
    grabbed = await native('real-grapple', '/grapple-shove', grapple)
    assert grabbed['condition_result']['condition'] == 'grappled' and grabbed['condition_result']['applied']
    move = await combat_turn_intent(session.id, {'entity_id': carrier.id, 'to_x': 6, 'to_y': 5})
    opened = await native('original-move', '/move', move)
    assert opened['pending_movement'] and opened['movement_used'] == 2 and rolls == grapple_dice
    prompt = opened['reaction_prompt']
    assert prompt['target_id'] == passenger_id and prompt['movement_owner_id'] == carrier.id
    await db_session.refresh(combat)
    frame = movement_frame(combat, carrier.id, 0)
    assert frame['ready_trigger_index'] == 1 and frame['ready_triggers'][1]['target_id'] == passenger_id
    assert frame['request']['request_id'] == move['request_id'] and frame['request']['entity_id'] == carrier.id
    release = ready_choice(holder, combat, prompt, 'ready_spell')
    released = await native('real-release', '/reaction', release)
    for row in (session, combat, holder):
        await db_session.refresh(row)
    states = {row['id']: row for row in session.game_state['enemies']}
    assert holder.spell_slots == {'4th': 0} and holder.concentration is None
    assert states['sentry']['spell_slots'] == {'1st': 0}
    assert combat.turn_states[holder.id]['reaction_used'] and rolls == all_dice
    grapple_request = GrappleShoveRequest(**grapple)
    origins = [(f"move:{move['request_id']}", carrier.id, move_command_payload(MoveRequest(**move))),
        (f"ready:{declaration['request_id']}", holder.id, ReadyActionRequest(**declaration).model_dump(exclude_none=True)),
        (f"reaction:{release['pending_reaction_id']}", holder.id, reaction_command_payload(ReactionRequest(**release))),
        (turn_command_key(grapple_request), carrier.id, turn_command_payload(grapple_request, 'grapple_shove'))]
    for key, actor_id, payload in origins:
        receipt = combat_receipt(session, key)
        assert receipt and receipt.actor_character_id == actor_id and receipt.fingerprint == combat_command_fingerprint(payload)

    if slot:
        assert released['pending_counterspell'] and released['pending_movement'] and released['pending_defense']
        assert combat.entity_positions[carrier.id] == {'x': 7, 'y': 5}
        assert combat.entity_positions[passenger_id] == {'x': 7, 'y': 6}
        assert states['sentry']['hp_current'] == states[passenger_id]['hp_current'] == 100
        ready = combat.turn_states[holder.id][FRAME]
        assert ready['target_id'] == passenger_id and ready['context']['pending']['area_sequence']['shared_damage']['raw'] == 20
        window, = read_gameplay_state(session).adjudication.instant_counter_windows.values()
        assert window.caster_id == 'sentry' and window.cast_state['movement_owner_id'] == carrier.id
        assert window.cast_state['ready_target_id'] == passenger_id
        assert {row['key'] for row in window.cast_state['movement_receipts']} >= {origins[0][0], origins[2][0]}
        assert await native('waiting-release-replay', '/reaction', release) == released
        waiting = await native('waiting-move-replay', '/move', move)
        assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['movement_used'] == 2
        child = counter_choice(observer, combat, released['reaction_prompt'], 'decline')
        settled = await native('real-decline', '/reaction', child)
        assert not settled.get('pending_counterspell') and not settled.get('pending_movement')
        assert await native('decline-replay', '/reaction', child) == settled
    else:
        assert not released.get('pending_counterspell') and not released.get('pending_movement')

    terminal = await native('terminal-move', '/move', move)
    assert terminal['movement_used'] == 4 and terminal['movement_steps'] == 2 and not terminal.get('pending_movement')
    assert not terminal['opportunity_attacks']
    ready, = terminal['ready_action_results']
    results = {row['target_id']: row for row in ready['target_results']}
    sentry_damage = 14 if slot else 20
    assert list(results) == [passenger_id, 'sentry']
    assert (results[passenger_id]['save']['d20'], results['sentry']['save']['d20']) == (20, 1)
    assert (results[passenger_id]['damage'], results['sentry']['damage']) == (10, sentry_damage)
    assert [(row['damage_type'], row['damage']) for row in results['sentry']['damage_components']] == [
        ('bludgeoning', 8), ('cold', sentry_damage - 8)]
    if slot:
        absorbed, = ready['dice_detail']['enemy_absorptions']
        assert absorbed['reactor_id'] == 'sentry' and absorbed['reduced_damage'] == sentry_damage
    else:
        assert not ready['dice_detail'].get('enemy_absorptions')
    for row in (session, combat, carrier, holder, observer):
        await db_session.refresh(row)
    states = {row['id']: row for row in session.game_state['enemies']}
    assert states[passenger_id]['hp_current'] == 90 and states['sentry']['hp_current'] == 100 - sentry_damage
    assert grapple_sources(states[passenger_id]['condition_durations']) == [carrier.id]
    assert combat.entity_positions[carrier.id] == {'x': 6, 'y': 5}
    assert combat.entity_positions[passenger_id] == {'x': 6, 'y': 6}
    assert combat.entity_positions['sentry'] == {'x': 10, 'y': 9}
    assert not combat.turn_states[carrier.id]['reaction_used'] and observer.spell_slots == {'3rd': 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert await native('terminal-move-replay', '/move', move) == terminal
    terminal_release = await native('terminal-release', '/reaction', release)
    assert await native('terminal-release-replay', '/reaction', release) == terminal_release
    assert await native('declaration-replay', '/ready-action', declaration) == held
    assert await native('grapple-replay', '/grapple-shove', grapple) == grabbed
    assert rolls == all_dice
