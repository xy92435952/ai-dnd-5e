"""A delegated turn must retain the Ready move that interrupted its paid route."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from services.character_control_service import set_character_control
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import calc_derived
from services.instant_counterspell_service import windows
from tests.integration import test_enemy_ready_dragged_feather_fall_264 as ready
from tests.integration.test_enemy_ally_reaction_dragged_feather_fall_276 import _add_rescuers
from tests.integration.test_enemy_ally_thunderwave_feather_fall_272 import assert_ally, slots
from tests.integration.test_long_casting_counterspell import choice
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401


pytestmark = [pytest.mark.integration,
    pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)]


async def _begin_delegated_ready(db, client, fixture, monkeypatch, *, backup_slots=1, nested=False, decision='ready_move',
        ledge=True):
    from services import ai_combat_agent

    _, session, combat, mover, _, _, decoy, host, _, _, _ = fixture
    native = ready.native
    observed = {}
    plan = AsyncMock(return_value={'action_type': 'disengage', 'reason': 'fixed route',
        '_planned': True, '_destination': {'x': 3, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', plan)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')

    async def delegated_root(client, url, path, headers, payload=None, **kwargs):
        if path == '/ready-action':
            rules = [{'slots': (0, backup_slots)}]
            if nested:
                rules.append({'offset': (2, 1), 'slots': (0, 0)})
            rescuers = await _add_rescuers(db, fixture, rules, ready.PASSENGER_DROP)
            observed['backup'] = rescuers[0]
            if nested:
                specialist_id = rescuers[1]
                world = deepcopy(session.game_state)
                specialist = next(enemy for enemy in world['enemies'] if enemy['id'] == specialist_id)
                specialist.update(char_class='Wizard', level=5, known_spells=['Counterspell'],
                    prepared_spells=['Counterspell'], spell_slots={'3rd': 1}, spell_ability='int')
                session.game_state = world
                decoy.level = 5
                decoy.known_spells = decoy.prepared_spells = ['Counterspell']
                decoy.spell_slots = {'3rd': 1}
                decoy.derived = {**calc_derived('Wizard', 5, decoy.ability_scores), 'hp_max': 30}
                observed['specialist'] = specialist_id
                await db.commit()
            if not ledge:
                grid = deepcopy(combat.grid_data)
                del grid['_authored_fall_cells']['4_7']
                combat.grid_data = grid
                await db.commit()
        if path == '/move':
            await db.refresh(session)
            if nested:
                order = combat.turn_order
                combat.turn_order = [row for row in order if row['character_id'] != decoy.id] + [
                    next(row for row in order if row['character_id'] == decoy.id)]
                combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order)
                    if row['character_id'] == mover.id)
            set_character_control(session, mover, user_id=None, policy='automatic')
            await db.commit()
            command = {key: payload[key] for key in ('combat_id', 'expected_turn_token')}
            observed['command'] = command
            ai = await native(client, url, '/ai-turn', host, command)
            await db.refresh(combat)
            root = movement_frame(combat, mover.id, 0)
            assert root and root['phase'] == 'ready', ('delegated route did not reach the Ready trigger', ai)
            assert await native(client, url, '/ai-turn', host, command) == ai
            observed['move'] = root['request']
            return ai
        if path == '/reaction' and decision != 'ready_move':
            payload = {**payload, 'reaction_type': decision}
        return await native(client, url, path, headers, payload, **kwargs)

    monkeypatch.setattr(ready, 'native', delegated_root)
    battle = await ready.start_encounter(db, client, fixture, observes=True)
    if decision != 'ready_move':
        battle.release = {**battle.release, 'reaction_type': decision}
    return battle, observed, plan


@pytest.mark.parametrize('mode', ['backup', 'empty-control', 'nested'])
async def test_delegated_ai_turn_keeps_its_ready_move_through_hostile_feather_fall(
        client, db_session, authored_reaction_drop, monkeypatch, mode):
    native = ready.native
    backup_slots = int(mode != 'empty-control')
    battle, observed, plan = await _begin_delegated_ready(db_session, client, authored_reaction_drop, monkeypatch,
        backup_slots=backup_slots, nested=mode == 'nested')
    session, combat, mover, host = battle.session, battle.combat, battle.mover, battle.mover_auth
    await ready.snapshot(db_session, battle)
    assert battle.released['pending_movement'] and battle.released['pending_counterspell']
    assert get_turn_state(combat, mover.id)['movement_used'] == 1
    child = movement_frame(combat, battle.carrier.id, 1)
    assert child['source']['ready_move_origin']['root']['key'] == 'move:' + observed['move']['request_id']
    window, = windows(session).values()
    board = await native(client, battle.url, '', battle.observer_auth)
    prompt = board['turn_states'][battle.observer.id]['pending_spell_reaction']
    assert (window.caster_id, window.reaction_id) == (battle.hostile_id, prompt['pending_reaction_id'])
    answer = choice(battle.observer, combat, prompt, 'counterspell', spell_slot_level=3)

    waiting = await native(client, battle.url, '/ai-turn', host, observed['command'])
    assert waiting['pending_movement'] and waiting['pending_counterspell']
    assert not waiting.get('reaction_prompt')
    assert await native(client, battle.url, '/ai-turn', host, observed['command']) == waiting
    response = await native(client, battle.url, '/reaction', battle.observer_auth, answer)
    if mode == 'nested':
        await ready.snapshot(db_session, battle)
        assert response['pending_movement'] and response['pending_counterspell']
        nested, = windows(session).values()
        assert len(nested.stack) == 3
        assert nested.stack[-1].side == 'enemy' and nested.stack[-1].caster_id == observed['specialist']
        nested_view = await native(client, battle.url, '', host)
        decoy = authored_reaction_drop[6]
        reply = nested_view['turn_states'][decoy.id]['pending_spell_reaction']
        assert reply['pending_reaction_id'] == nested.reaction_id
        refreshed = await native(client, battle.url, '/ai-turn', host, observed['command'])
        assert refreshed['pending_movement'] and refreshed['pending_counterspell']
        assert refreshed['reaction_prompt']['pending_reaction_id'] == nested.reaction_id
        assert await native(client, battle.url, '/ai-turn', host, observed['command']) == refreshed
        reply_command = choice(decoy, combat, reply, 'counterspell', spell_slot_level=3)
        terminal_reply = await native(client, battle.url, '/reaction', host, reply_command)
        assert not terminal_reply['pending_movement']
        assert await native(client, battle.url, '/reaction', host, reply_command) == terminal_reply
        response = await native(client, battle.url, '/reaction', battle.observer_auth, answer)
    await ready.snapshot(db_session, battle)
    assert response['reaction_effect']['outcome'] == 'countered'
    ready.assert_enemy(battle, slots={'1st': 0, '2nd': 1}, paid=True,
        landed=not backup_slots, protected=bool(backup_slots))
    assert_ally(battle, observed['backup'], slots(0, 0), reacted=bool(backup_slots))

    settled = await native(client, battle.url, '/ai-turn', host, observed['command'])
    saved = await ready.snapshot(db_session, battle)
    assert not settled['pending_movement'] and settled['next_turn_index'] != waiting['next_turn_index']
    assert settled['entity_positions'][mover.id] == ready.PARENT_END
    assert get_turn_state(combat, mover.id)['movement_used'] == 2
    assert await native(client, battle.url, '/ai-turn', host, observed['command']) == settled
    assert await native(client, battle.url, '/ready-action', battle.carrier_auth, battle.declaration) == battle.declared
    released = await native(client, battle.url, '/reaction', battle.carrier_auth, battle.release)
    assert not released['pending_movement']
    assert await native(client, battle.url, '/reaction', battle.observer_auth, answer) == response
    assert await ready.snapshot(db_session, battle) == saved
    plan.assert_awaited_once()


@pytest.mark.parametrize('decision', ['ready_move', 'decline'])
async def test_delegated_ready_without_a_fall_preserves_the_original_move(
        client, db_session, authored_reaction_drop, monkeypatch, decision):
    native = ready.native
    battle, observed, plan = await _begin_delegated_ready(db_session, client, authored_reaction_drop, monkeypatch,
        decision=decision, ledge=False)
    releases = [battle.release]
    if battle.released['pending_movement']:
        assert decision == 'decline'
        board = await native(client, battle.url, '', battle.carrier_auth)
        prompt = board['turn_states'][battle.carrier.id]['pending_ready_trigger']
        assert prompt['pending_reaction_id'] != battle.release['pending_reaction_id']
        releases.append({**battle.release, 'pending_reaction_id': prompt['pending_reaction_id']})
        declined = await native(client, battle.url, '/reaction', battle.carrier_auth, releases[-1])
        assert not declined['pending_movement']
    settled = await native(client, battle.url, '/ai-turn', battle.mover_auth, observed['command'])
    assert not settled['pending_movement'] and settled['entity_positions'][battle.mover.id] == ready.PARENT_END
    saved = await ready.snapshot(db_session, battle)
    assert get_turn_state(battle.combat, battle.mover.id)['movement_used'] == 2
    assert not windows(battle.session) and battle.rolls == battle.original_rolls
    assert await native(client, battle.url, '/ai-turn', battle.mover_auth, observed['command']) == settled
    for release in releases:
        released = await native(client, battle.url, '/reaction', battle.carrier_auth, release)
        assert not released['pending_movement']
    assert await ready.snapshot(db_session, battle) == saved
    plan.assert_awaited_once()


async def test_closing_delegated_ready_window_replays_the_cancelled_original_turn(
        client, db_session, authored_reaction_drop, monkeypatch):
    from services.long_casting_clock_service import finish_combat_clock, world_tick

    native = ready.native
    battle, observed, plan = await _begin_delegated_ready(db_session, client, authored_reaction_drop, monkeypatch)
    session, combat, mover, host = battle.session, battle.combat, battle.mover, battle.mover_auth
    await ready.snapshot(db_session, battle)
    assert battle.released['pending_counterspell'] and len(windows(session)) == 1
    assert get_turn_state(combat, mover.id)['movement_used'] == 1
    tick = world_tick(session)

    # Terminal encounter paths close the battle clock with already-paid child windows.
    await finish_combat_clock(db_session, session, combat)
    await db_session.delete(combat)
    await db_session.commit()
    await db_session.refresh(session)
    assert not session.combat_active and not windows(session) and world_tick(session) == tick + 1
    assert battle.hostile['spell_slots'] == {'1st': 0, '2nd': 1}
    assert battle.hostile['hp_current'] == 100
    assert battle.rolls == battle.original_rolls
    saved = deepcopy(session.game_state)
    terminal = await native(client, battle.url, '/ai-turn', host, observed['command'])
    assert terminal['combat_over'] and not terminal['pending_movement']
    assert terminal['entity_positions'][mover.id] == ready.PARENT_PAUSE
    assert not terminal.get('reaction_prompt') and not terminal.get('ai_turn_resumable')
    assert await native(client, battle.url, '/ai-turn', host, observed['command']) == terminal
    release = await native(client, battle.url, '/reaction', battle.carrier_auth, battle.release)
    assert release['combat_over'] and not release['pending_movement']
    assert release['entity_positions'][mover.id] == ready.PARENT_PAUSE
    await db_session.refresh(session)
    assert session.game_state == saved
    plan.assert_awaited_once()
