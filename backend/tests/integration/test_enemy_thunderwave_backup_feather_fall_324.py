"""A second NPC can use Feather Fall on the original Thunderwave fall."""

from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.instant_counterspell_service import windows
from tests.integration.test_authored_module_import import auth

from tests.integration.test_enemy_ally_npc_ready_thunderwave_feather_fall_275 import _stage_allied_rescue
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import (
    allied_ledge, assert_ally, observer_prompt, slots,
)
from tests.integration.test_enemy_npc_ready_thunderwave_feather_fall_259 import (
    WAVE_DICE as NPC_READY_DICE,
    _assert_fallen, _assert_push, _pull_apart_resources, _trigger_move, _wave_results,
)
from tests.integration.test_enemy_ready_thunderwave_feather_fall_257 import _assert_terminal, _ready_wave
from tests.integration.test_enemy_thunderwave_feather_fall_256 import (
    FALL_DICE, WAVE_DICE, _assert_terminal_wave, _state,
)
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_thunderwave_feather_fall_174 import (
    assert_public_response, cast, persisted, replay_exact, thunder_ledge, upload_env,  # noqa: F401
)
from tests.integration.test_thunderwave_sequential_falls_245 import delegated_cast


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('thunder_ledge', ['no_caster'], indirect=True)]


async def open_wave(client, db_session, battle, combat_turn_intent, monkeypatch, source):
    root_auth, planner, ready_commands = battle.host, None, None
    if source == 'direct':
        path, root, opened = await cast(client, battle)
    elif source == 'delegated':
        path, root, opened, planner = await delegated_cast(client, db_session, battle, monkeypatch)
    elif source == 'ready':
        ready_commands = await _ready_wave(client, db_session, battle, combat_turn_intent)
        root_auth, _, _, root, _, opened = ready_commands
        path = '/move'
    else:
        root, opened = await _trigger_move(client, battle)
        path = '/move'

    return path, root, opened, root_auth, planner, ready_commands


