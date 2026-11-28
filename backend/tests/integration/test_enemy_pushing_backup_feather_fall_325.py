"""Keep a paid weapon push suspended for a new eligible Feather Fall caster."""

from copy import deepcopy
from uuid import uuid4

import pytest

from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows
from tests.integration.test_ai_pushing_feather_fall_175 import ai_ledge  # noqa: F401
from tests.integration.test_enemy_ai_pushing_feather_fall_268 import assert_ai_replay, assert_paid_push
from tests.integration.test_enemy_ally_pushing_feather_fall_269 import (
    add_enemy_rescuers, assert_paid_fall, assert_rescuer,
)
from tests.integration.test_enemy_pushing_feather_fall_253 import (
    LEDGE, ORIGINAL_DICE, _assert_damage, _assert_push, _enemy, _prepare, _push,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_pushing_feather_fall_171 import authored_push_drop, persisted, upload_env  # noqa: F401
from tests.integration.test_voluntary_drag_feather_fall_247 import ACTUAL_FALL_DICE, native


pytestmark = pytest.mark.integration


@pytest.mark.parametrize('authored_push_drop', ['counter_counter'], indirect=True)
@pytest.mark.parametrize('ending', ['automatic', 'no-slot', 'decline', 'counterspell', 'automatic-first'])
async def test_paid_player_push_accepts_npc_backup_feather_fall(
        client, db_session, authored_push_drop, ending):
    fixture = authored_push_drop
    _, session, combat, hero, observer, host, guest, dice, rolls, alternate_observer = fixture
    further_choice = ending in {'decline', 'counterspell'}
    identity, _ = await _prepare(db_session, fixture, counter=True,
        helper_spell='Counterspell' if further_choice else None)
    if not further_choice:
        alternate_observer.known_spells = alternate_observer.prepared_spells = []
        alternate_observer.spell_slots = {}
    else:
        # Hide only the falling caster from the second observer. Both the
        # backup caster and their line to the falling creature remain clear.
        combat.grid_data = {**combat.grid_data, '3_9': 'wall'}
        combat.entity_positions = {
            **combat.entity_positions, alternate_observer.id: {'x': 1, 'y': 11, 'z': 20}}
    if ending == 'automatic-first':
        set_character_control(session, observer, user_id=None, policy='automatic')

    backup = str(uuid4())
    backup_point = {'x': 7, 'y': 8, 'z': 20}
    backup_slots = int(ending != 'no-slot')
    world = deepcopy(session.game_state)
    world['enemies'].append({**deepcopy(_enemy(session, identity)), 'id': backup, 'name': 'Backup ledge wizard',
        'spell_slots': {'1st': 0, '2nd': backup_slots}})
    session.game_state = world
    combat.entity_positions = {**combat.entity_positions, backup: backup_point}
    combat.turn_order = [*combat.turn_order,
        {'character_id': backup, 'name': 'Backup ledge wizard', 'initiative': 0, 'is_enemy': True}]
    await db_session.commit()
    before = len(rolls)
    dice[6].extend(value for _, value in ACTUAL_FALL_DICE)
    token = turn_token(combat)

    url, damage, original = await _push(client, fixture, identity, distance=15)
    if ending != 'automatic-first':
        assert original['pending_pushing'] and original['pending_counterspell'] and not original.get('reaction_prompt')
        waiting = await _assert_push(db_session, fixture, identity, position=LEDGE, hp=89,
            slots={'1st': 0, '2nd': 1}, reaction_used=True, pending=True)
        assert sorted(rolls[before:]) == sorted(ORIGINAL_DICE)
        assert _enemy(session, backup)['spell_slots']['2nd'] == backup_slots
        window, = windows(session).values()
        assert (window.caster_id, window.reactor_id) == (identity, observer.id)
        event_id = window.cast_state['fall_snapshot']['event']['id']
        guest_view = await native(client, url, '', guest)
        prompt = guest_view['turn_states'][observer.id]['pending_spell_reaction']
        first = choice(observer, combat, prompt, spell_slot_level=3)
        await native(client, url, '/reaction', host, first, status=403)
        assert await native(client, url, '/damage-roll', host, damage) == original
        assert await persisted(db_session, session, combat, hero, observer) == waiting
        first_reply = await native(client, url, '/reaction', guest, first)
        await persisted(db_session, session, combat, hero, observer)
        assert first_reply['reaction_effect']['outcome'] == 'countered'
        if further_choice:
            assert first_reply['pending_counterspell'] and first_reply['pending_pushing'], (
                combat.entity_positions[identity], _enemy(session, identity)['hp_current'], rolls[before:])
            assert not first_reply.get('reaction_prompt')
            await _assert_push(db_session, fixture, identity, position=LEDGE, hp=89,
                slots={'1st': 0, '2nd': 1}, reaction_used=True, pending=True)
            next_window, = windows(session).values()
            assert (next_window.caster_id, next_window.reactor_id) == (backup, alternate_observer.id)
            assert next_window.cast_state['fall_snapshot']['event']['id'] == event_id
            assert next_window.pending_snapshot['pending_attack_id'] == damage['pending_attack_id']
            assert next_window.turn_token == token
            host_view = await native(client, url, '', host)
            guest_view = await native(client, url, '', guest)
            prompt = host_view['turn_states'][alternate_observer.id]['pending_spell_reaction']
            assert prompt['pending_reaction_id'] == next_window.reaction_id
            assert not guest_view['turn_states'][alternate_observer.id].get('pending_spell_reaction')
            second = choice(alternate_observer, combat, prompt, ending,
                **({'spell_slot_level': 3} if ending == 'counterspell' else {}))
            await native(client, url, '/reaction', guest, second, status=403)
            await native(client, url, '/reaction', host, {**second, 'target_id': hero.id}, status=409)
            assert await native(client, url, '/reaction', guest, first) == first_reply
            continued = await native(client, url, '/damage-roll', host, damage)
            assert continued['reaction_prompt']['pending_reaction_id'] == next_window.reaction_id
            _assert_damage(original, continued)
            assert sorted(rolls[before:]) == sorted(ORIGINAL_DICE)
            second_reply = await native(client, url, '/reaction', host, second)
            assert second_reply['reaction_effect']['outcome'] == ('resolved' if ending == 'decline' else 'countered')
            assert second_reply['reaction_effect']['caster_id'] == backup
            await db_session.refresh(alternate_observer)
            assert alternate_observer.spell_slots == {'3rd': int(ending == 'decline')}

    protected = ending in {'automatic', 'decline', 'automatic-first'}
    hp = 89 if protected else 82
    point = {**LEDGE, 'z': 20 if protected else 0}
    terminal = await _assert_push(db_session, fixture, identity, position=point,
        hp=hp, slots={'1st': 0, '2nd': 1}, reaction_used=True, protected=protected)
    assert _enemy(session, backup)['spell_slots'] == {'1st': 0, '2nd': 0}
    assert bool(get_turn_state(combat, backup).get('reaction_used')) is bool(backup_slots)
    assert combat.entity_positions[backup] == backup_point and turn_token(combat) == token
    assert observer.spell_slots == {'3rd': 0}
    assert get_turn_state(combat, observer.id)['reaction_used']
    final = await native(client, url, '/damage-roll', host, damage)
    assert final['target_new_hp'] == hp and not final['pending_pushing'] and not final.get('pending_counterspell')
    assert final['maneuver_effect']['requested_distance_ft'] == 15
    _assert_damage(original, final)
    hazard, = final['maneuver_effect']['hazards']
    outcome = hazard['feather_fall']
    assert outcome['caster_id'] == (identity if ending == 'no-slot' else backup)
    assert outcome['outcome'] == ('resolved' if protected else 'countered')
    assert outcome['target_ids'] == [identity]
    if ending != 'automatic-first':
        await native(client, url, '/damage-roll', guest, damage, status=403)
        first_replay = await native(client, url, '/reaction', guest, first)
        assert not first_replay['pending_pushing'] and not first_replay.get('pending_counterspell')
        assert first_replay['reaction_effect']['outcome'] == 'countered'
        if further_choice:
            assert await native(client, url, '/reaction', host, second) == second_reply
        else:
            assert first_replay == first_reply
    assert await native(client, url, '/damage-roll', host, damage) == final
    assert await persisted(db_session, session, combat, hero, observer) == terminal
    assert not windows(session)
    assert sorted(rolls[before:]) == sorted(ORIGINAL_DICE + ([] if protected else ACTUAL_FALL_DICE))
    assert list(dice[6]) == ([3, 4] if protected else [])


@pytest.mark.parametrize('ai_ledge', ['no_caster'], indirect=True)
@pytest.mark.parametrize('automatic_counter', [False, True], ids=['human-counter', 'automatic-counter'])
async def test_paid_ai_push_keeps_the_original_turn_after_npc_backup_feather_fall(
        client, db_session, ai_ledge, automatic_counter):
    _, session, combat, fighter, observer, _, host, guest, target, _, _, _ = ai_ledge
    url, command, start_dice, (backup,) = await add_enemy_rescuers(db_session, ai_ledge,
        {'slots': (0, 1)}, observer=True, target_slots=(1, 1))
    if automatic_counter:
        set_character_control(session, observer, user_id=None, policy='automatic')
        await db_session.commit()

    opened = await native(client, url, '/ai-turn', host, command)
    await persisted(db_session, session, combat, fighter, observer)
    assert_paid_push(ai_ledge, opened)
    if not automatic_counter:
        assert opened['pending_pushing'] and opened['pending_counterspell'] and not opened.get('reaction_prompt')
        assert_paid_fall(ai_ledge, start_dice, landed=False, target_slots=(0, 1), self_cast=True, waiting=True)
        prompt = (await native(client, url, '', guest))['turn_states'][observer.id]['pending_spell_reaction']
        assert prompt['caster_id'] == target
        reply_command = choice(observer, combat, prompt, spell_slot_level=3)
        assert await native(client, url, '/ai-turn', host, command) == opened
        reply = await native(client, url, '/reaction', guest, reply_command)
        assert reply['ai_turn_resumable'] and not reply.get('pending_counterspell')
        assert reply['reaction_effect']['outcome'] == 'countered'
        await persisted(db_session, session, combat, fighter, observer)
        assert_paid_fall(ai_ledge, start_dice, landed=False, target_slots=(0, 1), self_cast=True)
        final = await native(client, url, '/ai-turn', host, command)
        assert await native(client, url, '/reaction', guest, reply_command) == reply
    else:
        final = opened

    await persisted(db_session, session, combat, fighter, observer)
    assert_paid_push(ai_ledge, final)
    assert_paid_fall(ai_ledge, start_dice, landed=False, target_slots=(0, 1), self_cast=True)
    assert_rescuer(ai_ledge, backup, slots=(0, 0), reacted=True)
    assert observer.spell_slots == {'3rd': 0}
    assert final['target_new_hp'] == 18
    assert not final.get('pending_pushing') and not final.get('pending_counterspell') and not windows(session)
    hazard, = final['maneuver_effect']['hazards']
    assert hazard['feather_fall']['caster_id'] == backup
    await assert_ai_replay(client, db_session, ai_ledge, url, command, final)
