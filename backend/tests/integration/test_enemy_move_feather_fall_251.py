"""Native enemy AI movement through its own authored drop and Feather Fall."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_ai_move_continuation_service import ai_move_fall_receipt_key
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_ai_move_feather_fall_248 import set_ai_carrier
from tests.integration.test_feather_fall_grapple_clock_249 import update_sole_ledge
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import fall_choice
from tests.integration.test_voluntary_drag_feather_fall_247 import (
    ACTUAL_FALL_DICE, native, prepare_voluntary_drag,
)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True),
]
LEDGE = {'x': 4, 'y': 6, 'z': 20}


def enemy(session, actor_id):
    return next(row for row in session.game_state['enemies'] if row['id'] == actor_id)


async def hostile_ledge(db, battle, monkeypatch, *, restriction=None, observer=False, height=20):
    _, session, combat, _, guest_character, caster, passenger, _, _, _, _ = battle
    await prepare_voluntary_drag(db, battle, 'passenger')
    await update_sole_ledge(db, session, combat, y=6, height=height, label='Hostile caster ledge')
    actor_id, command, plan = await set_ai_carrier(db, battle, monkeypatch, 'disengage', enemy=True)
    passenger.conditions, passenger.condition_durations = [], {}
    caster.known_spells = ['Counterspell'] if observer else []
    caster.prepared_spells = list(caster.known_spells)
    caster.spell_slots = {'3rd': 1} if observer else {}
    if observer:
        set_character_control(session, caster, user_id=guest_character.user_id)
    world = deepcopy(session.game_state)
    actor = next(row for row in world['enemies'] if row['id'] == actor_id)
    actor.update(char_class='Wizard', level=5, known_spells=['Feather Fall'],
        prepared_spells=[] if restriction == 'unprepared' else ['Feather Fall'],
        spell_slots={'1st': 0 if restriction == 'exhausted' else 1, '2nd': 0 if restriction == 'exhausted' else 1},
        equipment={} if restriction == 'missing-material' else {'gear': ['Small Feather']})
    if restriction == 'no-spell':
        actor['known_spells'] = actor['prepared_spells'] = []
    session.game_state = world
    if height != 20:
        combat.entity_positions = {key: {**point, 'z': height} for key, point in combat.entity_positions.items()}
    combat.turn_states = {**combat.turn_states, actor_id: {
        **combat.turn_states[actor_id], 'reaction_used': restriction == 'spent-reaction',
    }}
    await db.commit()
    return f'/game/combat/{session.id}', actor_id, command, plan


async def assert_paid_move(db, combat, actor_id, *, reaction_used, pending):
    await db.refresh(combat)
    state = get_turn_state(combat, actor_id)
    assert state['action_used'] and state['disengaged'] and state['movement_used'] == 1
    assert bool(state.get('reaction_used')) is reaction_used
    assert bool(movement_frame(combat, actor_id, 0)) is pending


@pytest.mark.parametrize('restriction', [
    None, 'exhausted', 'missing-material', 'unprepared', 'spent-reaction', 'no-spell',
], ids=['prepared', 'exhausted', 'missing-material', 'unprepared', 'spent-reaction', 'no-spell'])
async def test_hostile_own_feather_fall_checks_actual_casting_costs(
        client, db_session, authored_reaction_drop, monkeypatch, restriction):
    battle = authored_reaction_drop
    _, session, combat, _, _, _, _, host, _, queues, rolls = battle
    protected = restriction is None
    url, actor_id, command, plan = await hostile_ledge(db_session, battle, monkeypatch,
        restriction=restriction, height=80 if protected else 20)
    prior_dice, start_tick, start_round = list(rolls), world_tick(session), combat.round_number
    dice = ACTUAL_FALL_DICE * (4 if protected else 1)
    queues[6].extend(value for _, value in dice)

    result = await native(client, url, '/ai-turn', host, command)
    await db_session.refresh(session)
    actor = enemy(session, actor_id)
    assert result['entity_positions'][actor_id] == {**LEDGE, 'z': 20 if protected else 0}, (
        result['entity_positions'][actor_id], actor['hp_current'], actor['spell_slots'], rolls[len(prior_dice):])
    assert not result.get('pending_movement') and not result.get('pending_counterspell')
    assert result['round_number'] == start_round + 1 and world_tick(session) == start_tick + 1
    assert actor['hp_current'] == (100 if protected else 93)
    assert ('prone' in actor.get('conditions', [])) is not protected
    assert actor['spell_slots'] == {'1st': int(restriction not in {None, 'exhausted'}),
        '2nd': int(restriction != 'exhausted')}
    await assert_paid_move(db_session, combat, actor_id,
        reaction_used=protected or restriction == 'spent-reaction', pending=False)
    assert await native(client, url, '/ai-turn', host, command) == result
    plan.assert_awaited_once()
    assert rolls == prior_dice + ([] if protected else dice)
    assert list(queues[6]) == ([value for _, value in dice] if protected else [])


@pytest.mark.parametrize('answer', ['decline', 'counterspell'])
async def test_enemy_feather_fall_preserves_paid_move_and_cross_operator_counterspell(
        client, db_session, authored_reaction_drop, monkeypatch, answer):
    battle = authored_reaction_drop
    _, session, combat, hero, _, observer, _, host, guest, queues, rolls = battle
    url, actor_id, command, plan = await hostile_ledge(db_session, battle, monkeypatch, observer=True)
    countered = answer == 'counterspell'
    prior_dice = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    initial = await native(client, url, '/ai-turn', host, command)
    assert initial['pending_movement'] and initial['pending_counterspell']
    assert initial['entity_positions'][actor_id] == LEDGE and not initial.get('reaction_prompt')
    await assert_paid_move(db_session, combat, actor_id, reaction_used=True, pending=True)
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert enemy(session, actor_id)['hp_current'] == 100 and enemy(session, actor_id)['spell_slots'] == {
        '1st': 0, '2nd': 1}
    assert observer.spell_slots == {'3rd': 1} and rolls == prior_dice
    assert not (await native(client, url, '', host))['turn_states'].get(observer.id, {}).get(
        'pending_spell_reaction')
    prompt = (await native(client, url, '', guest))['turn_states'][observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == actor_id and prompt['move_feather_fall_counterspell']
    assert prompt['spell_name'] == '羽落术'
    response = choice(observer, combat, prompt, answer, **({'spell_slot_level': 3} if countered else {}))
    await native(client, url, '/reaction', host, response, status=403)
    await native(client, url, '/reaction', guest, {**response, 'target_id': hero.id}, status=409)
    assert await native(client, url, '/ai-turn', host, command) == initial

    if countered:
        await db_session.refresh(session)
        key = ai_move_fall_receipt_key(combat.id, command['expected_turn_token'])
        game = read_gameplay_state(session)
        original = game.adjudication.combat_commands[key].fingerprint
        game.adjudication.combat_commands[key].fingerprint = 'f' * 64
        write_gameplay_state(session, game)
        await db_session.commit()
        await native(client, url, '/reaction', guest, response, status=409)
        await db_session.refresh(session)
        await db_session.refresh(observer)
        assert enemy(session, actor_id)['hp_current'] == 100
        assert observer.spell_slots == {'3rd': 1} and rolls == prior_dice
        game = read_gameplay_state(session)
        game.adjudication.combat_commands[key].fingerprint = original
        write_gameplay_state(session, game)
        await db_session.commit()

    resolved = await native(client, url, '/reaction', guest, response)
    assert resolved['entity_positions'][actor_id] == {**LEDGE, 'z': 0 if countered else 20}
    assert not resolved.get('pending_counterspell') and not resolved.get('pending_movement')
    assert await native(client, url, '/reaction', guest, response) == resolved
    terminal = await native(client, url, '/ai-turn', host, command)
    assert not terminal.get('pending_movement') and not terminal.get('pending_counterspell')
    assert terminal['movement_stop']['reason'] == 'fall'
    assert terminal['entity_positions'][actor_id] == {**LEDGE, 'z': 0}
    assert terminal['round_number'] == initial['round_number'] + 1
    assert await native(client, url, '/ai-turn', host, command) == terminal
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert enemy(session, actor_id)['spell_slots'] == {'1st': 0, '2nd': 1}
    assert enemy(session, actor_id)['hp_current'] == (93 if countered else 100)
    assert observer.spell_slots == {'3rd': 0 if countered else 1}
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    await assert_paid_move(db_session, combat, actor_id, reaction_used=True, pending=False)
    plan.assert_awaited_once()
    assert rolls == prior_dice + (ACTUAL_FALL_DICE if countered else [])
    assert list(queues[6]) == ([] if countered else [value for _, value in ACTUAL_FALL_DICE])


async def test_enemy_feather_fall_survives_a_second_enemy_counterspell(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    from services.ws_manager import ws_manager

    _, session, combat, hero, guest_character, observer, passenger, host, guest, queues, rolls = battle
    host_id, guest_id = session.host_user_id, guest_character.user_id
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_id, guest_id]))
    url, actor_id, command, plan = await hostile_ledge(db_session, battle, monkeypatch, observer=True)
    hero.char_class, hero.level, hero.equipment = 'Wizard', 5, {}
    hero.known_spells = hero.prepared_spells = ['Counterspell']
    hero.spell_slots = {'3rd': 1}
    guard = {'id': 'ledge-counter-guard', 'name': 'Ledge counter guard', 'hp_current': 100,
        'char_class': 'Wizard', 'level': 5, 'equipment': {}, 'known_spells': ['Counterspell'],
        'prepared_spells': ['Counterspell'], 'spell_slots': {'3rd': 1}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, guard['id']: {'x': 7, 'y': 7, 'z': 20}}
    by_id = {row['character_id']: row for row in combat.turn_order}
    guard_row = {'character_id': guard['id'], 'name': guard['name'],
        'initiative': 17, 'is_enemy': True, 'is_player': False}
    combat.turn_order = [by_id[hero.id], guard_row, by_id[observer.id], by_id[actor_id], by_id[passenger.id]]
    combat.current_turn_index = 3
    command['expected_turn_token'] = turn_token(combat)
    await db_session.commit()
    prior_dice = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)
    initial = await native(client, url, '/ai-turn', host, command)
    assert initial.get('pending_counterspell') and initial['entity_positions'][actor_id] == LEDGE
    prompt = (await native(client, url, '', host))['turn_states'][hero.id]['pending_spell_reaction']
    assert prompt['spell_name'] == '羽落术' and prompt['caster_id'] == actor_id
    counter = choice(hero, combat, prompt, 'counterspell', spell_slot_level=3)

    waiting = await native(client, url, '/reaction', host, counter)
    assert waiting['pending_counterspell'] and waiting['pending_movement'] and not waiting.get('reaction_prompt')
    assert (await native(client, url, '/ai-turn', host, command))['pending_counterspell']
    assert await native(client, url, '/reaction', host, counter) == waiting
    await db_session.refresh(session)
    await db_session.refresh(hero)
    await db_session.refresh(observer)
    assert enemy(session, actor_id)['hp_current'] == 100
    assert enemy(session, guard['id'])['spell_slots'] == {'3rd': 0}
    assert hero.spell_slots == {'3rd': 0} and observer.spell_slots == {'3rd': 1}
    assert rolls == prior_dice

    reply = (await native(client, url, '', guest))['turn_states'][observer.id]['pending_spell_reaction']
    assert reply['caster_id'] == guard['id'] and reply['spell_name'] == '反制法术'
    decline = choice(observer, combat, reply, 'decline')
    await native(client, url, '/reaction', host, decline, status=403)
    still_waiting = await native(client, url, '/reaction', guest, decline)
    assert still_waiting['pending_counterspell'] and still_waiting['pending_movement']
    sent_before_replay = sent.await_count
    assert await native(client, url, '/reaction', guest, decline) == still_waiting
    assert sent.await_count == sent_before_replay
    final_prompt = (await native(client, url, '', guest))['turn_states'][observer.id]['pending_spell_reaction']
    assert final_prompt['caster_id'] == actor_id and final_prompt['spell_name'] == '羽落术'
    first_choice_id = reply['pending_reaction_id']
    current_choice_id = final_prompt['pending_reaction_id']
    assert first_choice_id != current_choice_id
    assert still_waiting['pending_reaction_id'] == first_choice_id
    assert still_waiting['reaction_prompt']['pending_reaction_id'] == current_choice_id
    assert still_waiting['turn_state']['pending_spell_reaction']['pending_reaction_id'] == current_choice_id
    host_replay = await native(client, url, '/reaction', host, counter)
    assert host_replay['pending_counterspell'] and host_replay.get('reaction_prompt') is None
    host_board = await native(client, url, '', host)
    assert current_choice_id not in repr((host_replay, host_board))
    events = [(uid, payload) for _, uid, payload in (call.args for call in sent.await_args_list)]
    assert any(current_choice_id in repr(payload) for uid, payload in events if uid == guest_id)
    assert all(current_choice_id not in repr(payload) for uid, payload in events if uid == host_id)
    assert all(marker not in repr((still_waiting, host_replay, events))
        for marker in ('_turn_state_owner_id', '_caster_turn_state_owner_id', 'cast_state'))
    own_spell_decline = choice(observer, combat, final_prompt, 'decline')
    terminal = await native(client, url, '/reaction', guest, own_spell_decline)
    assert not terminal.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, own_spell_decline) == terminal
    earlier_decline = await native(client, url, '/reaction', guest, decline)
    assert not earlier_decline.get('pending_counterspell')
    assert current_choice_id not in repr(earlier_decline)
    assert (earlier_decline.get('turn_state') or {}).get('pending_spell_reaction') is None
    assert await native(client, url, '/reaction', guest, decline) == earlier_decline
    completed_counter = await native(client, url, '/reaction', host, counter)
    assert not completed_counter.get('pending_counterspell')
    assert await native(client, url, '/reaction', host, counter) == completed_counter
    complete = await native(client, url, '/ai-turn', host, command)
    assert complete['entity_positions'][actor_id] == LEDGE and not complete.get('pending_movement')
    assert await native(client, url, '/ai-turn', host, command) == complete
    await assert_paid_move(db_session, combat, actor_id, reaction_used=True, pending=False)
    await db_session.refresh(session)
    await db_session.refresh(observer)
    assert enemy(session, actor_id)['hp_current'] == 100 and enemy(session, actor_id)['spell_slots'] == {
        '1st': 0, '2nd': 1}
    assert enemy(session, guard['id'])['spell_slots'] == {'3rd': 0}
    assert observer.spell_slots == {'3rd': 1} and rolls == prior_dice
    plan.assert_awaited_once()


async def test_party_can_protect_the_original_fall_after_enemy_feather_fall_is_countered(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, hero, _, observer, _, host, guest, queues, rolls = battle
    url, actor_id, command, plan = await hostile_ledge(db_session, battle, monkeypatch, observer=True)
    hero.char_class, hero.level, hero.equipment = 'Wizard', 5, {'gear': ['Small Feather']}
    hero.known_spells = hero.prepared_spells = ['Feather Fall']
    hero.spell_slots = {'1st': 1}
    await db_session.commit()
    prior_dice = list(rolls)
    queues[6].extend(value for _, value in ACTUAL_FALL_DICE)

    initial = await native(client, url, '/ai-turn', host, command)
    assert initial.get('pending_counterspell') and initial['entity_positions'][actor_id] == LEDGE
    prompt = (await native(client, url, '', guest))['turn_states'][observer.id]['pending_spell_reaction']
    counter = choice(observer, combat, prompt, 'counterspell', spell_slot_level=3)
    countered = await native(client, url, '/reaction', guest, counter)
    assert countered['pending_movement'] and not countered.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, counter) == countered
    waiting = await native(client, url, '/ai-turn', host, command)
    assert waiting['pending_movement'] and waiting['entity_positions'][actor_id] == LEDGE
    assert rolls == prior_dice

    fall = (await native(client, url, '', host))['turn_states'][hero.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage' and fall['target_id'] == actor_id
    rescue = fall_choice(hero, combat, fall)
    result = await native(client, url, '/reaction', host, rescue)
    assert not result.get('pending_movement') and result['entity_positions'][actor_id] == LEDGE
    assert await native(client, url, '/reaction', host, rescue) == result
    completed_counter = await native(client, url, '/reaction', guest, counter)
    assert not completed_counter.get('pending_movement') and not completed_counter.get('pending_counterspell')
    assert await native(client, url, '/reaction', guest, counter) == completed_counter
    final = await native(client, url, '/ai-turn', host, command)
    assert not final.get('pending_movement') and final['entity_positions'][actor_id] == {**LEDGE, 'z': 0}
    assert await native(client, url, '/ai-turn', host, command) == final
    await assert_paid_move(db_session, combat, actor_id, reaction_used=True, pending=False)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    await db_session.refresh(observer)
    assert observer.spell_slots == {'3rd': 0} and hero.spell_slots == {'1st': 0}
    assert enemy(session, actor_id)['spell_slots'] == {'1st': 0, '2nd': 1}
    assert enemy(session, actor_id)['hp_current'] == 100 and rolls == prior_dice
    plan.assert_awaited_once()
