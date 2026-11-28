"""Grouped hostile Feather Fall follows a Ready release and its triggering move."""
from uuid import uuid4

import pytest

from models import Character, SessionMember, User
from services.character_control_service import set_character_control
from services.combat_fall_move_service import is_falling_under_protection
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_authored_module_import import auth
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_enemy_reaction_move_group_feather_fall_326 import SECOND, place_second_passenger
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]
SECOND_EDGE = {'x': 5, 'y': 5, 'z': 20}


async def _rear_observer(db, fixture):
    _, session, combat, _, _, original, *_ = fixture
    user = User(id=str(uuid4()), username='ready327_rear', password_hash='unused')
    actor = Character(id=str(uuid4()), user_id=user.id, session_id=session.id,
        name='Rear bridge observer', race='Human', char_class='Wizard', level=5,
        hp_current=30, ability_scores=dict(original.ability_scores), derived=dict(original.derived),
        proficient_saves=['int', 'wis'], known_spells=['Counterspell'], prepared_spells=['Counterspell'],
        spell_slots={'3rd': 1}, equipment={}, is_player=True)
    db.add_all([user, actor])
    await db.flush()
    db.add(SessionMember(session_id=session.id, user_id=user.id, character_id=actor.id, role='player'))
    set_character_control(session, actor, user_id=user.id)
    combat.entity_positions = {**combat.entity_positions,
        actor.id: {'x': 0, 'y': 10, 'z': 20}, original.id: {'x': 15, 'y': 7, 'z': 20}}
    combat.grid_data = {**combat.grid_data, '3_8': 'wall'}
    combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'name': actor.name,
        'initiative': 0, 'is_player': True, 'is_enemy': False}]
    await db.commit()
    return actor, auth(user)


async def _encounter(client, db, fixture, monkeypatch, mode):
    native = ready.native
    monkeypatch.setattr(ready, 'PARENT_PAUSE', {'x': 4, 'y': 4, 'z': 20})
    monkeypatch.setattr(ready, 'PARENT_END', {'x': 3, 'y': 4, 'z': 20})
    allies, rear = [], []
    observed = mode in {'decline', 'counter', 'empty'}
    rules = {'slots': (0, int(mode != 'empty'))}
    if mode == 'range':
        rules['offset'] = (13, 0)  # 65 feet to the first ledge; 60 feet to the second.

    async def native_with_passengers(client, url, path, headers, payload=None, **kwargs):
        if path == '/ready-action' and not allies:
            _, _, combat, mover, *_ = fixture
            combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 5, 'y': 4, 'z': 20}}
            allies.extend(await _add_rescuers(db, fixture, (rules,), ready.PASSENGER_DROP))
            await place_second_passenger(db, fixture, SECOND_EDGE)
            if observed:
                rear.append(await _rear_observer(db, fixture))
        if path == '/move' and payload is not None and payload.get('to_y') == 5:
            payload['to_y'] = 4
        return await native(client, url, path, headers, payload, **kwargs)

    monkeypatch.setattr(ready, 'native', native_with_passengers)
    battle = await ready.start_encounter(db, client, fixture, slots=(int(observed), 0), observes=observed)
    return battle, allies[0], rear[0] if rear else (None, None)


async def _prompt(client, battle, actor, actor_auth, hidden_from):
    view = await ready.native(client, battle.url, '', actor_auth)
    prompt = view['turn_states'][actor.id]['pending_spell_reaction']
    for headers in hidden_from:
        hidden = await ready.native(client, battle.url, '', headers)
        assert not hidden['turn_states'].get(actor.id, {}).get('pending_spell_reaction')
    return prompt


