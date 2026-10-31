"""Select physical alternatives and matching chest/replica without mutations."""
from copy import deepcopy

from services.spell_material_provider_service import quantity
from services.spell_priced_material_service import descriptor, select_priced_materials


def _rare_materials(item):
    values = item.get('rare_materials')
    if (not isinstance(values, list) or not values
            or any(not isinstance(value, str) or not value.strip() for value in values)
            or len(set(values)) != len(values)):
        return None
    return set(values)


def _chest_pairs(gear):
    for chest in gear:
        if not isinstance(chest, dict) or descriptor(chest)[0] != 'exquisite_chest':
            continue
        identity = chest.get('instance_id')
        dimensions = chest.get('dimensions_ft')
        if (not isinstance(identity, str) or not identity or quantity(chest) != 1
                or not isinstance(dimensions, list) or len(dimensions) != 3
                or any(type(x) not in (int, float) for x in dimensions)
                or sorted(dimensions) != [2, 2, 3] or chest.get('exquisite') is not True):
            continue
        materials = _rare_materials(chest)
        if not materials:
            continue
        for replica in gear:
            if (not isinstance(replica, dict) or descriptor(replica)[0] != 'chest_replica'
                    or not isinstance(replica.get('instance_id'), str) or not replica['instance_id']
                    or replica['instance_id'] == identity or quantity(replica) != 1
                    or replica.get('replica_of') != identity or replica.get('size') != 'Tiny'
                    or _rare_materials(replica) != materials):
                continue
            yield identity, replica['instance_id']


def select_compound_materials(gear, requirement, *, hands):
    recipes = deepcopy(requirement['recipes'])
    if requirement.get('paired_chest'):
        recipes = [[{**recipes[0][0], 'properties': {'instance_id': chest}},
                    {**recipes[0][1], 'properties': {'instance_id': replica}}]
                   for chest, replica in _chest_pairs(gear)]
    for recipe in recipes:
        selected = select_priced_materials(gear, recipe, hands=hands)
        if selected is not None:
            for row in selected['uses']:
                item = gear[row['index']]
                if isinstance(item, dict) and item.get('instance_id'):
                    row['instance_id'] = item['instance_id']
            return selected
    return None
