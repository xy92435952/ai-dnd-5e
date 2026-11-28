"""Physical held objects shared by disarming, pickup and Weapon Bond.

Callers own the campaign lock, authorization, command receipt and transaction.
This module never commits or infers a monster's equipment from its prose.
Ground coordinates belong to one combat board, not every visit to a scene.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
from services.combat_grapple_rules_service import grapple_sources
from services.combat_grid_service import chebyshev_distance
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_tactical_service import terrain_kind

GROUND_ITEMS = 'ground_items'
ITEM_CATEGORIES = {'weapon': 'weapons', 'gear': 'gear'}


def _read(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def _write_equipment(entity, equipment):
    if isinstance(entity, dict):
        entity['equipment'] = equipment
    else:
        entity.equipment = equipment
        flag_modified(entity, 'equipment')


def _quantity(item):
    value = item.get('quantity', 1)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise HTTPException(409, '物品数量记录异常，请刷新或修复物品记录。')
    if item.get('instance_id') and value != 1:
        raise HTTPException(409, '有独立编号的物品不能同时代表多件物品。')
    return value


def is_held(item, category):
    # Wearing armor, carrying a pack or strapping on a shield is not holding it.
    return isinstance(item, dict) and bool(item.get('equipped') if category == 'weapon' else item.get('held'))


def _assert_unique_ids(equipment):
    identified = [item for key in ITEM_CATEGORIES.values()
        for item in equipment.get(key, []) if isinstance(item, dict) and item.get('instance_id')]
    identities = [item['instance_id'] for item in identified]
    if len(set(identities)) != len(identities):
        raise HTTPException(409, '物品的编号重复，无法确认唯一物品。')
    for item in identified:
        _quantity(item)


def held_items(entity):
    """Read-only projection. Stable IDs are assigned by the initiating write."""
    equipment = _read(entity, 'equipment', {}) or {}
    return [dict(category=category, item=deepcopy(item), item_index=index)
        for category, key in ITEM_CATEGORIES.items()
        for index, item in enumerate(equipment.get(key) or []) if is_held(item, category)]


def prepare_held_items(entity):
    """Identify one actual held object; split any remaining stack into the pack."""
    equipment = deepcopy(_read(entity, 'equipment', {}) or {})
    changed = False
    for category, key in ITEM_CATEGORIES.items():
        prepared = []
        for item in equipment.get(key) or []:
            if not is_held(item, category):
                prepared.append(item)
                continue
            count = _quantity(item)
            if item.get('instance_id') and count == 1:
                prepared.append(item)
                continue
            identified = {**item, 'instance_id': f'item_{uuid4().hex}', 'quantity': 1}
            prepared.append(identified)
            if count > 1:
                remainder = {**item, 'quantity': count - 1, 'equipped': False, 'held': False}
                remainder.pop('instance_id', None)
                prepared.append(remainder)
            changed = True
        if key in equipment:
            equipment[key] = prepared
    _assert_unique_ids(equipment)
    if changed:
        _write_equipment(entity, equipment)
    return held_items(entity)


def _persist_enemy(session, entity):
    if not isinstance(entity, dict):
        return
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    matches = [i for i, enemy in enumerate(enemies) if str(enemy.get('id')) == str(entity.get('id'))]
    if len(matches) != 1:
        raise HTTPException(409, '物品持有者不属于当前战场。')
    enemies[matches[0]] = {**enemies[matches[0]], 'equipment': deepcopy(entity.get('equipment') or {})}
    session.game_state = {**(session.game_state or {}), 'enemies': enemies}
    flag_modified(session, 'game_state')


def _assert_scope(session, combat, entity):
    if not session.combat_active or str(combat.session_id) != str(session.id):
        raise HTTPException(409, '物品所属战场已改变。')
    identity = str(_read(entity, 'id'))
    if isinstance(entity, dict):
        matches = [e for e in (session.game_state or {}).get('enemies', []) if str(e.get('id')) == identity]
        if len(matches) != 1:
            raise HTTPException(409, '物品持有者不属于当前战场。')
    elif str(_read(entity, 'session_id')) != str(session.id):
        raise HTTPException(409, '物品持有者不属于当前战役。')
    position = (combat.entity_positions or {}).get(identity)
    if (not isinstance(position, dict) or any(type(position.get(axis)) is not int for axis in ('x', 'y'))):
        raise HTTPException(409, '缺少有效战场位置，无法确定物品落点。')
    return deepcopy(position)


def drop_held_item(*, session, combat, entity, item_id, source='disarm'):
    """Move exactly one identified held object to the ground, without copying it.

    For a disarm the caller has already resolved the save. Weapon Bond blocks
    this movement, but does not refund the maneuver or suppress its extra damage.
    """
    position = _assert_scope(session, combat, entity)
    return _drop_at(session, entity, item_id, position, combat_id=str(combat.id), source=source)


def _drop_at(session, entity, item_id, position, *, combat_id, source):
    from services.weapon_bond_service import bond_prevents_disarm, plane_of
    from services.world_state_service import current_location_id

    if source not in {'disarm', 'voluntary', 'unconscious'}:
        raise HTTPException(400, '未知的物品落地来源。')
    if source == 'voluntary':
        try:
            validate_can_take_action(entity)
        except CombatActionRuleError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
    _assert_unique_ids(_read(entity, 'equipment', {}) or {})
    choices = [entry for entry in held_items(entity) if entry['item'].get('instance_id') == item_id]
    if not item_id or len(choices) != 1:
        raise HTTPException(409, '选择的物品已不在目标手中，请刷新。')
    choice = choices[0]
    item, category = choice['item'], choice['category']
    _quantity(item)
    if source == 'disarm' and category == 'weapon' and bond_prevents_disarm(entity, item):
        return {'dropped': False, 'weapon_bond_protected': True, 'item_id': item_id}
    state = deepcopy(session.game_state or {})
    entries = list(state.get(GROUND_ITEMS) or [])
    if any(entry.get('status') == 'available' and (entry.get('item') or {}).get('instance_id') == item_id for entry in entries):
        raise HTTPException(409, '地面上已经存在同一物品编号，无法重复落地。')
    equipment = deepcopy(_read(entity, 'equipment', {}) or {})
    equipment[ITEM_CATEGORIES[category]].pop(choice['item_index'])
    entry = {'id': f'ground_{uuid4().hex}', 'status': 'available', 'holder': 'ground',
        'item': {**item, 'quantity': 1, 'equipped': False, 'held': False},
        'category': category, 'combat_id': combat_id, 'location_id': current_location_id(session),
        'position': position, 'plane': plane_of(entity, session), 'source': source,
        'previous_holder_id': str(_read(entity, 'id'))}
    if combat_id is None:
        entry['scene'] = session.current_scene
    state[GROUND_ITEMS] = [*entries, entry]
    _write_equipment(entity, equipment)
    session.game_state = state
    flag_modified(session, 'game_state')
    if combat_id is not None:
        _persist_enemy(session, entity)
    from services.mending_contact_events_service import forget_item_contacts, item_identities
    forget_item_contacts(session, item_identities(item))
    return {'dropped': True, 'item_id': item_id, 'ground_item_id': entry['id'],
        'name': item['name'], 'position': position, 'category': category}


def drop_unconscious_held_items(*, session, combat, entity):
    for entry in prepare_held_items(entity):
        drop_held_item(session=session, combat=combat, entity=entity,
            item_id=entry['item']['instance_id'], source='unconscious')


def drop_exploration_unconscious_items(session, entity, position):
    """The serialized scene spell has already resolved the holder's exact cell."""
    from services.banishment_world_service import present_in_scene
    from schemas.physical_damage import TouchPosition

    if session.combat_active or not present_in_scene(entity, session):
        raise HTTPException(409, '物品所属探索场景已改变。')
    point = TouchPosition.model_validate(position).model_dump()
    for entry in prepare_held_items(entity):
        _drop_at(session, entity, entry['item']['instance_id'], point, combat_id=None, source='unconscious')


