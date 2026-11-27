"""Native authored ledges reached by voluntary movement with a dragged creature."""
from collections import deque
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Module
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived, default_death_saves
from services.game_combat_setup_service import _authored_battlefield
from tests.integration.test_combat_feather_fall_169 import public_only
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, fall_choice, grouped_prompt,
)


pytestmark = pytest.mark.integration
ACTUAL_FALL_DICE = [(6, 3), (6, 4)]


async def prepare_voluntary_drag(db, battle, layout, *, keep_current=False):
    _, session, combat, _, carrier, _, _, _, _, queues, _ = battle
    module = await db.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    cells = parsed['scenes'][0]['battlefield']['cells']
    drop = next(cell for cell in cells if (cell['x'], cell['y']) == (4, 7))
    if layout == 'both':
        cells.append({**drop, 'y': 6, 'label': 'Carrier edge'})
    elif layout == 'later':
        cells.append({**drop, 'x': 3, 'y': 6, 'label': 'A later carrier edge'})
    elif layout == 'hazard':
        cells.append({'x': 4, 'y': 6, 'terrain': 'hazard', 'label': 'Warm stone',
            'damage_type': 'fire', 'damage_dice': '1d4'})
    elif layout == 'different-height':
        drop['fall_from_z_ft'] = 25
    elif layout == 'off-route':
        drop['x'] = 10
    module.parsed_content = parsed
    authored = _authored_battlefield(module, session.game_state)
    drop_key = '10_7' if layout == 'off-route' else '4_7'
    assert authored['_authored_fall_cells'][drop_key]['fall_from_z_ft'] == (
        25 if layout == 'different-height' else 20)
    combat.grid_data = {**combat.grid_data, **authored}
    guard = session.game_state['enemies'][0]['id']
    states = deepcopy(combat.turn_states)
    states[carrier.id].update(movement_used=0, action_used=False, bonus_action_used=False)
    states.setdefault(guard, {})['reaction_used'] = True
    combat.turn_states = states
    if not keep_current:
        combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order)
            if row['character_id'] == carrier.id)
    for values in queues.values():
        values.clear()
    await db.commit()


def move_body(combat, carrier):
    return {'entity_id': carrier.id, 'to_x': 3, 'to_y': 6, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}


async def native(client, url, endpoint, headers, payload=None, status=200):
    if payload is None:
        response = await client.get(url + endpoint, headers=headers)
    else:
        response = await client.post(url + endpoint, headers=headers, json=payload)
    assert response.status_code == status, response.text
    result = response.json()
    if status == 200:
        public_only(result)
        serialized = repr(result)
        for field in ('boss_fall_group', 'fall_wait', 'payment_id', 'pending_movement_continuation'):
            assert f"'{field}':" not in serialized
    return result


