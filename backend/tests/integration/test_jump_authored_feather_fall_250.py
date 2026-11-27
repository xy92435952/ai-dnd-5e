"""Native HTTP acceptance for actual contact with an authored drop during a jump."""
from copy import deepcopy

import pytest

from services.combat_movement_frame_service import movement_frame
from services.dnd_rules import calc_derived
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import CARRIER_DROP, fall_choice
from tests.integration.test_voluntary_drag_feather_fall_247 import (
    ACTUAL_FALL_DICE, move_body, native, prepare_voluntary_drag, read_fall,
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


async def prepare_jump(db, battle, *, target_x=4, mode='standing'):
    _, session, combat, _, jumper, _, passenger, _, _, _, _ = battle
    await prepare_voluntary_drag(db, battle, 'both')
    passenger.conditions, passenger.condition_durations = [], {}
    jumper.ability_scores = {**jumper.ability_scores, 'str': 20}
    await db.commit()
    return f'/game/combat/{session.id}', {**move_body(combat, jumper), 'to_x': target_x, 'jump_mode': mode}


async def open_jump_fall(client, url, battle, move):
    _, _, _, _, jumper, caster, _, host, guest, _, rolls = battle
    before = list(rolls)
    first = await native(client, url, '/move', guest, move)
    assert first['pending_movement'], (first['entity_positions'][jumper.id], first['movement'].get('jump'))
    assert first['movement_used'] == 1 and first['entity_positions'][jumper.id] == CARRIER_DROP
    assert not (first['movement'].get('jump') or {}).get('in_flight')
    board, prompt = await read_fall(client, url, host, caster, jumper)
    assert board['entity_positions'][jumper.id] == CARRIER_DROP
    assert await native(client, url, '/move', guest, move) == first
    assert rolls == before
    return first, prompt


@pytest.mark.parametrize('protect', [True, False], ids=['protected', 'declined'])
async def test_standing_jump_into_drop_replays_paid_leg_once(client, db_session, authored_reaction_drop, protect):
    battle = authored_reaction_drop
    _, _, combat, _, jumper, caster, _, host, guest, queues, rolls = battle
    url, move = await prepare_jump(db_session, battle)
    before = list(rolls)
    if not protect:
        queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    _, prompt = await open_jump_fall(client, url, battle, move)
    answer = {**fall_choice(caster, combat, prompt), 'reaction_type': 'feather_fall' if protect else 'decline'}
    await native(client, url, '/reaction', guest, answer, status=403)
    await native(client, url, '/move', guest, {**move, 'to_x': 3}, status=409)
    await db_session.refresh(combat)
    await db_session.refresh(caster)
    assert combat.turn_states[jumper.id]['movement_used'] == 1
    assert caster.spell_slots == {'1st': 2} and rolls == before

    settled = await native(client, url, '/reaction', host, answer)
    final = await native(client, url, '/move', guest, move)
    assert not settled['pending_movement'] and not final['pending_movement']
    assert final['movement_used'] == final['movement_cost'] == 1
    assert final['entity_positions'][jumper.id] == {**CARRIER_DROP, 'z': 20 if protect else 0}
    assert final['hazard_result']['trigger'] == 'fall_damage'
    assert 'jump_in_flight' not in final['turn_state']
    for row in (combat, jumper, caster):
        await db_session.refresh(row)
    assert movement_frame(combat, jumper.id, 0) is None and 'jump_in_flight' not in combat.turn_states[jumper.id]
    assert jumper.hp_current == (30 if protect else 23)
    assert ('prone' in jumper.conditions) is not protect
    assert caster.spell_slots == {'1st': 1 if protect else 2}
    assert await native(client, url, '/reaction', host, answer) == settled
    assert await native(client, url, '/move', guest, move) == final
    assert rolls == before + ([] if protect else ACTUAL_FALL_DICE) and not any(queues.values())


async def test_standing_jump_crosses_airborne_drop_without_ground_contact(client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, _, _, _, jumper, caster, _, host, guest, queues, rolls = battle
    url, move = await prepare_jump(db_session, battle, target_x=3)
    before = list(rolls)
    done = await native(client, url, '/move', guest, move)
    assert not done['pending_movement'] and not done['hazard_results']
    assert done['entity_positions'][jumper.id] == {'x': 3, 'y': 6, 'z': 20}
    assert done['movement_used'] == done['movement_cost'] == len(done['movement_path']) == 2
    jump = done['movement']['jump']
    assert jump['landed'] and not jump['in_flight'] and jump['distance_travelled_feet'] == 10
    board = await native(client, url, '', host)
    assert not board['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    assert await native(client, url, '/move', guest, move) == done
    assert rolls == before and not any(queues.values())


async def test_running_jump_ground_approach_still_opens_first_drop(client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, _, combat, _, jumper, caster, _, host, guest, queues, rolls = battle
    url, move = await prepare_jump(db_session, battle, target_x=2, mode='running')
    first, prompt = await open_jump_fall(client, url, battle, move)
    assert not first['movement'].get('jump') or not first['movement']['jump'].get('distance_travelled_feet')
    before = list(rolls)
    answer = fall_choice(caster, combat, prompt)
    await native(client, url, '/reaction', host, answer)
    final = await native(client, url, '/move', guest, move)
    assert final['movement_used'] == final['movement_cost'] == len(final['movement_path']) == 1
    assert final['entity_positions'][jumper.id] == CARRIER_DROP and final['movement_stop']['reason'] == 'fall'
    assert rolls == before and not any(queues.values())


async def test_paid_jump_landing_feather_counterspell_restores_original_move(client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, hero, jumper, caster, _, host, guest, queues, rolls = battle
    url, move = await prepare_jump(db_session, battle)
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
    combat.turn_states = {**combat.turn_states, guard: {**combat.turn_states[guard], 'reaction_used': False}}
    await db_session.commit()
    before = list(rolls)
    _, prompt = await open_jump_fall(client, url, battle, move)
    answer = fall_choice(caster, combat, prompt)
    paid = await native(client, url, '/reaction', host, answer)
    assert paid['pending_counterspell'] and paid['pending_movement'] and paid['reaction_prompt']['caster_id'] == guard
    board = await native(client, url, '', host)
    counter = {'character_id': helper.id, 'combat_id': combat.id, 'target_id': guard, 'reaction_type': 'counterspell',
        'pending_reaction_id': board['turn_states'][helper.id]['pending_spell_reaction']['pending_reaction_id'],
        'spell_slot_level': 3}
    waiting = await native(client, url, '/move', guest, move)
    assert waiting['pending_counterspell'] and waiting['pending_movement'] and waiting['movement_used'] == 1
    assert await native(client, url, '/reaction', host, answer) == paid
    await native(client, url, '/reaction', guest, counter, status=403)
    settled = await native(client, url, '/reaction', host, counter)
    final = await native(client, url, '/move', guest, move)
    assert not settled['pending_counterspell'] and not settled['pending_movement']
    assert final['movement_used'] == final['movement_cost'] == 1 and final['entity_positions'][jumper.id] == CARRIER_DROP
    for row in (jumper, caster, helper):
        await db_session.refresh(row)
    assert jumper.hp_current == 30 and caster.spell_slots == {'1st': 1} and helper.spell_slots == {'3rd': 0}
    assert await native(client, url, '/move', guest, move) == final
    assert await native(client, url, '/reaction', host, counter) == settled
    assert rolls == before and not any(queues.values())


async def test_jump_fall_real_damage_and_indomitable_keep_original_receipt(client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, _, combat, _, jumper, caster, _, host, guest, queues, rolls = battle
    url, move = await prepare_jump(db_session, battle)
    jumper.char_class, jumper.subclass, jumper.level = 'Fighter', 'Eldritch Knight', 13
    jumper.derived = {**calc_derived('Fighter', 13, jumper.ability_scores, 'Eldritch Knight'), 'hp_max': 30}
    jumper.proficient_saves = ['str', 'con']
    jumper.class_resources = {'indomitable_remaining': 1}
    jumper.concentration = 'Protection from Evil and Good'
    await db_session.commit()
    before = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    queues[20].extend([1, 20])
    _, prompt = await open_jump_fall(client, url, battle, move)
    decline = {**fall_choice(caster, combat, prompt), 'reaction_type': 'decline'}
    injured = await native(client, url, '/reaction', host, decline)
    assert injured['pending_movement']
    await db_session.refresh(jumper)
    await db_session.refresh(combat)
    assert jumper.hp_current == 23 and jumper.concentration
    assert 'prone' in jumper.conditions and combat.entity_positions[jumper.id] == {**CARRIER_DROP, 'z': 0}
    board = await native(client, url, '', guest)
    failed = board['turn_states'][jumper.id]['pending_indomitable']
    assert failed['trigger'] == 'failed_saving_throw' and failed['save_result']['dc'] == 10
    waiting = await native(client, url, '/move', guest, move)
    assert waiting['pending_movement'] and waiting['movement_used'] == 1
    assert waiting['entity_positions'][jumper.id] == {**CARRIER_DROP, 'z': 0}
    assert rolls == before + ACTUAL_FALL_DICE + [(20, 1)]
    reroll = {'character_id': jumper.id, 'combat_id': combat.id,
        'pending_reaction_id': failed['pending_reaction_id'], 'reaction_type': 'indomitable'}
    settled = await native(client, url, '/reaction', guest, reroll)
    final = await native(client, url, '/move', guest, move)
    assert not settled['pending_movement'] and not final['pending_movement']
    assert final['movement_used'] == final['movement_cost'] == 1 and final['entity_positions'][jumper.id] == {**CARRIER_DROP, 'z': 0}
    await db_session.refresh(jumper)
    assert jumper.hp_current == 23 and jumper.concentration == 'Protection from Evil and Good'
    assert jumper.class_resources['indomitable_remaining'] == 0
    assert await native(client, url, '/reaction', guest, reroll) == settled
    assert await native(client, url, '/move', guest, move) == final
    assert rolls == before + ACTUAL_FALL_DICE + [(20, 1), (20, 20)] and not any(queues.values())


@pytest.mark.parametrize('protect', [True, False], ids=['protected', 'declined'])
async def test_midair_sentinel_interrupts_on_actual_authored_gap(client, db_session, authored_reaction_drop, protect):
    battle = authored_reaction_drop
    _, session, combat, _, jumper, caster, passenger, host, guest, queues, rolls = battle
    url, move = await prepare_jump(db_session, battle, target_x=3)
    guard = session.game_state['enemies'][0]
    guard = {**guard, 'traits': ['Sentinel'], 'derived': {**guard['derived'],
        'attack_bonus': 5, 'damage_dice': '1d6', 'damage_bonus': 0, 'damage_type': 'slashing'}}
    session.game_state = {**session.game_state, 'enemies': [guard]}
    combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 5, 'y': 7, 'z': 20},
        passenger.id: {'x': 7, 'y': 7, 'z': 20}}
    states = deepcopy(combat.turn_states)
    states[guard['id']]['reaction_used'] = False
    combat.turn_states = states
    jumper.char_class, jumper.subclass, jumper.level = 'Fighter', 'Battle Master', 10
    jumper.derived = {**calc_derived('Fighter', 10, jumper.ability_scores, 'Battle Master'), 'hp_max': 30}
    jumper.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 4}
    await db_session.commit()
    before = list(rolls)
    queues[20].append(19)
    queues[6].append(4)
    intercepted = await native(client, url, '/move', guest, move)
    assert intercepted['pending_movement'] and intercepted['movement']['jump']['in_flight']
    assert intercepted['entity_positions'][jumper.id] == CARRIER_DROP and intercepted['movement_used'] == 1
    hit = intercepted['reaction_prompt']
    answer = {'character_id': jumper.id, 'combat_id': combat.id,
        'pending_reaction_id': hit['pending_reaction_id'], 'reaction_type': 'decline'}
    interrupted = await native(client, url, '/reaction', guest, answer)
    assert interrupted['pending_movement']
    _, prompt = await read_fall(client, url, host, caster, jumper)
    assert rolls == before + [(20, 19), (6, 4)]
    assert (await native(client, url, '/move', guest, move))['pending_movement']
    assert (await native(client, url, '/reaction', guest, answer))['pending_movement']
    cast = fall_choice(caster, combat, prompt)
    if not protect:
        cast['reaction_type'] = 'decline'
        queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    complete = await native(client, url, '/reaction', host, cast)
    final = await native(client, url, '/move', guest, move)
    assert not complete['pending_movement'] and not final['pending_movement']
    assert final['entity_positions'][jumper.id] == {**CARRIER_DROP, 'z': 20 if protect else 0}
    assert final['movement_used'] == final['movement_cost'] == 1
    assert final['movement']['jump']['interrupted'] and not final['movement']['jump']['in_flight']
    assert len(final['opportunity_attacks']) == 1 and final['opportunity_attacks'][0]['damage'] == 6
    await db_session.refresh(jumper)
    await db_session.refresh(combat)
    assert jumper.hp_current == (24 if protect else 17) and 'jump_in_flight' not in combat.turn_states[jumper.id]
    assert ('prone' in jumper.conditions) is not protect
    earlier = await native(client, url, '/reaction', guest, answer)
    assert not earlier['pending_movement'] and earlier['movement_result']['movement_cost'] == 1
    assert await native(client, url, '/reaction', guest, answer) == earlier
    assert await native(client, url, '/reaction', host, cast) == complete
    assert await native(client, url, '/move', guest, move) == final
    assert rolls == before + [(20, 19), (6, 4)] + ([] if protect else ACTUAL_FALL_DICE)
    assert not any(queues.values())
