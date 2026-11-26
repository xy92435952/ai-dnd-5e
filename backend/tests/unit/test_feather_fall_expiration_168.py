from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from models import Character
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.unit.test_feather_fall_motion_166 import scene, tick


async def expired(*, count=1, height=660):
    from services.feather_fall_motion_service import prepare_fall_targets, apply_feather_fall_motion, advance_feather_fall_motion
    from services.exploration_fall_group_service import KEY as GROUPS, _stamp
    session, caster, _ = scene(height)
    session.is_multiplayer = False
    targets = [Character(id='falling' if i == 0 else f'falling{i}', session_id=session.id,
        user_id='user', is_player=True, name=f'Falling{i}', race='Human', char_class='Fighter', level=1,
        hp_current=30, conditions=[], condition_durations={}, class_resources={}, death_saves=None,
        ability_scores={key: 10 for key in ('str', 'dex', 'con', 'int', 'wis', 'cha')},
        derived={'hp_max': 30}, proficient_saves=[], concentration=None) for i in range(count)]
    state = read_gameplay_state(session)
    for i, target in enumerate(targets):
        state.world.physical_scene.positions[target.id] = state.world.physical_scene.positions['falling'].model_copy(update={'x': 2+i})
    write_gameplay_state(session, state)
    snapshot = prepare_fall_targets(session, {'fall_id': 'fall168', 'landing_z_ft': 0}, targets)
    resolutions = [{'trap_id': 'author-fall', 'name': 'Original fall', 'target_id': target.id,
        'target_name': target.name, 'save_ability': 'dex', 'save_dc': 30,
        'save': {'d20': 1, 'total': 1, 'success': False}, 'saved': False,
        'damage_dice': '2d6', 'damage_type': 'fall', 'damage_roll': {'notation': '2d6', 'rolls': [3, 3], 'total': 6},
        'rolled_damage': 6, 'half_on_save': False, 'final_damage': 6,
        'conditions_applied': ['prone'], 'mutates_hp': False} for target in targets]
    rows = [{**row, 'original_trap_resolution': deepcopy(resolutions[i])} for i, row in enumerate(snapshot['targets'])]
    frame = {'version': 1, 'id': 'cast168', 'session_id': session.id, 'actor_user_id': 'user',
        'trap': {'is_fall': True, 'landing_z_ft': 0, 'damage_dice': '2d6'}, 'snapshot': snapshot,
        'target_ids': [target.id for target in targets], 'originals': deepcopy(resolutions),
        'resolutions': deepcopy(resolutions), 'phase': 'completed'}
    frame['stamp'] = _stamp(frame)
    session.game_state = {**session.game_state, GROUPS: {'cast168': frame}}
    apply_feather_fall_motion(session, 'cast168', caster.id, rows, snapshot=snapshot)
    await tick(session, 10)
    advance_feather_fall_motion(session)
    actors = {target.id: target for target in targets}
    db = SimpleNamespace(get=AsyncMock(side_effect=lambda model, identity: actors.get(identity)), add=lambda _: None)
    return session, targets, db


async def test_expiry_applies_saved_damage_once_through_temporary_hp_and_lands_without_reroll(monkeypatch):
    from services.feather_fall_expiration_service import advance_feather_fall_expirations
    from services.dnd_character_rules import set_temporary_hp, get_temporary_hp
    from services import dnd_dice
    session, targets, db = await expired()
    set_temporary_hp(targets[0], 4)
    monkeypatch.setattr(dnd_dice, 'roll_dice', lambda *args, **kwargs: pytest.fail('saved fall cannot reroll'))
    result = await advance_feather_fall_expirations(db, session)
    assert targets[0].hp_current == 28 and get_temporary_hp(targets[0]) == 0
    assert 'prone' in targets[0].conditions
    assert read_gameplay_state(session).world.physical_scene.positions['falling'].z == 0
    row = result['target_results'][0]
    assert row['damage_roll']['rolls'] == [3, 3] and row['save']['d20'] == 1
    assert row['damage_application']['damage'] == 6
    before = deepcopy((session.game_state, targets[0].hp_current, targets[0].class_resources))
    assert not (await advance_feather_fall_expirations(db, session))['target_results']
    assert (session.game_state, targets[0].hp_current, targets[0].class_resources) == before


