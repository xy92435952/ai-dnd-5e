"""Choose a held character weapon's mode and range without consuming it."""

from services.combat_ammunition_service import choose_attack_weapon, character_melee_reach
from services.weapon_grip_service import weapon_data
from services.combat_weapon_range_service import weapon_ranges, weapon_range_details
from services.wild_shape_service import active_form


def _get(actor, key, default=None):
    return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)


def character_attack_range(actor, distance, *, prefer_melee=False):
    """Re-evaluate after movement or each throw; never draw a stowed weapon."""
    reach = character_melee_reach(actor)
    equipment = _get(actor, 'equipment', {}) or {}
    ranged_weapon = None if active_form(actor) else choose_attack_weapon(equipment, is_ranged=True)
    melee_weapon = choose_attack_weapon(equipment, is_ranged=False)
    melee_type = str(weapon_data(melee_weapon or {}).get('type') or '').lower()
    has_melee_weapon = bool(melee_weapon and 'ranged' not in melee_type and '远程' not in melee_type)
    ranged = bool(not prefer_melee and ranged_weapon and (distance * 5 > reach or not has_melee_weapon))
    normal, maximum = weapon_ranges(ranged_weapon) if ranged else (reach, reach)
    details = weapon_range_details(actor, normal, maximum, distance)
    return {'is_ranged': ranged, 'in_range': distance * 5 <= maximum, 'reach': reach,
        'normal_range': normal, 'long_range': maximum,
        'long_range_disadvantage': ranged and details['disadvantage']}
