"""Authored enemy attacks backed by physical inventory, never by a class Hit Die.

Only exact catalogue names or an author's explicit weapon reference create a
weapon dependency. A claw, spell or a weapon mentioned in prose is not an item.
Callers own the transaction, campaign lock, receipt and revision commit.
"""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from fractions import Fraction
import re

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_enemy_ammunition_service import (
    _is_attack_action, _action_is_ranged, _action_reach_tiles, _action_range_tiles,
    select_enemy_multiattack_actions,
    consume_enemy_attack_action_resource,
    _explicit_multiattack_names, _multiattack_names_from_texts, _name_key, _resource_available,
)
from services.combat_weapon_profile_service import weapon_data
from services.dnd_data import WEAPONS
from services.combat_damage_origin_service import capture_enemy_attack_origin


def _catalog_name(name):
    return next((key for key, value in WEAPONS.items()
        if str(name).casefold() in {key.casefold(), str(value.get('zh', '')).casefold()}), None)


def _stock_count(value, *, default=1):
    if value is None:
        return default
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 0:
        raise HTTPException(409, '敌人物品数量记录异常，请修复模组中的装备数据。')
    return value


def initialize_enemy_weapons(enemy, *, fresh_instance=False):
    """One-time conversion; an empty initialized inventory must stay empty."""
    if enemy.get('physical_weapons_version') == 1:
        return False
    supplied = isinstance(enemy.get('equipment'), dict)
    equipment = deepcopy(enemy.get('equipment') or {})
    weapons = list(equipment.get('weapons') or [])
    actions = deepcopy(enemy.get('actions') or [])
    for action in actions:
        if not isinstance(action, dict) or not _is_attack_action(action):
            continue
        if action.get('ammo') is None:
            action.pop('ammo', None)
        if action.get('natural') or action.get('attack_kind') == 'spell' or 'spell' in str(action.get('type', '')).lower():
            continue
        explicit = action.get('weapon_name') or action.get('required_weapon')
        name = explicit or _catalog_name(action.get('name'))
        if not name and not action.get('weapon_instance_id'):
            continue
        if name:
            action['required_weapon'] = _catalog_name(name) or name
        if supplied or not name:
            continue
        if any((_catalog_name(item.get('name')) or item.get('name')) == action['required_weapon'] for item in weapons):
            continue
        data = weapon_data({'name': action['required_weapon']})
        # Unknown custom weapons need item damage, distinct from the monster's
        # full attack damage (which already includes its ability modifier).
        if not data.get('damage') and not action.get('weapon_damage'):
            continue
        count = _stock_count(action.get('quantity'))
        if not count:
            continue
        item = {**data, 'damage': action.get('weapon_damage') or data['damage'],
            'equipped': not weapons, 'quantity': count}
        if action.get('ammo') is not None:
            item['ammo'] = _stock_count(action['ammo'])
        weapons.append(item)
    identified = []
    for weapon in weapons:
        count = _stock_count(weapon.get('quantity'))
        if weapon.get('instance_id') and count != 1:
            raise HTTPException(409, '有独立编号的敌人物品必须只代表一件物品。')
        if not count:
            continue
        if weapon.get('ammo') is not None:
            weapon['ammo'] = _stock_count(weapon['ammo'])
        else:
            weapon.pop('ammo', None)
        identified.append({**weapon, 'quantity': 1, 'instance_id': weapon.get('instance_id') or f'item_{uuid4().hex}'})
        if count > 1:
            rest = {**weapon, 'quantity': count - 1, 'equipped': False, 'held': False}
            rest.pop('instance_id', None)
            identified.append(rest)
    equipment['weapons'] = identified
    from services.combat_held_item_service import _assert_unique_ids
    _assert_unique_ids(equipment)
    if fresh_instance:
        # Author IDs refer to a template. Two spawned copies cannot own the
        # same physical item, but their action references must still resolve.
        remapped = {}
        for category in ('weapons', 'gear'):
            for item in equipment.get(category) or []:
                if isinstance(item, dict) and item.get('instance_id'):
                    old_id = item['instance_id']
                    item['instance_id'] = remapped.setdefault(old_id, f'item_{uuid4().hex}')
        for action in actions:
            if isinstance(action, dict) and action.get('weapon_instance_id') in remapped:
                action['weapon_instance_id'] = remapped[action['weapon_instance_id']]
    enemy.update(equipment=equipment, actions=actions, physical_weapons_version=1)
    return True