def public_ground_items(session, combat, *, viewer=None):
    """Current board's visible item names/positions, never the full item metadata."""
    from services.weapon_bond_service import plane_of
    if str(combat.session_id) != str(session.id):
        return []
    from services.combat_fear_service import can_see_fear_source
    from services.combat_core_spell_service import sight_blocked
    def visible(entry):
        # Internal ledger tests can omit a viewer. HTTP/WS callers always pass
        # an authorized character and never publish that unscoped projection.
        if viewer is None:
            return True
        origin = (combat.entity_positions or {}).get(str(_read(viewer, 'id')))
        target = entry.get('position')
        return bool(origin and target and can_see_fear_source(viewer, {}, origin, target, combat.grid_data or {})
            and not sight_blocked(combat.grid_data or {}, origin, target))
    return [{'id': entry['id'], 'item_id': entry['item']['instance_id'],
        'name': entry['item']['name'], 'category': entry['category'], 'position': deepcopy(entry['position'])}
        for entry in (session.game_state or {}).get(GROUND_ITEMS, [])
        if entry.get('status') == 'available' and entry.get('combat_id') == str(combat.id)
        and entry.get('holder') == 'ground' and entry.get('plane') == plane_of(viewer, session) and visible(entry)]


def _reachable(grid, start, end):
    if chebyshev_distance(start, end) > 1:
        return False
    blocking = {'wall', 'blocking', 'blocker', 'opaque', 'total_cover'}
    def blocked(x, y):
        return terrain_kind((grid or {}).get(f'{x}_{y}')) in blocking
    if blocked(start['x'], start['y']) or blocked(end['x'], end['y']):
        return False
    return not (start['x'] != end['x'] and start['y'] != end['y']
        and blocked(start['x'], end['y']) and blocked(end['x'], start['y']))