@pytest.mark.parametrize('mode', ['automatic', 'range', 'decline', 'counter', 'empty'])
async def test_ready_drag_group_preserves_its_paid_windows_and_origin_receipts(
        client, db_session, authored_reaction_drop, monkeypatch, mode):
    battle, ally, (rear, rear_auth) = await _encounter(client, db_session, authored_reaction_drop, monkeypatch, mode)
    await ready.snapshot(db_session, battle)
    targets = {battle.hostile_id: ready.PASSENGER_DROP, SECOND: SECOND_EDGE}
    original, successor = None, None
    if rear:
        first, = windows(battle.session).values()
        assert battle.released['pending_movement']
        assert (first.caster_id, first.reactor_id, first.stack[0].spell_level) == (
            battle.hostile_id, battle.observer.id, 1)
        assert set(first.cast_state['payment']['target_ids']) == set(targets)
        first_prompt = await _prompt(client, battle, battle.observer, battle.observer_auth,
            (battle.mover_auth, battle.carrier_auth, rear_auth))
        original = choice(battle.observer, battle.combat, first_prompt, 'counterspell', spell_slot_level=3)
        await ready.native(client, battle.url, '/reaction', rear_auth, original, status=403)
        before = await ready.snapshot(db_session, battle)
        root, release = await ready.replays(client, battle, waiting=True)
        ready.assert_route(battle, root, waiting=True)
        assert release == battle.released
        assert await ready.snapshot(db_session, battle) == before
        first_result = await ready.native(client, battle.url, '/reaction', battle.observer_auth, original)
        await ready.snapshot(db_session, battle)
        assert first_result['reaction_effect']['outcome'] == 'countered'
        assert battle.observer.spell_slots == {'3rd': 0}
        if mode != 'empty':
            second, = windows(battle.session).values()
            assert (second.caster_id, second.reactor_id, second.stack[0].spell_level) == (ally, rear.id, 2)
            assert set(second.cast_state['payment']['target_ids']) == set(targets)
            first_drop, second_drop = (item.cast_state['fall_snapshot'] for item in (first, second))
            assert all(first_drop[key] == second_drop[key] for key in ('fall_id', 'event', 'events', 'targets'))
            assert first_drop['cast_id'] != second_drop['cast_id']
            assert second.reaction_id != first.reaction_id and first_result['pending_counterspell']
            assert battle.rolls == battle.original_rolls
            assert {identity: battle.combat.entity_positions[identity] for identity in targets} == targets
            second_prompt = await _prompt(client, battle, rear, rear_auth,
                (battle.mover_auth, battle.carrier_auth, battle.observer_auth))
            successor = choice(rear, battle.combat, second_prompt,
                'counterspell' if mode == 'counter' else 'decline',
                **({'spell_slot_level': 3} if mode == 'counter' else {}))
            await ready.native(client, battle.url, '/reaction', battle.observer_auth, successor, status=403)
            before = await ready.snapshot(db_session, battle)
            root, _ = await ready.replays(client, battle, waiting=True)
            ready.assert_route(battle, root, waiting=True)
            assert await ready.native(client, battle.url, '/reaction', battle.observer_auth, original) == first_result
            assert await ready.snapshot(db_session, battle) == before
            second_result = await ready.native(client, battle.url, '/reaction', rear_auth, successor)
            assert second_result['reaction_effect']['outcome'] == ('countered' if mode == 'counter' else 'resolved')
            await db_session.refresh(rear)
            assert rear.spell_slots == {'3rd': int(mode != 'counter')}

    final = await ready.snapshot(db_session, battle)
    assert not windows(battle.session)
    protected = (set(targets) if mode in {'automatic', 'decline'} else {SECOND} if mode == 'range' else set())
    assert_ally(battle, ally, slots(0, 0), reacted=mode != 'empty')
    for identity, position in targets.items():
        enemy = next(row for row in battle.session.game_state['enemies'] if row['id'] == identity)
        saved = identity in protected
        observed = battle.combat.entity_positions[identity], enemy['hp_current']
        assert observed == ({**position, 'z': 20 if saved else 0}, 100 if saved else 93), (
            'original ready movement did not settle both hostile passengers at expected height and HP', identity, observed)
        assert is_falling_under_protection(battle.session, battle.combat, identity) is saved
    assert battle.hostile['spell_slots'] == slots(0, 0)
    root, release = await ready.replays(client, battle, waiting=False)
    ready.assert_route(battle, root, waiting=False)
    assert release['entity_positions'] == root['entity_positions']
    movement, = root['ready_action_results']
    hazards = {hazard['target_id']: hazard for hazard in movement['hazards'] if hazard.get('target_id') in targets}
    assert set(hazards) == set(targets)
    for identity, row in hazards.items():
        if identity in protected:
            assert row['protected'] and row['feather_fall']['caster_id'] == ally
            assert set(row['feather_fall']['target_ids']) == protected
        else:
            assert row['final_damage'] == 7
    if original:
        replay = await ready.native(client, battle.url, '/reaction', battle.observer_auth, original)
        assert replay['reaction_effect']['outcome'] == 'countered'
        assert not replay['pending_movement'] and not replay.get('pending_counterspell')
    if successor:
        assert await ready.native(client, battle.url, '/reaction', rear_auth, successor) == second_result
    assert await ready.snapshot(db_session, battle) == final
    assert battle.rolls == battle.original_rolls + ready.ACTUAL_FALL_DICE * (len(targets) - len(protected))
