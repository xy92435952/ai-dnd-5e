"""Real AI-turn receipts over ordinary authored ledges reached while dragging."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, fall_choice, grouped_prompt,
)
from tests.integration.test_voluntary_drag_feather_fall_247 import (
    ACTUAL_FALL_DICE, native, prepare_voluntary_drag, read_fall,
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


def ai_plan(monkeypatch, target_id, action):
    from services import ai_combat_agent
    plan = AsyncMock(return_value={'action_type': action, 'target_id': target_id, 'reason': 'fixed route',
        '_planned': True, '_destination': {'x': 3, 'y': 6}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    return plan


async def set_ai_carrier(db, battle, monkeypatch, action, *, enemy=False):
    _, session, combat, hero, carrier, _, passenger, *_ = battle
    guard = session.game_state['enemies'][0]
    positions = deepcopy(combat.entity_positions)
    # Dash uses the real approach planner with this destination-side target.
    positions[guard['id']] = {'x': 2, 'y': 6, 'z': 20}
    actor_id, target_id = carrier.id, guard['id']
    if enemy:
        actor_id, target_id = guard['id'], hero.id
        positions[actor_id] = positions.pop(carrier.id)
        old_index = combat.current_turn_index
        enemy_row = next(row for row in combat.turn_order if row['character_id'] == actor_id)
        combat.turn_order = [
            enemy_row if row['character_id'] == carrier.id else row
            for row in combat.turn_order if row['character_id'] != actor_id
        ]
        combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order)
            if row['character_id'] == actor_id)
        assert combat.current_turn_index <= old_index
        passenger.condition_durations = {'grappled': {'source_id': actor_id}}
        states = deepcopy(combat.turn_states)
        states[actor_id] = states.pop(carrier.id)
        combat.turn_states = states
        session.game_state = {**session.game_state, 'enemies': [{**guard, 'speed': 30}]}
    else:
        set_character_control(session, carrier, user_id=None, policy='automatic')
    combat.turn_states = {**combat.turn_states, actor_id: {**combat.turn_states[actor_id], 'movement_max': 6}}
    combat.entity_positions = positions
    await db.commit()
    request = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    return actor_id, request, ai_plan(monkeypatch, target_id, action)


async def assert_paid_turn(db, combat, actor_id, action, *, pending, cost=2, enemy=False):
    await db.refresh(combat)
    state = combat.turn_states[actor_id]
    assert state['action_used'] and state['movement_used'] == cost
    assert bool(state.get('disengaged')) is (action == 'disengage')
    assert state['movement_max'] == (6 if enemy else (24 if action == 'dash' else 12))
    assert bool(state.get('ai_attack_continuation')) is pending
    assert bool(movement_frame(combat, actor_id, 0)) is pending


@pytest.mark.parametrize('action, layout, enemy', [
    ('dash', 'passenger', False), ('disengage', 'both', False), ('disengage', 'passenger', True),
], ids=['ally-dash-passenger', 'ally-disengage-both', 'enemy-disengage-passenger'])
async def test_ai_drag_wait_and_completed_turn_replay_exactly(
        client, db_session, authored_reaction_drop, monkeypatch, action, layout, enemy):
    battle = authored_reaction_drop
    _, session, combat, _, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, layout)
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, action, enemy=enemy)
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    active_index = combat.current_turn_index
    first = await native(client, url, '/ai-turn', host, request)
    assert first['pending_movement'] and first['next_turn_index'] == active_index
    assert first['entity_positions'][actor_id] == CARRIER_DROP
    assert first['entity_positions'][passenger.id] == PASSENGER_DROP
    if layout == 'both':
        prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    else:
        _, prompt = await read_fall(client, url, host, caster, passenger)
        assert not prompt.get('falling_targets')
    assert first['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    await assert_paid_turn(db_session, combat, actor_id, action, pending=True, enemy=enemy)
    await native(client, url, '/ai-turn', guest, request, status=403)
    assert await native(client, url, '/ai-turn', host, request) == first
    assert rolls == before

    payment = fall_choice(caster, combat, prompt, [carrier, passenger] if layout == 'both' else [passenger])
    result = await native(client, url, '/reaction', host, payment)
    assert not result['pending_movement']
    assert result['entity_positions'][actor_id] == CARRIER_DROP
    assert result['entity_positions'][passenger.id] == PASSENGER_DROP
    assert await native(client, url, '/reaction', host, payment) == result
    final = await native(client, url, '/ai-turn', host, request)
    assert not final['pending_movement'] and not final.get('reaction_prompt')
    assert final['next_turn_index'] != active_index and final['movement_stop']['reason'] == 'fall'
    assert final['entity_positions'][actor_id] == {**CARRIER_DROP, 'z': 0 if layout == 'both' else 20}
    assert final['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert await native(client, url, '/ai-turn', host, request) == final
    await assert_paid_turn(db_session, combat, actor_id, action, pending=False, enemy=enemy)
    await db_session.refresh(passenger)
    await db_session.refresh(caster)
    assert passenger.hp_current == 30 and 'prone' not in passenger.conditions
    assert caster.spell_slots == {'1st': 1}
    plan.assert_awaited_once()
    assert rolls == before and not any(queues.values())


async def test_ai_drag_off_route_uses_normal_paid_turn_without_a_fall(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, _, _, caster, passenger, host, _, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'off-route')
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    result = await native(client, url, '/ai-turn', host, request)
    assert not result['pending_movement'] and not result.get('reaction_prompt')
    assert result['entity_positions'][actor_id] == {'x': 3, 'y': 6, 'z': 20}
    assert result['entity_positions'][passenger.id] == {'x': 3, 'y': 7, 'z': 20}
    await assert_paid_turn(db_session, combat, actor_id, 'disengage', pending=False, cost=4)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2}
    plan.assert_awaited_once()
    assert rolls == before and not any(queues.values())


async def test_ai_drag_replay_tracks_nested_counterspell_and_the_paid_subset(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'both')
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    # The guard can Counterspell without generating an opportunity attack.
    combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
    combat.turn_states = {**combat.turn_states, guard: {**combat.turn_states[guard], 'reaction_used': False}}
    await db_session.commit()
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    first = await native(client, url, '/ai-turn', host, request)
    assert first['pending_movement']
    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    pending = await native(client, url, '/reaction', host, cast)
    counter = pending['reaction_prompt']
    assert pending['pending_counterspell'] and pending['pending_movement'] and counter['caster_id'] == guard
    await db_session.refresh(caster)
    await db_session.refresh(helper)
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 1}
    answer = {'character_id': helper.id, 'combat_id': combat.id, 'target_id': guard, 'spell_slot_level': 3,
        'pending_reaction_id': counter['pending_reaction_id'], 'reaction_type': 'counterspell'}
    await native(client, url, '/reaction', guest, answer, status=403)
    await native(client, url, '/reaction', host, {**cast, 'feather_fall_target_ids': [carrier.id]}, status=409)

    waiting = await native(client, url, '/ai-turn', host, request)
    assert waiting['pending_counterspell'] and waiting['pending_movement']
    assert waiting['reaction_prompt']['pending_reaction_id'] == counter['pending_reaction_id']
    assert waiting['entity_positions'][actor_id] == CARRIER_DROP
    assert waiting['entity_positions'][passenger.id] == PASSENGER_DROP
    assert await native(client, url, '/ai-turn', host, request) == waiting and rolls == before

    resolved = await native(client, url, '/reaction', host, answer)
    assert not resolved['pending_counterspell'] and not resolved['pending_movement']
    assert await native(client, url, '/reaction', host, answer) == resolved
    effect = (await native(client, url, '/reaction', host, cast))['reaction_effect']
    assert effect['target_ids'] == [passenger.id]
    final = await native(client, url, '/ai-turn', host, request)
    assert not final['pending_movement'] and final['movement_stop']['reason'] == 'fall'
    assert final['entity_positions'][actor_id] == {**CARRIER_DROP, 'z': 0}
    assert final['entity_positions'][passenger.id] == PASSENGER_DROP
    assert await native(client, url, '/ai-turn', host, request) == final
    await assert_paid_turn(db_session, combat, actor_id, 'disengage', pending=False)
    for character in (carrier, passenger, caster, helper):
        await db_session.refresh(character)
    await db_session.refresh(session)
    guard_state = next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == guard)
    assert guard_state['spell_slots'] == {'3rd': 0}
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 0}
    assert carrier.hp_current == 23 and 'prone' in carrier.conditions
    assert passenger.hp_current == 30 and 'grappled' not in passenger.conditions
    plan.assert_awaited_once()
    assert rolls == before + ACTUAL_FALL_DICE and not any(queues.values())


async def test_ai_drag_replay_reads_landed_passenger_while_indomitable_waits(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, _, _, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    passenger.char_class, passenger.subclass, passenger.level = 'Fighter', 'Eldritch Knight', 13
    passenger.derived = {**calc_derived('Fighter', 13, passenger.ability_scores, 'Eldritch Knight'), 'hp_max': 30}
    passenger.proficient_saves = ['str', 'con']
    passenger.class_resources = {'indomitable_remaining': 1}
    passenger.concentration = 'Protection from Evil and Good'
    await db_session.commit()
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    queues[20].extend([1, 20])
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    assert (await native(client, url, '/ai-turn', host, request))['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, passenger)
    decline = {**fall_choice(caster, combat, prompt), 'reaction_type': 'decline'}
    injured = await native(client, url, '/reaction', host, decline)
    assert injured['pending_movement']
    failed = injured['reaction_prompt']
    assert failed['trigger'] == 'failed_saving_throw' and failed['save_result']['dc'] == 10
    await db_session.refresh(passenger)
    assert passenger.hp_current == 23 and 'prone' in passenger.conditions and passenger.concentration
    assert passenger.class_resources['indomitable_remaining'] == 1
    reroll = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': failed['pending_reaction_id'], 'reaction_type': 'indomitable'}
    await native(client, url, '/reaction', guest, reroll, status=403)

    waiting = await native(client, url, '/ai-turn', host, request)
    assert waiting['pending_movement'] and waiting['reaction_prompt']['pending_reaction_id'] == failed['pending_reaction_id']
    assert waiting['entity_positions'][actor_id] == CARRIER_DROP
    assert waiting['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert await native(client, url, '/ai-turn', host, request) == waiting
    assert rolls == before + ACTUAL_FALL_DICE + [(20, 1)]

    resolved = await native(client, url, '/reaction', host, reroll)
    assert not resolved['pending_movement']
    assert await native(client, url, '/reaction', host, reroll) == resolved
    final = await native(client, url, '/ai-turn', host, request)
    assert not final['pending_movement'] and final['movement_stop']['reason'] == 'fall'
    assert final['entity_positions'][actor_id] == CARRIER_DROP
    assert final['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert await native(client, url, '/ai-turn', host, request) == final
    await assert_paid_turn(db_session, combat, actor_id, 'disengage', pending=False)
    await db_session.refresh(passenger)
    await db_session.refresh(caster)
    assert passenger.hp_current == 23 and 'grappled' not in passenger.conditions
    assert passenger.concentration == 'Protection from Evil and Good'
    assert passenger.class_resources['indomitable_remaining'] == 0 and caster.spell_slots == {'1st': 2}
    plan.assert_awaited_once()
    assert rolls == before + ACTUAL_FALL_DICE + [(20, 1), (20, 20)] and not any(queues.values())


async def test_ai_attack_approach_cannot_strike_beyond_the_stopped_step(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, _, carrier, caster, passenger, host, _, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    carrier.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True,
        'damage': '1d8', 'damage_type': 'slashing'}]}
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'attack')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=[]))
    guard = session.game_state['enemies'][0]
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    active_index = combat.current_turn_index
    first = await native(client, url, '/ai-turn', host, request)
    assert first['pending_movement'] and first['next_turn_index'] == active_index
    assert first['entity_positions'][actor_id] == CARRIER_DROP
    _, prompt = await read_fall(client, url, host, caster, passenger)
    protect = fall_choice(caster, combat, prompt, [passenger])
    settled = await native(client, url, '/reaction', host, protect)
    assert not settled['pending_movement'] and settled['entity_positions'][passenger.id] == PASSENGER_DROP
    final = await native(client, url, '/ai-turn', host, request)
    assert not final['pending_movement'] and final['next_turn_index'] != active_index
    assert final['entity_positions'][actor_id] == CARRIER_DROP
    assert final['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert final['target_id'] == guard['id'] and not final.get('attack_result') and final['damage'] == 0
    assert final['movement_stop']['reason'] == 'fall'
    assert await native(client, url, '/ai-turn', host, request) == final
    await db_session.refresh(combat)
    await db_session.refresh(session)
    state = combat.turn_states[actor_id]
    assert state['movement_used'] == 2 and not state.get('attacks_made')
    assert not state.get('ai_attack_continuation') and movement_frame(combat, actor_id, 0) is None
    assert session.game_state['enemies'][0]['hp_current'] == guard['hp_current']
    plan.assert_awaited_once()
    assert rolls == before and not any(queues.values())


@pytest.mark.parametrize('phase', ['direct', 'counter'])
async def test_ai_drag_child_cannot_consume_a_changed_scoped_turn_receipt(
        client, db_session, authored_reaction_drop, monkeypatch, phase):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, _, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    _, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    if phase == 'counter':
        guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
        combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
        combat.turn_states = {**combat.turn_states, guard: {**combat.turn_states[guard], 'reaction_used': False}}
        await db_session.commit()
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    assert (await native(client, url, '/ai-turn', host, request))['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, passenger)
    protect = fall_choice(caster, combat, prompt, [passenger])
    answer = protect
    if phase == 'counter':
        waiting = await native(client, url, '/reaction', host, protect)
        assert waiting['pending_counterspell']
        answer = {'character_id': helper.id, 'combat_id': combat.id, 'target_id': guard, 'spell_slot_level': 3,
            'pending_reaction_id': waiting['reaction_prompt']['pending_reaction_id'], 'reaction_type': 'counterspell'}
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    key = f"ai-move-fall:{combat.id}:{request['expected_turn_token']}"
    record = state.adjudication.combat_commands.get(key)
    assert record and record.response, f'Missing scoped AI receipt before {phase} child'
    original_actor_id = record.actor_character_id
    record.actor_character_id = passenger.id
    write_gameplay_state(session, state)
    await db_session.commit()

    await native(client, url, '/ai-turn', host, request, status=409)
    await native(client, url, '/reaction', host, answer, status=409)
    await db_session.refresh(caster)
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 1 if phase == 'counter' else 2}
    assert bool(combat.turn_states.get(caster.id, {}).get('reaction_used')) is (phase == 'counter')
    if phase == 'counter':
        await db_session.refresh(helper)
        assert helper.spell_slots == {'3rd': 1}
    assert passenger.hp_current == 30 and combat.entity_positions[passenger.id] == PASSENGER_DROP
    assert combat.turn_states[carrier.id]['movement_used'] == 2
    assert rolls == before

    async def replace_receipt_actor(actor_id):
        await db_session.refresh(session)
        state = read_gameplay_state(session)
        state.adjudication.combat_commands[key].actor_character_id = actor_id
        write_gameplay_state(session, state)
        await db_session.commit()

    await replace_receipt_actor(original_actor_id)
    settled = await native(client, url, '/reaction', host, answer)
    assert not settled['pending_movement'] and not settled['pending_counterspell']
    if phase == 'direct':
        await replace_receipt_actor(passenger.id)
        await native(client, url, '/ai-turn', host, request, status=409)
        await replace_receipt_actor(original_actor_id)
    final = await native(client, url, '/ai-turn', host, request)
    assert not final['pending_movement'] and final['movement_stop']['reason'] == 'fall'
    if phase == 'direct':
        await replace_receipt_actor(passenger.id)
        await native(client, url, '/ai-turn', host, request, status=409)
        await replace_receipt_actor(original_actor_id)
    assert await native(client, url, '/ai-turn', host, request) == final
    plan.assert_awaited_once()
    assert rolls == before and not any(queues.values())


async def test_force_closing_a_paid_ai_drag_counter_preserves_spent_slots_without_landing(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, _, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'both')
    _, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
    combat.turn_states = {**combat.turn_states, guard: {**combat.turn_states[guard], 'reaction_used': False}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    first = await native(client, url, '/ai-turn', host, request)
    assert first['pending_movement']
    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    counter = await native(client, url, '/reaction', host, cast)
    assert counter['pending_movement'] and counter['pending_counterspell']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    positions = deepcopy(combat.entity_positions)
    await leave_combat_clock(db_session, session, combat)
    await db_session.commit()

    closed = await native(client, url, '/ai-turn', host, request)
    assert closed['combat_over'] and not closed.get('reaction_prompt')
    assert not any(closed.get(flag) for flag in ('pending_movement', 'pending_damage', 'pending_defense',
        'pending_counterspell', 'pending_save', 'pending_concentration'))
    assert closed['entity_positions'] == positions
    assert await native(client, url, '/ai-turn', host, request) == closed
    cancelled = await native(client, url, '/reaction', host, cast)
    assert cancelled['combat_over'] and not cancelled.get('pending_counterspell')
    assert cancelled['reaction_effect']['outcome'] == 'cancelled'
    assert cancelled['reaction_effect']['feather_fall_descents'] == []
    for actor in (carrier, passenger, caster, helper):
        await db_session.refresh(actor)
    await db_session.refresh(session)
    assert carrier.hp_current == passenger.hp_current == 30
    assert not any('prone' in actor.conditions for actor in (carrier, passenger))
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 1}
    assert next(enemy for enemy in session.game_state['enemies'] if enemy['id'] == guard)['spell_slots'] == {'3rd': 0}
    plan.assert_awaited_once()
    assert rolls == before and not any(queues.values())


async def test_ai_drag_unprotected_passenger_lands_once_when_no_caster_can_react(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, _, _, caster, passenger, host, _, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    caster.spell_slots = {'1st': 0}
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    final = await native(client, url, '/ai-turn', host, request)
    assert not final['pending_movement'] and not final.get('reaction_prompt')
    assert final['movement_stop']['reason'] == 'fall'
    assert final['entity_positions'][actor_id] == CARRIER_DROP
    assert final['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert await native(client, url, '/ai-turn', host, request) == final
    await assert_paid_turn(db_session, combat, actor_id, 'disengage', pending=False)
    await db_session.refresh(passenger)
    await db_session.refresh(caster)
    assert passenger.hp_current == 23 and 'prone' in passenger.conditions
    assert 'grappled' not in passenger.conditions and caster.spell_slots == {'1st': 0}
    plan.assert_awaited_once()
    assert rolls == before + ACTUAL_FALL_DICE and not any(queues.values())
