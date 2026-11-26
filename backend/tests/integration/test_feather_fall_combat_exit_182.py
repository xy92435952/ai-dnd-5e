"""Verify Feather Fall's last combat tick through the native encounter exit."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, GameLog
from services.feather_fall_motion_service import KEY
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_combat_feather_fall_expiration_181 import (
    carried_fall, current_turn, request,  # noqa: F401
)
from tests.integration.test_feather_fall_group_166 import authored_group  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401


pytestmark = pytest.mark.integration


def motion_state(battle):
    state = read_gameplay_state(battle.session)
    scene = state.world.physical_scene
    assert scene is not None
    return {
        actor.id: scene.positions[actor.id].z
        for actor in battle.group
    }


async def persisted_exit(db, battle):
    for entity in (battle.session, *battle.actors):
        await db.refresh(entity)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == battle.session.id))
    logs = (await db.scalars(select(GameLog.id).where(GameLog.session_id == battle.session.id))).all()
    return deepcopy({
        'world_tick': world_tick(battle.session),
        'combat_id': combat.id if combat else None,
        'combat_active': battle.session.combat_active,
        'game_state': battle.session.game_state,
        'positions': motion_state(battle) if not battle.session.combat_active else None,
        'party': [(actor.id, actor.hp_current, actor.conditions, actor.spell_slots, actor.class_resources,
            actor.concentration) for actor in battle.actors],
        'rolls': battle.rolls,
        'logs': sorted(logs),
    })


@pytest.mark.parametrize('carried_fall', ['human-choice', 'safe-landings', 'ai-expiry'], indirect=True,
    ids=['exit-expiry-owned-concentration', 'exit-deadline-safe-landing', 'exit-with-protection-remaining'])
async def test_native_exit_final_tick_resolves_original_fall(client, db_session, carried_fall):
    battle = carried_fall
    exact_expiry = battle.mode == 'human-choice'
    safe = battle.mode == 'safe-landings'
    prior_ticks = 9 if exact_expiry or safe else 8
    session_path = f'/game/sessions/{battle.session.id}'
    exit_path = battle.url + '/end'
    assert len(battle.combat.turn_order) == 4
    # The session read initializes the existing room metadata. Do that before
    # acquiring gameplay snapshots so later reads and replays must be identical.
    if exact_expiry:
        await request(client, battle, 'initial-room-get', session_path, battle.owner)

    # Real first turn of the last active round ends before manual exit. A
    # pristine round would not earn a final six-second interval.
    for index in range(prior_ticks * 4 + 1):
        endpoint, payload, headers = await current_turn(db_session, battle)
        body = await request(client, battle, f'pre-exit-turn-{index + 1:02d}', battle.url + endpoint, headers, payload)
        assert not body.get('reaction_prompt') and not body.get('combat_over')
    for actor in (battle.session, battle.combat, *battle.actors):
        await db_session.refresh(actor)
    assert world_tick(battle.session) == prior_ticks
    assert battle.combat.round_number == prior_ticks + 1 and battle.combat.current_turn_index == 1
    assert battle.first.hp_current == battle.second.hp_current == 30
    assert battle.caster.spell_slots == {'1st': 1} and battle.rolls == battle.original_rolls
    height_before = [battle.combat.entity_positions[actor.id]['z'] for actor in battle.group]
    assert height_before == ([120, 120] if exact_expiry else [0, 60] if safe else [180, 180])

    command = {'combat_id': battle.combat.id, 'request_id': str(uuid4())}
    exit_result = await request(client, battle, 'original-exit-command', exit_path, battle.host, command)
    assert exit_result['combat_over'] and exit_result['outcome'] == 'ended'
    state = await persisted_exit(db_session, battle)
    assert state['world_tick'] == prior_ticks + 1 and not state['combat_active'] and state['combat_id'] is None
    battle.capture('exit-state-summary', {
        'world_tick': state['world_tick'], 'positions': state['positions'], 'active': state['combat_active'],
        'hp': [actor.hp_current for actor in battle.group], 'conditions': [actor.conditions for actor in battle.group],
        'caster_slots': battle.caster.spell_slots, 'dice': battle.rolls,
    })
    child = None
    if exact_expiry:
        assert (battle.first.hp_current, battle.second.hp_current) == (24, 30), (
            'The exit final tick must immediately injure the original first target, then wait for the owned CON choice.',
            exit_result, state['positions'])
        assert list(state['positions'].values()) == [0, 60]
        assert 'prone' in battle.first.conditions and 'prone' not in battle.second.conditions
        assert battle.rolls == battle.original_rolls + [(20, 1)]
        assert battle.first.concentration == 'Protection from Evil and Good'
        assert battle.first.class_resources['indomitable_remaining'] == 1
        owner_view = await request(client, battle, 'owner-waiting-get', session_path, battle.owner)
        observer_view = await request(client, battle, 'host-waiting-get', session_path, battle.host)
        prompt = owner_view['game_state']['pending_exploration_reaction']
        assert prompt['type'] == 'indomitable' and prompt['save_kind'] == 'concentration'
        assert prompt['reactor_character_id'] == battle.first.id and prompt['damage_applied'] == 6
        assert prompt['save_result']['ability'] == 'con' and prompt['save_result']['dc'] == 10
        assert prompt['save_result']['success'] is False
        assert not observer_view['game_state'].get('pending_exploration_reaction')
        assert not exit_result.get('exploration_reaction_prompt')
        child = {'prompt_id': prompt['id'], 'character_id': battle.first.id, 'reaction_type': 'indomitable'}
        await request(client, battle, 'wrong-operator', session_path + '/exploration-reaction',
            battle.host, child, status=403)
        replay = await request(client, battle, 'waiting-exit-replay', exit_path, battle.host, command)
        assert replay == exit_result
        assert await persisted_exit(db_session, battle) == state

        # A mismatched saved exit receipt cannot spend the original owned
        # concentration decision or proceed to the second injury.
        receipt_key = f'end_combat:{command["request_id"]}'
        gameplay = read_gameplay_state(battle.session)
        receipt = gameplay.adjudication.combat_commands[receipt_key]
        fingerprint = receipt.fingerprint
        receipt.fingerprint = 'f' * 64
        write_gameplay_state(battle.session, gameplay)
        await db_session.commit()
        stale = await persisted_exit(db_session, battle)
        await request(client, battle, 'wrong-exit-receipt', session_path + '/exploration-reaction',
            battle.owner, child, status=409)
        assert await persisted_exit(db_session, battle) == stale
        gameplay = read_gameplay_state(battle.session)
        gameplay.adjudication.combat_commands[receipt_key].fingerprint = fingerprint
        write_gameplay_state(battle.session, gameplay)
        await db_session.commit()
        assert await persisted_exit(db_session, battle) == state
        resolved = await request(client, battle, 'original-concentration-choice', session_path + '/exploration-reaction',
            battle.owner, child)
        assert not resolved.get('exploration_reaction_prompt')
    else:
        assert not exit_result.get('exploration_reaction_prompt')
        assert battle.rolls == battle.original_rolls

    terminal = await persisted_exit(db_session, battle)
    assert terminal['world_tick'] == prior_ticks + 1 and terminal['combat_id'] is None
    assert (battle.first.hp_current, battle.second.hp_current) == ((24, 22) if exact_expiry else (30, 30))
    assert list(terminal['positions'].values()) == ([0, 0] if exact_expiry or safe else [120, 120])
    assert [('prone' in actor.conditions) for actor in battle.group] == [exact_expiry] * 2
    assert battle.caster.spell_slots == {'1st': 1}
    assert battle.rolls == battle.original_rolls + ([(20, 1), (20, 20)] if exact_expiry else [])
    assert not any(battle.queues.values())
    if exact_expiry:
        assert battle.first.concentration == 'Protection from Evil and Good'
        assert battle.first.class_resources['indomitable_remaining'] == 0

    final_command = await request(client, battle, 'terminal-exit-replay', exit_path, battle.host, command)
    assert final_command['combat_over'] and not final_command.get('exploration_reaction_prompt')
    rows = final_command.get('feather_fall_expiration_results') or []
    if exact_expiry:
        assert [row['target_id'] for row in rows] == [actor.id for actor in battle.group]
        assert [row['final_damage'] for row in rows] == [6, 8]
        for original, row in zip(battle.original['targets'], rows, strict=True):
            resolution = original['original_trap_resolution']
            assert row['damage_roll'] == resolution['damage_roll']
            assert (row.get('save') or row.get('saving_throw')) == resolution['save']
            assert 'prone' in row['target_state']['conditions']
    else:
        assert not rows
    assert await request(client, battle, 'repeat-terminal-exit', exit_path, battle.host, command) == final_command
    if child:
        restored = await request(client, battle, 'terminal-child-replay', session_path + '/exploration-reaction',
            battle.owner, child)
        assert await request(client, battle, 'repeat-terminal-child', session_path + '/exploration-reaction',
            battle.owner, child) == restored
    # GET must observe the original physical-scene handoff, without needing any
    # world action or extra elapsed time to finish the already-paid consequence.
    view = await request(client, battle, 'terminal-world-get', session_path, battle.owner)
    assert not view['game_state'].get('pending_exploration_reaction')
    assert await persisted_exit(db_session, battle) == terminal
    final_cast = battle.session.game_state[KEY]['casts'][battle.cast_id]
    assert final_cast['stamp'] == battle.original['stamp']
    for original, result in zip(battle.original['targets'], final_cast['targets'], strict=True):
        for key in ('target_id', 'origin', 'original_trap_resolution', 'cast_tick', 'deadline_tick'):
            assert result[key] == original[key]
        assert result['landed'] is (exact_expiry or safe)
        assert result['protected'] is (not exact_expiry and not safe)
