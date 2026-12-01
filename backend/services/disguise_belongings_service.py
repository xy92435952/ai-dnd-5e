"""Project real belongings and purely visual accessories from the same disguise."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.narrative_cantrip import DisguiseAppearance, DisguiseItemOption
from services.mending_target_service import _physical_items
from services.spell_component_service import field


def _digest(*parts):
    data = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return sha256(data.encode('utf-8')).hexdigest()


def _exposed(bucket, root):
    return (root.get('held') is True or root.get('worn_visible') is True or root.get('exposed') is True
        or bucket == 'weapons' and root.get('equipped') is True
        or bucket in {'armor', 'shield'} and root.get('equipped') is not False)


def _candidates(owner_id, equipment, *, exposed_only=False):
    rows = list(_physical_items(equipment)) if isinstance(equipment, dict) else []
    ids = Counter(item.get('instance_id') for _, _, _, item, _ in rows if isinstance(item.get('instance_id'), str))
    candidates = {}
    for bucket, index, nested, item, root in rows:
        name = item.get('name')
        if (not isinstance(name, str) or not name.strip()
                or any(type(part.get('quantity', 1)) is not int or part.get('quantity', 1) != 1 for part in (root,item))
                or any(part.get('hidden') or part.get('invisible') or part.get('visible') is False
                    or part.get('inaccessible') or part.get('destroyed') for part in (root, item))
                or exposed_only and not _exposed(bucket, root)):
            continue
        identity = item.get('instance_id')
        if identity is None:
            # Legacy equipment can be selected read-only. Only a paid spell
            # writes this provisional identity to that still-matching object.
            identity = 'choice_' + _digest(owner_id, bucket, index, nested, item)
            if identity in ids:
                continue
        elif not isinstance(identity, str) or not 0 < len(identity) <= 100 or ids[identity] != 1:
            continue
        candidates[identity] = item
    return candidates


def disguise_item_options(caster):
    return [DisguiseItemOption(item_id=identity, name=item['name'])
        for identity, item in _candidates(str(field(caster, 'id')), field(caster, 'equipment') or {}).items()]


def validate_disguise_belongings(caster, appearance, *, bind=False):
    if not appearance.item_changes:
        return appearance
    equipment = field(caster, 'equipment') or {}
    if bind:
        equipment = deepcopy(equipment)
    candidates = _candidates(str(field(caster, 'id')), equipment)
    if any(change.item_id not in candidates for change in appearance.item_changes):
        raise HTTPException(400, '只能改变目前能确认是随身单件物品的外观。')
    if not bind:
        return appearance
    changes = []
    for change in appearance.item_changes:
        item = candidates[change.item_id]
        if item.get('instance_id') is None:
            item['instance_id'] = f'item_{uuid4().hex}'
        changes.append(change.model_copy(update={'item_id': item['instance_id']}))
    if changes != appearance.item_changes:
        caster.equipment = equipment
    return appearance.model_copy(update={'item_changes': changes})


def disguise_binding_matches(original, saved):
    try:
        appearance = DisguiseAppearance.model_validate(saved)
    except ValidationError:
        return False
    if len(original.item_changes) != len(appearance.item_changes):
        return False
    restored = []
    for requested, bound in zip(original.item_changes, appearance.item_changes, strict=True):
        if requested.item_id != bound.item_id and not (
            requested.item_id.startswith('choice_') and bound.item_id.startswith('item_')
        ):
            return False
        restored.append(bound.model_copy(update={'item_id': requested.item_id}))
    return appearance.model_copy(update={'item_changes': restored}).model_dump() == original.model_dump()


@dataclass(frozen=True)
class ApparentBelonging:
    key: str
    description: str
    altered: bool
    touch_evidence: str | None = None


def visible_disguise_belongings(subject_id, subject, effect):
    """Rebuild the view from the current wearer, equipment and cast identity."""
    changes = {change.item_id: change for change in effect.appearance.item_changes} if effect else {}
    equipment = field(subject, 'equipment') or {}
    for identity, item in _candidates(str(subject_id), equipment, exposed_only=True).items():
        # A visual alteration only belongs to the persisted physical instance.
        change = changes.get(identity) if item.get('instance_id') == identity else None
        evidence = {'larger': '手穿过了所见边缘', 'smaller': '手提前碰到了实际边缘'}.get(change.outline) if change else None
        yield ApparentBelonging(_digest(str(subject_id), identity), change.description if change else item['name'],
            change is not None, evidence)
    if effect:
        for index, description in enumerate(effect.appearance.illusory_accessories):
            key = _digest('disguise-accessory', str(subject_id), effect.cast_id, index)
            yield ApparentBelonging(key, description, True, '手穿过了所见配饰，触不到对应的实物')
