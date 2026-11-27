"""Exercise an enemy's Feather Fall during a human Ready Thunderwave."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import is_falling_under_protection
from services.combat_turn_state_service import get_turn_state
from tests.integration.test_authored_module_import import auth
from tests.integration.test_enemy_thunderwave_feather_fall_256 import (
    FALL_DICE, FALL_ENTRY, WAVE_DICE, _original_wave, _prepare, _state,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, persisted, replay_exact, rows_by_id, thunder_ledge, upload_env,
)
from tests.integration.test_thunderwave_sequential_falls_245 import (
    SECOND_EDGE, SECOND_ORIGIN, second_authored_drop,
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]
MOVE_ENTRY = {'x': 2, 'y': 3, 'z': 20}
MOVE_END = {'x': 2, 'y': 2, 'z': 20}


async def _request(client, battle, path, headers, payload=None, *, status=200):
    if payload is None:
        response = await client.get(battle.url + path, headers=headers)
    else:
        response = await client.post(battle.url + path, headers=headers, json=payload)
    assert response.status_code == status, response.text
    result = response.json()
    if status == 200:
        assert_public_response(result)
    return result


async def _ready_wave(client, db, battle, combat_turn_intent):
    mover = User(id=str(uuid4()), username='ready257_mover', password_hash='unused')
    db.add(mover)
    await db.flush()
    battle.victim.user_id, battle.victim.is_player = mover.id, True
    set_character_control(battle.session, battle.victim, user_id=mover.id)
    db.add(SessionMember(session_id=battle.session.id, user_id=mover.id, character_id=battle.victim.id, role='player'))
    battle.combat.turn_order = [
        {**row, 'is_player': True} if row['character_id'] == battle.victim.id else row
        for row in battle.combat.turn_order
    ]
    await db.commit()
    mover_auth = auth(mover)

    declaration = {'entity_id': battle.hero.id, 'combat_id': battle.combat.id, 'action_type': 'spell',
        'target_id': battle.victim.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': '雷鸣波', 'spell_level': 1, 'aoe_direction': '1_0', 'area_include_origin': False,
        'area_face_offset_ft': 0, 'expected_turn_token': turn_token(battle.combat), 'request_id': str(uuid4())}
    declared = await _request(client, battle, '/ready-action', battle.host, declaration)
    await db.refresh(battle.hero)
    assert battle.hero.spell_slots == {'1st': 2}
    await _request(client, battle, '/end-turn', battle.host, await combat_turn_intent(battle.session.id))
    await db.refresh(battle.combat)
    assert battle.combat.turn_order[battle.combat.current_turn_index]['character_id'] == battle.victim.id
    move = {'entity_id': battle.victim.id, 'combat_id': battle.combat.id, 'to_x': MOVE_END['x'],
        'to_y': MOVE_END['y'], 'expected_turn_token': turn_token(battle.combat), 'request_id': str(uuid4())}
    opened = await _request(client, battle, '/move', mover_auth, move)
    assert opened['pending_movement'] and opened['movement_used'] == 1
    assert opened['entity_positions'][battle.victim.id] == MOVE_ENTRY
    caster_view = await _request(client, battle, '', battle.host)
    trigger = caster_view['turn_states'][battle.hero.id]['pending_ready_trigger']
    assert trigger['trigger'] == 'readied_spell' and trigger['target_id'] == battle.victim.id
    release = {'character_id': battle.hero.id, 'target_id': battle.victim.id, 'combat_id': battle.combat.id,
        'pending_reaction_id': trigger['pending_reaction_id'], 'reaction_type': 'ready_spell'}
    released = await _request(client, battle, '/reaction', battle.host, release)
    return mover_auth, declaration, declared, move, release, released


async def _assert_terminal(client, db, battle, commands, *, falls):
    mover_auth, declaration, declared, move, release, _ = commands
    saved = await persisted(db, battle)
    completed = await replay_exact(client, battle, 'ready-wave-terminal-move', '/move', mover_auth, move)
    released = await replay_exact(client, battle, 'ready-wave-terminal-release', '/reaction', battle.host, release)
    declaration_replay = await replay_exact(client, battle, 'ready-wave-declaration', '/ready-action',
        battle.host, declaration)
    assert declaration_replay == declared
    for receipt in (completed, released):
        assert not receipt['pending_movement'] and not receipt.get('pending_counterspell')
        assert receipt['entity_positions'][battle.victim.id] == MOVE_END
    assert completed['movement_used'] == 2
    assert battle.victim.hp_current == 30 and battle.combat.entity_positions[battle.victim.id] == MOVE_END
    assert get_turn_state(battle.combat, battle.hero.id)['reaction_used']
    assert battle.hero.concentration is None
    wave, = completed['ready_action_results']
    push = _original_wave(battle, wave)['forced_movement']
    assert push['path'] == [FALL_ENTRY] and push['distance_ft'] == 5 and push['requested_distance_ft'] == 10
    assert push['to'] == {**FALL_ENTRY, 'z': 0 if falls else 20}
    if falls:
        fall, = push['hazards']
        assert fall.get('rolled_damage') == 7, fall
    assert await persisted(db, battle) == saved


@pytest.mark.parametrize('first,second', [(0, 0), (1, 1), (0, 1)],
    ids=['empty-control', 'lowest-first-level', 'second-level-fallback'])
async def test_paid_ready_thunderwave_enemy_fall_uses_lowest_legal_slot(
        client, db_session, thunder_ledge, combat_turn_intent, first, second):
    battle = thunder_ledge
    slots = {'1st': first, '2nd': second}
    initial_rolls = await _prepare(db_session, battle, slots)
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    await persisted(db_session, battle)
    pays = bool(first or second)
    if pays:
        slots['1st' if first else '2nd'] -= 1
    _state(battle, hp=88 if pays else 81, height=20 if pays else 0, slots=slots,
        reaction_spent=pays, protected=pays)
    await _assert_terminal(client, db_session, battle, commands, falls=not pays)
    assert sorted(battle.rolls[initial_rolls:]) == sorted(WAVE_DICE + ([] if pays else FALL_DICE))
    assert list(battle.queues[6]) == ([3, 4] if pays else [])


@pytest.mark.parametrize('kind', ['decline', 'counterspell'])
async def test_ready_thunderwave_enemy_fall_counter_restores_the_other_players_original_move(
        client, db_session, thunder_ledge, combat_turn_intent, kind):
    battle = thunder_ledge
    initial_rolls = await _prepare(db_session, battle, {'1st': 1, '2nd': 1}, observer=True)
    commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
    mover_auth, _, _, move, release, released = commands
    waiting = await persisted(db_session, battle)
    assert released['pending_movement'] and released.get('pending_counterspell'), released
    assert released['entity_positions'][battle.victim.id] == MOVE_ENTRY
    _state(battle, hp=88, height=20, slots={'1st': 0, '2nd': 1}, reaction_spent=True, protected=False)
    assert battle.hero.concentration is None and get_turn_state(battle.combat, battle.hero.id)['reaction_used']
    assert battle.rescuer.spell_slots == {'3rd': 1}
    assert sorted(battle.rolls[initial_rolls:]) == sorted(WAVE_DICE)

    for actor_auth in (battle.host, mover_auth):
        snapshot = await _request(client, battle, '', actor_auth)
        assert not snapshot['turn_states'][battle.rescuer.id].get('pending_spell_reaction')
    guest = await _request(client, battle, '', battle.guest)
    prompt = guest['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert prompt['trigger'] == 'spell_cast' and prompt['spell_name'] == '羽落术'
    assert prompt['caster_id'] == battle.enemies['later-guard']
    assert any(item['type'] == 'counterspell' and item['target_id'] == prompt['caster_id']
        for item in prompt['options'])

    pending_move = await replay_exact(client, battle, 'ready-wave-waiting-move', '/move', mover_auth, move)
    assert pending_move['pending_movement'] and pending_move.get('pending_counterspell')
    assert pending_move['movement_used'] == 1
    assert pending_move['entity_positions'][battle.victim.id] == MOVE_ENTRY
    wave, = pending_move['ready_action_results']
    push = _original_wave(battle, wave)['forced_movement']
    assert push['path'] == [FALL_ENTRY] and push['to'] == FALL_ENTRY
    assert await replay_exact(client, battle, 'ready-wave-waiting-release', '/reaction', battle.host, release) == released

    counters = kind == 'counterspell'
    answer = choice(battle.rescuer, battle.combat, prompt, kind, **({'spell_slot_level': 3} if counters else {}))
    await _request(client, battle, '/reaction', mover_auth, answer, status=403)
    await _request(client, battle, '/reaction', battle.guest, {**answer, 'target_id': battle.enemies['sentry']}, status=409)
    assert await persisted(db_session, battle) == waiting
    result = await _request(client, battle, '/reaction', battle.guest, answer)
    assert not result['pending_movement'] and not result.get('pending_counterspell')
    await persisted(db_session, battle)
    _state(battle, hp=81 if counters else 88, height=0 if counters else 20, slots={'1st': 0, '2nd': 1},
        reaction_spent=True, protected=not counters)
    assert battle.rescuer.spell_slots == {'3rd': int(not counters)}
    assert bool(get_turn_state(battle.combat, battle.rescuer.id).get('reaction_used')) is counters
    assert await replay_exact(client, battle, 'ready-wave-observer-terminal', '/reaction', battle.guest, answer) == result
    await _assert_terminal(client, db_session, battle, commands, falls=counters)
    assert sorted(battle.rolls[initial_rolls:]) == sorted(WAVE_DICE + (FALL_DICE if counters else []))


async def test_ready_thunderwave_keeps_original_move_paused_across_two_enemy_fall_windows(
        client, db_session, thunder_ledge, combat_turn_intent):
    battle = thunder_ledge
    initial_rolls = await _prepare(db_session, battle, {'1st': 1}, observer=True)
    first, second = battle.enemies['sentry'], battle.enemies['later-guard']
    world = deepcopy(battle.session.game_state)
    first_enemy = next(row for row in world['enemies'] if row['id'] == first)
    first_enemy.update(char_class='Wizard', level=5, known_spells=['Feather Fall'], prepared_spells=['Feather Fall'],
        spell_slots={'1st': 1}, equipment={'gear': ['Small Feather']})
    battle.session.game_state = world
    battle.combat.entity_positions = {**battle.combat.entity_positions, first: SECOND_ORIGIN.copy()}
    assert battle.combat.grid_data['_authored_fall_cells']['6_4']['fall_from_z_ft'] == 20
    battle.queues[20].clear()
    battle.queues[20].extend([3, 2])
    battle.queues[6].extend([1, 2])
    await db_session.commit()

    mover_auth, declaration, declared, move, release, released = await _ready_wave(
        client, db_session, battle, combat_turn_intent)
    assert released['pending_movement'] and released['pending_counterspell']
    await persisted(db_session, battle)
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {'x': 4, 'y': 5, 'z': 20}
    enemies = {row['id']: row for row in battle.session.game_state['enemies']}
    assert (enemies[first]['hp_current'], enemies[second]['hp_current']) == (88, 88)
    assert (enemies[first]['spell_slots']['1st'], enemies[second]['spell_slots']['1st']) == (0, 1)
    guest = await _request(client, battle, '', battle.guest)
    first_window = guest['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert first_window['caster_id'] == first
    decline = choice(battle.rescuer, battle.combat, first_window, 'decline')
    opened = await _request(client, battle, '/reaction', battle.guest, decline)
    assert opened['pending_movement'] and opened['pending_counterspell']
    await persisted(db_session, battle)
    assert is_falling_under_protection(battle.session, battle.combat, first)
    assert not is_falling_under_protection(battle.session, battle.combat, second)
    waiting = await replay_exact(client, battle, 'ready-second-window-move', '/move', mover_auth, move)
    assert waiting['pending_movement'] and waiting['pending_counterspell'] and waiting['movement_used'] == 1
    assert waiting['entity_positions'][battle.victim.id] == MOVE_ENTRY
    wave, = waiting['ready_action_results']
    rows = rows_by_id(wave)
    assert list(rows) == [first, second]
    assert [(row['save']['d20'], row['damage']) for row in rows.values()] == [(3, 12), (2, 12)]
    assert rows[second]['forced_movement']['path'] == [FALL_ENTRY]
    guest = await _request(client, battle, '', battle.guest)
    second_window = guest['turn_states'][battle.rescuer.id]['pending_spell_reaction']
    assert second_window['caster_id'] == second
    assert second_window['pending_reaction_id'] != first_window['pending_reaction_id']
    assert await replay_exact(client, battle, 'ready-first-decline-during-second-window',
        '/reaction', battle.guest, decline) == opened

    counter = choice(battle.rescuer, battle.combat, second_window, 'counterspell', spell_slot_level=3)
    terminal = await _request(client, battle, '/reaction', battle.guest, counter)
    settled = await persisted(db_session, battle)
    assert await replay_exact(client, battle, 'ready-second-terminal-counter', '/reaction', battle.guest, counter) == terminal
    completed = await replay_exact(client, battle, 'ready-both-terminal-move', '/move', mover_auth, move)
    released = await replay_exact(client, battle, 'ready-both-terminal-release', '/reaction', battle.host, release)
    earlier = await replay_exact(client, battle, 'ready-first-settled-decline', '/reaction', battle.guest, decline)
    for receipt in (completed, released, earlier):
        assert not receipt['pending_movement'] and not receipt.get('pending_counterspell')
    assert completed['movement_used'] == 2 and completed['entity_positions'][battle.victim.id] == MOVE_END
    assert await replay_exact(client, battle, 'ready-both-terminal-declaration', '/ready-action',
        battle.host, declaration) == declared
    assert battle.combat.entity_positions[first] == SECOND_EDGE
    assert battle.combat.entity_positions[second] == {**FALL_ENTRY, 'z': 0}
    enemies = {row['id']: row for row in battle.session.game_state['enemies']}
    assert (enemies[first]['hp_current'], enemies[second]['hp_current']) == (88, 81)
    assert (enemies[first]['spell_slots']['1st'], enemies[second]['spell_slots']['1st']) == (0, 0)
    assert battle.hero.spell_slots == {'1st': 2} and battle.rescuer.spell_slots == {'3rd': 0}
    assert sorted(battle.rolls[initial_rolls:]) == sorted([(20, 3), (20, 2), (8, 5), (8, 7), *FALL_DICE])
    assert list(battle.queues[6]) == [1, 2]
    assert await persisted(db_session, battle) == settled