def _weapon_for_action(enemy, action, *, include_stowed=False):
    weapons = (enemy.get('equipment') or {}).get('weapons') or []
    for item in sorted(weapons, key=lambda row: (int(row.get('ammo', 1) or 0) <= 0, not row.get('equipped'))):
        if int(item.get('quantity', 1) or 0) < 1 or (not include_stowed and not item.get('equipped')):
            continue
        if action.get('weapon_instance_id'):
            matches = item.get('instance_id') == action['weapon_instance_id']
        else:
            matches = (_catalog_name(item.get('name')) or item.get('name')) == action.get('required_weapon')
        if matches:
            return item
    return None


def available_enemy_actions(enemy, *, include_stowed=False, others=()):
    result = []
    for index, source in enumerate(enemy.get('actions') or []):
        if not isinstance(source, dict) or not _is_attack_action(source):
            continue
        action = {**source, '_source_index': index}
        if source.get('required_weapon') or source.get('weapon_instance_id'):
            weapon = _weapon_for_action(enemy, source, include_stowed=include_stowed)
            if not weapon:
                continue
            from services.combat_held_item_service import occupied_hands, held_items
            fixed_hands = occupied_hands(enemy, others=others) - len(held_items(enemy))
            if fixed_hands >= (1 if _two_hands_for_attack(weapon, action) else 2):
                continue
            action['_physical_weapon'] = deepcopy(weapon)
            action.setdefault('properties', weapon_data(weapon).get('properties', []))
            for key in ('ammo', 'quantity'):
                if key in weapon:
                    action[key] = weapon[key]
        result.append(capture_enemy_attack_origin(enemy, action))
    legacy = {**(enemy.get('derived') or {}), **enemy}
    if not result and not enemy.get('actions') and legacy.get('damage_dice'):
        result.append({'name': '攻击', 'type': 'melee_attack',
            'attack_bonus': legacy.get('attack_bonus', 2),
            'damage_dice': legacy['damage_dice'], 'damage_type': legacy.get('damage_type', 'bludgeoning')})
    return result


