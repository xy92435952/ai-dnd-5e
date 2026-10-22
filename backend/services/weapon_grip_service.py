"""2014 attack-time hand requirements and persisted versatile attack preference."""
from copy import deepcopy
import re

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_attack_roll_service import CombatAttackRollError
from services.dnd_data import WEAPONS


def weapon_data(weapon):
    if not weapon:
        return {}
    name = weapon.get('name')
    catalog = WEAPONS.get(name) or next((row for row in WEAPONS.values() if row.get('zh') == name), {})
    return {**catalog, **weapon}


def properties_of(data):
    values = data.get('properties') or []
    return [str(value).lower() for value in ([values] if isinstance(values, str) else values)]


def versatile_damage(data):
    for prop in properties_of(data):
        match = re.fullmatch(r'(?:versatile|双用|两用)\s*[（(]\s*(\d+d\d+(?:[+-]\d+)?)\s*[)）]', prop)
        if match:
            return match.group(1)
    return None


def two_handed_damage(data):
    versatile = versatile_damage(data)
    if not versatile:
        return None
    flat = re.search(r'[+-]\d+$', str(data.get('damage', '')).replace(' ', ''))
    return versatile + (flat.group() if flat and not re.search(r'[+-]\d+$', versatile) else '')


def attack_grip(data, *, is_ranged=False, equipment=None, extra_hands=0):
    if not data or data.get('natural'):
        return 'none'
    properties = properties_of(data)
    required_two = any(prop in {'two-handed', 'two handed', '双手'} for prop in properties)
    versatile = versatile_damage(data)
    requested = data.get('grip', 'two_handed' if required_two else 'one_handed')
    if requested not in {'one_handed', 'two_handed'}:
        raise CombatAttackRollError(400, '武器的攻击持握方式无效，请重新选择。')
    # Versatile's larger die applies to a two-handed melee attack, not a throw.
    mode = 'two_handed' if required_two else 'one_handed' if is_ranged else requested
    if mode == 'two_handed' and not (required_two or versatile):
        raise CombatAttackRollError(400, '该武器不能选择双手攻击。')
    if mode == 'two_handed' and equipment is not None:
        held = sum(bool(item.get('equipped')) for item in equipment.get('weapons', []) if isinstance(item, dict))
        held += sum(bool(item.get('held')) for item in equipment.get('gear', []) if isinstance(item, dict))
        shield = equipment.get('shield')
        held += int(isinstance(shield, dict) and shield.get('equipped') is not False)
        if held + extra_hands > 1:
            raise CombatAttackRollError(400, '双手攻击需要另一只空手；请先处理盾牌、其他手持物品或擒抱。')
    return mode


async def attack_hand_extras(db, session, combat, actor):
    """Hands committed to other creatures, deduplicating rescue/grapple targets."""
    from models import Character
    from services.combat_grapple_rules_service import grapple_sources
    from services.dnd_rules import normalize_conditions
    identity = str(actor.id)
    targets = list((getattr(session, 'game_state', None) or {}).get('enemies') or [])
    if combat:
        for entry in getattr(combat, 'turn_order', None) or []:
            if not entry.get('is_enemy') and str(entry.get('character_id')) != identity:
                target = await db.get(Character, entry.get('character_id'))
                if target:
                    targets.append(target)
    occupied = set()
    for target in targets:
        read = target.get if isinstance(target, dict) else lambda key, default=None: getattr(target, key, default)
        if ('grappled' in normalize_conditions(read('conditions', []) or [])
                and identity in grapple_sources(read('condition_durations', {}) or {})):
            occupied.add(str(read('id')))
    rescued = (getattr(actor, 'class_resources', None) or {}).get('rescue_target')
    if rescued:
        occupied.add(str(rescued))
    return len(occupied)


def grip_options(actor):
    if (getattr(actor, 'class_resources', None) or {}).get('wild_shape_active'):
        return []
    return [{'item_index': index, 'item_name': item['name'], 'grip': item.get('grip', 'one_handed'),
        'one_handed_dice': weapon_data(item).get('damage'), 'two_handed_dice': two_handed_damage(weapon_data(item))}
        for index, item in enumerate((getattr(actor, 'equipment', None) or {}).get('weapons', []))
        if isinstance(item, dict) and item.get('name') and item.get('equipped')
        and not item.get('natural') and versatile_damage(weapon_data(item))]


def change_weapon_grip(actor, req, *, extra_hands=0):
    from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
    try:
        validate_can_take_action(actor)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if (actor.class_resources or {}).get('wild_shape_active'):
        raise HTTPException(400, '请先恢复原形，再调整武器攻击方式。')
    equipment = deepcopy(actor.equipment or {})
    weapons = equipment.get('weapons', [])
    if (req.item_index >= len(weapons) or weapons[req.item_index] != req.item_snapshot
            or weapons[req.item_index].get('name') != req.item_name):
        raise HTTPException(409, '所选武器已经改变，请刷新后重新选择。')
    item = weapons[req.item_index]
    if not item.get('equipped') or not versatile_damage(weapon_data(item)) or item.get('natural'):
        raise HTTPException(400, '请选择手中具有双用属性的武器。')
    item['grip'] = req.grip
    try:
        attack_grip(weapon_data(item), equipment=equipment, extra_hands=extra_hands)
    except CombatAttackRollError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    actor.equipment = equipment
    flag_modified(actor, 'equipment')
    return {'equipment': equipment, 'grip': req.grip, 'cost': 'none',
        'narration': f"{actor.name}改用{'双手' if req.grip == 'two_handed' else '单手'}攻击{req.item_name}；不消耗动作或物品交互。"}
