"""Exact payment and Counterspell receipts for a grouped reaction-move fall."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows
from services.feather_fall_motion_service import _ledger
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_reaction_move_feather_fall_173 import (
    authored_reaction_drop, start_reaction_move, upload_env,  # noqa: F401
)
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import (
    CARRIER_DROP, PASSENGER_DROP, add_carrier_ledge, fall_choice, grouped_prompt, native,
)


pytestmark = pytest.mark.integration


async def enable_counter_chain(db, session, combat, hero, caster):
    guard, *others = session.game_state['enemies']
    guard = {**guard, 'known_spells': ['Counterspell'], 'prepared_spells': ['Counterspell'],
        'spell_slots': {'3rd': 1}, 'spell_ability': 'int'}
    session.game_state = {**session.game_state, 'enemies': [guard, *others]}
    helper = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        name='Counterspell ally', race='Human', char_class='Wizard', level=5,
        ability_scores=deepcopy(caster.ability_scores),
        derived=calc_derived('Wizard', 5, caster.ability_scores), hp_current=30, is_player=False,
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1})
    db.add(helper)
    set_character_control(session, helper, user_id=hero.user_id)
    combat.entity_positions = {**combat.entity_positions, helper.id: {'x': 7, 'y': 4, 'z': 20}}
    combat.turn_order = [*combat.turn_order, {'character_id': helper.id, 'name': helper.name,
        'initiative': 0, 'is_player': True, 'is_enemy': False}]
    await db.commit()
    return guard['id'], helper


async def open_paid_group(client, db, battle):
    _, session, combat, hero, carrier, caster, passenger, host, _, _, _ = battle
    await add_carrier_ledge(db, battle)
    guard, helper = await enable_counter_chain(db, session, combat, hero, caster)
    url, _, damage, before_damage, move, _ = await start_reaction_move(client, battle)
    prompt = grouped_prompt(await native(client, url, '', host), caster, carrier, passenger)
    cast = fall_choice(caster, combat, prompt, [passenger])
    pending = await native(client, url, '/reaction', host, cast)
    assert pending['pending_counterspell'] and pending['pending_movement']
    assert pending['reaction_prompt']['spell_name'] == '反制法术'
    assert pending['reaction_prompt']['caster_id'] == guard
    board = await native(client, url, '', host)
    counter = board['turn_states'][helper.id]['pending_spell_reaction']
    assert counter['pending_reaction_id'] == pending['reaction_prompt']['pending_reaction_id']
    assert counter['instant_spell_id'] == pending['reaction_prompt']['instant_spell_id']
    await db.refresh(session)
    await db.refresh(combat)
    saved, = windows(session).values()
    assert saved.reactor_id == helper.id
    assert saved.cast_state['payment']['target_ids'] == [passenger.id]
    command = {'character_id': helper.id, 'target_id': guard, 'combat_id': combat.id,
        'pending_reaction_id': counter['pending_reaction_id'], 'reaction_type': 'counterspell',
        'spell_slot_level': 3}
    return url, damage, before_damage, move, cast, pending, command, helper, saved


def update_fingerprint(session, key, fingerprint):
    state = read_gameplay_state(session)
    previous = state.adjudication.combat_commands[key].fingerprint
    state.adjudication.combat_commands[key].fingerprint = fingerprint
    write_gameplay_state(session, state)
    return previous


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_group_counter_window_keeps_the_paid_subset_and_original_movement_receipt(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    queues[6].extend([3, 4])
    url, damage, before_damage, move, cast, pending, counter, helper, window = await open_paid_group(
        client, db_session, battle)
    original_rolls = list(rolls)
    assert await native(client, url, '/reaction', host, cast) == pending
    assert (await native(client, url, '/reaction', guest, move))['pending_counterspell']
    assert (await native(client, url, '/damage-roll', host, damage))['pending_movement']
    await native(client, url, '/reaction', guest, counter, status=403)
    await native(client, url, '/reaction', host, {**cast, 'feather_fall_target_ids': [carrier.id]}, status=409)

    key = f"reaction:{move['pending_reaction_id']}"
    fingerprint = update_fingerprint(session, key, 'changed-original-movement')
    await db_session.commit()
    try:
        await native(client, url, '/reaction', host, counter, status=409)
        assert list(rolls) == original_rolls
        await db_session.refresh(helper)
        await db_session.refresh(combat)
        assert helper.spell_slots == {'3rd': 1}
        assert combat.entity_positions[carrier.id] == CARRIER_DROP
        assert combat.entity_positions[passenger.id] == PASSENGER_DROP
    finally:
        update_fingerprint(session, key, fingerprint)
        await db_session.commit()

    terminal = await native(client, url, '/reaction', host, counter)
    assert not terminal['pending_counterspell'] and not terminal['pending_movement']
    final_cast = await native(client, url, '/reaction', host, cast)
    assert final_cast['reaction_effect']['target_ids'] == [passenger.id]
    assert not final_cast['pending_movement'] and 'payment_id' not in final_cast['reaction_effect']
    final_move = await native(client, url, '/reaction', guest, move)
    final_damage = await native(client, url, '/damage-roll', host, damage)
    assert final_damage['total_damage'] == before_damage['total_damage']
    assert final_damage['maneuver_damage'] == before_damage['maneuver_damage']
    assert final_move['reaction_effect']['path'] == [{'x': 4, 'y': 6}]
    assert final_move['reaction_effect']['cost_ft'] == 5
    assert not final_move['pending_movement'] and not final_damage['pending_movement']
    for member in (hero, carrier, caster, passenger, helper):
        await db_session.refresh(member)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert carrier.hp_current == 23 and 'prone' in carrier.conditions
    assert passenger.hp_current == 30 and 'prone' not in passenger.conditions
    assert combat.entity_positions[carrier.id] == {**CARRIER_DROP, 'z': 0}
    assert combat.entity_positions[passenger.id] == PASSENGER_DROP
    assert caster.spell_slots == {'1st': 1} and helper.spell_slots.get('3rd', 0) == 0
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    paid = _ledger(session)['combat_payments'][window.cast_state['fall_snapshot']['cast_id']][caster.id]
    assert paid['outcome'] == 'resolved' and paid['payment']['target_ids'] == [passenger.id]
    for route, headers, request, result in [
        ('/reaction', host, counter, terminal), ('/reaction', host, cast, final_cast),
        ('/reaction', guest, move, final_move), ('/damage-roll', host, damage, final_damage),
    ]:
        assert await native(client, url, route, headers, request) == result
    assert rolls == original_rolls + [(6, 3), (6, 4)] and not any(queues.values())


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_close_paid_grouped_reaction_move_retains_the_unfulfilled_subset(
        client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, _, carrier, caster, passenger, host, _, queues, rolls = battle
    url, _, _, _, cast, _, _, helper, window = await open_paid_group(client, db_session, battle)
    before_rolls = list(rolls)
    positions = deepcopy(combat.entity_positions)
    await native(client, url, '/end', host, {'combat_id': combat.id, 'request_id': str(uuid4())}, status=409)
    assert windows(session) and combat.entity_positions == positions
    await leave_combat_clock(db_session, session, combat)
    session.combat_active = False
    await db_session.commit()

    await db_session.refresh(caster)
    await db_session.refresh(helper)
    paid = _ledger(session)['combat_payments'][window.cast_state['fall_snapshot']['cast_id']][caster.id]
    assert paid['outcome'] == 'cancelled' and paid['payment']['target_ids'] == [passenger.id]
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['reaction_used']
    assert session.game_state['enemies'][0]['spell_slots'].get('3rd', 0) == 0
    assert helper.spell_slots == {'3rd': 1} and not get_turn_state(combat, helper.id).get('reaction_used')
    assert not windows(session) and not _ledger(session)['casts']
    assert not public_combat_feather_fall_rows(session, combat)
    cancelled = await native(client, url, '/reaction', host, cast)
    assert cancelled['cancelled'] and not cancelled['pending_counterspell'] and not cancelled['reaction_prompt']
    assert not cancelled['pending_movement']
    assert cancelled['reaction_effect']['target_ids'] == [passenger.id]
    assert 'payment_id' not in cancelled['reaction_effect']
    assert await native(client, url, '/reaction', host, cast) == cancelled
    assert carrier.hp_current == passenger.hp_current == 30 and combat.entity_positions == positions
    assert rolls == before_rolls and not any(queues.values())
