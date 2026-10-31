"""Read-only matching of complete material alternatives against actual gear."""
from fastapi import HTTPException


def quantity(item):
    if isinstance(item, str):
        return 1
    value = item.get('quantity', 1) if isinstance(item, dict) else None
    return value if type(value) is int and value > 0 else 0


def select_material_items(gear, item_sets, *, hands):
    """Return (index, quantity) allocations without reusing any inventory unit.

    One free hand may access a complete set. With no free hand, every selected
    material must already be held; holding only one part cannot supply the rest.
    """
    if hands > 2:
        return None
    counts = [quantity(item) for item in gear]
    for item_set in item_sets:
        # Allocate more restrictive groups first so overlapping alternatives
        # cannot consume the only item needed by a later mandatory component.
        groups = sorted(item_set, key=lambda group: len(group['names']))
        def choose(group_index, remaining, selected):
            if group_index == len(groups):
                return selected
            group = groups[group_index]
            candidates = [i for i, item in enumerate(gear)
                if remaining[i] and (item if isinstance(item, str) else item.get('name')) in group['names']
                and (hands < 2 or isinstance(item, dict) and item.get('held') is True)]
            def allocate(offset, needed, left, picks):
                if needed == 0:
                    return choose(group_index + 1, left, picks)
                if offset == len(candidates):
                    return None
                index = candidates[offset]
                for count in range(min(needed, left[index]), -1, -1):
                    updated = left[:]
                    updated[index] -= count
                    picked = dict(picks)
                    if count:
                        picked[index] = picked.get(index, 0) + count
                    found = allocate(offset + 1, needed - count, updated, picked)
                    if found is not None:
                        return found
                return None
            return allocate(0, group['quantity'], remaining, selected)
        found = choose(0, counts, {})
        if found is not None:
            return sorted(found.items())
    return None


def validate_material_inventory(gear):
    identities = []
    for item in gear:
        if isinstance(item, dict) and item.get('instance_id'):
            if not isinstance(item['instance_id'], str) or quantity(item) != 1:
                raise HTTPException(409, '有独立编号的施法物品不能同时代表多件物品；未消耗施法资源。')
            identities.append(item['instance_id'])
    if len(set(identities)) != len(identities):
        raise HTTPException(409, '施法物品编号重复，无法确认实际数量；未消耗施法资源。')