async def read_fall(client, url, headers, caster, target):
    board = await native(client, url, '', headers)
    prompt = board['turn_states'][caster.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == target.id
    return board, prompt


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('layout,selection', [
    ('passenger', 'protect'), ('passenger', 'decline'),
    ('both', 'protect'), ('both', 'passenger'), ('later', 'protect'), ('hazard', 'decline'),
], ids=['passenger-protected', 'passenger-declines', 'both-protected', 'both-passenger-only',
    'later-excluded', 'carrier-hazard-first'])
async def test_voluntary_drag_binds_actual_entered_drop_and_replays_once(
        client, db_session, authored_reaction_drop, layout, selection):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, layout)
    if selection in {'decline', 'passenger'}:
        queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    if layout == 'hazard':
        queues[4] = deque([2])
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    move = move_body(combat, carrier)
    first = await native(client, url, '/move', guest, move)
    assert first['pending_movement'], 'The original /move did not wait on the entered authored drop'
    assert first['movement_used'] == 2
    first_target = carrier if layout == 'both' else passenger
    board, prompt = await read_fall(client, url, host, caster, first_target)
    assert board['entity_positions'][carrier.id] == CARRIER_DROP
    assert board['entity_positions'][passenger.id] == PASSENGER_DROP
    if layout == 'both':
        assert grouped_prompt(board, caster, carrier, passenger) == prompt
    else:
        assert not prompt.get('falling_targets')
    assert not (await native(client, url, '', guest))['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    assert await native(client, url, '/move', guest, move) == first
    await native(client, url, '/move', guest, {**move, 'to_x': 4}, status=409)
    targets = [carrier, passenger] if layout == 'both' and selection == 'protect' else [passenger]
    cast = (fall_choice(caster, combat, prompt, targets) if selection != 'decline' else
        {**fall_choice(caster, combat, prompt), 'reaction_type': 'decline'})
    await native(client, url, '/reaction', guest, cast, status=403)
    await native(client, url, '/reaction', host,
        {**fall_choice(caster, combat, prompt, [hero if layout != 'later' else carrier])}, status=409)
    await db_session.refresh(caster)
    entered = before + ([(4, 2)] if layout == 'hazard' else [])
    assert caster.spell_slots == {'1st': 2} and rolls == entered

    child = await native(client, url, '/reaction', host, cast)
    assert not child['pending_movement']
    final = await native(client, url, '/move', guest, move)
    assert not final['pending_movement'] and final['movement_used'] == 2
    assert final['movement_stop']['reason'] == 'fall'
    carrier_landed = layout == 'both' and selection == 'passenger'
    passenger_landed = selection == 'decline'
    await db_session.refresh(combat)
    assert movement_frame(combat, carrier.id, 0) is None
    assert final['entity_positions'][carrier.id] == {**CARRIER_DROP, 'z': 0 if carrier_landed else 20}
    assert final['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0 if passenger_landed else 20}
    for actor, landed in ((carrier, carrier_landed), (passenger, passenger_landed)):
        await db_session.refresh(actor)
        expected_hp = 28 if layout == 'hazard' and actor is carrier else (23 if landed else 30)
        assert actor.hp_current == expected_hp
        assert ('prone' in actor.conditions) is landed
    assert ('grappled' in passenger.conditions) is not (carrier_landed or passenger_landed)
    assert bool(passenger.condition_durations.get('grappled')) is not (carrier_landed or passenger_landed)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2 if selection == 'decline' else 1}
    assert not combat.turn_states[carrier.id].get('reaction_used')
    assert await native(client, url, '/reaction', host, cast) == child
    assert await native(client, url, '/move', guest, move) == final
    assert rolls == entered + (ACTUAL_FALL_DICE if carrier_landed or passenger_landed else [])
    assert not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('layout', ['different-height', 'off-route'])
async def test_other_authored_edges_do_not_stop_the_drag(client, db_session, authored_reaction_drop, layout):
    battle = authored_reaction_drop
    _, session, combat, _, carrier, caster, passenger, host, guest, _, rolls = battle
    await prepare_voluntary_drag(db_session, battle, layout)
    url = f'/game/combat/{session.id}'
    before = list(rolls)
    move = move_body(combat, carrier)
    complete = await native(client, url, '/move', guest, move)
    assert not complete['pending_movement'] and complete['movement_used'] == 4
    assert complete['entity_positions'][carrier.id] == {'x': 3, 'y': 6, 'z': 20}
    actual = complete['entity_positions'][passenger.id]
    assert (actual['x'], actual['y']) == (3, 7)
    board = await native(client, url, '', host)
    assert not board['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    assert await native(client, url, '/move', guest, move) == complete and rolls == before
    if layout == 'different-height':
        assert actual.get('z') == 20, 'A horizontal drag silently cleared the passenger altitude'


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_ready_for_actual_passenger_resolves_before_landing(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, _, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger', keep_current=True)
    url = f'/game/combat/{session.id}'
    declare = {'entity_id': hero.id, 'action_type': 'move', 'target_id': passenger.id,
        'move_to_x': 4, 'move_to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    await native(client, url, '/ready-action', host, declare)
    await db_session.refresh(combat)
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order)
        if row['character_id'] == carrier.id)
    await db_session.commit()

    initial_rolls = list(rolls)
    move = move_body(combat, carrier)
    first = await native(client, url, '/move', guest, move)
    assert first['pending_movement'] and first['movement_used'] == 2
    waiting = await native(client, url, '', host)
    ready = waiting['turn_states'][hero.id]['pending_ready_trigger']
    assert ready['trigger'] == 'readied_move'
    assert not waiting['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    release = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': passenger.id,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    released = await native(client, url, '/reaction', host, release)
    assert released['pending_movement'], 'Ready release should reveal the passenger fall on the same paid step'
    board, prompt = await read_fall(client, url, host, caster, passenger)
    assert board['entity_positions'][hero.id] == {'x': 4, 'y': 5, 'z': 20}
    assert board['entity_positions'][carrier.id] == CARRIER_DROP
    assert board['entity_positions'][passenger.id] == PASSENGER_DROP
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    rescue = fall_choice(caster, combat, prompt, [passenger])
    complete = await native(client, url, '/reaction', host, rescue)
    final = await native(client, url, '/move', guest, move)
    assert not complete['pending_movement'] and not final['pending_movement'] and final['movement_used'] == 2
    assert final['movement_stop']['reason'] == 'fall'
    assert final['entity_positions'][passenger.id] == PASSENGER_DROP and rolls == initial_rolls
    assert not (await native(client, url, '/reaction', host, release))['pending_movement']


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_voluntary_drag_nested_counter_keeps_the_exact_paid_target(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'both')
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    # Keep the guard out of opportunity attack range without disabling Counterspell.
    combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
    combat.turn_states = {**combat.turn_states, guard: {**combat.turn_states[guard], 'reaction_used': False}}
    await db_session.commit()
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    original_rolls = list(rolls)
    url = f'/game/combat/{session.id}'
    move = move_body(combat, carrier)
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    initial = await native(client, url, '/reaction', host, cast)
    assert initial['pending_counterspell'] and initial['pending_movement']
    assert initial['reaction_prompt']['caster_id'] == guard and rolls == original_rolls
    counter_prompt = (await native(client, url, '', host))['turn_states'][helper.id]['pending_spell_reaction']
    counter = {'character_id': helper.id, 'combat_id': combat.id, 'target_id': guard,
        'pending_reaction_id': counter_prompt['pending_reaction_id'], 'reaction_type': 'counterspell',
        'spell_slot_level': 3}
    await native(client, url, '/reaction', guest, counter, status=403)
    await native(client, url, '/reaction', host, {**cast, 'feather_fall_target_ids': [carrier.id]}, status=409)
    waiting = await native(client, url, '/move', guest, move)
    assert waiting['pending_counterspell'] and waiting['pending_movement'] and rolls == original_rolls
    child = await native(client, url, '/reaction', host, counter)
    assert not child['pending_counterspell'] and not child['pending_movement']
    final_cast = await native(client, url, '/reaction', host, cast)
    assert final_cast['reaction_effect']['target_ids'] == [passenger.id]
    final_move = await native(client, url, '/move', guest, move)
    assert final_move['movement_used'] == 2 and final_move['movement_stop']['reason'] == 'fall'
    assert final_move['entity_positions'][carrier.id] == {**CARRIER_DROP, 'z': 0}
    assert final_move['entity_positions'][passenger.id] == PASSENGER_DROP
    for actor in (carrier, passenger, caster, helper):
        await db_session.refresh(actor)
    assert carrier.hp_current == 23 and passenger.hp_current == 30
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 0}
    assert await native(client, url, '/reaction', host, counter) == child
    assert await native(client, url, '/move', guest, move) == final_move
    assert rolls == original_rolls + ACTUAL_FALL_DICE and not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_passenger_concentration_suspends_the_original_move_until_indomitable(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, _, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    passenger.char_class, passenger.subclass, passenger.level = 'Fighter', 'Eldritch Knight', 13
    passenger.derived = {**calc_derived('Fighter', 13, passenger.ability_scores, 'Eldritch Knight'), 'hp_max': 30}
    passenger.proficient_saves = ['str', 'con']
    passenger.class_resources = {'indomitable_remaining': 1}
    passenger.concentration = 'Protection from Evil and Good'
    await db_session.commit()
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    queues[20].extend([1, 20])
    before = list(rolls)
    url = f'/game/combat/{session.id}'
    move = move_body(combat, carrier)
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, passenger)
    decline = {**fall_choice(caster, combat, prompt), 'reaction_type': 'decline'}
    injured = await native(client, url, '/reaction', host, decline)
    assert injured['pending_movement']
    failed = injured['reaction_prompt']
    assert failed['trigger'] == 'failed_saving_throw' and failed['save_result']['dc'] == 10
    await db_session.refresh(passenger)
    await db_session.refresh(combat)
    assert passenger.hp_current == 23 and 'prone' in passenger.conditions and passenger.concentration
    assert passenger.class_resources['indomitable_remaining'] == 1
    assert combat.entity_positions[passenger.id] == {**PASSENGER_DROP, 'z': 0}
    pending_move = await native(client, url, '/move', guest, move)
    assert pending_move['pending_movement'] and pending_move['movement_used'] == 2
    assert pending_move['entity_positions'][carrier.id] == CARRIER_DROP
    assert pending_move['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert rolls == before + ACTUAL_FALL_DICE + [(20, 1)]

    reroll = {'character_id': passenger.id, 'combat_id': combat.id,
        'pending_reaction_id': failed['pending_reaction_id'], 'reaction_type': 'indomitable'}
    await native(client, url, '/reaction', guest, reroll, status=403)
    complete = await native(client, url, '/reaction', host, reroll)
    assert not complete['pending_movement']
    final = await native(client, url, '/move', guest, move)
    assert final['movement_used'] == 2 and final['movement_stop']['reason'] == 'fall'
    assert final['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    assert final['entity_positions'][carrier.id] == CARRIER_DROP
    await db_session.refresh(passenger)
    await db_session.refresh(caster)
    assert passenger.hp_current == 23 and 'grappled' not in passenger.conditions
    assert passenger.concentration == 'Protection from Evil and Good'
    assert passenger.class_resources['indomitable_remaining'] == 0 and caster.spell_slots == {'1st': 2}
    settled_decline = await native(client, url, '/reaction', host, decline)
    assert await native(client, url, '/reaction', host, decline) == settled_decline
    assert await native(client, url, '/reaction', host, reroll) == complete
    assert await native(client, url, '/move', guest, move) == final
    assert rolls == before + ACTUAL_FALL_DICE + [(20, 1), (20, 20)] and not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_rescue_drag_passenger_landing_releases_the_paid_rescue_link(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, _, carrier, caster, passenger, host, guest, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    passenger.hp_current = 0
    passenger.conditions = ['unconscious', 'prone']
    passenger.condition_durations = {}
    passenger.death_saves = default_death_saves(stable=True)
    await db_session.commit()
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    before = list(rolls)
    url = f'/game/combat/{session.id}'
    move = move_body(combat, carrier)
    rescue_drag = {key: value for key, value in move.items() if key not in {'to_x', 'to_y'}}
    rescue_drag.update(request_id=str(uuid4()), action_text='rescue_drag', target_id=passenger.id)
    rescue = await native(client, url, '/action', guest, rescue_drag)
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    assert carrier.class_resources['rescue_target'] == passenger.id
    assert passenger.class_resources['assisted_by'] == carrier.id
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, passenger)
    decline = {**fall_choice(caster, combat, prompt), 'reaction_type': 'decline'}
    await native(client, url, '/reaction', host, decline)
    result = await native(client, url, '/move', guest, move)
    assert not result['pending_movement'] and result['movement_used'] == 2
    assert result['entity_positions'][carrier.id] == CARRIER_DROP
    assert result['entity_positions'][passenger.id] == {**PASSENGER_DROP, 'z': 0}
    await db_session.refresh(carrier)
    await db_session.refresh(passenger)
    assert not carrier.class_resources.get('rescue_target')
    assert not passenger.class_resources.get('assisted_by')
    assert passenger.hp_current == 0 and passenger.death_saves['failures'] == 1
    assert not passenger.death_saves['stable']
    assert await native(client, url, '/action', guest, rescue_drag) == rescue
    assert await native(client, url, '/move', guest, move) == result
    assert rolls == before + ACTUAL_FALL_DICE and not any(queues.values())