@pytest.mark.parametrize(('source', 'backup_slots'), [
    ('direct', 1), ('delegated', 1), ('ready', 1), ('npc-ready', 1), ('direct', 0),
], ids=['direct', 'delegated', 'ready', 'npc-ready', 'no-backup-slot'])
async def test_second_npc_protects_the_same_thunderwave_fall(
        client, db_session, thunder_ledge, combat_turn_intent, monkeypatch, source, backup_slots):
    battle = thunder_ledge
    add_backup = _stage_allied_rescue if source == 'npc-ready' else allied_ledge
    start, (backup,) = await add_backup(db_session, battle, {'slots': (0, backup_slots)},
        self_cast=True, observer=True)
    path, root, opened, root_auth, planner, ready_commands = await open_wave(
        client, db_session, battle, combat_turn_intent, monkeypatch, source)
    target = battle.enemies['later-guard']
    await persisted(db_session, battle)
    assert opened['pending_counterspell'] and opened['pending_movement']
    diced = NPC_READY_DICE if source == 'npc-ready' else WAVE_DICE
    assert sorted(battle.rolls[start:]) == sorted(diced)
    assert_ally(battle, backup, slots(0, backup_slots), reacted=False)

    prompt = await observer_prompt(client, battle, target)
    answer = choice(battle.rescuer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    refused = await client.post(battle.url + '/reaction', headers=battle.host, json=answer)
    assert refused.status_code == 403
    response = await client.post(battle.url + '/reaction', headers=battle.guest, json=answer)
    assert response.status_code == 200, response.text
    result = response.json()
    assert_public_response(result)
    final = await persisted(db_session, battle)

    protected = bool(backup_slots)
    hp, height = (88, 20) if protected else (81, 0)
    if source == 'npc-ready':
        _assert_fallen(battle, slots(0, 0), hp=hp, height=height, reacted=True, protected=protected)
        _pull_apart_resources(battle)
    else:
        _state(battle, hp=hp, height=height, slots=slots(0, 0), reaction_spent=True, protected=protected)
    assert_ally(battle, backup, slots(0, 0), reacted=protected)
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert result['reaction_effect']['outcome'] == 'countered'

    terminal = await replay_exact(client, battle, 'backup-wave-parent', path, root_auth, root)
    if source == 'ready':
        await _assert_terminal(client, db_session, battle, ready_commands, falls=not protected)
        wave, = terminal['ready_action_results']
        row = next(row for row in wave['target_results'] if row['target_id'] == target)
    elif source == 'npc-ready':
        row = _wave_results(battle, terminal, waiting=False)[target]
        _assert_push(row, lands=not protected)
    else:
        _assert_terminal_wave(battle, terminal, falls=not protected)
        row = next(row for row in terminal['target_results'] if row['target_id'] == target)
    if protected:
        hazard, = row['forced_movement']['hazards']
        assert hazard['protected'] and hazard['final_damage'] == 0
        assert hazard['feather_fall']['caster_id'] == backup
        assert hazard['feather_fall']['slot_level_number'] == 2

    assert await replay_exact(client, battle, 'backup-wave-counter', '/reaction', battle.guest, answer) == result
    assert await persisted(db_session, battle) == final
    assert sorted(battle.rolls[start:]) == sorted(diced + ([] if protected else FALL_DICE))
    if planner is not None:
        planner.assert_awaited_once()



async def add_second_observer(db, battle):
    user = User(id=str(uuid4()), username='thunderwave324_observer', password_hash='unused')
    actor = Character(id=str(uuid4()), user_id=user.id, session_id=battle.session.id,
        name='Further bridge observer', race='Human', char_class='Wizard', level=5,
        hp_current=26, ability_scores=dict(battle.hero.ability_scores), derived=dict(battle.hero.derived),
        proficient_saves=['int', 'wis'], known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, equipment={}, is_player=True)
    db.add_all([user, actor])
    await db.flush()
    db.add(SessionMember(session_id=battle.session.id, user_id=user.id, character_id=actor.id, role='player'))
    set_character_control(battle.session, actor, user_id=user.id)
    battle.combat.entity_positions = {**battle.combat.entity_positions, actor.id: {'x': 3, 'y': 9, 'z': 20}}
    battle.combat.grid_data = {**battle.combat.grid_data, '4_7': 'wall', '3_7': 'wall'}
    battle.combat.turn_order = [*battle.combat.turn_order, {
        'character_id': actor.id, 'name': actor.name, 'initiative': 0, 'is_player': True, 'is_enemy': False}]
    await db.commit()
    return actor, auth(user)


@pytest.mark.parametrize(('source', 'decision'), [
    ('direct', 'decline'), ('delegated', 'decline'), ('ready', 'decline'), ('npc-ready', 'decline'),
    ('direct', 'counterspell'),
])
async def test_thunderwave_backup_cast_opens_an_independent_second_observer_window(
        client, db_session, thunder_ledge, combat_turn_intent, monkeypatch, source, decision):
    battle = thunder_ledge
    add_backup = _stage_allied_rescue if source == 'npc-ready' else allied_ledge
    start, (backup,) = await add_backup(db_session, battle, {'slots': (0, 1)}, self_cast=True, observer=True)
    observer, observer_auth = await add_second_observer(db_session, battle)
    path, root, opened, root_auth, planner, _ = await open_wave(
        client, db_session, battle, combat_turn_intent, monkeypatch, source)
    target = battle.enemies['later-guard']
    await persisted(db_session, battle)
    original, = windows(battle.session).values()
    assert original.caster_id == target and opened['pending_counterspell']
    first = await observer_prompt(client, battle, target)
    first_answer = choice(battle.rescuer, battle.combat, first, 'counterspell', spell_slot_level=3)
    response = await client.post(battle.url + '/reaction', headers=battle.guest, json=first_answer)
    assert response.status_code == 200, response.text
    first_result = response.json()
    waiting = await persisted(db_session, battle)
    assert first_result['pending_counterspell'] and not first_result.get('reaction_prompt')
    current, = windows(battle.session).values()
    assert current.caster_id == backup and current.reactor_id == observer.id
    assert current.cast_state['fall_snapshot']['fall_id'] == original.cast_state['fall_snapshot']['fall_id']
    assert current.turn_token == original.turn_token and current.pending_spell_id != original.pending_spell_id
    assert battle.combat.entity_positions[target]['z'] == 20
    assert_ally(battle, backup, slots(0, 0), reacted=True)
    dice = NPC_READY_DICE if source == 'npc-ready' else WAVE_DICE
    assert sorted(battle.rolls[start:]) == sorted(dice)

    old_view = await client.get(battle.url, headers=battle.guest)
    new_view = await client.get(battle.url, headers=observer_auth)
    assert old_view.status_code == new_view.status_code == 200
    assert not old_view.json()['turn_states'][observer.id].get('pending_spell_reaction')
    prompt = new_view.json()['turn_states'][observer.id]['pending_spell_reaction']
    assert_public_response(new_view.json())
    assert prompt['caster_id'] == backup and prompt['pending_reaction_id'] != first['pending_reaction_id']
    pending = await replay_exact(client, battle, 'two-window-parent', path, root_auth, root)
    assert pending['pending_counterspell']
    assert await replay_exact(client, battle, 'two-window-first', '/reaction', battle.guest, first_answer) == first_result
    second = choice(observer, battle.combat, prompt, decision,
        **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
    refused = await client.post(battle.url + '/reaction', headers=battle.guest, json=second)
    assert refused.status_code == 403
    assert await persisted(db_session, battle) == waiting

    response = await client.post(battle.url + '/reaction', headers=observer_auth, json=second)
    assert response.status_code == 200, response.text
    final = await persisted(db_session, battle)
    await db_session.refresh(observer)
    protected = decision == 'decline'
    assert battle.combat.entity_positions[target]['z'] == (20 if protected else 0)
    assert observer.spell_slots == {'3rd': int(protected)}
    assert response.json()['reaction_effect']['outcome'] == ('resolved' if protected else 'countered')
    assert response.json()['reaction_effect']['caster_id'] == backup
    assert sorted(battle.rolls[start:]) == sorted(dice + ([] if protected else FALL_DICE))
    assert await replay_exact(client, battle, 'two-window-second', '/reaction', observer_auth, second) == response.json()
    terminal = await replay_exact(client, battle, 'two-window-terminal', path, root_auth, root)
    first_terminal = await replay_exact(client, battle, 'two-window-first-terminal',
        '/reaction', battle.guest, first_answer)
    assert not terminal.get('pending_counterspell') and not first_terminal.get('pending_counterspell')
    assert first_terminal['reaction_effect']['outcome'] == 'countered'
    assert await persisted(db_session, battle) == final
    if planner is not None:
        planner.assert_awaited_once()


@pytest.mark.parametrize('source', ['direct', 'delegated'])
async def test_automated_first_counter_allows_the_same_thunderwave_fall_to_be_protected(
        client, db_session, thunder_ledge, combat_turn_intent, monkeypatch, source):
    battle = thunder_ledge
    start, (backup,) = await allied_ledge(db_session, battle, {'slots': (0, 1)}, self_cast=True, observer=True)
    set_character_control(battle.session, battle.rescuer, user_id=None)
    await db_session.commit()

    path, root, result, root_auth, planner, _ = await open_wave(
        client, db_session, battle, combat_turn_intent, monkeypatch, source)
    final = await persisted(db_session, battle)
    assert not windows(battle.session)
    _state(battle, hp=88, height=20, slots=slots(0, 0), reaction_spent=True, protected=True)
    assert_ally(battle, backup, slots(0, 0), reacted=True)
    assert battle.rescuer.spell_slots == {'3rd': 0}
    assert sorted(battle.rolls[start:]) == sorted(WAVE_DICE)
    _assert_terminal_wave(battle, result, falls=False)
    row = next(row for row in result['target_results'] if row['target_id'] == battle.enemies['later-guard'])
    hazard, = row['forced_movement']['hazards']
    assert hazard['protected'] and hazard['feather_fall']['caster_id'] == backup
    assert await replay_exact(client, battle, 'automatic-counter-exact', path, root_auth, root) == result
    assert await persisted(db_session, battle) == final
    if planner is not None:
        planner.assert_awaited_once()
