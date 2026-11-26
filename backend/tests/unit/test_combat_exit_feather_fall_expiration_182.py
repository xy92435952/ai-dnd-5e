from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from schemas.long_casting import CombatWorldClock
from services import feather_fall_motion_service as motion
from services.exploration_reaction_service import pending_exploration_reaction
from services.feather_fall_expiration_service import (
    KEY, finish_battle_exit_feather_fall_expirations, require_feather_fall_expiration,
    resume_feather_fall_expirations,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.unit.test_combat_feather_fall_expiration_181 import combat_descent
from tests.unit.test_feather_fall_motion_166 import tick


async def leave(session, combat, elapsed):
    await tick(session, 9)
    combat.round_number = 10
    motion.advance_feather_fall_motion(session, combat=combat)
    await tick(session, elapsed)
    motion.advance_feather_fall_motion(session, combat=combat)
    state = read_gameplay_state(session)
    state.adjudication.combat_clock = CombatWorldClock(combat_id=combat.id, round_number=10, closed=True)
    state.world.physical_scene = None
    write_gameplay_state(session, state)
    motion.handoff_feather_fall_motion(session, combat)
    session.combat_active = False


def origin(combat):
    return {'key': 'end_combat:one', 'actor_id': 'caster', 'combat_id': combat.id,
        'payload': {'request_id': 'one'}}


@pytest.mark.parametrize('anchored', [True, False])
async def test_handoff_settles_known_injury_without_extra_tick_or_reapplication(anchored):
    from services.dnd_character_rules import get_temporary_hp, set_temporary_hp

    session, combat, (target,), db, logs = await combat_descent()
    set_temporary_hp(target, 4)
    target.conditions = ['unconscious']
    target.condition_durations = {'magical_sleep': 2, 'unconscious': 2}
    await leave(session, combat, 1)
    assert world_tick(session) == 10
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 60
    assert 'combat_binding' not in session.game_state[motion.KEY]

    anchor = origin(combat) if anchored else None
    reply = await finish_battle_exit_feather_fall_expirations(db, session, combat, origin=anchor)
    assert reply['exploration_reaction_prompt'] is None
    result, = reply['feather_fall_expiration_results']
    assert result['damage_roll']['rolls'] == [3, 3] and result['save']['d20'] == 2
    assert result['conditions_applied'] == [] and result['conditions_added'] == ['prone']
    assert result['target_state']['conditions'] == ['prone']
    assert result['position'] == {'x': 2, 'y': 1, 'z': 0}
    assert (target.hp_current, get_temporary_hp(target)) == (28, 0)
    assert not target.condition_durations
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 0

    settled = deepcopy(session.game_state)
    assert await finish_battle_exit_feather_fall_expirations(db, session, combat, origin=anchor) == {}
    assert session.game_state == settled and world_tick(session) == 10
    assert target.hp_current == 28 and len(logs) == 1


@pytest.mark.parametrize(('height', 'elapsed', 'known', 'expected_z'),
    [(660, 0, True, 120), (600, 1, True, 0), (660, 1, False, 60)])
async def test_exit_leaves_safe_or_unsettleable_landings_intact(height, elapsed, known, expected_z):
    session, combat, (target,), db, logs = await combat_descent(height=height, resolved_trap=known)
    await leave(session, combat, elapsed)
    before = deepcopy(session.game_state)
    assert await finish_battle_exit_feather_fall_expirations(db, session, combat) == {}
    assert session.game_state == before and world_tick(session) == 9 + elapsed
    assert target.hp_current == 30 and not target.conditions and not logs
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == expected_z


async def test_closed_combat_identity_required_before_expiration():
    session, combat, (target,), db, _ = await combat_descent()
    await leave(session, combat, 1)
    before = deepcopy(session.game_state)
    foreign = SimpleNamespace(id='different', session_id=session.id)
    assert await finish_battle_exit_feather_fall_expirations(db, session, foreign) == {}
    with pytest.raises(HTTPException, match='原离战指令'):
        await finish_battle_exit_feather_fall_expirations(db, session, combat,
            origin={**origin(combat), 'combat_id': foreign.id})
    assert session.game_state == before and target.hp_current == 30


async def test_original_exit_binds_next_injury_to_actual_concentration_reroll(monkeypatch):
    from services import dnd_rules
    from services.exploration_concentration_service import resolve_exploration_concentration

    session, combat, (first, second), db, _ = await combat_descent(count=2)
    first.concentration = 'Bless'
    first.class_resources = {'indomitable_remaining': 1}
    monkeypatch.setattr(dnd_rules, 'roll_saving_throw', lambda *args, **kwargs: {
        'ability': 'con', 'dc': 10, 'd20': 2, 'modifier': 0, 'total': 2, 'success': False})
    monkeypatch.setattr(dnd_rules, 'roll_dice', lambda _: {'total': 20})
    await leave(session, combat, 1)

    anchor = origin(combat)
    reply = await finish_battle_exit_feather_fall_expirations(db, session, combat, origin=anchor)
    prompt = reply['exploration_reaction_prompt']
    pending = deepcopy(pending_exploration_reaction(session))
    assert prompt['reactor_character_id'] == first.id and prompt['damage_applied'] == 6
    assert prompt['save_result']['dc'] == 10
    assert [first.hp_current, second.hp_current] == [24, 30]
    assert [pos.z for key, pos in read_gameplay_state(session).world.physical_scene.positions.items()
        if key in {first.id, second.id}] == [0, 60]
    assert require_feather_fall_expiration(session, pending)[1]['exit_origin'] == anchor
    assert 'exit_origin' not in prompt and '_feather_fall_expiration' not in prompt
    before = deepcopy(session.game_state)
    assert await finish_battle_exit_feather_fall_expirations(db, session, combat, origin=anchor) == reply
    assert await finish_battle_exit_feather_fall_expirations(db, session, combat,
        origin={**anchor, 'key': 'end_combat:another'}) == {}
    assert session.game_state == before

    # An altered receipt binding cannot reach the caller's resource-spending step.
    active = session.game_state[KEY]['active_id']
    saved = session.game_state[KEY]['batches'][active]['exit_origin']
    saved['key'] = 'end_combat:tampered'
    with pytest.raises(HTTPException, match='原离战指令'):
        require_feather_fall_expiration(session, pending)
    saved['key'] = anchor['key']
    batch = session.game_state[KEY]['batches'][active]
    del batch['exit_origin']
    with pytest.raises(HTTPException, match='原离战指令'):
        require_feather_fall_expiration(session, pending)
    batch['exit_origin'] = saved
    assert first.class_resources['indomitable_remaining'] == 1

    log = await resolve_exploration_concentration(db, session, first, pending,
        SimpleNamespace(reaction_type='indomitable', prompt_id=pending['id'], indomitable_die=None))
    final = await resume_feather_fall_expirations(db, session, pending, concentration_check=log.dice_result)
    assert not final['exploration_reaction_prompt'] and not pending_exploration_reaction(session)
    assert [result['target_id'] for result in final['target_results']] == [first.id, second.id]
    assert final['target_results'][0]['concentration_check']['d20'] == 20
    assert final['target_results'][0]['concentration_check']['damage_applied'] == 6
    assert [first.hp_current, second.hp_current] == [24, 23]
    assert first.concentration == 'Bless' and first.class_resources['indomitable_remaining'] == 0
    assert first.conditions == second.conditions == ['prone'] and world_tick(session) == 10
