"""2014 weapon ranges shared by declarations, previews and committed attacks."""
import re

from services.weapon_grip_service import weapon_data
from services.feat_effect_service import has_feat_effect, get_feat_list_effect_value
from services.combat_grid_service import check_attack_range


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


def check_weapon_range(origin, destination, is_ranged, *, weapon=None, melee_reach=5,
        check_range=check_attack_range):
    kwargs = {'weapon_range': weapon_ranges(weapon)[1]} if is_ranged else (
        {'melee_reach': melee_reach} if melee_reach != 5 else {})
    return check_range(origin, destination, is_ranged, **kwargs)


def weapon_range_details(actor, normal, maximum, distance, *, derived=None):
    stats = derived if derived is not None else _get(actor, 'derived', {})
    sharpshooter = has_feat_effect(stats, 'Sharpshooter', 'sharpshooter') or bool(
        get_feat_list_effect_value(_get(actor, 'feats', []), 'Sharpshooter', 'sharpshooter'))
    return {'normal': normal, 'long': maximum, 'distance': distance * 5,
        'disadvantage': distance * 5 > normal and not sharpshooter}
