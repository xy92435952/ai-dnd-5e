"""Authoritative sphere and membership for one 2014 Confusion cast."""
from fastapi import HTTPException

from services.combat_area_target_service import (
    sphere_affects as confusion_affects, sphere_board_position, sphere_point, spell_sphere_center,
)


CONFUSION_LEVEL = 4
CONFUSION_DURATION_ROUNDS = 10


def is_confusion(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == 'Confusion'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def confusion_point(value):
    return sphere_point(value, '混乱术')


def confusion_center(start, chosen, grid):
    return spell_sphere_center(start, chosen, grid, '混乱术')


def confusion_radius(spell_level):
    return 10 + 5 * (spell_level - CONFUSION_LEVEL)


async def prepare_confusion_area(db, *, session, combat, caster, caster_id, center, enemies, spell_level):
    from services.combat_banishment_service import is_banished
    from services.combat_core_spell_service import field, resolve_target
    from services.combat_presence_service import require_present
    from services.dnd_rules import get_life_state
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of

    require_present(caster, status_code=400)
    if combat is None:
        raise HTTPException(400, '混乱术需要当前战场。')
    if type(spell_level) is not int or not CONFUSION_LEVEL <= spell_level <= 9:
        raise HTTPException(400, '混乱术需要四环或更高法术位。')
    grid, positions = combat.grid_data or {}, combat.entity_positions or {}
    requested = confusion_point(center)
    center = confusion_center(positions.get(str(caster_id)), requested, grid)
    radius = confusion_radius(spell_level)
    identities = dict.fromkeys([str(row['character_id']) for row in combat.turn_order or []
        if isinstance(row, dict) and row.get('character_id')] + [str(key) for key in positions])
    plane = plane_of(caster, session)
    targets = []
    for identity in identities:
        if not confusion_affects(center, positions.get(identity), grid, radius):
            continue
        actor = await resolve_target(db, enemies, identity)
        if actor is None or is_banished(actor) or get_life_state(actor) == 'dead':
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        if plane_of(actor, session) == plane and field(actor, 'present', True) is not False:
            targets.append(identity)
    return {'version': 7, 'kind': 'confusion', 'center': center, 'requested_center': requested, 'radius_ft': radius,
        'creature_ids': targets, 'inorganic_ids': [], 'objects': []}


def require_confusion_area(plan, snapshot):
    level = snapshot.get('spell_level')
    if (plan.get('version') != 7 or plan.get('kind') != 'confusion'
            or not is_confusion(snapshot.get('spell')) or type(level) is not int or not CONFUSION_LEVEL <= level <= 9
            or not sphere_board_position(plan.get('center')) or not sphere_board_position(plan.get('requested_center'))
            or plan['center'].get('z', 0) != plan['requested_center'].get('z', 0)
            or plan.get('radius_ft') != confusion_radius(level)
            or plan.get('inorganic_ids') or plan.get('objects')):
        raise HTTPException(409, '混乱术缺少与原施法相符的范围计划，请刷新。')
