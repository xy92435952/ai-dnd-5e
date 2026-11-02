"""Historical first-handoff writer from c9357d324cd56de3d0adc28ccf73e471457bd92e; audit fixture only."""
from copy import deepcopy
import re
from services.banishment_return_geometry_service import merge_return_terrain


def handoff_arena(combat, previous, *, session, actors, key):
    arena = previous['arena'] if previous else {'width': 20, 'height': 12, 'grid_data': {}}
    grid = {tile: deepcopy(value) for tile, value in (combat.grid_data or {}).items()
        if re.fullmatch(r'\d+_\d+', tile)}
    positions = deepcopy(combat.entity_positions or {})
    valid = True
    if previous:
        from services.banishment_reentry_occupancy_service import return_positions
        recovered = return_positions(session, combat, {'world_origin_record_id': key}, actors, positions)
        valid = recovered is not None
        positions = recovered if valid else {**deepcopy(arena.get('positions', {})), **positions}
    return {'valid': valid, 'width': arena['width'], 'height': arena['height'],
        'positions': positions,
        'grid_data': merge_return_terrain(arena['grid_data'], grid)}
