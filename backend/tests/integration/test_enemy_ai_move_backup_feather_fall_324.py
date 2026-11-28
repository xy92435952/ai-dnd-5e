"""Keep a paid enemy AI move suspended for a second eligible Feather Fall."""

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_ally_move_feather_fall_271 import (
    allied_ledge, assert_ally, assert_fallen_mover, assert_stopped_move, slots,
)
from tests.integration.test_enemy_move_feather_fall_251 import LEDGE
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]


@pytest.mark.parametrize('ending', ['automatic', 'no-slot', 'decline', 'counterspell'])
async def test_backup_enemy_feather_fall_keeps_the_original_ai_move_and_counter_receipts(
        client, db_session, authored_reaction_drop, monkeypatch, ending):
    battle = authored_reaction_drop
    _, session, combat, _, _, observer, backup_observer, host, guest, queues, rolls = battle
    backup_slots = int(ending != 'no-slot')
    url, mover, command, plan, (ally,) = await allied_ledge(db_session, battle, monkeypatch,
        {'slots': slots(0, backup_slots), 'offset': (2, 1)}, self_cast=True, observer=True)
    if ending in {'decline', 'counterspell'}:
        # This wall hides the mover's cast from the host's second wizard. The
        # ally's cast and its own clear line to the mover remain available.
        combat.grid_data = {**combat.grid_data, '3_8': 'wall'}
        combat.entity_positions = {
            **combat.entity_positions, backup_observer.id: {'x': 1, 'y': 10, 'z': 20}}
        backup_observer.char_class, backup_observer.level = 'Wizard', 5
        backup_observer.known_spells = backup_observer.prepared_spells = ['Counterspell']
        backup_observer.spell_slots = {'3rd': 1}
        await db_session.commit()
    before = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    point = dict(combat.entity_positions[ally])

    opening = await native(client, url, '/ai-turn', host, command)
    assert opening['pending_movement'] and opening['pending_counterspell']
    assert opening['entity_positions'][mover] == LEDGE and not opening.get('reaction_prompt')
    await assert_fallen_mover(db_session, session, combat, mover, protected=False, self_cast=True, waiting=True)
    assert_ally(session, combat, ally, slots(0, backup_slots), reacted=False)
    window, = windows(session).values()
    assert (window.caster_id, window.reactor_id) == (mover, observer.id)
    fall_id = window.cast_state['fall_snapshot']['event']['id']
    original_request = movement_frame(combat, mover, 0)['request']
    assert original_request['expected_turn_token'] == command['expected_turn_token']
    guest_view = await native(client, url, '', guest)
    first_prompt = guest_view['turn_states'][observer.id]['pending_spell_reaction']
    first = choice(observer, combat, first_prompt, spell_slot_level=3)
    await native(client, url, '/reaction', host, first, status=403)
    assert await native(client, url, '/ai-turn', host, command) == opening
    assert rolls == before

    first_reply = await native(client, url, '/reaction', guest, first)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(observer)
    assert first_reply['reaction_effect']['outcome'] == 'countered'
    assert observer.spell_slots == {'3rd': 0}
    if ending in {'decline', 'counterspell'}:
        assert first_reply['pending_movement'] and first_reply['pending_counterspell'], (
            combat.entity_positions[mover], rolls[len(before):])
        assert not first_reply.get('reaction_prompt')
        await assert_fallen_mover(db_session, session, combat, mover, protected=False, self_cast=True, waiting=True)
        assert_ally(session, combat, ally, slots(0, 0), reacted=True)
        followup, = windows(session).values()
        assert (followup.caster_id, followup.reactor_id) == (ally, backup_observer.id)
        assert followup.cast_state['fall_snapshot']['event']['id'] == fall_id
        assert followup.turn_token == command['expected_turn_token'] == turn_token(combat)
        assert movement_frame(combat, mover, 0)['request'] == original_request
        host_view = await native(client, url, '', host)
        guest_view = await native(client, url, '', guest)
        second_prompt = host_view['turn_states'][backup_observer.id]['pending_spell_reaction']
        assert second_prompt['pending_reaction_id'] == followup.reaction_id
        assert not guest_view['turn_states'][backup_observer.id].get('pending_spell_reaction')
        waiting = await native(client, url, '/ai-turn', host, command)
        assert waiting['reaction_prompt']['pending_reaction_id'] == followup.reaction_id
        assert await native(client, url, '/reaction', guest, first) == first_reply
        second = choice(backup_observer, combat, second_prompt, ending,
            **({'spell_slot_level': 3} if ending == 'counterspell' else {}))
        await native(client, url, '/reaction', guest, second, status=403)
        await native(client, url, '/reaction', host, {**second, 'target_id': mover}, status=409)
        await db_session.refresh(backup_observer)
        assert backup_observer.spell_slots == {'3rd': 1} and rolls == before
        second_reply = await native(client, url, '/reaction', host, second)
        assert second_reply['reaction_effect']['outcome'] == ('resolved' if ending == 'decline' else 'countered')
        assert second_reply['reaction_effect']['caster_id'] == ally
        await db_session.refresh(combat)
        assert bool(get_turn_state(combat, backup_observer.id).get('reaction_used')) is (ending == 'counterspell')

    protected = ending in {'automatic', 'decline'}
    await assert_fallen_mover(db_session, session, combat, mover, protected=protected, self_cast=True)
    assert_ally(session, combat, ally, slots(0, 0), reacted=bool(backup_slots))
    assert combat.entity_positions[ally] == point
    assert turn_token(combat) == command['expected_turn_token']
    assert rolls == before + ([] if protected else ACTUAL_FALL_DICE)
    assert list(queues[6]) == ([3, 4] if protected else [])
    assert not windows(session)
    final = await native(client, url, '/ai-turn', host, command)
    assert_stopped_move(final, mover, 20 if protected else 0)
    await db_session.refresh(combat)
    assert turn_token(combat) != command['expected_turn_token']
    first_replay = await native(client, url, '/reaction', guest, first)
    assert not first_replay.get('pending_counterspell') and not first_replay.get('pending_movement')
    assert first_replay['reaction_effect']['outcome'] == 'countered'
    if ending in {'decline', 'counterspell'}:
        await db_session.refresh(backup_observer)
        assert backup_observer.spell_slots == {'3rd': int(ending == 'decline')}
        assert await native(client, url, '/reaction', host, second) == second_reply
    else:
        assert first_replay == first_reply
    assert await native(client, url, '/ai-turn', host, command) == final
    plan.assert_awaited_once()
