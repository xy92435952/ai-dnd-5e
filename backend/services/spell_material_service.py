"""Audited 2014 material requirements. Unknown spells are not declared component-free.

The adapters cover reviewed ordinary sets and priced components. They enable no spells.
Fresh casts also validate audited verbal and non-material somatic components.
Other material providers/costs and special class exemptions remain separate work.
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
    from services.spell_component_service import component_definition
    from services.spell_material_definitions import ORDINARY_MATERIALS
    from services.spell_priced_material_definitions import PRICED_MATERIALS
    from services.spell_compound_material_definitions import COMPOUND_MATERIALS
    from services.spell_identity_service import identity_for_catalog_spell
    identity = identity_for_catalog_spell((spell or {}).get('name'), spell or {})
    if not identity:
        return None
    definition = component_definition(spell)
    if definition is None:
        return None
    name = identity['canonical_name']
    priced = PRICED_MATERIALS.get(name) or COMPOUND_MATERIALS.get(name)
    if priced:
        if definition['material_text'] != priced['material_text']:
            raise HTTPException(409, '施法材料定义与已核实来源不一致；未消耗施法资源。')
        return {'items': [], 'focus_classes': [], **deepcopy(REQUIREMENTS.get(name, {})),
                **deepcopy(priced), 'version': 4 if 'recipes' in priced else 3,
                'ruleset': '5e_2014', 'spell_id': identity['spell_id'],
                'components': definition['components'], 'source': definition['source_url']}
    if name in REQUIREMENTS:
        return deepcopy(REQUIREMENTS[name])
    ordinary = ORDINARY_MATERIALS.get(name)
    if ordinary is None:
        from services.combat_control_rules_service import spell_control_rule
        control = spell_control_rule(spell)
        material = control.ordinary_material if control else None
        if material is None:
            return None
        ordinary = {'label': material.label, 'material_text': material.material_text,
            'focus_classes': list(spell.get('classes', ())),
            'item_sets': [[{'names': material.item_names, 'quantity': 1}]]}
    if definition['material_text'] != ordinary['material_text']:
        raise HTTPException(409, '施法材料定义与已核实来源不一致；未消耗施法资源。')
    return {'version': 2, 'ruleset': '5e_2014', 'spell_id': identity['spell_id'],
        **deepcopy(ordinary), 'items': [], 'cost_gp': 0, 'consumed': False,
        'components': definition['components'], 'source': definition['source_url']}


@dataclass
class MaterialPlan:
    requirement: dict
    item_name: str
    before: dict
    after: dict
    hand_use: str
    details: list | None = None


def _occupied_hands(caster, others):
    from services.spell_component_service import occupied_casting_hands
    return occupied_casting_hands(caster, others)


def plan_spell_material(caster, spell, *, others=(), target_ids=(), omit_verbal_somatic=False,
        learning_source=None, waived_components=(), spell_resource=None) -> MaterialPlan | None:
    from services.spell_casting_state_service import validate_spell_casting_state
    validate_spell_casting_state(caster)
    from services.cantrip_source_service import bound_source
    learning_source = learning_source or bound_source(spell)
    from services.spell_component_service import validate_spell_components, component_definition
    definition = component_definition(spell)
    if definition is None and (spell.get('level') == 0
            or 'magical_secrets' in (field(caster, 'class_resources', {}) or {})
            or learning_source and learning_source.id.startswith('magical_secrets:')):
        from services.cantrip_source_service import source_options
        options = source_options(caster, spell.get('name_en') or spell.get('name')) if learning_source is None else []
        source_id = learning_source.id if learning_source else options[0]['id'] if options else ''
        if source_id.startswith('pact:tome:'):
            raise HTTPException(409, '此书契戏法的施法成分尚未核实，暂不能自动结算；未支付施法成本。')
        if source_id.startswith('magical_secrets:'):
            raise HTTPException(409, '此魔法奥秘法术的施法成分尚未核实，暂不能自动结算；未支付施法成本。')
        from services.artificer_initiate_service import SOURCE_ID
        if source_id == SOURCE_ID:
            raise HTTPException(409, '此奇械师入门戏法的施法成分尚未核实；未支付施法成本。')
    if definition and definition['spell_id'] == '5e_2014:spell:mending':
        from services.mending_casting_state_service import validate_mending_state, ignores_mending_components
        validate_mending_state(caster, learning_source=learning_source)
        if ignores_mending_components(caster, learning_source=learning_source):
            return None
    from services.artificer_casting_service import artificer_focus
    focus = artificer_focus(caster, spell, learning_source=learning_source, spell_resource=spell_resource, others=others)
    if focus:
        from services.spell_component_service import validate_component_parts
        if definition is None:
            raise HTTPException(409, '此奇械师法术的施法成分尚未核实；未支付施法成本。')
        requirement = material_requirement(spell)
        waivers = (*waived_components, 'V', 'S') if omit_verbal_somatic else waived_components
        parts = [part for part in definition['components'] if part not in waivers]
        remaining = [*parts, 'M'] if 'M' not in parts else parts
        validate_component_parts(caster, remaining, others=others)
        if 'M' in parts and requirement is None:
            raise HTTPException(409, '此奇械师法术的材料要求尚未核实；未支付施法成本。')
        if not requirement or (not requirement['cost_gp'] and not requirement['consumed']
                and not {'priced_groups', 'material_modes', 'recipes'}.intersection(requirement)):
            equipment = deepcopy(field(caster, 'equipment', {}) or {})
            tool_requirement = {'spell_id': definition['spell_id'], 'components': remaining, 'cost_gp': 0, 'consumed': False}
            return MaterialPlan(tool_requirement, focus, equipment, deepcopy(equipment), 'held')
    elif waived_components:
        from services.spell_component_service import spell_components_after_waiver, validate_component_parts
        waivers = (*waived_components, 'V', 'S') if omit_verbal_somatic else waived_components
        remaining = spell_components_after_waiver(spell, waivers)
        validate_component_parts(caster, remaining, others=others)
        if 'M' not in remaining:
            return None
    elif omit_verbal_somatic:
        # Server-only option from a qualified paid/planned cast; material stays mandatory.
        from services.spell_component_service import subtle_spell_components, validate_component_parts
        remaining = subtle_spell_components(spell)
        validate_component_parts(caster, remaining, others=others)
    else:
        validate_spell_components(caster, spell, others=others)
    requirement = material_requirement(spell)
    if requirement is None:
        if (omit_verbal_somatic or waived_components) and 'M' in remaining:
            raise HTTPException(409, '此法术的材料取用尚未核实，不能应用成分减免。' if waived_components
                else '此法术的材料取用尚未核实，不能应用精妙超魔。')
        return None
    if omit_verbal_somatic or waived_components:
        requirement = {**requirement, 'components': remaining}
    equipment = deepcopy(field(caster, 'equipment', {}) or {})
    if not isinstance(equipment, dict):
        raise HTTPException(409, '背包材料记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    gear = equipment.get('gear', [])
    if not isinstance(gear, list):
        raise HTTPException(409, '背包材料记录无法识别，请先检查角色装备；未消耗本次施法资源。')
    from services.spell_focus_service import available_focus_names
    from services.spell_material_provider_service import quantity, select_material_items, validate_material_inventory
    validate_material_inventory(gear)
    item_sets = requirement.get('item_sets') or [[{'names': requirement['items'], 'quantity': 1}]]
    focuses = available_focus_names(caster, requirement, learning_source=learning_source, spell_resource=spell_resource)
    hands = _occupied_hands(caster, others)
    from services.holy_symbol_service import special_holy_symbol
    holy_symbol = special_holy_symbol(caster, focuses, requirement['components'], hands=hands)
    if holy_symbol and not requirement['cost_gp'] and not requirement['consumed']:
        item, hand_use = holy_symbol
        return MaterialPlan(requirement, item['name'], equipment, deepcopy(equipment), hand_use)
    if 'priced_groups' in requirement or 'material_modes' in requirement or 'recipes' in requirement:
        from services.spell_priced_material_service import select_priced_materials
        from services.spell_compound_material_service import select_compound_materials
        groups = requirement.get('priced_groups')
        if groups is None and 'recipes' not in requirement:
            mode = (spell or {}).get('material_mode')
            if not isinstance(mode, str) or mode not in requirement['material_modes']:
                raise HTTPException(400, '请先选择聆听或观察方式，以核对对应的专用施法材料；未消耗施法资源。')
            groups = requirement['material_modes'][mode]
        def select(available_hands):
            if 'recipes' in requirement:
                return select_compound_materials(gear, requirement, hands=available_hands)
            return select_priced_materials(gear, groups, hands=available_hands, focuses=focuses)
        selected = select(hands)
        if selected is None:
            if select(0) is not None:
                raise HTTPException(400, '施法需要空手取用全部材料，或已手持所需材料；战争施法者不能免除材料要求。')
            if 'recipes' in requirement:
                raise HTTPException(400, f"缺少完整施法材料、有效的容器或对应物品：{requirement['label']}；材料包和普通法器不能替代有价或消耗部分，请核对物品与所需工序。")
            raise HTTPException(400, f"缺少施法材料或价值不足：{requirement['label']}；金币、材料包与法器不能替代其中有价或消耗的部分。")
        after = {**deepcopy(equipment), 'gear': selected['gear']}
        used = [gear[row['index']] for row in selected['uses']]
        names = [item if isinstance(item, str) else item['name'] for item in used]
        hand_use = 'held' if all(isinstance(item, dict) and item.get('held') is True for item in used) else 'accessible'
        return MaterialPlan(requirement, ' + '.join(names), equipment, after, hand_use,
            [{**row, 'name': name} for row, name in zip(selected['uses'], names)])
    hand_error = None
    def select_ordinary(available_hands):
        if requirement.get('targeted_material'):
            from services.spell_target_material_service import select_target_materials
            return select_target_materials(gear, target_ids, hands=available_hands)
        return select_material_items(gear, item_sets, hands=available_hands)
    selected = select_ordinary(hands)
    hand_use = None
    if selected is None and select_ordinary(0) is not None:
        hand_error = '施法需要一只空手取用全部材料；只持有部分材料不能代替完整组合。战争施法者不能免除材料要求。'
    if selected is None and not requirement['cost_gp'] and not requirement['consumed']:
        for index, item in enumerate(gear):
            name = item if isinstance(item, str) else item.get('name') if isinstance(item, dict) else None
            if not quantity(item) or name not in [*focuses, 'Component Pouch', '材料包']:
                continue
            held = isinstance(item, dict) and item.get('held') is True
            if name in focuses and not held:
                hand_error = ('佩戴的圣徽可以提供材料，但姿势成分仍需要空手或战争施法者；请先收起武器或其他手持物品。'
                    if isinstance(item, dict) and item.get('worn_visible') is True and name in ('Holy Symbol', '圣徽') else
                    '请先拿出本职业可用的施法法器，再施放此法术；也可用空手取用材料包或实际材料。')
                continue
            if hands > 2 or hands >= 2 and name not in focuses:
                hand_error = '施法需要一只空手取用材料；请先收起武器、手持物品或结束擒抱。战争施法者不能免除材料要求。'
                continue
            selected = [(index, 1)]
            hand_use = 'held' if name in focuses else 'accessible'
            break
    if selected is not None:
        if hand_use is None:
            hand_use = 'held' if all(isinstance(gear[i], dict) and gear[i].get('held') is True for i, _ in selected) else 'accessible'
        after = deepcopy(equipment)
        if requirement['consumed']:
            for index, used in sorted(selected, reverse=True):
                remaining = quantity(gear[index]) - used
                if remaining:
                    after['gear'][index]['quantity'] = remaining
                else:
                    after['gear'].pop(index)
        names = [gear[i] if isinstance(gear[i], str) else gear[i]['name'] for i, _ in selected]
        return MaterialPlan(requirement, ' + '.join(names), equipment, after, hand_use)
    if hand_error:
        raise HTTPException(400, hand_error)
    alternatives = '；金币、材料包与法器不能替代'
    if not requirement['cost_gp'] and not requirement['consumed']:
        alternatives = '；可使用材料包替代'
        if focuses:
            alternatives += '，也可使用本职业可用的施法法器'
    raise HTTPException(400, f"缺少施法材料：{requirement['label']}{alternatives}。")


def material_error(caster, spell, *, others=(), target_ids=None, omit_verbal_somatic=False, waived_components=(), spell_resource=None):
    """Preview candidate materials by default; actual casts must pass targets."""
    try:
        plan_spell_material(caster, spell, others=others, target_ids=target_ids,
            omit_verbal_somatic=omit_verbal_somatic, waived_components=waived_components, spell_resource=spell_resource)
    except HTTPException as exc:
        return str(exc.detail)
    return None


def material_status(caster, *, others=(), omit_verbal_somatic=False):
    """Implemented component checks only; null does not certify full rules."""
    from services.spell_component_service import component_definition
    from services.spell_service import SPELL_REGISTRY
    options = {'others': others, 'omit_verbal_somatic': omit_verbal_somatic}
    status = {requirement['spell_id']: material_error(caster, {'name_en': name}, **options)
              for name, requirement in REQUIREMENTS.items()}
    for spell in SPELL_REGISTRY.values():
        definition = component_definition(spell)
        if definition:
            status[definition['spell_id']] = material_error(caster, spell, **options)
    return status


def subtle_material_status(caster, *, others=()):
    """Return the component preview only for a caster who learned Subtle Spell."""
    from services.metamagic_learning_service import require_known
    try:
        require_known(caster, 'subtle')
    except HTTPException:
        return None
    return material_status(caster, others=others, omit_verbal_somatic=True)


async def plan_session_spell_material(db, session, caster, spell, *, enemies=None, target_ids=(), omit_verbal_somatic=False,
        learning_source=None, spell_resource=None):
    from services.spell_casting_state_service import validate_spell_casting_state
    # Unknown components and component waivers cannot waive casting restrictions.
    validate_spell_casting_state(caster)
    from services.spell_component_service import component_definition
    from services.artificer_casting_service import artificer_class
    if not artificer_class(caster) and material_requirement(spell) is None and component_definition(spell) is None:
        # New Tome grants still require verified components. The old unknown
        # spell fast path must not skip the source-specific admission check.
        if (omit_verbal_somatic or spell.get('level') == 0
                or 'magical_secrets' in (field(caster, 'class_resources', {}) or {})):
            return plan_spell_material(caster, spell, learning_source=learning_source,
                omit_verbal_somatic=omit_verbal_somatic)
        return None
    from services.spell_component_service import session_component_others
    others = await session_component_others(db, session, enemies=enemies)
    return plan_spell_material(caster, spell, others=others, target_ids=target_ids, omit_verbal_somatic=omit_verbal_somatic,
        learning_source=learning_source, spell_resource=spell_resource)


def pay_spell_material(caster, plan, *, session=None):
    """Apply alongside slot/action payment, under the caller's transaction lock.

    Restoring a paid Ready/deferred cast must not call this again. No gold debit
    or auto-purchase occurs; market price does not change a material's identity.
    """
    if plan is None:
        return
    if (field(caster, 'equipment', {}) or {}) != plan.before:
        raise HTTPException(409, '施法材料已改变，请重新确认本次施法。')
    if plan.requirement['consumed']:
        from services.mending_contact_events_service import forget_removed_equipment_contacts
        forget_removed_equipment_contacts(session, plan.before, plan.after)
        if isinstance(caster, dict):
            caster['equipment'] = deepcopy(plan.after)
        else:
            caster.equipment = deepcopy(plan.after)


def material_receipt(plan):
    if plan is None:
        return None
    receipt = {'version': 1, 'spell_id': plan.requirement['spell_id'],
            'item_name': plan.item_name, 'consumed': plan.requirement['consumed'],
            'cost_gp': plan.requirement['cost_gp'], 'hand_use': plan.hand_use}
    if plan.details is not None:
        receipt.update(version=2, items=[{key: value for key, value in row.items() if key != 'index'}
                                       for row in plan.details])
        if plan.requirement.get('procedure'):
            receipt['procedure'] = plan.requirement['procedure']
    return receipt
