"""Combat closure consumes a pending Ready-drag window without replaying either move."""
from copy import deepcopy

import pytest

from services.combat_fall_move_service import is_falling_under_protection
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import leave_combat_clock
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def test_combat_clock_closure_keeps_the_paid_ready_drag_and_terminal_receipts(
        client, db_session, authored_reaction_drop):
    encounter = await ready.start_encounter(db_session, client, authored_reaction_drop, observes=True)
    await ready.snapshot(db_session, encounter)
    window, = windows(encounter.session).values()
    assert (window.caster_id, window.reactor_id) == (encounter.hostile_id, encounter.observer.id)
    original_positions = deepcopy(encounter.combat.entity_positions)
    await leave_combat_clock(db_session, encounter.session, encounter.combat)
    await db_session.commit()
    settled = await ready.snapshot(db_session, encounter)
    assert not windows(encounter.session)
    assert movement_frame(encounter.combat, encounter.mover.id, 0) is None
    assert movement_frame(encounter.combat, encounter.carrier.id, 1) is None
    assert encounter.combat.entity_positions == original_positions
    assert get_turn_state(encounter.combat, encounter.mover.id)['movement_used'] == 1
    assert get_turn_state(encounter.combat, encounter.carrier.id)['reaction_used']
    assert encounter.hostile['spell_slots'] == {'1st': 0, '2nd': 1}
    assert get_turn_state(encounter.combat, encounter.hostile_id)['reaction_used']
    assert encounter.observer.spell_slots == {'3rd': 1}
    assert not is_falling_under_protection(encounter.session, encounter.combat, encounter.hostile_id)
    assert encounter.hostile['hp_current'] == 100 and encounter.rolls == encounter.original_rolls

    root = await ready.native(client, encounter.url, '/move', encounter.mover_auth, encounter.root)
    released = await ready.native(client, encounter.url, '/reaction', encounter.carrier_auth, encounter.release)
    for response in (root, released):
        assert response['combat_over'] and not response['pending_movement']
        assert not response.get('reaction_prompt') and not response.get('pending_counterspell')
        assert response['entity_positions'] == original_positions
    child, = root['ready_action_results']
    assert child['actor_id'] == encounter.carrier.id and child['distance_ft'] == 5
    assert child['movement_stop']['reason'] == 'combat_ended' and child['pending_movement'] is False
    assert await ready.native(client, encounter.url, '/ready-action',
        encounter.carrier_auth, encounter.declaration) == encounter.declared
    assert await ready.native(client, encounter.url, '/move', encounter.mover_auth, encounter.root) == root
    assert await ready.native(client, encounter.url, '/reaction', encounter.carrier_auth, encounter.release) == released
    assert await ready.snapshot(db_session, encounter) == settled

async def test_exact_ready_drag_replay_rejects_a_stale_self_cast_before_spending(
        client, db_session, authored_reaction_drop):
    encounter = await ready.start_encounter(db_session, client, authored_reaction_drop, observes=True)
    valid = await ready.snapshot(db_session, encounter)
    root, release = await ready.replays(client, encounter, waiting=True)
    board = await ready.native(client, encounter.url, '', encounter.observer_auth)
    prompt = board['turn_states'][encounter.observer.id]['pending_spell_reaction']
    attempt = choice(encounter.observer, encounter.combat, prompt, 'counterspell', spell_slot_level=3)
    original = encounter.combat.entity_positions
    encounter.combat.entity_positions = {**original, encounter.hostile_id: {**original[encounter.hostile_id], 'z': 15}}
    await db_session.commit()
    for endpoint, headers, command in (('/move', encounter.mover_auth, encounter.root),
            ('/reaction', encounter.carrier_auth, encounter.release),
            ('/reaction', encounter.observer_auth, attempt)):
        reply = await client.post(f'{encounter.url}{endpoint}', headers=headers, json=command)
        assert reply.status_code == 409, endpoint
    await ready.snapshot(db_session, encounter)
    assert encounter.observer.spell_slots == {'3rd': 1}
    assert encounter.rolls == encounter.original_rolls
    encounter.combat.entity_positions = original
    await db_session.commit()
    assert await ready.snapshot(db_session, encounter) == valid
    assert await ready.replays(client, encounter, waiting=True) == (root, release)
    response = await ready.native(client, encounter.url, '/reaction', encounter.observer_auth, attempt)
    assert response['reaction_effect']['outcome'] == 'countered'
    assert await ready.native(client, encounter.url, '/reaction', encounter.observer_auth, attempt) == response
    await ready.snapshot(db_session, encounter)
    assert encounter.observer.spell_slots == {'3rd': 0}
    assert encounter.hostile['hp_current'] == 93
    assert encounter.rolls[len(encounter.original_rolls):] == ready.ACTUAL_FALL_DICE
