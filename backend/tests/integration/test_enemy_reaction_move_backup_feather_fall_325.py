"""A second hostile caster can protect the same passenger during reaction movement."""

from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from services.character_control_service import set_character_control

from services.instant_counterspell_service import windows
from tests.integration import test_enemy_reaction_dragged_feather_fall_263 as active
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_authored_module_import import auth
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import (
    _add_rescuers, _assert_move_fall, _start_active,
)
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, assert_feather_effect, slots
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
              pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


@pytest.mark.parametrize(('group', 'backup_slots'), [
    (False, 1), (True, 1), (False, 0), (True, 0),
], ids=['passenger-only', 'carrier-also-falls', 'empty-control', 'group-empty-control'])
async def test_paid_reaction_move_tries_another_npc_before_landing_the_same_passenger(
        client, db_session, authored_reaction_drop, monkeypatch, group, backup_slots):
    battle, (backup,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch,
        {'slots': (0, backup_slots)}, self_cast=True, observes=True, group=group)
    waiting = await active.snapshot(db_session, battle)
    first, = windows(battle.session).values()
    assert (first.caster_id, first.reactor_id) == (battle.hostile_id, battle.observer.id)
    board = await active.native(client, battle.url, '', battle.host)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    answer = choice(battle.observer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    await active.native(client, battle.url, '/reaction', battle.guest, answer, status=403)
    assert await active.assert_replays(client, battle, pending=True) == battle.opened
    assert await active.snapshot(db_session, battle) == waiting

    response = await active.native(client, battle.url, '/reaction', battle.host, answer)
    settled = await active.snapshot(db_session, battle)
    protected = bool(backup_slots)
    active.assert_enemy(battle, paid=True, landed=not protected, protected=protected, carrier_fell=group)
    assert_ally(battle, backup, slots(0, 0), reacted=protected)
    assert battle.observer.spell_slots == {'3rd': 0}
    assert response['reaction_effect']['outcome'] == 'countered'
    assert not windows(battle.session)

    restored = await active.assert_replays(client, battle, pending=False)
    active.assert_movement(battle, restored, pending=False, carrier_fell=group)
    if protected:
        _assert_move_fall(restored['reaction_effect'], battle.hostile_id, backup, level=2, carrier_fell=group)
    assert await active.native(client, battle.url, '/reaction', battle.host, answer) == response
    assert await active.snapshot(db_session, battle) == settled



async def test_readied_move_uses_the_backup_for_its_original_passenger(
        client, db_session, authored_reaction_drop, monkeypatch):
    native = ready.native
    allies = []

    async def with_backup(client, url, path, headers, payload=None, **kwargs):
        if path == '/ready-action' and not allies:
            allies.extend(await _add_rescuers(db_session, authored_reaction_drop, ({'slots': (0, 1)},),
                ready.PASSENGER_DROP))
        return await native(client, url, path, headers, payload, **kwargs)

    monkeypatch.setattr(ready, 'native', with_backup)
    battle = await ready.start_encounter(db_session, client, authored_reaction_drop, observes=True)
    backup, = allies
    await ready.snapshot(db_session, battle)
    board = await ready.native(client, battle.url, '', battle.observer_auth)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert prompt['caster_id'] == battle.hostile_id and prompt['spell_name'] == '羽落术'
    answer = choice(battle.observer, battle.combat, prompt, 'counterspell', spell_slot_level=3)
    response = await ready.native(client, battle.url, '/reaction', battle.observer_auth, answer)
    saved = await ready.snapshot(db_session, battle)
    ready.assert_enemy(battle, slots={'1st': 0, '2nd': 1}, paid=True, landed=False, protected=True)
    assert_ally(battle, backup, slots(0, 0), reacted=True)
    assert response['reaction_effect']['outcome'] == 'countered'
    root, _ = await ready.replays(client, battle, waiting=False)
    ready.assert_route(battle, root, waiting=False)
    movement, = root['ready_action_results']
    hazard, = [hazard for hazard in movement['hazards'] if hazard.get('target_id') == battle.hostile_id]
    assert hazard['protected']
    assert_feather_effect(hazard['feather_fall'], backup, battle.hostile_id, level=2, outcome='resolved')
    assert await ready.native(client, battle.url, '/reaction', battle.observer_auth, answer) == response
    assert await ready.snapshot(db_session, battle) == saved


@pytest.mark.parametrize('backup_slots', [1, 0], ids=['backup', 'no-backup'])
async def test_automatic_first_counter_resolves_the_real_reaction_move_fall(
        client, db_session, authored_reaction_drop, monkeypatch, backup_slots):
    native_start = active.start_reaction_move

    async def delegate_observer(client, fixture):
        _, session, _, _, _, observer, *_ = fixture
        set_character_control(session, observer, user_id=None)
        await db_session.commit()
        return await native_start(client, fixture)

    monkeypatch.setattr(active, 'start_reaction_move', delegate_observer)
    battle, (backup,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch,
        {'slots': (0, backup_slots)}, self_cast=True, observes=True)
    saved = await active.snapshot(db_session, battle)
    protected = bool(backup_slots)
    active.assert_enemy(battle, paid=True, landed=not protected, protected=protected)
    assert_ally(battle, backup, slots(0, 0), reacted=protected)
    assert battle.observer.spell_slots == {'3rd': 0}
    assert not windows(battle.session)
    assert await active.assert_replays(client, battle, pending=False) == battle.opened
    if protected:
        _assert_move_fall(battle.opened['reaction_effect'], battle.hostile_id, backup, level=2)
    assert await active.snapshot(db_session, battle) == saved


@pytest.mark.parametrize(('group', 'decision'), [(False, 'counterspell'), (True, 'decline')])
async def test_a_second_player_reacts_to_the_original_reaction_move_backup(
        client, db_session, authored_reaction_drop, monkeypatch, group, decision):
    native_start = active.start_reaction_move
    watchers = []

    async def install_observer(client, fixture):
        _, session, combat, _, _, original, *_ = fixture
        user = User(id=str(uuid4()), username='reaction325_observer', password_hash='unused')
        actor = Character(id=str(uuid4()), user_id=user.id, session_id=session.id,
            name='Rear bridge observer', race='Human', char_class='Wizard', level=5,
            hp_current=30, ability_scores=dict(original.ability_scores), derived=dict(original.derived),
            proficient_saves=['int', 'wis'], known_spells=['Counterspell'], prepared_spells=['Counterspell'],
            spell_slots={'3rd': 1}, equipment={}, is_player=True)
        db_session.add_all([user, actor])
        await db_session.flush()
        db_session.add(SessionMember(session_id=session.id, user_id=user.id, character_id=actor.id, role='player'))
        set_character_control(session, actor, user_id=user.id)
        combat.entity_positions = {**combat.entity_positions,
            actor.id: {'x': 0, 'y': 10, 'z': 20}, original.id: {'x': 15, 'y': 7, 'z': 20}}
        combat.grid_data = {**combat.grid_data, '3_8': 'wall'}
        combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'name': actor.name,
            'initiative': 0, 'is_player': True, 'is_enemy': False}]
        await db_session.commit()
        watchers.append((actor, auth(user)))
        return await native_start(client, fixture)

    monkeypatch.setattr(active, 'start_reaction_move', install_observer)
    battle, (backup,) = await _start_active(db_session, client, authored_reaction_drop, monkeypatch,
        {'slots': (0, 1)}, self_cast=True, observes=True, group=group)
    (observer, observer_auth), = watchers
    await active.snapshot(db_session, battle)
    first, = windows(battle.session).values()
    assert first.caster_id == battle.hostile_id and first.reactor_id == battle.observer.id
    root_view = await active.native(client, battle.url, '', battle.host)
    first_prompt = root_view['turn_states'][battle.observer.id]['pending_spell_reaction']
    first_choice = choice(battle.observer, battle.combat, first_prompt, 'counterspell', spell_slot_level=3)
    first_result = await active.native(client, battle.url, '/reaction', battle.host, first_choice)
    waiting = await active.snapshot(db_session, battle)
    assert first_result['pending_counterspell'] and not first_result.get('reaction_prompt')
    next_window, = windows(battle.session).values()
    assert (next_window.caster_id, next_window.reactor_id) == (backup, observer.id)
    assert next_window.cast_state['fall_snapshot']['event'] == first.cast_state['fall_snapshot']['event']
    assert_ally(battle, backup, slots(0, 0), reacted=True)
    active.assert_enemy(battle, paid=True, landed=False, protected=False)

    second_view = await active.native(client, battle.url, '', observer_auth)
    second_prompt = second_view['turn_states'][observer.id]['pending_spell_reaction']
    other = await active.native(client, battle.url, '', battle.host)
    assert not other['turn_states'][observer.id].get('pending_spell_reaction')
    assert second_prompt['caster_id'] == backup and second_prompt['pending_reaction_id'] != first.reaction_id
    assert (await active.assert_replays(client, battle, pending=True))['pending_counterspell']
    assert await active.native(client, battle.url, '/reaction', battle.host, first_choice) == first_result
    second_choice = choice(observer, battle.combat, second_prompt, decision,
        **({'spell_slot_level': 3} if decision == 'counterspell' else {}))
    await active.native(client, battle.url, '/reaction', battle.host, second_choice, status=403)
    assert await active.snapshot(db_session, battle) == waiting

    second_result = await active.native(client, battle.url, '/reaction', observer_auth, second_choice)
    finished = await active.snapshot(db_session, battle)
    await db_session.refresh(observer)
    protected = decision == 'decline'
    assert second_result['reaction_effect']['caster_id'] == backup
    assert second_result['reaction_effect']['outcome'] == ('resolved' if protected else 'countered')
    assert observer.spell_slots == {'3rd': int(protected)}
    active.assert_enemy(battle, paid=True, landed=not protected, protected=protected, carrier_fell=group)
    restored = await active.assert_replays(client, battle, pending=False)
    active.assert_movement(battle, restored, pending=False, carrier_fell=group)
    first_replay = await active.native(client, battle.url, '/reaction', battle.host, first_choice)
    assert first_replay['reaction_effect']['outcome'] == 'countered'
    assert not first_replay.get('pending_counterspell') and not first_replay['pending_movement']
    assert await active.native(client, battle.url, '/reaction', observer_auth, second_choice) == second_result
    assert await active.snapshot(db_session, battle) == finished
