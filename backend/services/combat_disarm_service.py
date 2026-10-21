"""A hit-bound choice of one physical held object, followed by its saved save."""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_held_item_service import held_items, prepare_held_items, drop_held_item
from services.combat_maneuver_save_service import maneuver_target
from services.combat_fear_service import can_see_fear_source
from services.combat_core_spell_service import sight_blocked


def _key(entry):
    # Read-only prompts must not assign IDs or expose hidden item attributes.
    encoded = json.dumps(entry['item'], sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return f"{entry['category']}:{entry['item_index']}:{sha256(encoded.encode()).hexdigest()[:24]}"


async def disarm_choices(db, *, session, combat, character, target_id):
    target, _ = await maneuver_target(db, session, target_id)
    from services.weapon_bond_service import plane_of
    if plane_of(character, session) != plane_of(target, session):
        return []
    if str(target_id) != str(character.id):
        positions = combat.entity_positions or {}
        start, end = positions.get(str(character.id)), positions.get(str(target_id))
        if (not start or not end or not can_see_fear_source(character, target, start, end, combat.grid_data or {})
                or sight_blocked(combat.grid_data or {}, start, end)):
            return []
    return [{**entry, 'key': _key(entry)} for entry in held_items(target)
        if entry['item'].get('name') and not entry['item'].get('hidden')]


async def disarm_options(db, **kwargs):
    choices = await disarm_choices(db, **kwargs)
    return [{'type': 'disarm_attack', 'label': f"缴械攻击：{entry['item']['name']}",
        'character_id': str(kwargs['character'].id), 'target_id': str(kwargs['target_id']),
        'maneuver_item_key': entry['key'],
        'cost': '消耗1枚优势骰加入伤害；力量豁免失败使所选手持物品落在目标脚下，不消耗反应'}
        for entry in choices]


async def select_disarm_item(db, *, session, combat, character, pending, item_key):
    choices = await disarm_choices(db, session=session, combat=combat, character=character, target_id=pending['target_id'])
    choice = next((entry for entry in choices if entry['key'] == item_key), None)
    if choice is None:
        raise HTTPException(409, '所选物品已不在目标手中或无法看见，请刷新后重新选择。')
    target, enemy = await maneuver_target(db, session, pending['target_id'])
    ordinal = next(index for index, entry in enumerate(held_items(target))
        if entry['category'] == choice['category'] and entry['item_index'] == choice['item_index'])
    prepared = prepare_held_items(target)
    identified = prepared[ordinal]
    if enemy:
        from services.combat_enemy_weapon_service import persist_enemy_weapons
        persist_enemy_weapons(session, target)
    return {'item_id': identified['item']['instance_id'], 'item_name': identified['item']['name'],
        'item_category': choice['category']}


async def apply_disarm(db, *, session, combat, pending, enemies):
    maneuver = pending['maneuver']
    save = deepcopy(maneuver['save_result'])
    effect = {'name': 'disarm', 'save': save, 'item_id': maneuver['item_id'],
        'item_name': maneuver['item_name'], 'dropped': False}
    if save['success']:
        return {**effect, 'narration': '目标抵抗了缴械；优势骰伤害仍然生效。'}
    # Use the caller's already-damaged enemy instance. Persisting equipment must
    # not replace its new HP with the pre-damage JSON snapshot.
    target = next((entry for entry in enemies if str(entry.get('id')) == str(pending['target_id'])), None)
    if target is None:
        target, _ = await maneuver_target(db, session, pending['target_id'])
    if not any(entry['item'].get('instance_id') == maneuver['item_id'] for entry in held_items(target)):
        return {**effect, 'reason': 'item_unavailable', 'narration': '所选物品已离开目标手中；优势骰伤害仍然生效。'}
    result = drop_held_item(session=session, combat=combat, entity=target, item_id=maneuver['item_id'])
    if isinstance(target, dict):
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
    narration = f"{maneuver['item_name']}落在目标脚下。" if result['dropped'] else '武器绑定阻止了缴械；优势骰伤害仍然生效。'
    return {**effect, **result, 'narration': narration}