@pytest.mark.parametrize('fault', ['column', 'height', 'missing_original', 'tampered_original', 'early_invalid', 'combat'])
async def test_untrusted_or_nonexpired_rows_remain_unapplied(fault):
    from services.feather_fall_expiration_service import advance_feather_fall_expirations
    from services.feather_fall_motion_service import KEY
    session, targets, db = await expired()
    row = session.game_state[KEY]['casts']['cast168']['targets'][0]
    if fault in {'column', 'height'}:
        state = read_gameplay_state(session)
        if fault == 'column': state.world.physical_scene.positions['falling'].x = 8
        else: state.world.physical_scene.positions['falling'].z = 1
        write_gameplay_state(session, state)
    elif fault == 'missing_original': row.pop('original_trap_resolution')
    elif fault == 'tampered_original': row['original_trap_resolution']['final_damage'] = 29
    elif fault == 'early_invalid': row['current_z'] = 130
    elif fault == 'combat': session.combat_active = True
    before = deepcopy(session.game_state)
    assert not (await advance_feather_fall_expirations(db, session))['target_results']
    assert targets[0].hp_current == 30 and session.game_state == before


async def test_existing_prompt_is_not_overwritten_or_charged():
    from services.feather_fall_expiration_service import advance_feather_fall_expirations
    from services.exploration_reaction_service import persist_pending_exploration_reaction
    session, targets, db = await expired()
    persist_pending_exploration_reaction(session, {'id': 'unrelated', 'type': 'counterspell'})
    before = deepcopy(session.game_state)
    await advance_feather_fall_expirations(db, session)
    assert session.game_state == before and targets[0].hp_current == 30


async def test_two_concentration_waits_resume_in_order_and_never_reapply_injury(monkeypatch):
    from services.feather_fall_expiration_service import advance_feather_fall_expirations, resume_feather_fall_expirations
    from services.exploration_reaction_service import (pending_exploration_reaction,
        persist_pending_exploration_reaction, clear_pending_exploration_reaction)
    from services import exploration_concentration_service
    session, targets, db = await expired(count=2)
    calls = []
    async def concentration(db, session, target, damage, **kwargs):
        calls.append((target.id, damage))
        prompt = {'id': f'con:{target.id}', 'type': 'indomitable', 'save_kind': 'concentration',
            'reactor_user_id': 'user', 'reactor_character_id': target.id, 'target_character_id': target.id,
            '_concentration_check': {'spell_name': 'Fly', 'damage_applied': damage}}
        persist_pending_exploration_reaction(session, prompt)
        return prompt, None
    monkeypatch.setattr(exploration_concentration_service, 'check_exploration_damage', concentration)
    first = await advance_feather_fall_expirations(db, session)
    assert first['pending_concentration'] and [t.hp_current for t in targets] == [24, 30]
    raw = deepcopy(pending_exploration_reaction(session))
    before = deepcopy((session.game_state, calls))
    await advance_feather_fall_expirations(db, session)
    assert (session.game_state, calls) == before
    wrong = {**raw, 'target_character_id': targets[1].id}
    clear_pending_exploration_reaction(session)  # The shared resolver owns the CON choice.
    with pytest.raises(HTTPException):
        await resume_feather_fall_expirations(db, session, wrong)
    second = await resume_feather_fall_expirations(db, session, raw)
    assert second['pending_concentration'] and [t.hp_current for t in targets] == [24, 24]
    raw2 = deepcopy(pending_exploration_reaction(session))
    clear_pending_exploration_reaction(session)
    final = await resume_feather_fall_expirations(db, session, raw2)
    assert not final['pending_concentration'] and len(final['target_results']) == 2
    assert calls == [('falling', 6), ('falling1', 6)]
    assert '_feather_fall_expiration' not in (first.get('exploration_reaction_prompt') or {})
