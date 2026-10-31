"""Audited 2014 material requirements. Unknown spells are not declared component-free.

This first adapter covers Mage Armor's existing execution paths and the priced
Stoneskin requirement for the shared cost contract. It does not enable Stoneskin.
The two audited V/S/M spells share the physical hand check. Other spells' component
definitions and special class exemptions remain separate work.
"""
from copy import deepcopy
from dataclasses import dataclass

from fastapi import HTTPException


REQUIREMENTS = {
    'Mage Armor': {
        'version': 1, 'ruleset': '5e_2014', 'spell_id': '5e_2014:spell:mage-armor',
        'label': '鞣制皮革', 'items': ['Cured Leather', '鞣制皮革'],
        'cost_gp': 0, 'consumed': False, 'focus_classes': ['Wizard', 'Sorcerer'],
        'components': ['V', 'S', 'M'],
        'source': 'https://www.dndbeyond.com/spells/2172-mage-armor',
    },
    'Stoneskin': {
        'version': 1, 'ruleset': '5e_2014', 'spell_id': '5e_2014:spell:stoneskin',
        'label': '价值100金币的钻石粉', 'items': ['Diamond Dust (100 gp)'],
        'cost_gp': 100, 'consumed': True, 'focus_classes': [],
        'components': ['V', 'S', 'M'],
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
    hand_use: str


def _occupied_hands(caster, others):
    from services.combat_held_item_service import occupied_hands
    from services.combat_grapple_rules_service import grapple_sources
    from services.dnd_rules import normalize_conditions
    identity = str(field(caster, 'id'))
    rescue = str((field(caster, 'class_resources', {}) or {}).get('rescue_target') or '')
    targets = {str(field(target, 'id')) for target in others
        if 'grappled' in normalize_conditions(field(target, 'conditions', []) or [])
        and identity in grapple_sources(field(target, 'condition_durations', {}) or {})}
    targets.discard(rescue)  # Rescuing and grappling the same creature uses one hand.
    return occupied_hands(caster) + len(targets)


def plan_spell_material(caster, spell, *, others=()) -> MaterialPlan | None:
    requirement = material_requirement(spell)
    if requirement is None:
        return None
    from services.dnd_rules import normalize_conditions
    if {'silenced', 'gagged'} & set(normalize_conditions(field(caster, 'conditions', []) or [])):
        raise HTTPException(400, '此法术需要言语成分，沉默或被堵住嘴时无法施放。')
    from services.dnd_rules import _normalize_class
    equipment = deepcopy(field(caster, 'equipment', {}) or {})
    if not isinstance(equipment, dict):
        raise HTTPException(409, '背包材料记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    gear = equipment.get('gear', [])
    if not isinstance(gear, list):
        raise HTTPException(409, '背包材料记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    acceptable = list(requirement['items'])
    focuses = []
    if not requirement['cost_gp'] and not requirement['consumed']:
        acceptable += ['Component Pouch', '材料包']
        if _normalize_class(field(caster, 'char_class', '') or '') in requirement['focus_classes']:
            focuses = ['Arcane Focus', '奥术法器']
            acceptable += focuses
    hands = _occupied_hands(caster, others)
    hand_error = None
    for index, item in enumerate(gear):
        name = _available_item(item)
        if name not in acceptable:
            continue
        held = isinstance(item, dict) and item.get('held') is True
        if name in focuses and not held:
            hand_error = '请先拿出奥术法器，再施放此法术；也可用空手取用材料包或实际材料。'
            continue
        # A pouch holds the material; holding the pouch is not the same as
        # having its contents in hand. An actual component/focus hand also does S.
        material_in_hand = held and name not in {'Component Pouch', '材料包'}
        if hands > 2 or (hands >= 2 and not material_in_hand):
            hand_error = '施法需要一只空手取用材料；请先收起武器、手持物品或结束擒抱。战争施法者不能免除材料要求。'
            continue
        after = deepcopy(equipment)
        if requirement['consumed']:
            quantity = item.get('quantity', 1) if isinstance(item, dict) else 1
            if quantity > 1:
                after['gear'][index]['quantity'] = quantity - 1
            else:
                after['gear'].pop(index)
        return MaterialPlan(requirement, name, equipment, after, 'held' if material_in_hand else 'accessible')
    if hand_error:
        raise HTTPException(400, hand_error)
    alternatives = '；金币、材料包与法器不能替代'
    if not requirement['cost_gp'] and not requirement['consumed']:
        alternatives = '；可使用材料包替代'
        if _normalize_class(field(caster, 'char_class', '') or '') in requirement['focus_classes']:
            alternatives += '，也可使用奥术法器'
    raise HTTPException(400, f"缺少施法材料：{requirement['label']}{alternatives}。")


def material_error(caster, spell, *, others=()):
    try:
        plan_spell_material(caster, spell, others=others)
    except HTTPException as exc:
        return str(exc.detail)
    return None


def material_status(caster, *, others=()):
    """Read-only eligibility for combat previews, without exposing inventory."""
    return {requirement['spell_id']: material_error(caster, {'name_en': name}, others=others)
            for name, requirement in REQUIREMENTS.items()}


async def plan_session_spell_material(db, session, caster, spell, *, enemies=None):
    if material_requirement(spell) is None:
        return None
    from services.character_roster import CharacterRoster
    others = await CharacterRoster(db, session).party() if session is not None else []
    others.extend(((session.game_state or {}).get('enemies') or []) if enemies is None and session is not None else enemies or [])
    return plan_spell_material(caster, spell, others=others)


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
            'cost_gp': plan.requirement['cost_gp'], 'hand_use': plan.hand_use}
