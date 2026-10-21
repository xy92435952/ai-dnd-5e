"""Decision-only observations, deliberately separate from authoritative stats."""
from services.combat_grid_service import chebyshev_distance
from services.combat_tactical_service import get_cover_analysis
from services.dnd_rules import normalize_conditions


def visible_targets(actor, targets, positions, grid_data=None):
    origin = positions.get(str(actor.get('id')))
    if not origin or 'blinded' in normalize_conditions(actor.get('conditions') or []):
        return []
    return [target for target in targets if target.get('hp_current', 0) > 0
            and positions.get(str(target.get('id')))
            and not ({'invisible', 'hidden'} & set(normalize_conditions(target.get('conditions') or [])))
            and not get_cover_analysis(grid_data or {}, origin, positions[str(target['id'])])['blocks_target']]


def observed_target(target, positions):
    hp = target.get('hp_current', 0)
    maximum = target.get('hp_max') or (target.get('derived') or {}).get('hp_max') or max(hp, 1)
    condition = '重伤' if hp / maximum <= .3 else '负伤' if hp < maximum else '未见明显伤势'
    # No class, AC, slots, exact HP, hidden concentration spell or private role.
    return f"ID: {target['id']} | {target.get('name', '对手')} | {condition} | 位置: {positions.get(str(target['id']))}"


def isolated_target(target, targets, positions):
    pos = positions.get(str(target['id']))
    return not any(str(other['id']) != str(target['id'])
                   and chebyshev_distance(pos, positions.get(str(other['id']))) <= 1
                   for other in targets)
