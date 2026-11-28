"""Keep both hostile rescues separate from the ordinary mover's own fall."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_ai_move_feather_fall_248 import set_ai_carrier
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_enemy_dragged_feather_fall_262 import request, snapshot
from tests.integration.test_enemy_dragged_group_feather_fall_330 import SECOND_DROP, enemy, prepare_group
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import SECOND
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import fall_choice
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, CARRIER_DROP, PASSENGER_DROP


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def prepare_mixed_fall(db, fixture, monkeypatch, *, delegated=False, nested=False):
    battle, (rescuer,) = await prepare_group(db, fixture, 'automatic', layout='both')
    combat, caster = battle.combat, battle.observer
    helper = plan = None
    if nested:
        _, helper = await enable_counter_chain(db, battle.session, combat, fixture[3], caster)
        # The human counter-caster can see the nearer hostile Counterspell,
        # but is 70 feet away from the hostile's earlier Feather Fall.
        combat.entity_positions = {**combat.entity_positions, rescuer: {'x': 16, 'y': 7, 'z': 20},
            helper.id: {'x': 2, 'y': 4, 'z': 20}}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    caster.spell_slots = {'1st': 2}
    endpoint, body, headers = '/move', battle.move, battle.guest
    if delegated:
        passenger_start = deepcopy(combat.entity_positions[battle.target_id])
        _, _, plan = await set_ai_carrier(db, fixture, monkeypatch, 'disengage')
        combat.entity_positions = {**combat.entity_positions, battle.target_id: passenger_start}
        # Let the former passenger take the next turn so caster reactions
        # and expenditures still reflect the original move after it finishes.
        rows = combat.turn_order
        first_ids = [fixture[3].id, battle.carrier.id, fixture[6].id]
        first_rows = [next(row for row in rows if row['character_id'] == actor) for actor in first_ids]
        combat.turn_order = first_rows + [row for row in rows if row['character_id'] not in first_ids]
        combat.current_turn_index = 1
        endpoint, headers = '/ai-turn', battle.host
        body = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    await db.commit()
    return battle, rescuer, helper, endpoint, body, headers, plan


async def open_carrier_fall(client, battle, endpoint, body, headers):
    opened = await request(client, battle, endpoint, headers, body)
    assert opened['pending_movement'] and not opened.get('pending_counterspell'), opened
    board = await request(client, battle, '', battle.host)
    prompt = board['turn_states'][battle.observer.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage' and prompt['target_id'] == battle.carrier.id
    assert {row['id'] for row in prompt.get('falling_targets', [])} == {battle.carrier.id}
    if endpoint == '/move':
        assert not opened.get('reaction_prompt')
    guest = await request(client, battle, '', battle.guest)
    assert not guest['turn_states'].get(battle.observer.id, {}).get('pending_attack_reaction')
    return opened, prompt


def assert_hostile_rescue(battle, rescuer):
    for identity, position in ((battle.target_id, PASSENGER_DROP), (SECOND, SECOND_DROP)):
        assert battle.combat.entity_positions[identity] == position
        assert enemy(battle, identity)['hp_current'] == 100
        assert is_falling_under_protection(battle.session, battle.combat, identity)
    assert_ally(battle, rescuer, slots(0, 0), reacted=True)


@pytest.mark.parametrize('delegated', [False, True], ids=['human-move', 'delegated-turn'])
@pytest.mark.parametrize('outcome', ['protect', 'decline', 'countered', 'counterspell'])
async def test_ordinary_drag_carrier_has_one_private_feather_fall_after_hostile_group_rescue(
        client, db_session, authored_reaction_drop, monkeypatch, delegated, outcome):
    nested = outcome in {'countered', 'counterspell'}
    battle, rescuer, helper, endpoint, root, headers, plan = await prepare_mixed_fall(
        db_session, authored_reaction_drop, monkeypatch, delegated=delegated, nested=nested)
    combat, caster = battle.combat, battle.observer
    opened, prompt = await open_carrier_fall(client, battle, endpoint, root, headers)
    opening = await snapshot(db_session, battle)
    assert_hostile_rescue(battle, rescuer)
    assert opened['entity_positions'][battle.carrier.id] == CARRIER_DROP
    original_move = movement_frame(combat, battle.carrier.id, 0)['request']
    move_id = original_move['request_id']
    assert original_move['expected_turn_token'] == root['expected_turn_token']
    assert get_turn_state(combat, battle.carrier.id)['movement_used'] == 2
    assert not is_falling_under_protection(battle.session, combat, battle.carrier.id)
    assert battle.rolls == battle.original_rolls and caster.spell_slots == {'1st': 2}

    cast = fall_choice(caster, combat, prompt, [battle.carrier])
    if outcome == 'decline':
        cast = {**fall_choice(caster, combat, prompt), 'reaction_type': 'decline'}
    await request(client, battle, '/reaction', battle.guest, cast, status=403)
    await request(client, battle, '/reaction', battle.host,
        {**cast, 'reaction_type': 'feather_fall', 'feather_fall_target_ids': [SECOND]}, status=409)
    assert await request(client, battle, endpoint, headers, root) == opened
    assert await snapshot(db_session, battle) == opening
    paid = await request(client, battle, '/reaction', battle.host, cast)
    if nested:
        await snapshot(db_session, battle)
        window, = windows(battle.session).values()
        assert paid['pending_counterspell'] and paid['pending_movement']
        assert window.caster_id == caster.id and window.reactor_id == helper.id
        assert window.cast_state['payment']['target_ids'] == [battle.carrier.id]
        assert [(frame.caster_id, frame.spell_level) for frame in window.stack] == [
            (caster.id, 1), (battle.target_id, 3)]
        assert enemy(battle, battle.target_id)['spell_slots'] == {'3rd': 0}
        assert caster.spell_slots == {'1st': 1}
        assert_hostile_rescue(battle, rescuer)
        assert battle.rolls == battle.original_rolls
        waiting = await snapshot(db_session, battle)
        assert await request(client, battle, '/reaction', battle.host, cast) == paid
        root_waiting = await request(client, battle, endpoint, headers, root)
        assert root_waiting['pending_counterspell'] and root_waiting['pending_movement']
        assert await snapshot(db_session, battle) == waiting

        board = await request(client, battle, '', battle.host)
        counter_prompt = board['turn_states'][helper.id]['pending_spell_reaction']
        guest = await request(client, battle, '', battle.guest)
        assert not guest['turn_states'].get(helper.id, {}).get('pending_spell_reaction')
        counter = choice(helper, combat, counter_prompt,
            'counterspell' if outcome == 'counterspell' else 'decline',
            **({'spell_slot_level': 3} if outcome == 'counterspell' else {}))
        await request(client, battle, '/reaction', battle.guest, counter, status=403)
        child = await request(client, battle, '/reaction', battle.host, counter)
        assert child['reaction_effect']['target_ids'] == [battle.carrier.id]
        assert child['reaction_effect']['outcome'] == ('countered' if outcome == 'countered' else 'resolved')
        await db_session.refresh(helper)
        assert helper.spell_slots == {'3rd': int(outcome == 'countered')}
    else:
        child = paid
    assert not child['pending_movement'] and not child.get('pending_counterspell')

    await snapshot(db_session, battle)
    terminal = await request(client, battle, endpoint, headers, root)
    assert not terminal['pending_movement'] and not terminal.get('pending_counterspell')
    assert terminal['movement_stop']['reason'] == 'fall'
    movement = combat_receipt(battle.session, f'move:{move_id}').response
    assert not movement['pending_movement'] and movement['entity_positions'] == terminal['entity_positions']
    assert [(point['x'], point['y']) for point in movement['movement_path']] == [(4, 6)]
    assert get_turn_state(combat, battle.carrier.id)['movement_used'] == 2
    assert movement_frame(combat, battle.carrier.id, 0) is None
    assert not windows(battle.session)
    protected = outcome in {'protect', 'counterspell'}
    assert terminal['entity_positions'][battle.carrier.id] == {**CARRIER_DROP, 'z': 20 if protected else 0}
    assert battle.carrier.hp_current == (30 if protected else 23)
    assert ('prone' in battle.carrier.conditions) is not protected
    assert is_falling_under_protection(battle.session, combat, battle.carrier.id) is protected
    assert not get_turn_state(combat, battle.carrier.id).get('reaction_used')
    assert caster.spell_slots == {'1st': 2 if outcome == 'decline' else 1}
    assert bool(get_turn_state(combat, caster.id).get('reaction_used')) is (outcome != 'decline')
    assert battle.rolls == battle.original_rolls + ([] if protected else ACTUAL_FALL_DICE)
    assert_hostile_rescue(battle, rescuer)
    drags = {row['target_id']: row for row in terminal['grapple_drag']['targets']}
    assert set(drags) == {battle.target_id, SECOND}
    for row in drags.values():
        assert row['steps'] == 1 and row['distance_ft'] == 5
        assert row['hazard_result']['protected']
        effect = row['hazard_result']['feather_fall']
        assert effect['caster_id'] == rescuer and set(effect['target_ids']) == set(drags)

    final = await snapshot(db_session, battle)
    assert await request(client, battle, endpoint, headers, root) == terminal
    cast_replay = await request(client, battle, '/reaction', battle.host, cast)
    assert not cast_replay['pending_movement'] and not cast_replay.get('pending_counterspell')
    if nested:
        assert await request(client, battle, '/reaction', battle.host, counter) == child
    else:
        assert cast_replay == child
    assert await snapshot(db_session, battle) == final
    if delegated:
        plan.assert_awaited_once()
