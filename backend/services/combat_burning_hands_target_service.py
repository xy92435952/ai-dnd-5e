"""Burning Hands: authoritative planar cone and original DEX cover facts."""
from copy import deepcopy
import math
import re

from fastapi import HTTPException

from services.combat_area_target_service import area_point, shatter_path_blocked
from services.combat_core_spell_service import resolve_target, field


def burning_direction(value, *, name='燃烧之手'):
    if isinstance(value, str) and re.fullmatch(r'-?1_(-?1|0)|0_-?1|-?1_0', value):
        x, y = map(int, value.split('_'))
        return {'x': x, 'y': y}
    if (isinstance(value, dict) and all(type(value.get(k)) is int and -1 <= value[k] <= 1 for k in ('x', 'y'))
            and (value['x'] or value['y'])):
        return {k: value[k] for k in ('x', 'y')}
    raise HTTPException(400, f'请选择{name}的有效朝向。')


def direction_from_point(origin, point, *, name='燃烧之手'):
    target = area_point(point)
    return burning_direction({k: (target[k] > origin[k]) - (target[k] < origin[k]) for k in ('x', 'y')}, name=name)


def validate_saved_area_aim(ready, snapshot, spell_level):
    if spell_level != snapshot['spell_level']:
        raise HTTPException(409, '原准备范围法术环位不一致。')
    if snapshot['spell'].get('name_en') == 'Thunderwave':
        from services.combat_thunderwave_target_service import validate_thunderwave_aim
        validate_thunderwave_aim(ready)
    elif snapshot['spell'].get('name_en') == 'Lightning Bolt':
        from services.combat_lightning_bolt_target_service import validate_lightning_bolt_aim
        validate_lightning_bolt_aim(ready)
    elif snapshot['spell'].get('name_en') == 'Fireball':
        from services.combat_fireball_target_service import fireball_point
        try:
            fireball_point(ready.get('aoe_center'))
        except HTTPException:
            raise HTTPException(409, '原准备火球术缺少有效的原爆点选择。') from None
    elif snapshot['spell'].get('name_en') == 'Burning Hands':
        if type(ready.get('area_include_origin')) is not bool:
            raise HTTPException(409, '原准备燃烧之手缺少原点选择，不能从当前目标补齐。')
        try:
            burning_direction(ready.get('aoe_direction'))
        except HTTPException:
            raise HTTPException(409, '原准备燃烧之手缺少原朝向，不能从当前目标补齐。') from None
    elif snapshot['spell'].get('name_en') == 'Color Spray':
        from services.combat_color_spray_service import validate_color_spray_aim
        validate_color_spray_aim(ready)
    elif snapshot['spell'].get('name_en') == 'Ice Storm':
        from services.combat_ice_storm_target_service import ice_storm_point
        try:
            ice_storm_point(ready.get('aoe_center'))
        except HTTPException:
            raise HTTPException(409, '原准备冰风暴缺少有效的圆心。') from None
    elif snapshot['spell'].get('name_en') == 'Sleep':
        from services.combat_area_target_service import sphere_point
        try:
            sphere_point(ready.get('aoe_center'), '睡眠术')
        except HTTPException:
            raise HTTPException(409, '原准备睡眠术缺少有效的球心。') from None
    elif snapshot['spell'].get('name_en') == 'Confusion':
        from services.combat_confusion_cast_service import confusion_point
        try:
            confusion_point(ready.get('aoe_center'))
        except HTTPException:
            raise HTTPException(409, '原准备混乱术缺少有效的球心。') from None
    elif snapshot['spell'].get('name_en') == 'Slow':
        from services.combat_slow_cast_service import slow_placement
        try:
            slow_placement(ready.get('aoe_center'))
        except HTTPException:
            raise HTTPException(409, '原准备缓慢术缺少有效的立方原点和出发面。') from None
        if type(ready.get('area_include_origin')) is not bool:
            raise HTTPException(409, '原准备缓慢术缺少原点选择。')
    elif not ready.get('aoe_center'):
        raise HTTPException(409, '原准备碎裂术缺少原中心或环位不一致。')


def burning_member(origin, direction, point, *, include_origin=False, use_elevation=False):
    # User ruling 2026-11-16: sample cell centres in a 15-ft long cone,
    # width equal to axial distance; eight compass headings, inclusive edges.
    dx, dy = point['x'] - origin['x'], point['y'] - origin['y']
    dz = (point.get('z', 0) - origin.get('z', 0)) / 5 if use_elevation else 0
    if dx == dy == 0:
        return include_origin and dz == 0
    length = math.hypot(direction['x'], direction['y'])
    forward = (dx * direction['x'] + dy * direction['y']) / length
    lateral = abs(dx * direction['y'] - dy * direction['x']) / length
    return 0 < forward <= 3 + 1e-9 and math.hypot(lateral, dz) <= forward / 2 + 1e-9


async def prepare_burning_hands_area(db, *, session, combat, caster, caster_id, center,
        enemies, direction=None, include_origin=False):
    from services.combat_presence_service import require_present
    from services.combat_banishment_service import is_banished
    from services.dnd_rules import get_life_state
    from services.weapon_bond_service import plane_of
    from services.session_access_service import assert_character_in_session
    from services.combat_spell_cover_service import analyze_spell_save_cover
    from services.combat_burning_hands_object_service import collect_burning_hands_objects, prepare_burning_hands_object_targets
    require_present(caster, status_code=400)
    if combat is None or type(include_origin) is not bool:
        raise HTTPException(400, '燃烧之手需要当前战场及明确的原点选择。')
    origin = area_point((combat.entity_positions or {}).get(str(caster_id)))
    direction = burning_direction(direction) if direction is not None else direction_from_point(origin, center)
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    ids, cover = [], {}
    identities = list(dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions]))
    for identity in identities:
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor) != plane_of(caster) or field(actor, 'present', True) is False:
            continue
        point = area_point(positions.get(identity))
        if burning_member(origin, direction, point, include_origin=include_origin) and not shatter_path_blocked(grid, origin, point):
            ids.append(identity)
            cover[identity] = analyze_spell_save_cover(grid_data=grid, positions=positions,
                caster_id=caster_id, target_id=identity, spell={'name_en': 'Burning Hands', 'template': 'cone'},
                save_ability='dex', direct_target=True)
    objects = []
    for row in collect_burning_hands_objects(session, combat):
        point = area_point(row['position'])
        if burning_member(origin, direction, point, include_origin=include_origin) and not shatter_path_blocked(grid, origin, point):
            objects.append(row['id'])
    from services.combat_prop_service import combustible_props
    fire_cells = {(x, y) for x in range(max(0, origin['x'] - 3), min(20, origin['x'] + 4))
                  for y in range(max(0, origin['y'] - 3), min(12, origin['y'] + 4))
                  if (burning_member(origin, direction, area_point({'x': x, 'y': y}), include_origin=include_origin)
                      and not shatter_path_blocked(grid, origin, {'x': x, 'y': y}))}
    fire_props = combustible_props(grid, fire_cells)
    return {'version': 2, 'kind': 'burning_hands', 'center': deepcopy(origin),
        **({'fire_props': fire_props} if fire_props else {}),
        'direction': deepcopy(direction), 'include_origin': include_origin,
        'creature_ids': ids, 'inorganic_ids': [], 'save_cover': cover,
        'objects': prepare_burning_hands_object_targets(session, combat, objects)}
