from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from models import Character, CombatState
from services import feather_fall_motion_service as motion
from services.combat_feather_fall_expiration_service import (
    KEY, begin_battle_feather_expirations, require_combat_feather_fall_expiration,
    resume_battle_feather_expirations,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.exploration_fall_group_service import KEY as GROUPS, _stamp
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.indomitable_service import PENDING_INDOMITABLE, reroll_failed_save
from tests.unit.test_feather_fall_motion_166 import scene, tick


async def combat_descent(*, count=1, height=660, resolved_trap=True, damage=6, conditions=()):
    session, caster, _ = scene(height)
    targets = [Character(id='falling' if n == 0 else f'falling{n}', session_id=session.id,
        user_id='user', is_player=True, name=f'Target {n}', race='Human', char_class='Fighter', level=9,
        hp_current=30, conditions=[], condition_durations={}, class_resources={}, death_saves=None,
        ability_scores={key: 10 for key in ('str', 'dex', 'con', 'int', 'wis', 'cha')},
        derived={'hp_max': 30}, proficient_saves=[]) for n in range(count)]
    state = read_gameplay_state(session)
    for n, target in enumerate(targets):
        point = state.world.physical_scene.positions['falling']
        state.world.physical_scene.positions[target.id] = point.model_copy(update={'x': 2+n})
    write_gameplay_state(session, state)
    snapshot = motion.prepare_fall_targets(session, {'fall_id': 'fall181', 'landing_z_ft': 0}, targets)
    resolutions = [{'trap_id': 'author-fall', 'name': 'Original shaft', 'target_id': target.id,
        'target_name': target.name, 'save_ability': 'dex', 'save_dc': 15, 'save': {'d20': 2, 'total': 2, 'success': False},
        'damage_dice': '2d6', 'damage_type': 'bludgeoning',
        'damage_roll': {'notation': '2d6', 'rolls': [3, 3+n], 'total': 6+n},
        'rolled_damage': 6+n, 'final_damage': damage+n, 'conditions_applied': list(conditions)}
        for n, target in enumerate(targets)]
    rows = snapshot['targets']
    if resolved_trap:
        frame = {'version': 1, 'id': 'cast181', 'session_id': session.id, 'actor_user_id': 'user',
            'trap': {'is_fall': True, 'landing_z_ft': 0, 'damage_dice': '2d6'}, 'snapshot': snapshot,
            'target_ids': [target.id for target in targets], 'originals': deepcopy(resolutions), 'phase': 'completed'}
        frame['stamp'] = _stamp(frame)
        session.game_state = {**session.game_state, GROUPS: {frame['id']: frame}}
        rows = [{**row, 'original_trap_resolution': deepcopy(resolution)} for row, resolution in zip(rows, resolutions)]
    motion.apply_feather_fall_motion(session, 'cast181', caster.id, rows, snapshot=snapshot)
    party = [caster.id, *[target.id for target in targets]]
    prepared = motion.prepare_feather_fall_combat(session, participant_ids=party,
        grid_data={}, positions={identity: {'x': n+1, 'y': 1} for n, identity in enumerate(party)})
    combat = CombatState(id='combat181', session_id=session.id, round_number=1, current_turn_index=0,
        entity_positions=prepared['positions'], grid_data=prepared['grid_data'], turn_states={},
        turn_order=[{'character_id': identity} for identity in party])
    session.combat_active = True
    motion.bind_feather_fall_combat(session, combat, prepared)
    logs = []
    lookup = {target.id: target for target in targets}
    db = SimpleNamespace(get=AsyncMock(side_effect=lambda model, identity: lookup.get(identity)), add=logs.append)
    return session, combat, targets, db, logs


async def run_boundary(session, combat, db, elapsed):
    await tick(session, elapsed)
    combat.round_number += elapsed
    motion.advance_feather_fall_motion(session, combat=combat)
    return await begin_battle_feather_expirations(db, session=session, combat=combat,
        entity_id='caster', after={'origin': 'test-end-turn'})


async def test_real_descent_applies_saved_trap_once_with_temporary_hp():
    from services.dnd_character_rules import set_temporary_hp, get_temporary_hp
    session, combat, (target,), db, logs = await combat_descent()
    set_temporary_hp(target, 4)
    assert await run_boundary(session, combat, db, 9) == ([], None)
    assert combat.entity_positions[target.id]['z'] == 120
    results, prompt = await run_boundary(session, combat, db, 1)
    assert prompt is None and len(results) == 1
    result = results[0]
    assert result['saving_throw']['d20'] == 2 and result['damage_roll']['rolls'] == [3, 3]
    assert (result['final_damage'], target.hp_current, get_temporary_hp(target)) == (6, 28, 0)
    assert target.conditions == ['prone'] and combat.entity_positions[target.id]['z'] == 0
    assert result['conditions_applied'] == [] and result['conditions_added'] == ['prone']
    assert result['conditions'] == result['target_state']['conditions'] == ['prone']
    assert len(logs) == 1 and logs[0].dice_result['hazard']['final_damage'] == 6
    assert await run_boundary(session, combat, db, 1) == ([], None)
    assert target.hp_current == 28 and len(logs) == 1
    assert KEY not in session.game_state


@pytest.mark.parametrize(('damage', 'expected'), [(0, ['poisoned']), (6, ['poisoned', 'prone'])])
async def test_expiry_preserves_authored_condition_and_adds_prone_only_after_damage(damage, expected):
    session, combat, (target,), db, _ = await combat_descent(damage=damage, conditions=('poisoned',))
    results, prompt = await run_boundary(session, combat, db, 10)
    assert prompt is None
    assert target.hp_current == 30 - damage
    assert target.conditions == expected
    assert results[0]['conditions_applied'] == ['poisoned']
    assert results[0]['conditions_added'] == expected
    assert results[0]['target_state']['conditions'] == expected
    assert combat.entity_positions[target.id]['z'] == 0


@pytest.mark.parametrize('invalid', ['other column', 'missing position', 'wall', 'wrong source', 'tampered', 'safe landing'])
async def test_known_source_is_required_and_natural_expiration_is_left_pending(invalid):
    session, combat, (target,), db, logs = await combat_descent(
        resolved_trap=invalid != 'wrong source', height=600 if invalid == 'safe landing' else 660)
    if invalid == 'other column':
        combat.entity_positions[target.id]['x'] = 8
    elif invalid == 'missing position':
        combat.entity_positions.pop(target.id)
    elif invalid == 'wall':
        combat.grid_data['2_1'] = 'wall'
    elif invalid == 'tampered':
        row = session.game_state[motion.KEY]['casts']['cast181']['targets'][0]
        row['original_trap_resolution']['final_damage'] = 29
    assert await run_boundary(session, combat, db, 10) == ([], None)
    assert target.hp_current == 30 and not logs
    row = session.game_state[motion.KEY]['casts']['cast181']['targets'][0]
    expected = 'landed' if invalid == 'safe landing' else 'needs_fall_resolution'
    assert row['status'] == expected and 'expiry_event_id' not in row


async def test_indomitable_stops_then_resumes_original_target_order(monkeypatch):
    session, combat, (first, second), db, logs = await combat_descent(count=2)
    first.concentration = 'Bless'
    first.class_resources = {'indomitable_remaining': 1}
    from services import dnd_rules
    monkeypatch.setattr(dnd_rules, 'roll_saving_throw', lambda *args, **kwargs: {
        'ability': 'con', 'dc': 10, 'd20': 2, 'modifier': 0, 'total': 2, 'success': False})
    results, prompt = await run_boundary(session, combat, db, 10)
    assert [target.hp_current for target in (first, second)] == [24, 30]
    assert results[0]['target_id'] == first.id and prompt['reactor_character_id'] == first.id
    assert 'continuation' not in prompt
    state = get_turn_state(combat, first.id)
    pending = state[PENDING_INDOMITABLE]
    req = SimpleNamespace(pending_reaction_id=pending['pending_reaction_id'],
        combat_id=combat.id, target_id=first.id, pending_spell_id=None)
    saved = pending['continuation']
    first_position = deepcopy(combat.entity_positions[first.id])
    combat.entity_positions[first.id]['z'] = 10
    with pytest.raises(HTTPException, match='位置'):
        require_combat_feather_fall_expiration(session, combat, first, req, saved)
    combat.entity_positions[first.id] = first_position
    require_combat_feather_fall_expiration(session, combat, first, req, saved)
    save = reroll_failed_save(first, pending['save_result'], roller=lambda _: {'total': 20})
    state.pop(PENDING_INDOMITABLE)
    save_turn_state(combat, first.id, state)
    final, prompt, finished = await resume_battle_feather_expirations(db, session=session,
        combat=combat, character=first, req=req, continuation=saved, save=save)
    assert prompt is None and [result['target_id'] for result in final] == [first.id, second.id]
    assert [target.hp_current for target in (first, second)] == [24, 23]
    assert first.concentration == 'Bless' and first.class_resources['indomitable_remaining'] == 0
    assert finished['concentration_check']['d20'] == 20
    assert finished['concentration_check']['damage_applied'] == 6
    assert KEY not in session.game_state
    assert len(logs) == 3
