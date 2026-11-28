"""Physical holy symbols: visibly worn or carried by one actual shield.

Mounting/unmounting is an out-of-combat equipment preparation abstraction, not
an in-combat engraving action. The symbol moves into the shield, never copies.
"""
from copy import deepcopy
from uuid import uuid4
from fastapi import HTTPException
from services.spell_material_provider_service import quantity, validate_material_inventory

HOLY_SYMBOL_NAMES = ('Holy Symbol', '圣徽')


def special_holy_symbol(caster, focuses, parts, *, hands):
    """Read-only provider; a worn symbol does not itself supply a somatic hand."""
    from services.spell_component_service import field, _war_caster_hand
    equipment = field(caster, 'equipment', {}) or {}
    shield = equipment.get('shield')
    attached = shield.get('holy_symbol') if isinstance(shield, dict) else None
    all_items = [*equipment.get('gear', []), *equipment.get('weapons', [])]
    if isinstance(shield, dict): all_items.append(shield)
    if attached is not None:
        if (not isinstance(attached, dict) or attached.get('name') not in HOLY_SYMBOL_NAMES
                or not attached.get('instance_id') or quantity(attached) != 1 or attached.get('held')
                or attached.get('worn_visible')):
            raise HTTPException(409, '盾牌圣徽记录异常，请先整理装备；未消耗施法资源。')
        all_items.append(attached)
    validate_material_inventory(all_items)
    if not set(HOLY_SYMBOL_NAMES) & set(focuses) or hands > 2:
        return None
    if attached and shield.get('equipped') is not False:
        return attached, 'shield'
    for item in equipment.get('gear', []):
        if (isinstance(item, dict) and item.get('name') in HOLY_SYMBOL_NAMES
                and item.get('worn_visible') is True and not item.get('held') and quantity(item)):
            if 'S' not in parts or hands < 2 or _war_caster_hand(caster):
                return item, 'worn_visible'
    return None


def change_holy_symbol(*, session, combat, entity, req, others=()):
    from services.combat_held_item_service import (
        _assert_scope, _write_equipment, _assert_unique_ids, spend_object_interaction,
    )
    from services.spell_component_service import occupied_casting_hands
    from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    if combat is not None:
        _assert_scope(session, combat, entity)
    elif session.combat_active or str(entity.session_id) != str(session.id):
        raise HTTPException(409, '圣徽所属战役已改变，请刷新。')
    try:
        validate_can_take_action(entity)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if (entity.class_resources or {}).get('wild_shape_active'):
        raise HTTPException(400, '请先恢复原形，再整理圣徽。')
    if combat is not None and (req.source == 'shield' or req.placement == 'shield'):
        raise HTTPException(409, '圣徽的盾牌装配须在战斗结束后整理。')
    equipment = deepcopy(entity.equipment or {})
    gear = equipment.get('gear', [])
    shield = equipment.get('shield')
    if not isinstance(gear, list):
        raise HTTPException(409, '背包记录异常，请刷新。')
    if req.source == 'shield' or req.placement == 'shield':
        if not isinstance(shield, dict) or shield != req.shield_snapshot:
            raise HTTPException(409, '盾牌已经改变，请刷新后重新选择。')
    original = (shield.get('holy_symbol') if req.source == 'shield' else
                gear[req.item_index] if req.item_index < len(gear) else None)
    if original is None or original != req.item_snapshot:
        raise HTTPException(409, '所选圣徽已经改变，请刷新背包。')
    item = {'name': original} if isinstance(original, str) else deepcopy(original)
    if not isinstance(item, dict) or item.get('name') not in HOLY_SYMBOL_NAMES or not quantity(item):
        raise HTTPException(400, '请选择真实的圣徽物品。')
    if item.get('instance_id') and quantity(item) != 1:
        raise HTTPException(409, '独立圣徽不能代表多件物品。')
    current = 'shield' if req.source == 'shield' else 'held' if item.get('held') else 'worn_visible' if item.get('worn_visible') else 'stowed'
    if current == req.placement:
        raise HTTPException(409, '圣徽使用方式已经改变，请刷新。')
    if req.placement == 'shield' and shield.get('holy_symbol') is not None:
        raise HTTPException(400, '盾牌已有圣徽，请先卸下现有圣徽。')
    if occupied_casting_hands(entity, others) - int(bool(item.get('held'))) >= 2:
        raise HTTPException(400, '整理圣徽需要一只空手，请先收起武器或其他手持物品。')
    _assert_unique_ids(equipment)
    special_holy_symbol(entity, [], [], hands=0)  # Validate nested identity even when no focus feature applies.
    turn_state, cost = (spend_object_interaction(get_turn_state(combat, entity.id), allow_action=req.allow_action, actor=entity)
                        if combat is not None else (None, 'none'))
    changed = {**item, 'instance_id': item.get('instance_id') or f'item_{uuid4().hex}',
               'quantity': 1, 'held': False}
    changed.pop('worn_visible', None)
    if req.source == 'shield':
        shield.pop('holy_symbol')
    else:
        gear.pop(req.item_index)
        if quantity(item) > 1:
            remainder = {**item, 'quantity': quantity(item)-1, 'held': False}
            remainder.pop('instance_id', None); remainder.pop('worn_visible', None)
            gear.insert(req.item_index, remainder)
    if req.placement == 'shield':
        shield['instance_id'] = shield.get('instance_id') or f'item_{uuid4().hex}'
        shield['holy_symbol'] = changed
    else:
        if req.placement == 'worn_visible': changed['worn_visible'] = True
        gear.insert(min(req.item_index, len(gear)), changed)
    equipment['gear'] = gear
    _write_equipment(entity, equipment)
    from services.mending_contact_events_service import forget_item_contacts
    forget_item_contacts(session, {changed["instance_id"]})
    if combat is not None: save_turn_state(combat, entity.id, turn_state)
    names = {'shield':'固定在盾牌上', 'worn_visible':'佩戴在显眼处', 'stowed':'收入背包'}
    return {'equipment':equipment, 'item_id':changed['instance_id'], 'placement':req.placement,
            'cost':cost, 'narration':f'{entity.name}将圣徽{names[req.placement]}。'}
