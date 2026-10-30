"""Audited 2014 material requirements. Unknown spells are not declared component-free.

This first adapter covers Mage Armor's existing execution paths and the priced
Stoneskin requirement for the shared cost contract. It does not enable Stoneskin.
Hand occupancy, V/S components and further spell definitions remain separate work.
"""
from copy import deepcopy
from dataclasses import dataclass

from fastapi import HTTPException


REQUIREMENTS = {
    'Mage Armor': {
        'version': 1, 'ruleset': '5e_2014', 'spell_id': '5e_2014:spell:mage-armor',
        'label': '鞣制皮革', 'items': ['Cured Leather', '鞣制皮革'],
        'cost_gp': 0, 'consumed': False, 'focus_classes': ['Wizard', 'Sorcerer'],
        'source': 'https://www.dndbeyond.com/spells/2172-mage-armor',
    },
    'Stoneskin': {
        'version': 1, 'ruleset': '5e_2014', 'spell_id': '5e_2014:spell:stoneskin',
        'label': '价值100金币的钻石粉', 'items': ['Diamond Dust (100 gp)'],
        'cost_gp': 100, 'consumed': True, 'focus_classes': [],
        'source': 'https://www.dndbeyond.com/spells/2266-stoneskin',
    },
}


def field(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def material_requirement(spell):
    return deepcopy(REQUIREMENTS.get((spell or {}).get('name_en')))


def _available_item(item):
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return None
    quantity = item.get('quantity', 1)
    if type(quantity) is not int or quantity < 1:
        return None
    return item.get('name')


@dataclass
class MaterialPlan:
    requirement: dict
    item_name: str
    before: dict
    after: dict


def plan_spell_material(caster, spell) -> MaterialPlan | None:
    requirement = material_requirement(spell)
    if requirement is None:
        return None
    from services.dnd_rules import _normalize_class
    equipment = deepcopy(field(caster, 'equipment', {}) or {})
    if not isinstance(equipment, dict):
        raise HTTPException(409, '背包材料记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    gear = equipment.get('gear', [])
    if not isinstance(gear, list):
        raise HTTPException(409, '背包材料记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    acceptable = list(requirement['items'])
    if not requirement['cost_gp'] and not requirement['consumed']:
        acceptable += ['Component Pouch', '材料包']
        if _normalize_class(field(caster, 'char_class', '') or '') in requirement['focus_classes']:
            acceptable += ['Arcane Focus', '奥术法器']
    for index, item in enumerate(gear):
        name = _available_item(item)
        if name not in acceptable:
            continue
        after = deepcopy(equipment)
        if requirement['consumed']:
            quantity = item.get('quantity', 1) if isinstance(item, dict) else 1
            if quantity > 1:
                after['gear'][index]['quantity'] = quantity - 1
            else:
                after['gear'].pop(index)
        return MaterialPlan(requirement, name, equipment, after)
    alternatives = '；金币、材料包与法器不能替代'
    if not requirement['cost_gp'] and not requirement['consumed']:
        alternatives = '；可使用材料包替代'
        if _normalize_class(field(caster, 'char_class', '') or '') in requirement['focus_classes']:
            alternatives += '，也可使用奥术法器'
    raise HTTPException(400, f"缺少施法材料：{requirement['label']}{alternatives}。")


def material_error(caster, spell):
    try:
        plan_spell_material(caster, spell)
    except HTTPException as exc:
        return str(exc.detail)
    return None


def material_status(caster):
    """Read-only eligibility for combat previews, without exposing inventory."""
    return {requirement['spell_id']: material_error(caster, {'name_en': name})
            for name, requirement in REQUIREMENTS.items()}


def pay_spell_material(caster, plan):
    """Apply alongside slot/action payment, under the caller's transaction lock.

    Restoring a paid Ready/deferred cast must not call this again. No gold debit
    or auto-purchase occurs; market price does not change a material's identity.
    """
    if plan is None:
        return
    if (field(caster, 'equipment', {}) or {}) != plan.before:
        raise HTTPException(409, '施法材料已改变，请重新确认本次施法。')
    if plan.requirement['consumed']:
        if isinstance(caster, dict):
            caster['equipment'] = deepcopy(plan.after)
        else:
            caster.equipment = deepcopy(plan.after)


def material_receipt(plan):
    if plan is None:
        return None
    return {'version': 1, 'spell_id': plan.requirement['spell_id'],
            'item_name': plan.item_name, 'consumed': plan.requirement['consumed'],
            'cost_gp': plan.requirement['cost_gp']}