def can_reach_adjacent(grid, start, end):
    return _reachable(grid, start, end) and abs(start.get('z', 0) - end.get('z', 0)) <= 5


def occupied_hands(entity, *, others=()):
    equipment = _read(entity, 'equipment', {}) or {}
    shield = equipment.get('shield')
    # Holding even a two-handed weapon occupies one hand; attacking needs two.
    hands = len(held_items(entity)) + int(isinstance(shield, dict) and shield.get('equipped') is not False)
    identity = str(_read(entity, 'id'))
    hands += sum(identity in grapple_sources(_read(target, 'condition_durations', {})) for target in others)
    hands += bool((_read(entity, 'class_resources', {}) or {}).get('rescue_target'))
    return hands


def spend_object_interaction(turn_state, *, allow_action=False, actor=None):
    """First interaction is free; a second requires an explicitly accepted action."""
    updated = dict(turn_state)
    if not updated.get('object_interaction_used'):
        updated['object_interaction_used'] = True
        return updated, 'object_interaction'
    if not allow_action:
        raise HTTPException(400, '本回合免费物品交互已使用；须明确选择消耗动作。')
    from services.combat_action_rules_service import require_slow_action
    require_slow_action(actor, updated, 'action')
    if updated.get('action_used') or updated.get('attacks_made', 0):
        raise HTTPException(400, '没有可用于物品交互的完整动作。')
    updated['action_used'] = True
    return updated, 'action'


def change_item_hold(*, session, combat, entity, category, item_index, expected_name,
        held, others=(), allow_action=False):
    """Draw or stow one item. The command must bind the original index and name.

    A new command's session revision must also be checked by its HTTP caller;
    an index alone is never a durable identity or permission to select a fallback.
    """
    if combat is not None:
        _assert_scope(session, combat, entity)
    elif (session.combat_active or isinstance(entity, dict)
            or str(_read(entity, 'session_id')) != str(session.id)):
        raise HTTPException(409, '物品持有者或战场已经改变，请刷新。')
    try:
        validate_can_take_action(entity)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if (_read(entity, 'class_resources', {}) or {}).get('wild_shape_active'):
        raise HTTPException(400, '请先恢复原形，再整理手中物品。')
    if category not in ITEM_CATEGORIES or type(item_index) is not int or item_index < 0 or type(held) is not bool:
        raise HTTPException(400, '请选择武器或手持用品；盾牌和护甲须使用穿脱流程。')
    equipment = deepcopy(_read(entity, 'equipment', {}) or {})
    key = ITEM_CATEGORIES[category]
    items = list(equipment.get(key) or [])
    if item_index < len(items) and isinstance(items[item_index], str) and category == 'gear':
        items[item_index] = {'name': items[item_index], 'quantity': 1, 'held': False}
    if item_index >= len(items) or not isinstance(items[item_index], dict) or items[item_index].get('name') != expected_name:
        raise HTTPException(409, '背包中的物品位置已改变，请刷新后重新选择。')
    item = items[item_index]
    if is_held(item, category) == held:
        raise HTTPException(409, '物品持握状态已经改变，请刷新。')
    if held and occupied_hands(entity, others=others) >= 2:
        raise HTTPException(400, '拿出物品需要一只空手。')
    count = _quantity(item)
    turn_state, cost = (spend_object_interaction(get_turn_state(combat, _read(entity, 'id')), allow_action=allow_action, actor=entity)
        if combat is not None else (None, 'none'))
    changed = {**item, 'instance_id': item.get('instance_id') or f'item_{uuid4().hex}', 'quantity': 1}
    changed['equipped' if category == 'weapon' else 'held'] = held
    changed.pop('worn_visible', None)
    items[item_index] = changed
    if count > 1:
        remaining = {**item, 'quantity': count - 1, 'equipped': False, 'held': False}
        remaining.pop('instance_id', None)
        items.insert(item_index + 1, remaining)
    equipment[key] = items
    _assert_unique_ids(equipment)
    _write_equipment(entity, equipment)
    _persist_enemy(session, entity)
    from services.mending_contact_events_service import forget_item_contacts, item_identities
    forget_item_contacts(session, item_identities(changed))
    if combat is not None:
        save_turn_state(combat, _read(entity, 'id'), turn_state)
    return {'item_id': changed['instance_id'], 'name': expected_name, 'held': held, 'cost': cost,
        'equipment': equipment, 'turn_state': get_turn_state(combat, _read(entity, 'id')) if combat else None}


