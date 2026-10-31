"""Target-linked ordinary components, supplied by authored inventory facts.

None targets is a read-only catalog preview. An actual cast passes its resolved
target IDs. A reusable object can satisfy several targets that dislike it.
"""
from services.spell_material_provider_service import quantity


def select_target_materials(gear, target_ids, *, hands):
    if hands > 2:
        return None
    targets = None if target_ids is None else set(str(x) for x in target_ids if x)
    if targets == set():
        return None
    needed = set(targets or ())
    selected = []
    for index, item in enumerate(gear):
        if not isinstance(item, dict) or not quantity(item) or (hands >= 2 and item.get('held') is not True):
            continue
        if not isinstance(item.get('name'), str) or not item['name'].strip():
            continue
        links = item.get('distasteful_to')
        if (not isinstance(links, list) or not links
                or any(not isinstance(x, str) or not x.strip() for x in links)):
            continue
        if targets is None:
            return [(index, 1)]
        if needed.intersection(links):
            selected.append((index, 1))
            needed.difference_update(links)
        if not needed:
            return selected
    return None
