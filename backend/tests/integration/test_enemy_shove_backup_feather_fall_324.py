"""A paid Shove keeps the same fall open for a second hostile Feather Fall."""
import pytest

from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_ally_shove_feather_fall_270 import assert_rescuer, prepare_rescuers
from tests.integration.test_enemy_shove_feather_fall_252 import (
    LEDGE, SHOVE, _assert_shove, _command, _enemy, _same_contest,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import persisted
from tests.integration.test_shove_feather_fall_172 import authored_shove_drop, public_only, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native

pytestmark = [pytest.mark.integration, pytest.mark.parametrize('authored_shove_drop', ['no_caster'], indirect=True)]


@pytest.mark.parametrize('mode', ['no-backup', 'unopposed-backup', 'allow-backup', 'counter-backup'])
async def test_shove_preserves_the_fall_for_the_next_npc_feather_fall(
        client, db_session, authored_shove_drop, mode):
    battle = authored_shove_drop
    _, session, combat, hero, ward, host, guest, queues, rolls, contest, _ = battle
    second_observer = mode in {'allow-backup', 'counter-backup'}
    backup_slots = (0, int(mode != 'no-backup'))
    if second_observer:
        target_id, (first_id, backup_id) = await prepare_rescuers(db_session, battle,
            {'offset': (5, 0), 'slots': (1, 0)}, {'offset': (-1, 0), 'slots': backup_slots}, counter=True)
        hero.subclass, hero.level = 'Eldritch Knight', 13
        hero.known_spells = hero.prepared_spells = ['Counterspell']
        hero.spell_slots = {'3rd': 1}
        combat.grid_data = {**combat.grid_data, '7_6': 'wall', '7_4': 'wall'}
        await db_session.commit()
        target_slots = {'1st': 0, '2nd': 0}
    else:
        target_id, (backup_id,) = await prepare_rescuers(db_session, battle,
            {'slots': backup_slots}, self_cast=True, counter=True)
        first_id = target_id
        target_slots = {'1st': 0, '2nd': 1}

    url, command = f'/game/combat/{session.id}', _command(combat, target_id)
    original_dice = list(rolls) + [(20, value) for value in contest]
    opened = await native(client, url, SHOVE, host, command)
    assert opened['pending_counterspell'] and not opened.get('reaction_prompt'), opened
    waiting = await _assert_shove(db_session, battle, target_id, protected=True, slots=target_slots,
        reaction_used=not second_observer, pending=True)
    assert_rescuer(session, combat, backup_id, expected_slots=backup_slots, reacted=False)
    first_window, = windows(session).values()
    assert (first_window.caster_id, first_window.reactor_id) == (first_id, ward.id)
    prompt = (await native(client, url, '', guest))['turn_states'][ward.id]['pending_spell_reaction']
    assert prompt['spell_level'] == 1 and prompt['caster_id'] == first_id
    assert not (await native(client, url, '', host))['turn_states'].get(ward.id, {}).get('pending_spell_reaction')
    first = choice(ward, combat, prompt, spell_slot_level=3)
    await native(client, url, '/reaction', host, first, status=403)
    assert await native(client, url, SHOVE, host, command) == opened
    assert await persisted(db_session, session, combat, hero, ward) == waiting and rolls == original_dice

    first_answer = await native(client, url, '/reaction', guest, first)
    assert first_answer['reaction_effect']['outcome'] == 'countered'
    second = second_answer = None
    if second_observer:
        assert first_answer['pending_counterspell'] and not first_answer.get('reaction_prompt'), (
            first_answer.get('target_state'), rolls)
        waiting = await _assert_shove(db_session, battle, target_id, protected=True,
            slots=target_slots, reaction_used=False, pending=True)
        assert_rescuer(session, combat, first_id, expected_slots=(0, 0), reacted=True)
        assert_rescuer(session, combat, backup_id, expected_slots=(0, 0), reacted=True)
        backup_window, = windows(session).values()
        assert backup_window.pending_spell_id != first_window.pending_spell_id
        assert backup_window.cast_state['fall_snapshot']['event'] == first_window.cast_state['fall_snapshot']['event']
        assert (backup_window.caster_id, backup_window.reactor_id) == (backup_id, hero.id)
        root_wait = await native(client, url, SHOVE, host, command)
        _same_contest(opened, root_wait)
        assert root_wait['entity_positions'][target_id] == LEDGE
        assert not (await native(client, url, '', guest))['turn_states'].get(hero.id, {}).get('pending_spell_reaction')
        next_prompt = (await native(client, url, '', host))['turn_states'][hero.id]['pending_spell_reaction']
        assert (next_prompt['caster_id'], next_prompt['spell_level']) == (backup_id, 2)
        assert next_prompt['pending_reaction_id'] != prompt['pending_reaction_id']
        second = choice(hero, combat, next_prompt, 'counterspell' if mode == 'counter-backup' else 'decline',
            **({'spell_slot_level': 3} if mode == 'counter-backup' else {}))
        await native(client, url, '/reaction', guest, second, status=403)
        await native(client, url, '/reaction', host, {**second, 'target_id': first_id}, status=409)
        assert await native(client, url, '/reaction', guest, first) == first_answer
        assert await persisted(db_session, session, combat, hero, ward) == waiting and rolls == original_dice
        second_answer = await native(client, url, '/reaction', host, second)
        assert second_answer['reaction_effect']['outcome'] == (
            'countered' if mode == 'counter-backup' else 'resolved')

    protected = mode in {'unopposed-backup', 'allow-backup'}
    terminal = await _assert_shove(db_session, battle, target_id, protected=protected, slots=target_slots,
        reaction_used=not second_observer)
    assert_rescuer(session, combat, backup_id, expected_slots=(0, 0), reacted=mode != 'no-backup')
    assert ward.spell_slots == {'3rd': 0} and get_turn_state(combat, ward.id)['reaction_used']
    if second_observer:
        assert hero.spell_slots == {'3rd': int(mode != 'counter-backup')}
    final = await native(client, url, SHOVE, host, command)
    _same_contest(opened, final)
    assert not final.get('pending_counterspell') and not final.get('reaction_prompt')
    if protected:
        assert final['reaction_effect']['caster_id'] == backup_id
        assert final['reaction_effect']['slot_level_number'] == 2
    for response in (opened, first_answer, final, second_answer):
        public_only(response)
    replay = await native(client, url, '/reaction', guest, first)
    assert not replay.get('pending_counterspell') and not replay.get('reaction_prompt')
    assert replay['reaction_effect']['outcome'] == 'countered'
    if second:
        assert await native(client, url, '/reaction', host, second) == second_answer
    assert await native(client, url, SHOVE, host, command) == final
    assert await persisted(db_session, session, combat, hero, ward) == terminal
    assert rolls == original_dice + ([] if protected else ACTUAL_FALL_DICE)
    assert list(queues[6]) == ([3, 4] if protected else [])
