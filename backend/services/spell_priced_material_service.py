"""Plan exact material deductions without changing equipment or reading gold prices."""
from copy import deepcopy
from fastapi import HTTPException
from services.spell_material_provider_service import quantity
from services.spell_priced_material_definitions import MATERIAL_ALIASES, MATERIAL_KINDS


def descriptor(item):
    name = item if isinstance(item, str) else item.get('name') if isinstance(item, dict) else None
    known_kind, inferred_value = MATERIAL_ALIASES.get(name, (None, 0)) if isinstance(name, str) else (None, 0)
    if not isinstance(item, dict):
        return known_kind, inferred_value
    kind = item.get('material_kind', known_kind)
    if not isinstance(kind, str) or kind not in MATERIAL_KINDS:
        return None, 0
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(409, '施法材料名称无法识别；未消耗施法资源。')
    if known_kind is not None and kind != known_kind:
        raise HTTPException(409, '施法材料名称与种类记录冲突；未消耗施法资源。')
    value = item.get('material_value_cp', inferred_value)
    if type(value) is not int or not 0 <= value <= 2**53 - 1:
        raise HTTPException(409, '施法材料价值须为可保存的非负整数铜币；未消耗施法资源。')
    return kind, value


def _partial_item(item, kind, value):
    result = deepcopy(item) if isinstance(item, dict) else {}
    result.pop('zh', None)
    result.pop('label', None)
    # A remaining portion no longer has the original package's printed value.
    result.update(name=f'{MATERIAL_KINDS[kind]} ({value / 100:g} gp)',
                  material_kind=kind, material_value_cp=value, quantity=1, cost=value / 100)
    return result


def material_sale_value(item):
    """Return intrinsic value of this whole entry, not its acquisition price."""
    kind, value = descriptor(item)
    if kind is None:
        return None
    if not value and (not isinstance(item, dict) or 'material_value_cp' not in item):
        # An unvalued legacy feather/pearl keeps its ordinary trading price;
        # that price still cannot satisfy a spell's intrinsic value requirement.
        return None
    count = quantity(item)
    if not count:
        raise HTTPException(409, '施法材料数量无法识别；未出售物品。')
    return value * count / 100


def _deduct_value(item, kind, unit_value, spent):
    count = quantity(item)
    whole, partial = divmod(spent, unit_value)
    remaining = count - whole - bool(partial)
    result = []
    if remaining:
        full = deepcopy(item) if isinstance(item, dict) else {'name': item}
        full['quantity'] = remaining
        result.append(full)
    if partial:
        result.append(_partial_item(item, kind, unit_value - partial))
    return result


def _pooled_parts(gear, descriptors, candidates, group):
    """Each physical ingredient contributes; gold cannot replace a missing kind.

    Copper is the saved value resolution, not a new minimum price in the rules.
    Unpriced portions still consume a physical unit and contribute zero value.
    """
    picked = {}
    remaining = group['min_value_cp']
    for kind in group['kinds']:
        matches = [i for i in candidates if descriptors[i][0] == kind]
        if not matches:
            return None
        index = next((i for i in matches if descriptors[i][1]), matches[0])
        amount = 1 if descriptors[index][1] else 0
        picked[index] = {'index': index, 'kind': kind, 'value_cp': amount,
                         'consumed': True, 'divisible': bool(amount)}
        remaining -= amount
    if remaining < 0:
        return None
    for index in candidates:
        if not remaining:
            break
        available = descriptors[index][1] * quantity(gear[index]) - picked.get(index, {}).get('value_cp', 0)
        take = min(remaining, available)
        if take:
            row = picked.setdefault(index, {'index': index, 'kind': descriptors[index][0],
                'value_cp': 0, 'consumed': True, 'divisible': True})
            row['value_cp'] += take
            remaining -= take
    return list(picked.values()) if not remaining else None


def _properties_match(item, properties):
    return not properties or (isinstance(item, dict) and all(
        type(item.get(key)) is type(value) and item.get(key) == value
        for key, value in properties.items()))


def select_priced_materials(gear, groups, *, hands, focuses=()):
    """Return an exact plan or None. Values are per unit, independent of cost/gold.

    A held stack must already have been split by the existing draw-item service.
    This prevents partial consumption from duplicating a held object's identity.
    """
    descriptors = [descriptor(item) for item in gear]
    if hands > 2:
        return None
    reserved, uses = set(), []
    for group in groups:
        candidates = []
        kinds = group.get('kinds') or [group['kind']]
        for index, item in enumerate(gear):
            if index in reserved or not quantity(item):
                continue
            held = isinstance(item, dict) and item.get('held') is True
            if held and quantity(item) > 1 and descriptors[index][0] in kinds:
                raise HTTPException(409, '请先将手持材料分为独立一份，再进行施法；未消耗施法资源。')
            if (descriptors[index][0] in kinds and (hands < 2 or held)
                    and _properties_match(item, group.get('properties'))):
                candidates.append(index)
        amount = group['min_value_cp']
        selected = []
        if 'kinds' in group:
            selected = _pooled_parts(gear, descriptors, candidates, group)
            if selected is None:
                return None
            amount = 0
        elif group['divisible']:
            for index in candidates:
                value = descriptors[index][1]
                spend = min(amount, quantity(gear[index]) * value)
                if spend:
                    selected.append({'index': index, 'kind': group['kind'], 'value_cp': spend,
                                     'consumed': group['consumed'], 'divisible': True})
                    amount -= spend
                if not amount:
                    break
        else:
            index = next((i for i in candidates if descriptors[i][1] >= amount), None)
            if index is not None:
                selected.append({'index': index, 'kind': group['kind'], 'value_cp': descriptors[index][1],
                                 'consumed': group['consumed'], 'divisible': False})
                amount = 0
        if not selected or amount:
            # Only an unpriced, nonconsumed component in a mixed recipe may
            # use a generic provider; the priced pearl/focus remains mandatory.
            if not group['replaceable'] or group['consumed'] or group['min_value_cp']:
                return None
            replacement = next((i for i, item in enumerate(gear) if i not in reserved and quantity(item)
                and ((hands < 2 and (item if isinstance(item, str) else item.get('name')) in ('Component Pouch', '材料包'))
                    or (isinstance(item, dict) and item.get('held') is True and item.get('name') in focuses))), None)
            if replacement is None:
                return None
            selected = [{'index': replacement, 'kind': group['kind'], 'value_cp': 0,
                         'consumed': False, 'divisible': False, 'substitute': True}]
        uses.extend(selected)
        reserved.update(row['index'] for row in selected)
    after = deepcopy(gear)
    for row in sorted(uses, key=lambda r: r['index'], reverse=True):
        if row['consumed']:
            index = row['index']
            if row['divisible']:
                after[index:index + 1] = _deduct_value(gear[index], row['kind'], descriptors[index][1], row['value_cp'])
            elif quantity(gear[index]) == 1:
                after.pop(index)
            else:
                after[index]['quantity'] -= 1
    return {'gear': after, 'uses': uses}
