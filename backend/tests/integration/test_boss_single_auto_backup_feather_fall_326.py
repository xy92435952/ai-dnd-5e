"""A boss displacement still has eligible rescuers after an automatic Counterspell."""

from copy import deepcopy

import pytest

from services.character_control_service import set_character_control
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_motion_service import KEY as FEATHER_FALL_MOTION
from services.instant_counterspell_service import windows
from tests.integration.test_boss_feather_fall_179 import enemy, native_boss, post, state, upload_env  # noqa: F401
from tests.integration.test_enemy_ally_boss_feather_fall_280 import (
    FALL_DICE, assert_falls, assert_rescuer, npc, open_action, prepare,
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])]
SECOND = 'b326-second-rescuer'
THIRD = 'b326-third-rescuer'


@pytest.mark.parametrize(('counters', 'backup_slots'), [(1, 1), (2, 1), (1, 0)],
    ids=['one-counter', 'two-counters', 'no-backup'])
async def test_single_boss_fall_checks_later_npc_casters_after_auto_counterspell(
        client, db_session, native_boss, counters, backup_slots):
    b = native_boss
    targets, points = await prepare(db_session, b, 1, observer=True, fallback=counters == 2)
    assert len(targets) == 1
    set_character_control(b.session, b.rescuer, user_id=None)
    if counters == 2:
        b.peer.level = 5
        b.peer.known_spells = b.peer.prepared_spells = ['Counterspell']
        b.peer.spell_slots = {'3rd': 1}
        set_character_control(b.session, b.peer, user_id=None)

    backup_ids = [SECOND] + ([THIRD] if counters == 2 else [])
    world = deepcopy(b.session.game_state)
    world['enemies'].extend(npc(identity, identity, {'2nd': backup_slots}) for identity in backup_ids)
    b.session.game_state = world
    positions = dict(b.combat.entity_positions)
    order = list(b.combat.turn_order)
    for offset, identity in enumerate(backup_ids):
        positions[identity] = {'x': 10, 'y': 4 + offset, 'z': 20}
        order.append({'character_id': identity, 'name': identity,
            'initiative': 0, 'is_enemy': True, 'is_player': False})
    b.combat.entity_positions = positions
    b.combat.turn_order = order
    await db_session.commit()

    path, command, result, dice_at = await open_action(client, db_session, b, targets)
    final = await state(db_session, b)
    protected = bool(backup_slots)
    assert_falls(b, result, targets, points, [protected])
    assert_rescuer(b, {'1st': 0, '2nd': 0}, True)
    assert b.rescuer.spell_slots == {'3rd': 0}
    if counters == 2:
        assert b.peer.spell_slots == {'3rd': 0}
    for identity in backup_ids:
        assert enemy(b, identity)['spell_slots'] == {'2nd': 0}
        assert bool(get_turn_state(b.combat, identity).get('reaction_used')) is protected
    if protected:
        casts = b.session.game_state[FEATHER_FALL_MOTION]['casts'].values()
        assert [(cast['caster_id'], [row['target_id'] for row in cast['targets']])
            for cast in casts] == [(backup_ids[-1], targets)]
    assert not windows(b.session) and not result.get('pending_counterspell')
    assert await post(client, b, 'exact-single-boss-fall-replay', path, b.host, command) == result
    assert await state(db_session, b) == final
    assert b.rolls[dice_at:] == [(6, 6), (6, 6), (20, 1)] + ([] if protected else FALL_DICE)
