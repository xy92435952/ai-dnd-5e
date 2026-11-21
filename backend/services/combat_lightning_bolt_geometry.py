"""Grid-centre geometry for the 2014 Lightning Bolt spell."""
from services.combat_area_target_service import SOLID_AREA_TERRAIN
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind


def lightning_bolt_member(origin, direction, point, *, include_origin=False):
    dx = point['x'] - origin['x']
    dy = point['y'] - origin['y']
    if not dx and not dy:
        return include_origin

    direction_x, direction_y = direction['x'], direction['y']
    direction_length_squared = direction_x ** 2 + direction_y ** 2
    forward = dx * direction_x + dy * direction_y
    lateral = dx * direction_y - dy * direction_x
    # Divide by the direction's length to get projected distances. Squaring
    # keeps the 100-foot end and 5-foot width inclusive without rounding.
    return (forward > 0 and forward ** 2 <= 400 * direction_length_squared
        and 4 * lateral ** 2 <= direction_length_squared)


def lightning_bolt_path_blocked(origin, point, grid):
    def solid(x, y):
        return terrain_kind(grid.get(f'{x}_{y}')) in SOLID_AREA_TERRAIN

    previous = origin
    for cell in build_movement_path_cells(origin, point):
        x, y = cell['x'], cell['y']
        if solid(x, y):
            return True
        if x != previous['x'] and y != previous['y'] and solid(x, previous['y']) and solid(previous['x'], y):
            return True
        previous = cell
    return False


def lightning_bolt_cells(origin, direction, grid, *, include_origin=False):
    affected = set()
    for x in range(20):
        for y in range(12):
            point = {'x': x, 'y': y}
            if (lightning_bolt_member(origin, direction, point, include_origin=include_origin)
                    and not lightning_bolt_path_blocked(origin, point, grid)):
                affected.add((x, y))
    return affected
