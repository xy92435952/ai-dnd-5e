"""A linked Pushing Attack can leave the same fall open for another NPC spell."""
from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from services.character_control_service import set_character_control

from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.instant_counterspell_service import windows
from tests.integration.test_enemy_ally_linked_pushing_feather_fall_279 import (
    ALLY, assert_rescuer, install_rescuer, open_push, verify_terminal,
)
from tests.integration.test_enemy_linked_pushing_feather_fall_254 import FALL_DICE, ORIGINAL_DICE, _prepare, _state
from tests.integration.test_authored_module_import import auth
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reactive_pushing_feather_fall_175 import (
    exact, persisted, post, pushing_ledge, read_prompt, upload_env,  # noqa: F401
)


pytestmark = [pytest.mark.integration, pytest.mark.parametrize('pushing_ledge', ['opportunity_cast'], indirect=True)]


async def install_observer(db, battle):
    user = User(id=str(uuid4()), username='linked_push_325_observer', password_hash='unused')
    observer = Character(id=str(uuid4()), user_id=user.id, session_id=battle.session.id,
        name='Further ledge observer', race='Human', char_class='Wizard', level=5, hp_current=30,
        ability_scores=dict(battle.rescuer.ability_scores), derived=dict(battle.rescuer.derived), is_player=True,
        known_spells=['Counterspell'], prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, equipment={})
    db.add_all([user, observer])
    await db.flush()
    db.add(SessionMember(session_id=battle.session.id, user_id=user.id, character_id=observer.id, role='player'))
    set_character_control(battle.session, observer, user_id=user.id)
    combat = battle.combat
    combat.entity_positions = {**combat.entity_positions, observer.id: {'x': 9, 'y': 2, 'z': 20}}
    combat.grid_data = {**combat.grid_data, '8_3': 'wall'}
    combat.turn_order = [*combat.turn_order, {'character_id': observer.id, 'name': observer.name,
        'initiative': 0, 'is_player': True, 'is_enemy': False}]
    await db.commit()
    return observer, auth(user)


