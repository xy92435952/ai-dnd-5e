"""AI spell templates use the same geometry as player spell targeting."""
from services.combat_spell_aoe_geometry_service import filter_spell_aoe_targets
from services.combat_tactical_service import get_cover_analysis


def planned_area_targets(spell, actor_id, target_id, hostiles, friends, positions, grid_data):
    from services.combat_banishment_service import is_banished
    if any(str(e['id']) == str(actor_id) and is_banished(e) for e in hostiles + friends):
        return []
    hostiles = [e for e in hostiles if not is_banished(e)]
    friends = [e for e in friends if not is_banished(e)]
    center = positions.get(str(target_id))
    origin = positions.get(str(actor_id))
    if not center or not origin:
        return []
    all_entities = hostiles + friends
    area = filter_spell_aoe_targets(spell=spell, target_ids=[str(e['id']) for e in all_entities],
        positions=positions, caster_id=str(actor_id), aoe_center=center)
    if not area.geometry_applied:
        return []
    affected = {key for key in area.target_ids if not get_cover_analysis(grid_data or {}, origin, positions.get(key))['blocks_target']}
    # Do not choose friendly fire. The engine still settles actual saves/damage.
    if affected & {str(e['id']) for e in friends}:
        return []
    return [str(e['id']) for e in hostiles if str(e['id']) in affected and e.get('hp_current', 0) > 0]
