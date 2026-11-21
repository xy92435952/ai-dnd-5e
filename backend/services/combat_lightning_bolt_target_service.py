"""Prepare Lightning Bolt's line from trusted occupied cells and scene objects."""
from fastapi import HTTPException

from services.combat_area_target_service import area_point
from services.combat_burning_hands_target_service import burning_direction, direction_from_point
from services.combat_core_spell_service import field, resolve_target
from services.combat_lightning_bolt_geometry import lightning_bolt_cells


def lightning_bolt_direction(value, *, origin=None, center=None):
    try:
        return direction_from_point(origin, center) if value is None and origin is not None else burning_direction(value)
    except HTTPException:
        raise HTTPException(400, '请选择闪电箭的有效朝向。') from None


def validate_lightning_bolt_aim(ready):
    if type(ready.get('area_include_origin')) is not bool:
        raise HTTPException(409, '原准备闪电箭缺少原点选择。')
    try:
        lightning_bolt_direction(ready.get('aoe_direction'))
    except HTTPException:
        raise HTTPException(409, '原准备闪电箭缺少有效的原朝向。') from None


async def prepare_lightning_bolt_area(db, *, session, combat, caster, caster_id, center,
        enemies, direction=None, include_origin=False):
    from services.combat_banishment_service import is_banished
    from services.combat_lightning_bolt_object_service import (
        collect_lightning_bolt_objects, prepare_lightning_bolt_object_targets,
    )
    from services.combat_presence_service import require_present
    from services.combat_spell_cover_service import analyze_spell_save_cover
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of

    require_present(caster, status_code=400)
    if combat is None or type(include_origin) is not bool:
        raise HTTPException(400, '闪电箭需要当前战场及明确的原点选择。')
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    origin = area_point(positions.get(str(caster_id)))
    direction = lightning_bolt_direction(direction, origin=origin, center=center)
    cells = lightning_bolt_cells(origin, direction, grid, include_origin=include_origin)
    identities = list(dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions]))
    caster_plane = plane_of(caster, session)
    creature_ids, cover = [], {}
    for identity in identities:
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor, session) != caster_plane or field(actor, 'present', True) is False:
            continue
        location = area_point(positions.get(identity))
        if (location['x'], location['y']) not in cells:
            continue
        creature_ids.append(identity)
        cover[identity] = analyze_spell_save_cover(grid_data=grid, positions=positions,
            caster_id=caster_id, target_id=identity, spell={'name_en': 'Lightning Bolt', 'template': 'line'},
            save_ability='dex', direct_target=True)

    object_ids = [row['id'] for row in collect_lightning_bolt_objects(session, combat)
        if (row['position']['x'], row['position']['y']) in cells]
    return {'version': 5, 'kind': 'lightning_bolt', 'center': origin, 'direction': direction,
        'include_origin': include_origin, 'creature_ids': creature_ids, 'inorganic_ids': [],
        'save_cover': cover, 'objects': prepare_lightning_bolt_object_targets(session, combat, object_ids)}
