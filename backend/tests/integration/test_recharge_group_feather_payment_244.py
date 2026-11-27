"""Keep a grouped Recharge Feather Fall payment when the battle closes."""
from copy import deepcopy

import pytest

from services.combat_recharge_sequence_service import require_recharge_frame
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows
from services.feather_fall_motion_service import _ledger
from services.instant_counterspell_service import windows
from services.long_casting_clock_service import leave_combat_clock
from tests.integration.test_recharge_feather_fall_178 import (
    enemy, native_recharge, post, replay, state, upload_env,  # noqa: F401
)
from tests.integration.test_recharge_simultaneous_feather_fall_244 import _cast, _offered, _open, _prepare_peer


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('native_recharge', ['counter-counter'], indirect=True)
async def test_close_grouped_recharge_without_refunding_or_protecting(client, db_session, native_recharge):
    b = native_recharge
    _, peer_drop = await _prepare_peer(db_session, b)
    _, prompt, _ = await _open(client, db_session, b)
    assert _offered(prompt) == {b.ward.id, b.peer.id}
    cast = _cast(b, prompt, [b.peer.id])
    waiting = await post(client, b, 'group-paid-before-close', '/reaction', b.guest, cast)
    assert waiting['pending_counterspell'] and waiting['reaction_effect']['target_ids'] == [b.peer.id]
    assert 'payment_id' not in waiting['reaction_effect']
    before = await state(db_session, b)
    await post(client, b, 'guarded-end-while-countering', '/end', b.host,
        {'combat_id': b.combat.id, 'request_id': 'pending-grouped-feather-244'}, 409)
    assert await state(db_session, b) == before

    window, = windows(b.session).values()
    cast_id = window.cast_state['fall_snapshot']['cast_id']
    assert window.reactor_id == b.backup.id
    dice = list(b.rolls)
    positions = deepcopy(b.combat.entity_positions)
    await leave_combat_clock(db_session, b.session, b.combat)
    b.session.combat_active = False
    await db_session.commit()
    closed = await state(db_session, b)

    ledger = _ledger(b.session)
    saved = ledger['combat_payments'][cast_id][b.rescuer.id]
    assert saved['outcome'] == 'cancelled' and saved['payment']['target_ids'] == [b.peer.id]
    assert b.rescuer.spell_slots == {'1st': 1} and get_turn_state(b.combat, b.rescuer.id)['reaction_used']
    assert enemy(b, b.counter_id)['spell_slots'].get('3rd', 0) == 0
    assert b.backup.spell_slots == {'3rd': 1} and not get_turn_state(b.combat, b.backup.id).get('reaction_used')
    assert not windows(b.session) and not ledger['casts']
    assert not public_combat_feather_fall_rows(b.session, b.combat)
    frame = require_recharge_frame(b.combat)
    assert 'boss_fall_group' not in frame
    assert all(row['result']['forced_movement']['fall']['cancelled'] for row in frame['targets'])
    assert b.ward.hp_current == b.peer.hp_current == 88
    assert b.combat.entity_positions == positions and positions[b.peer.id] == peer_drop and b.rolls == dice

    terminal = await replay(client, b, 'group-cancelled-receipt', '/reaction', b.guest, cast)
    assert terminal['cancelled'] and not terminal['pending_counterspell'] and not terminal['reaction_prompt']
    assert terminal['reaction_effect']['target_ids'] == [b.peer.id] and 'payment_id' not in terminal['reaction_effect']
    assert await state(db_session, b) == closed