def unarmed_action(enemy):
    derived = enemy.get('derived') or {}
    strength = int((derived.get('ability_modifiers') or {}).get('str', 0))
    try:
        challenge = int(Fraction(str(enemy.get('cr') or 0)))
    except (ValueError, ZeroDivisionError):
        challenge = 0
    prof = int(derived.get('proficiency_bonus') or max(2, 2 + (challenge - 1) // 4))
    return capture_enemy_attack_origin(enemy, {
        'name': '徒手攻击', 'type': 'melee_attack', 'attack_kind': 'weapon', 'attack_bonus': strength + prof,
        'damage_dice': str(max(0, 1 + strength)), 'damage_type': 'bludgeoning', '_unarmed_fallback': True})


def choose_enemy_action(enemy, *, is_ranged=False, distance=None, include_stowed=False, index=0, count=1, melee_only=False, others=()):
    actions = available_enemy_actions(enemy, include_stowed=include_stowed, others=others)
    if melee_only:
        actions = [action for action in actions if not _action_is_ranged(action)]
    if not any(_resource_available(action) for action in actions):
        return unarmed_action(enemy)
    view = {**enemy, 'actions': actions}
    names = _explicit_multiattack_names(enemy) or _multiattack_names_from_texts(enemy, enemy.get('actions') or [])
    if count > 1 and names and actions:
        name = names[index] if index < len(names) else None
        selected = next((action for action in actions if _name_key(action.get('name')) == _name_key(name)
            and _resource_available(action)), None)
        return selected or {**unarmed_action(enemy), '_unavailable_multiattack': True}
    selections = select_enemy_multiattack_actions(view, preferred_is_ranged=is_ranged,
        target_distance_tiles=distance, attack_count=count)
    selection = selections[min(index, len(selections) - 1)]
    return selection.action or unarmed_action(enemy)


def enemy_action_derived(enemy, action):
    from services.combat_damage_origin_service import enemy_attack_origin
    derived = dict(enemy.get('derived') or {})
    damage = str(action.get('damage_dice') or action.get('damage') or enemy.get('damage_dice') or '').replace(' ', '').lower()
    match = re.fullmatch(r'(\d+)d(\d+)([+-]\d+)?', damage)
    if (not match and not re.fullmatch(r'\d+', damage)) or (match and (int(match.group(1)) < 1 or int(match.group(2)) < 1)):
        raise CombatAttackRollError(400, f"{action.get('name', '敌人攻击')}缺少可结算的伤害数据。")
    raw_bonus = next((value for value in (action.get('attack_bonus'), action.get('to_hit'),
        enemy.get('attack_bonus'), derived.get('attack_bonus'), 2) if value is not None), 2)
    if isinstance(raw_bonus, bool) or not re.fullmatch(r'[+-]?\d+', str(raw_bonus)):
        raise CombatAttackRollError(400, f"{action.get('name', '敌人攻击')}缺少有效的命中加值。")
    bonus = int(raw_bonus)
    profile = {'name': action.get('name', '攻击'), 'dice': damage, 'base_dice':
        f'{match.group(1)}d{match.group(2)}' if match else None,
        'hit_die': int(match.group(2)) if match else 0,
        'modifier': int(match.group(3) or 0) if match else int(damage),
        'attack_bonus': bonus, 'damage_type': action.get('damage_type') or enemy.get('damage_type', 'bludgeoning'),
        'unarmed': bool(action.get('_unarmed_fallback')), 'static': not bool(match),
        'magical': enemy_attack_origin(action), 'ability': enemy_weapon_ability(action)}
    return {**derived, 'name': enemy.get('name', '敌人'), 'attack_bonus': bonus,
        'ranged_attack_bonus': bonus, 'damage_type': profile['damage_type'], '_weapon_profile': profile}


def enemy_weapon_ability(action):
    """Use authored ability when present; only weapon attacks default to STR/DEX."""
    ability = action.get('attack_ability')
    if ability is not None:
        return ability if ability in {'str', 'dex', 'con', 'int', 'wis', 'cha'} else None
    if action.get('attack_kind') == 'spell' or 'spell' in str(action.get('type', '')).lower():
        return None
    if action.get('_unarmed_fallback') or _is_attack_action(action):
        return 'dex' if _action_is_ranged(action) else 'str'
    return None


def enemy_action_reach(action):
    return _action_reach_tiles(action) * 5


def enemy_action_in_range(action, distance):
    return distance <= (_action_range_tiles(action) if _action_is_ranged(action) else _action_reach_tiles(action))


def _two_hands_for_attack(weapon, action):
    properties = weapon_data(weapon).get('properties') or []
    if isinstance(properties, str):
        properties = [properties]
    return any('two-handed' in str(prop).lower() or '双手' in str(prop) or
        (_action_is_ranged(action) and 'ammunition' in str(prop).lower()) for prop in properties)


def enemy_attack_hands_available(enemy, action, *, others=()):
    from services.combat_held_item_service import occupied_hands
    weapon = action.get('_physical_weapon')
    if not weapon:
        return True
    return bool(weapon.get('equipped')) and occupied_hands(enemy, others=others) <= (1 if _two_hands_for_attack(weapon, action) else 2)


def persist_enemy_weapons(session, enemy):
    entries = deepcopy((session.game_state or {}).get('enemies') or [])
    for index, entry in enumerate(entries):
        if str(entry.get('id')) == str(enemy.get('id')):
            entries[index] = {**entry, **{key: deepcopy(enemy[key]) for key in
                ('equipment', 'actions', 'physical_weapons_version') if key in enemy}}
            session.game_state = {**(session.game_state or {}), 'enemies': entries}
            flag_modified(session, 'game_state')
            return
    raise HTTPException(409, '敌人装备不属于当前战场。')


def enemy_inventory_snapshot(session):
    return deepcopy([(enemy.get('id'), enemy.get('equipment'), enemy.get('actions'), enemy.get('physical_weapons_version'))
        for enemy in (session.game_state or {}).get('enemies', [])])


def ready_enemy_weapon(session, combat, enemy, action, *, others=()):
    """AI explicitly spends object interaction/action to use a packed weapon."""
    from services.combat_held_item_service import change_item_hold, occupied_hands, held_items
    weapon = action.get('_physical_weapon')
    if not weapon:
        return True, []
    notes = []
    needs_two = _two_hands_for_attack(weapon, action)
    limit = (1 if needs_two else 2) if weapon.get('equipped') else (0 if needs_two else 1)
    while occupied_hands(enemy, others=others) > limit:
        choices = [entry for entry in held_items(enemy) if entry['item'].get('instance_id') != weapon.get('instance_id')]
        if not choices:
            return False, [*notes, '没有可用空手拿出武器']
        item = choices[-1]
        try:
            result = change_item_hold(session=session, combat=combat, entity=enemy,
                category=item['category'], item_index=item['item_index'], expected_name=item['item']['name'],
                held=False, others=others, allow_action=True)
        except HTTPException as exc:
            return False, [*notes, str(exc.detail)]
        notes.append(f"收起{result['name']}（{'动作' if result['cost'] == 'action' else '免费交互'}）")
        if result['cost'] == 'action':
            return False, notes
    if weapon.get('equipped'):
        return True, notes
    items = enemy['equipment']['weapons']
    index = next((i for i, item in enumerate(items) if item == weapon), None)
    if index is None:
        return False, [*notes, '武器位置已改变']
    try:
        result = change_item_hold(session=session, combat=combat, entity=enemy, category='weapon',
            item_index=index, expected_name=weapon['name'], held=True, others=others, allow_action=True)
    except HTTPException as exc:
        return False, [*notes, str(exc.detail)]
    action['_physical_weapon'] = deepcopy(next(item for item in enemy['equipment']['weapons']
        if item.get('instance_id') == result['item_id']))
    notes.append(f"拿出{result['name']}（{'动作' if result['cost'] == 'action' else '免费交互'}）")
    return result['cost'] != 'action', notes


def consume_enemy_weapon(session, enemy, action):
    from services.combat_ammunition_service import consume_attack_weapon_resource
    from services.combat_thrown_recovery_service import record_recoverable_thrown_weapon
    weapon = action.get('_physical_weapon')
    if weapon:
        items = deepcopy(enemy['equipment']['weapons'])
        index = next((i for i, item in enumerate(items) if item.get('instance_id') == weapon.get('instance_id')), None)
        if index is None or not items[index].get('equipped'):
            raise CombatAttackRollError(409, '所选武器已不在敌人手中。')
        actor = SimpleNamespace(equipment={'weapons': [items[index]]}, class_resources=enemy.get('class_resources') or {})
        result = consume_attack_weapon_resource(actor, is_ranged=_action_is_ranged(action), weapon_name=weapon['name'], session=session).to_dict()
        items[index:index + 1] = actor.equipment['weapons']
        enemy['equipment'] = {**enemy['equipment'], 'weapons': items}
        recovered = record_recoverable_thrown_weapon(session.game_state, character_id=enemy['id'],
            character_name=enemy.get('name', '敌人'), weapon_resource=result, source='enemy_attack')
        if recovered is not None:
            session.game_state = recovered
            flag_modified(session, 'game_state')
    else:
        index = action.get('_source_index')
        source = enemy['actions'][index] if index is not None else None
        result = consume_enemy_attack_action_resource(source)
    persist_enemy_weapons(session, enemy)
    return result
