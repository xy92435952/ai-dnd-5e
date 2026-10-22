"""Choose a held character weapon's mode and range without consuming it."""
import re

from services.combat_ammunition_service import choose_attack_weapon, character_melee_reach
from services.weapon_grip_service import weapon_data
from services.feat_effect_service import has_feat_effect, get_feat_list_effect_value
from services.wild_shape_service import active_form


def _get(actor, key, default=None):
    return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)


def weapon_ranges(weapon):
    """Read the 2014 catalog's normal/long feet, retaining unknown-weapon fallback."""
    data = weapon_data(weapon or {})
    properties = data.get('properties') or []
    if isinstance(properties, str):
        properties = [properties]
    for value in [data.get('range'), *properties]:
        match = re.search(r'(\d+)\s*/\s*(\d+)', str(value or ''))
        if match:
            normal, maximum = map(int, match.groups())
            if 0 < normal <= maximum:
                return normal, maximum
    explicit = data.get('range')
    if isinstance(explicit, (int, float)) and explicit > 0:
        return int(explicit), int(explicit)
    return 120, 120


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
    sharpshooter = has_feat_effect(_get(actor, 'derived', {}), 'Sharpshooter', 'sharpshooter') or bool(
        get_feat_list_effect_value(_get(actor, 'feats', []), 'Sharpshooter', 'sharpshooter'))
    return {'is_ranged': ranged, 'in_range': distance * 5 <= maximum, 'reach': reach,
        'normal_range': normal, 'long_range': maximum,
        'long_range_disadvantage': ranged and distance * 5 > normal and not sharpshooter}