def _validate_ground_pickup_actor(entity):
    try:
        validate_can_take_action(entity)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if (_read(entity, 'class_resources', {}) or {}).get('wild_shape_active'):
        raise HTTPException(400, '请先恢复原形，再用手拾取物品。')


def pickup_ground_item(*, session, combat, entity, ground_item_id, others=(), allow_action=False):
    """Take an adjacent unheld object into a free hand during the current turn."""
    from services.weapon_bond_service import plane_of
    position = _assert_scope(session, combat, entity)
    _validate_ground_pickup_actor(entity)
    entries = deepcopy((session.game_state or {}).get(GROUND_ITEMS) or [])
    matches = [entry for entry in entries if entry.get('id') == ground_item_id and entry.get('status') == 'available']
    if len(matches) != 1:
        raise HTTPException(409, '该物品已不在地面，请刷新战场。')
    entry = matches[0]
    if entry.get('combat_id') != str(combat.id) or entry.get('holder') != 'ground':
        raise HTTPException(409, '该物品不在当前战场。')
    if entry.get('plane') != plane_of(entity, session):
        raise HTTPException(400, '该物品不在同一位面。')
    target = entry['position']
    if not _reachable(combat.grid_data, position, target):
        raise HTTPException(400, '物品须在5尺内且未被完全遮挡。')
    item, equipment = _ground_pickup_contents(entity, entry, entries, others)
    turn_state, cost = spend_object_interaction(get_turn_state(combat, _read(entity, 'id')), allow_action=allow_action, actor=entity)
    _transfer_ground_item(session, entity, entry, entries, item, equipment)
    save_turn_state(combat, _read(entity, 'id'), turn_state)
    return {'picked_up': True, 'ground_item_id': ground_item_id, 'item_id': item['instance_id'],
        'name': item['name'], 'cost': cost, 'equipment': equipment, 'turn_state': get_turn_state(combat, _read(entity, 'id'))}


def _ground_pickup_contents(entity, entry, entries, others):
    if occupied_hands(entity, others=others) >= 2:
        raise HTTPException(400, '拾取物品需要一只空手。')
    category = entry.get('category')
    if category not in ITEM_CATEGORIES:
        raise HTTPException(409, '地面物品类别异常。')
    item = deepcopy(entry.get('item'))
    if not isinstance(item, dict) or not item.get('instance_id') or _quantity(item) != 1:
        raise HTTPException(409, '无法确认地面物品的唯一编号。')
    if sum(isinstance(candidate, dict) and isinstance(candidate.get('item'), dict)
            and candidate['item'].get('instance_id') == item['instance_id']
            and candidate.get('status') == 'available' for candidate in entries) != 1:
        raise HTTPException(409, '地面上存在重复的物品编号。')
    equipment = deepcopy(_read(entity, 'equipment', {}) or {})
    if any(existing.get('instance_id') == item['instance_id']
            for owner in (entity, *others) for key in ITEM_CATEGORIES.values()
            for existing in (_read(owner, 'equipment', {}) or {}).get(key, []) if isinstance(existing, dict)):
        raise HTTPException(409, '有持有者已经拥有同一物品编号。')
    item['equipped' if category == 'weapon' else 'held'] = True
    equipment[ITEM_CATEGORIES[category]] = [*equipment.get(ITEM_CATEGORIES[category], []), item]
    _assert_unique_ids(equipment)
    return item, equipment


def _transfer_ground_item(session, entity, entry, entries, item, equipment):
    entry.update(status='picked_up', recovered_by_character_id=str(_read(entity, 'id')))
    _write_equipment(entity, equipment)
    session.game_state = {**(session.game_state or {}), GROUND_ITEMS: entries}
    flag_modified(session, 'game_state')
    _persist_enemy(session, entity)
    from services.mending_contact_events_service import forget_item_contacts, item_identities
    forget_item_contacts(session, item_identities(item))


def prepare_exploration_ground_pickup(session, entity, expected_entry, *, others):
    _validate_ground_pickup_actor(entity)
    if session.combat_active:
        raise HTTPException(409, '地面物品已进入战场，请使用战斗拾取。')
    entries = deepcopy((session.game_state or {}).get(GROUND_ITEMS) or [])
    matches = [entry for entry in entries if isinstance(entry, dict) and entry.get('id') == expected_entry['id']]
    if len(matches) != 1 or matches[0] != expected_entry or expected_entry.get('status') != 'available':
        raise HTTPException(409, '原地面物品已改变，请刷新。')
    entry, = matches
    item, equipment = _ground_pickup_contents(entity, entry, entries, others)
    return entry, entries, item, equipment


def take_exploration_ground_item(session, entity, expected_entry, *, others):
    _transfer_ground_item(session, entity, *prepare_exploration_ground_pickup(
        session, entity, expected_entry, others=others))