@pytest.mark.parametrize('source', ['opportunity', 'ready'])
@pytest.mark.parametrize('mode', ['no-backup', 'unopposed', 'allow-backup', 'counter-backup'])
async def test_a_second_npc_can_protect_the_same_paid_linked_push(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch, source, mode):
    battle = pushing_ledge
    another_observer = mode in {'allow-backup', 'counter-backup'}
    await _prepare(db_session, battle, observer=True)
    observer, observer_auth = (await install_observer(db_session, battle) if another_observer else (None, None))
    slots = {'1st': 0, '2nd': int(mode != 'no-backup')}
    point = await install_rescuer(db_session, battle, slots=slots)
    route = await open_push(client, db_session, battle, combat_turn_intent, monkeypatch, source)
    assert (route.opening.get('pending_counterspell'), route.opening.get('reaction_prompt')) == (True, None)
    await _state(db_session, battle, hp=89, height=20, slots={'1st': 0, '2nd': 1}, used=True, protected=False)
    initial_window, = windows(battle.session).values()
    assert initial_window.caster_id == battle.monster_id
    assert_rescuer(battle, point, slots, reacted=False)
    prompt = await read_prompt(client, battle, 'pending_spell_reaction', battle.rescuer, battle.guest, 'first-counter')
    first = choice(battle.rescuer, battle.combat, prompt, spell_slot_level=3)
    result = await post(client, battle, 'first-counter-response', '/reaction', first, headers=battle.guest)
    assert (result.get('reaction_effect') or {}).get('outcome') == 'countered', result.get('reaction_prompt')
    second = second_result = None
    if another_observer:
        assert result.get('pending_counterspell') and not result.get('reaction_prompt'), (
            result.get('target_state'), battle.rolls[route.before:])
        waiting = await _state(db_session, battle, hp=89, height=20,
            slots={'1st': 0, '2nd': 1}, used=True, protected=False)
        assert_rescuer(battle, point, {'1st': 0, '2nd': 0}, reacted=True)
        backup, = windows(battle.session).values()
        assert backup.cast_state['fall_snapshot']['event'] == initial_window.cast_state['fall_snapshot']['event']
        assert (backup.caster_id, backup.reactor_id) == (ALLY, observer.id)
        assert backup.pending_spell_id != initial_window.pending_spell_id
        assert await read_prompt(client, battle, 'pending_spell_reaction', observer, battle.guest,
            'guest-cannot-see-backup') is None
        assert await exact(client, battle, db_session, 'first-choice-waiting', '/reaction', first,
            headers=battle.guest) == result
        for request in (route.push, route.release):
            original = await exact(client, battle, db_session, 'original-push-or-release', '/reaction', request)
            assert original.get('pending_movement') and original.get('pending_counterspell')
        resumed = await exact(client, battle, db_session, 'original-ai-waiting', '/ai-turn', route.ai)
        assert resumed.get('pending_movement') and resumed.get('pending_counterspell')
        next_prompt = await read_prompt(client, battle, 'pending_spell_reaction', observer, observer_auth, 'next-reaction')
        selection = 'counterspell' if mode == 'counter-backup' else 'decline'
        second = choice(observer, battle.combat, next_prompt, selection,
            **({'spell_slot_level': 3} if selection == 'counterspell' else {}))
        alias = await client.post(battle.url + '/reaction', headers=observer_auth,
            json={**second, 'target_id': battle.monster_id})
        assert alias.status_code == 409, alias.text
        denied = await client.post(battle.url + '/reaction', headers=battle.guest, json=second)
        assert denied.status_code == 403, denied.text
        if selection == 'counterspell':
            key = f"reaction:{first['pending_reaction_id']}"
            state = read_gameplay_state(battle.session)
            first_stamp = state.adjudication.combat_commands[key].fingerprint
            state.adjudication.combat_commands[key].fingerprint = '0' * 64
            write_gameplay_state(battle.session, state)
            await db_session.commit()
            rejected = await client.post(battle.url + '/reaction', headers=observer_auth, json=second)
            assert rejected.status_code == 409, rejected.text
            await persisted(db_session, battle)
            await db_session.refresh(observer)
            assert observer.spell_slots == {'3rd': 1} and sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
            state = read_gameplay_state(battle.session)
            state.adjudication.combat_commands[key].fingerprint = first_stamp
            write_gameplay_state(battle.session, state)
            await db_session.commit()
        assert await persisted(db_session, battle) == waiting
        assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
        second_result = await post(client, battle, 'finish-backup-counter', '/reaction', second, headers=observer_auth)
        assert second_result['reaction_effect']['caster_id'] == ALLY
        assert second_result['reaction_effect']['outcome'] == ('countered' if selection == 'counterspell' else 'resolved')
    protected = mode in {'unopposed', 'allow-backup'}
    await _state(db_session, battle, hp=89 if protected else 82, height=20 if protected else 0,
        slots={'1st': 0, '2nd': 1}, used=True, protected=protected)
    assert_rescuer(battle, point, {'1st': 0, '2nd': 0}, reacted=mode != 'no-backup')
    assert battle.rescuer.spell_slots == {'3rd': 0}
    if another_observer:
        await db_session.refresh(observer)
        assert observer.spell_slots == {'3rd': int(protected)}
    assert not windows(battle.session)
    first_terminal = await exact(client, battle, db_session, 'first-choice-terminal', '/reaction', first,
        headers=battle.guest)
    assert (first_terminal.get('reaction_effect') or {}).get('outcome') == 'countered'
    assert not first_terminal.get('pending_movement') and not first_terminal.get('pending_counterspell')
    if second:
        assert await exact(client, battle, db_session, 'second-choice-terminal', '/reaction', second, headers=observer_auth) == second_result
    await verify_terminal(client, db_session, battle, route, source)
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE + ([] if protected else FALL_DICE))


@pytest.mark.parametrize('source', ['opportunity', 'ready'])
async def test_the_first_counterspell_can_settle_automatically_without_cutting_off_the_backup(
        client, db_session, pushing_ledge, combat_turn_intent, monkeypatch, source):
    battle = pushing_ledge
    await _prepare(db_session, battle, other_spell='Counterspell')
    set_character_control(battle.session, battle.ward, user_id=None)
    point = await install_rescuer(db_session, battle, slots={'1st': 0, '2nd': 1})
    route = await open_push(client, db_session, battle, combat_turn_intent, monkeypatch, source)
    assert not route.opening.get('pending_counterspell') and not route.opening.get('reaction_prompt')
    await _state(db_session, battle, hp=89, height=20, slots={'1st': 0, '2nd': 1}, used=True, protected=True)
    assert_rescuer(battle, point, {'1st': 0, '2nd': 0}, reacted=True)
    assert battle.ward.spell_slots == {'3rd': 0}
    assert get_turn_state(battle.combat, battle.ward.id)['reaction_used']
    assert await verify_terminal(client, db_session, battle, route, source) == route.opening
    assert sorted(battle.rolls[route.before:]) == sorted(ORIGINAL_DICE)
