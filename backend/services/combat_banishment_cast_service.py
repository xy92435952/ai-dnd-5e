"""Banishment admission and initial saves; public support stays gated until B06c."""
from uuid import uuid4

from fastapi import HTTPException

from services.combat_banishment_service import begin_banishment, is_banished
from services.combat_core_spell_service import field, resolve_target, sight_blocked
from services.combat_fear_service import can_see_fear_source
from services.combat_grid_service import chebyshev_distance
from services.weapon_bond_service import plane_of


async def validate_banishment_targets(db, *, session, caster, caster_id, target_ids,
        spell_level, enemies, positions, grid):
    if type(spell_level) is not int or not 4 <= spell_level <= 9:
        raise HTTPException(400, '放逐术需要 4–9 环法术位。')
    ids = [str(key) for key in target_ids]
    if not ids or len(ids) != len(set(ids)) or len(ids) > spell_level - 3:
        raise HTTPException(400, f'本次放逐可选择 1–{spell_level - 3} 个不同目标。')
    origin = positions.get(str(caster_id))
    if not origin or is_banished(caster):
        raise HTTPException(400, '施法者必须在当前战场。')
    from services.session_access_service import assert_character_in_session
    from services.dnd_rules import get_life_state
    for target_id in ids:
        target = await resolve_target(db, enemies, target_id)
        if target is not None and not isinstance(target, dict):
            await assert_character_in_session(target, session, db)
        point = positions.get(target_id)
        if target is None or not point or is_banished(target) or get_life_state(target) == 'dead':
            raise HTTPException(400, '请选择仍在战场且未死亡的生物。')
        if plane_of(target, session).casefold() != plane_of(caster, session).casefold():
            raise HTTPException(400, '放逐目标必须与施法者位于同一位面。')
        if chebyshev_distance(origin, point) > 12:
            raise HTTPException(400, '放逐目标必须在 60 尺内。')
        if sight_blocked(grid, origin, point) or not can_see_fear_source(caster, target, origin, point, grid):
            raise HTTPException(400, '施法者必须能够看见放逐目标，且不能隔着实体障碍。')
    return ids


async def apply_banishment_cast(db, *, session, combat, caster_id, spell_level, enemies,
        target_ids, spell_save_dc, resolved_saves=None, roller=None,
        use_bardic_inspiration=False, bardic_inspiration_roll=None, bardic_target_id=None):
    from services.combat_spell_application_service import SpellApplicationResult
    from services.combat_spell_effect_service import roll_spell_save
    if session is None or combat is None:
        raise HTTPException(400, '放逐术目前需要有效战斗。')
    result = SpellApplicationResult(enemies_changed=True)
    saves, failed = {}, []
    bardic_spend_state = {'spent': False}
    for target_id in target_ids:
        saved = await roll_spell_save(db, enemies, target_id, save_ability='cha',
            spell_save_dc=spell_save_dc, caster_id=caster_id, combat=combat, session=session,
            resolved_saves=resolved_saves, d20_roller=roller, use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_inspiration_roll, bardic_target_id=bardic_target_id,
            bardic_spend_state=bardic_spend_state)
        saves[target_id] = saved
        if not saved['success']:
            failed.append(target_id)
    summary = await begin_banishment(db, session=session, combat=combat, caster_id=caster_id,
        target_ids=failed, spell_level=spell_level, cast_id=str(uuid4()))
    records = {row['target_id']: row for row in summary['targets']}
    from services.combat_banishment_hooks import public_banishments
    public = public_banishments(combat)
    for target_id in target_ids:
        target = await resolve_target(db, enemies, target_id)
        row = {'target_id': target_id, 'target_name': field(target, 'name'),
            'save': saves[target_id], 'new_hp': field(target, 'hp_current'),
            'hp_current': field(target, 'hp_current'), 'conditions': field(target, 'conditions', []) or [],
            'condition_durations': field(target, 'condition_durations', {}) or {},
            'class_resources': {key: value for key, value in (field(target, 'class_resources', {}) or {}).items()
                if not isinstance(target, dict) or key not in {'native_plane', 'current_plane', 'current_location_id', 'condition_sources', '_condition_time_bookmarks'}},
            'banishment': public.get(target_id),
            'banishment_status': records.get(target_id, {}).get('status', 'saved'),
            'native_plane_assumed': records.get(target_id, {}).get('native_plane_assumed', False)}
        result.aoe_results.append(row)
    result.dice_detail = {'banishment_results': result.aoe_results,
        'mechanical_summary': '；'.join(f"{r['target_name']}：" + (
            '魅力豁免成功' if r['save']['success'] else '暂时离场，等待专注结束或十轮届满' if r['banishment_status'] == 'active'
            else '专注已结束，目标返场') for r in result.aoe_results)}
    if len(result.aoe_results) == 1:
        result.target_state = result.aoe_results[0]
        result.target_new_hp = result.target_state['new_hp']
        result.save_detail = result.target_state['save']
    return result
