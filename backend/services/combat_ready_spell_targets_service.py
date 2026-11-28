"""Validate the recipients of a held spell when its trigger occurs."""
from fastapi import HTTPException

from services.combat_banishment_cast_service import validate_banishment_targets
from services.combat_core_spell_service import core_spell_kind, resolve_target, field
from services.spell_service import spell_service


def is_magic_missile_ready(ready):
    return ready.get('action_type') == 'spell' and ready.get('magic_missile_policy') == {
        'version': 2, 'damage': 'shared_1d4_plus_1', 'events': 'each_dart'}


def is_slow_ready(ready):
    from services.combat_slow_cast_service import is_slow
    return ready.get('action_type') == 'spell' and is_slow((ready.get('area_cast_snapshot') or {}).get('spell'))


async def ready_slow_area(db, session, combat, actor, ready, selected):
    from services.combat_slow_cast_service import prepare_slow_area

    return await prepare_slow_area(db, session=session, combat=combat, caster=actor, caster_id=actor.id,
        center=ready['aoe_center'], enemies=(session.game_state or {}).get('enemies', []),
        selected_ids=selected, include_origin=ready['area_include_origin'])


def auto_ready_slow_targets(session, choice):
    enemy_ids = {str(enemy['id']) for enemy in (session.game_state or {}).get('enemies', [])}
    return [row['id'] for row in choice['candidates'] if row['id'] in enemy_ids][:choice['max_targets']]


def is_banishment_ready(ready):
    if ready.get('action_type') != 'spell':
        return False
    from services.combat_spell_reference_service import saved_spell_name
    name = saved_spell_name(ready)
    spell = spell_service.get(name) or {}
    return core_spell_kind(name, spell) == 'banishment'


async def validate_release_targets(db, session, combat, actor, ready, selected):
    if is_slow_ready(ready):
        area = await ready_slow_area(db, session, combat, actor, ready, selected)
        return area['creature_ids']
    from services.combat_blight_cast_service import saved_blight_cast
    if saved_blight_cast(ready):
        if selected is not None:
            raise HTTPException(409, '准备的枯萎术使用原受术者，不支持额外目标。')
        return None
    if is_magic_missile_ready(ready):
        from services.combat_magic_missile_service import prepare_magic_missile_plan
        ids = selected if selected is not None else [str(ready['target_id'])]
        if not ids or str(ids[0]) != str(ready['target_id']):
            raise HTTPException(409, '第一枚飞弹须保留触发移动的目标。')
        plan = await prepare_magic_missile_plan(db, session=session, caster=actor, caster_id=actor.id,
            spell_level=ready['spell_level'], target_ids=ids,
            enemies=(session.game_state or {}).get('enemies', []),
            positions=combat.entity_positions or {}, grid=combat.grid_data or {})
        return plan['dart_target_ids']
    from services.combat_acid_splash_service import is_acid_splash, validate_acid_splash_targets
    from services.combat_spell_reference_service import saved_spell_name
    spell = spell_service.get(saved_spell_name(ready)) or {}
    if ready.get('action_type') == 'spell' and is_acid_splash(spell):
        ids = selected if selected is not None else [ready['target_id']]
        if not ids or str(ids[0]) != str(ready['target_id']):
            raise HTTPException(409, '释放时须保留触发移动的目标作为首个目标。')
        return await validate_acid_splash_targets(db, session=session, caster=actor, caster_id=actor.id,
            target_ids=ids, enemies=(session.game_state or {}).get('enemies', []),
            positions=combat.entity_positions or {}, grid=combat.grid_data or {}, spell_range=spell.get('range', 12))
    if not is_banishment_ready(ready):
        if selected is not None:
            raise HTTPException(409, '这个准备法术没有额外目标选择。')
        return None
    ids = selected if selected is not None else [ready['target_id']]
    if not ids or str(ids[0]) != str(ready['target_id']):
        raise HTTPException(409, '释放时须保留触发移动的目标作为首个目标。')
    return await validate_banishment_targets(db, session=session, caster=actor, caster_id=actor.id,
        target_ids=ids, spell_level=ready['spell_level'], enemies=(session.game_state or {}).get('enemies', []),
        positions=combat.entity_positions or {}, grid=combat.grid_data or {})


async def release_target_prompt(db, session, combat, actor, ready):
    if is_slow_ready(ready):
        from services.combat_slow_cast_service import SLOW_MAX_TARGETS

        enemies = (session.game_state or {}).get('enemies', [])
        candidates = []
        for identity in combat.entity_positions or {}:
            try:
                await ready_slow_area(db, session, combat, actor, ready, [str(identity)])
            except HTTPException:
                continue
            target = await resolve_target(db, enemies, identity)
            candidates.append({'id': str(identity), 'name': field(target, 'name') or str(identity)})
        return {'min_targets': 1, 'max_targets': SLOW_MAX_TARGETS, 'candidates': candidates}
    from services.combat_blight_cast_service import saved_blight_cast
    if saved_blight_cast(ready):
        return None
    if is_magic_missile_ready(ready):
        trigger_id = str(ready['target_id'])
        count = int(ready['spell_level']) + 2
        enemies = (session.game_state or {}).get('enemies', [])
        candidates = []
        for identity in combat.entity_positions or {}:
            ids = [trigger_id, str(identity), *([trigger_id] * (count - 2))]
            try:
                await validate_release_targets(db, session, combat, actor, ready, ids)
            except HTTPException:
                continue
            target = await resolve_target(db, enemies, identity)
            candidates.append({'id': str(identity), 'name': field(target, 'name') or str(identity)})
        return {'required_target_id': trigger_id, 'max_targets': count, 'dart_count': count,
            'candidates': candidates}
    from services.combat_acid_splash_service import is_acid_splash, validate_acid_splash_targets
    from services.combat_spell_reference_service import saved_spell_name
    spell = spell_service.get(saved_spell_name(ready)) or {}
    if ready.get('action_type') == 'spell' and is_acid_splash(spell):
        enemies = (session.game_state or {}).get('enemies', [])
        trigger_id = str(ready['target_id'])
        candidates = []
        for identity in combat.entity_positions or {}:
            ids = [trigger_id] if str(identity) == trigger_id else [trigger_id, str(identity)]
            try:
                await validate_acid_splash_targets(db, session=session, caster=actor, caster_id=actor.id,
                    target_ids=ids, enemies=enemies, positions=combat.entity_positions,
                    grid=combat.grid_data or {}, spell_range=spell.get('range', 12))
            except HTTPException:
                continue
            target = await resolve_target(db, enemies, identity)
            candidates.append({'id': str(identity), 'name': field(target, 'name') or str(identity)})
        return {'required_target_id': trigger_id, 'max_targets': 2, 'candidates': candidates}
    if not is_banishment_ready(ready) or ready['spell_level'] <= 4:
        return None
    enemies = (session.game_state or {}).get('enemies', [])
    candidates = []
    for identity in combat.entity_positions or {}:
        try:
            await validate_banishment_targets(db, session=session, caster=actor, caster_id=actor.id,
                target_ids=[identity], spell_level=ready['spell_level'], enemies=enemies,
                positions=combat.entity_positions, grid=combat.grid_data or {})
        except HTTPException:
            continue
        target = await resolve_target(db, enemies, identity)
        candidates.append({'id': str(identity), 'name': field(target, 'name') or str(identity)})
    return {'required_target_id': str(ready['target_id']), 'max_targets': ready['spell_level'] - 3,
        'candidates': candidates}
