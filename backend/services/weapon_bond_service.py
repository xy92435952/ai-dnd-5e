"""Stable, physical weapons for the 2014 Eldritch Knight bond ritual."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
from services.dnd_rules import get_effective_derived, get_incapacitating_reasons
from services.inventory_models import copy_equipment, find_named_item

BONDS = 'weapon_bonds'
PENDING_BOND = 'pending_weapon_bond'
WORLD_WEAPONS = 'world_weapon_locations'


def read(entity, name, default=None):
    return entity.get(name, default) if isinstance(entity, dict) else getattr(entity, name, default)


def plane_of(entity, session=None):
    return str((read(entity, 'class_resources', {}) or {}).get('current_plane')
        or (read(session, 'game_state', {}) or {}).get('current_plane') or 'material')


def require_weapon_bond(character):
    if not get_effective_derived(character).get('subclass_effects', {}).get('weapon_bond'):
        raise HTTPException(400, '武器绑定需要至少3级奥法骑士。')
    try:
        validate_can_take_action(character)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


def bond_prevents_disarm(character, weapon):
    """Binding protects the actual held weapon, unless its wielder is incapacitated."""
    if not weapon or get_incapacitating_reasons(character):
        return False
    if not get_effective_derived(character).get('subclass_effects', {}).get('weapon_bond'):
        return False
    return any(bond.get('weapon_id') == weapon.get('instance_id')
        for bond in (read(character, 'class_resources', {}) or {}).get(BONDS, []) if bond.get('weapon_id'))


def prepare_weapon_bond(character, *, item_name, item_index=0, replace_weapon_id=None):
    require_weapon_bond(character)
    if (character.class_resources or {}).get('pending_pact_tome'):
        raise HTTPException(409, '已安排影之书重造，请先完成或取消该仪式。')
    equipment = copy_equipment(character.equipment)
    weapons = equipment.get('weapons') or []
    if item_index >= sum(isinstance(w, dict) and w.get('name') == item_name for w in weapons):
        raise HTTPException(400, '所选武器序号已改变，请刷新背包。')
    found = find_named_item(weapons, item_name, item_index)
    if found is None or not isinstance(found[1], dict):
        raise HTTPException(400, '请从随身武器中选择仪式目标。')
    index, weapon = found
    bonds = (character.class_resources or {}).get(BONDS, [])
    if weapon.get('instance_id') and any(b['weapon_id'] == weapon['instance_id'] for b in bonds):
        raise HTTPException(400, '这把武器已经与你绑定。')
    if replace_weapon_id and not any(b['weapon_id'] == replace_weapon_id for b in bonds):
        raise HTTPException(400, '要解除的旧武器绑定不存在。')
    if len(bonds) >= 2 and not replace_weapon_id:
        raise HTTPException(400, '最多同时绑定两把武器，请选择本次仪式要替换的绑定。')
    # One item, never the whole stack. Unbound copies retain their own identity.
    quantity = max(1, int(weapon.get('quantity', 1)))
    weapon = {**weapon, 'instance_id': weapon.get('instance_id') or f'weapon_{uuid4().hex}', 'quantity': 1}
    if quantity > 1:
        remainder = {**weapons[index], 'quantity': quantity - 1, 'equipped': False}
        remainder.pop('instance_id', None)
        weapons.append(remainder)
    weapons[index] = weapon
    equipment['weapons'] = weapons
    character.equipment = equipment
    pending = {'weapon_id': weapon['instance_id'], 'name': weapon['name'], 'replace_weapon_id': replace_weapon_id}
    character.class_resources = {**(character.class_resources or {}), PENDING_BOND: pending}
    return pending


def finish_weapon_bond(character, *, interrupted=False):
    resources = dict(character.class_resources or {})
    pending = resources.pop(PENDING_BOND, None)
    if not pending:
        return None
    character.class_resources = resources
    weapons = (character.equipment or {}).get('weapons', [])
    present = any(item.get('instance_id') == pending['weapon_id'] for item in weapons if isinstance(item, dict))
    if (interrupted or not present or get_incapacitating_reasons(character)
            or not get_effective_derived(character).get('subclass_effects', {}).get('weapon_bond')):
        return {'status': 'interrupted', 'name': pending['name'], 'reason': '仪式被打断或武器不在身边，原有绑定保留。'}
    previous = resources.get(BONDS, [])
    bonds = [b for b in previous if b['weapon_id'] != pending.get('replace_weapon_id')]
    if (len(bonds) >= 2 or any(b['weapon_id'] == pending['weapon_id'] for b in previous)
            or pending.get('replace_weapon_id') and not any(b['weapon_id'] == pending['replace_weapon_id'] for b in previous)):
        return {'status': 'interrupted', 'name': pending['name'], 'reason': '绑定名额已改变，请重新选择。'}
    bonds.append({'weapon_id': pending['weapon_id'], 'name': pending['name']})
    character.class_resources = {**resources, BONDS: bonds}
    return {'status': 'completed', 'name': pending['name'], 'weapon_id': pending['weapon_id']}


async def conduct_weapon_bond(db, session, character, request):
    from services.exploration_activity_service import needs_activity_clock
    if session and request.mode == 'ritual':
        from services.long_casting_action_service import stop_casting_for_activity
        await stop_casting_for_activity(db, session, character, activity='other_action')
        if needs_activity_clock(session, character.id, request.request_id, 'weapon_bond'):
            return await _conduct_timed_weapon_bond(db, session, character, request)
    require_weapon_bond(character)
    if request.mode == 'cancel':
        resources = dict(character.class_resources or {})
        resources.pop(PENDING_BOND, None)
        character.class_resources = resources
        return {'status': 'cancelled', 'ritual_minutes': 0}
    pending = prepare_weapon_bond(character, item_name=request.item_name, item_index=request.item_index,
        replace_weapon_id=request.replace_weapon_id)
    if request.mode == 'during_rest':
        return {'status': 'scheduled', 'ritual_minutes': 60, 'pending_weapon_bond': pending}
    timing = {'elapsed_minutes': 60, 'interrupted': False}
    if session:
        from services.character_rest_service import advance_character_time_in_session
        from services.character_roster import CharacterRoster
        from services.world_state_service import advance_world_time
        timing = advance_world_time(session, 60, source_action_id=request.request_id, resting=True)
        from services.condition_time_service import advance_encounter_condition_time
        await advance_encounter_condition_time(db, session, elapsed_rounds=timing['elapsed_minutes'] * 10)
        for member in await CharacterRoster(db, session).party():
            await advance_character_time_in_session(db, session, member, timing['elapsed_minutes'])
    result = finish_weapon_bond(character, interrupted=timing['interrupted'] or timing['elapsed_minutes'] < 60)
    if session:
        db.add(GameLog(session_id=session.id, role='system', log_type='system',
            content=f"{character.name}为{pending['name']}进行武器绑定仪式，经过{timing['elapsed_minutes']}分钟，"
                + ('绑定完成。' if result['status'] == 'completed' else '仪式中断，原有绑定保留。')))
    return {**result, 'ritual_minutes': 60, **{k: v for k, v in timing.items() if k != 'event_ids'}}


def _ritual_place(session, character):
    from services.world_state_service import current_location_id
    return [session.current_scene, current_location_id(session), plane_of(character, session)]


async def _conduct_timed_weapon_bond(db, session, character, request):
    from services.exploration_activity_service import (activity_for, begin_activity, advance_activity,
        activity_timing, finish_activity)
    from services.banishment_world_service import present_in_scene
    activity = activity_for(session, character.id, request.request_id, 'weapon_bond')
    if activity is None:
        if not present_in_scene(character, session):
            raise HTTPException(409, '该角色不在当前场景，不能开始武器绑定。')
        pending = prepare_weapon_bond(character, item_name=request.item_name, item_index=request.item_index,
                                      replace_weapon_id=request.replace_weapon_id)
        # The active ritual belongs to the private activity, not the separate
        # "during rest" queue. Cancelling it must never complete it at a later rest.
        resources = dict(character.class_resources or {})
        resources.pop(PENDING_BOND, None)
        character.class_resources = resources
        activity = begin_activity(session, character, request_id=request.request_id, kind='weapon_bond',
            rounds=600, payload=request.model_dump(), context={'pending': deepcopy(pending),
                'bonds': deepcopy(resources.get(BONDS, [])), 'place': _ritual_place(session, character)})
    pending = activity.context['pending']
    async def valid():
        try:
            require_weapon_bond(character)
        except HTTPException:
            return False
        return (present_in_scene(character, session) and _ritual_place(session, character) == activity.context['place']
            and (character.class_resources or {}).get(BONDS, []) == activity.context['bonds']
            and not (character.class_resources or {}).get(PENDING_BOND)
            and any(isinstance(item, dict) and item.get('instance_id') == pending['weapon_id']
                    for item in (character.equipment or {}).get('weapons', [])))
    if not await valid():
        finish_activity(session, activity, reason='ritual_invalid')
    else:
        activity = await advance_activity(db, session, activity, valid=valid, resting=True)
    if activity.phase == 'waiting':
        return {'status': 'awaiting_spell_completion', 'ritual_minutes': 60, 'name': pending['name'],
            **activity_timing(session, activity), 'narration': '绑定仪式进度已保存，请先结算同伴的施法，再继续原仪式。'}
    if activity.phase == 'interrupted':
        result = {'status': 'interrupted', 'name': pending['name']}
    else:
        character.class_resources = {**(character.class_resources or {}), PENDING_BOND: deepcopy(pending)}
        result = finish_weapon_bond(character)
        finish_activity(session, activity, reason='ritual_invalid' if result['status'] != 'completed' else None)
    timing = activity_timing(session, activity)
    narration = (f"{character.name}为{pending['name']}进行武器绑定仪式，经过{timing['elapsed_seconds']}秒游戏时间，"
        + ('绑定完成。' if result['status'] == 'completed' else '仪式中断，原有绑定保留。'))
    db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration))
    return {**result, 'ritual_minutes': 60, **timing, 'narration': narration}


def archive_sold_weapon(session, weapon, character):
    """Retain a sold physical item instead of manufacturing it from the bond record."""
    if not session or not isinstance(weapon, dict) or not weapon.get('instance_id'):
        return
    state = deepcopy(session.game_state or {})
    items = list(state.get(WORLD_WEAPONS) or [])
    items.append({'item': deepcopy(weapon), 'status': 'available', 'plane': plane_of(character, session), 'holder': 'merchant'})
    state[WORLD_WEAPONS] = items
    session.game_state = state
    flag_modified(session, 'game_state')


async def recall_bound_weapon(db, *, session, character, weapon_id, combat=None, turn_state=None):
    require_weapon_bond(character)
    if not any(b.get('weapon_id') == weapon_id for b in (character.class_resources or {}).get(BONDS, [])):
        raise HTTPException(400, '请选择与你绑定的武器。')
    if turn_state and turn_state.get('bonus_action_used'):
        raise HTTPException(400, '本回合附赠动作已使用。')
    party = list((await db.scalars(select(Character).where(Character.session_id == session.id))).all()) if session else [character]
    state = deepcopy(session.game_state or {}) if session else {}
    candidates = []
    for holder in [*party, *(state.get('enemies') or [])]:
        for item in (read(holder, 'equipment', {}) or {}).get('weapons', []):
            if isinstance(item, dict) and item.get('instance_id') == weapon_id:
                candidates.append((item, holder, None, plane_of(holder, session)))
    from services.combat_thrown_recovery_service import THROWN_RECOVERY_POOL_KEY
    from services.combat_held_item_service import GROUND_ITEMS, occupied_hands
    ground_weapons = [entry for entry in state.get(GROUND_ITEMS, []) if entry.get('category') == 'weapon']
    for entry in [*(state.get(THROWN_RECOVERY_POOL_KEY) or {}).get('items', []), *(state.get(WORLD_WEAPONS) or []), *ground_weapons]:
        if entry.get('status') == 'available' and (entry.get('item') or {}).get('instance_id') == weapon_id:
            candidates.append((entry['item'], None, entry, entry.get('plane', 'material')))
    if len(candidates) != 1:
        raise HTTPException(409, '无法确认这把武器的唯一位置，请刷新后重试；不会凭空生成武器。')
    item, holder, entry, plane = candidates[0]
    if int(item.get('quantity', 1)) != 1:
        raise HTTPException(409, '绑定武器必须是独立的一把，请先修复物品记录。')
    if plane != plane_of(character, session):
        raise HTTPException(400, '绑定武器不在同一位面，无法召回。')
    equipment = copy_equipment(character.equipment)
    if holder is character and item.get('equipped'):
        raise HTTPException(400, '这把武器已经在你手中。')
    hands = occupied_hands(character, others=[*party, *(state.get('enemies') or [])] if combat else ())
    if hands >= 2:
        raise HTTPException(400, '召回需要一只空手，请先收起或放下手中物品。')
    if holder is not None:
        source_equipment = copy_equipment(read(holder, 'equipment', {}))
        source_equipment['weapons'] = [w for w in source_equipment.get('weapons', []) if w.get('instance_id') != weapon_id]
        if holder is character:
            equipment = source_equipment
        elif isinstance(holder, dict):
            holder['equipment'] = source_equipment
        else:
            holder.equipment = source_equipment
    else:
        entry['status'] = 'recalled'
        entry['recovered_by_character_id'] = str(character.id)
    equipment['weapons'] = [*equipment.get('weapons', []), {**deepcopy(item), 'quantity': 1, 'equipped': True}]
    character.equipment = equipment
    if session:
        session.game_state = state
        flag_modified(session, 'game_state')
    from services.mending_contact_events_service import forget_item_contacts
    forget_item_contacts(session, {weapon_id})
    if combat:
        from services.combat_turn_state_service import save_turn_state
        turn_state['bonus_action_used'] = True
        save_turn_state(combat, character.id, turn_state)
    return {'weapon_id': weapon_id, 'name': item['name'], 'equipment': equipment,
        'narration': f"{character.name}将绑定的{item['name']}召回手中。"}


async def resolve_combat_weapon_recall(db, *, session, character, combat, turn_state, weapon_id):
    from services.combat_class_feature_service import CombatClassFeatureResult
    from services.dnd_rules import get_effective_hp_max, get_temporary_hp
    result = await recall_bound_weapon(db, session=session, character=character, weapon_id=weapon_id,
        combat=combat, turn_state=turn_state)
    return CombatClassFeatureResult(narration=result['narration'], dice_roll=None, turn_state=turn_state,
        class_resources=dict(character.class_resources or {}), character_class='Fighter',
        hp_max=get_effective_hp_max(character), temporary_hp=get_temporary_hp(character), target=character,
        effects={'weapon_recall': {'weapon_id': weapon_id, 'name': result['name']}})
