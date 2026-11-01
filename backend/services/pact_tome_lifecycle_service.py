"""2014 Book of Shadows: death, physical destruction and a one-hour replacement.

The caller owns the campaign lock, original receipt and transaction. Destruction
touches live inventory roots only, never historical receipts or paid spell data.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.pact_tome_service import KEY, PactTome, record, has_book, book_item
from services.spell_component_service import field

PENDING = 'pending_pact_tome'


def _destroy_item(item, owner_id, book_id, *, ash):
    if not isinstance(item, dict) or (item.get('instance_id'), item.get('pact_tome_owner')) != (book_id, str(owner_id)):
        return False
    if item.get('destroyed'):
        return False
    item.update(name='影之书的灰烬' if ash else '已毁的影之书', destroyed=True, magical=False,
                equipped=False, held=False, desc='这本影之书已失效；修复术不能恢复它的魔力。')
    item.pop('physical_damage', None)
    return True


def _destroy_equipment(holder, owner_id, book_id, *, ash):
    equipment = deepcopy(field(holder, 'equipment', {}) or {})
    changed = False
    for item in equipment.get('gear', []):
        changed |= _destroy_item(item, owner_id, book_id, ash=ash)
    if changed:
        if isinstance(holder, dict):
            holder['equipment'] = equipment
        else:
            holder.equipment = equipment
    return changed


def mark_tome_death(character):
    """Synchronous damage/death-save hook; resurrection cannot revive this ID."""
    from services.dnd_character_rules import is_dead
    resources = field(character, 'class_resources', {}) or {}
    if not resources.get(KEY) or not is_dead(character):
        return
    try:
        row = PactTome.model_validate(resources[KEY])
    except (ValueError, TypeError):
        # A corrupt optional boon must not abort the core death calculation.
        return
    if row.book_state != 'ash':
        from services.state_revision_service import mark_character_session_revision_changed
        mark_character_session_revision_changed(character)
    row.book_state = 'ash'
    updated = {**resources, KEY: row.model_dump()}
    if isinstance(character, dict):
        character['class_resources'] = updated
    else:
        character.class_resources = updated
    _destroy_equipment(character, field(character, 'id'), row.book_id, ash=True)


async def destroy_book(db, session, owner_id, book_id, *, ash=False, party=None):
    party = party if party is not None else list((await db.scalars(
        select(Character).where(Character.session_id == session.id))).all())
    changed = False
    for holder in party:
        changed |= _destroy_equipment(holder, owner_id, book_id, ash=ash)
    state = deepcopy(session.game_state or {})
    world_changed = False
    for holder in state.get('enemies', []):
        world_changed |= _destroy_equipment(holder, owner_id, book_id, ash=ash)
    from services.combat_held_item_service import GROUND_ITEMS
    from services.weapon_bond_service import WORLD_WEAPONS
    from services.combat_thrown_recovery_service import THROWN_RECOVERY_POOL_KEY
    for entry in [*state.get(GROUND_ITEMS, []), *state.get(WORLD_WEAPONS, []),
                  *(state.get(THROWN_RECOVERY_POOL_KEY) or {}).get('items', [])]:
        if entry.get('status') == 'available':
            world_changed |= _destroy_item(entry.get('item'), owner_id, book_id, ash=ash)
    if world_changed:
        session.game_state = state
        flag_modified(session, 'game_state')
    return changed or world_changed


async def sync_dead_tomes(db, session):
    """Write boundary cleanup, including books carried by a different character.

    All campaign characters are considered, including absent/dead owners. A saved
    ash tombstone also handles a death followed by resurrection in one transaction.
    Reads never perform this cleanup.
    """
    party = list((await db.scalars(select(Character).where(Character.session_id == session.id))).all())
    changed = False
    for owner in party:
        if not (owner.class_resources or {}).get(KEY):
            continue
        before = deepcopy(owner.class_resources)
        mark_tome_death(owner)
        changed |= before != owner.class_resources
        try:
            row = PactTome.model_validate((owner.class_resources or {})[KEY])
        except (ValueError, TypeError):
            continue
        if row.book_state == 'ash':
            changed |= await destroy_book(db, session, owner.id, row.book_id, ash=True, party=party)
    return changed


def _place(session, character):
    from services.weapon_bond_service import _ritual_place
    return _ritual_place(session, character)


def require_replacement(session, character, book_id):
    from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
    from services.banishment_world_service import present_in_scene
    if not session:
        raise HTTPException(409, '请先进入战役，再举行影之书重造仪式。')
    try:
        validate_can_take_action(character)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    row = record(character)
    if not row or row.book_id != book_id:
        raise HTTPException(409, '影之书记录已改变，请刷新后重新安排仪式。')
    if has_book(character, row):
        raise HTTPException(409, '影之书仍在身边，无需重造。')
    if (character.class_resources or {}).get('pending_weapon_bond'):
        raise HTTPException(409, '已安排武器绑定，请先完成或取消该仪式。')
    if not present_in_scene(character, session):
        raise HTTPException(409, '角色不在当前场景，不能举行重造仪式。')
    return row


async def finish_replacement(db, session, character, pending, *, interrupted=False):
    try:
        row = require_replacement(session, character, pending['book_id'])
        valid = _place(session, character) == pending['place']
    except HTTPException:
        valid = False
    if interrupted or not valid:
        return {'status': 'interrupted', 'reason':'重造仪式未完成；原来的戏法选择保留。'}
    await destroy_book(db, session, character.id, row.book_id)
    row.book_id, row.book_state = 'tome_' + uuid4().hex, 'intact'
    equipment = deepcopy(character.equipment or {})
    equipment['gear'] = [*equipment.get('gear', []), book_item(character, row)]
    character.equipment = equipment
    character.class_resources = {**(character.class_resources or {}), KEY:row.model_dump()}
    return {'status':'completed', 'book_id':row.book_id}


async def finish_rest_replacement(db, session, character, *, interrupted=False):
    resources = dict(character.class_resources or {})
    pending = resources.pop(PENDING, None)
    if not pending:
        return None
    character.class_resources = resources
    return await finish_replacement(db, session, character, pending, interrupted=interrupted)


async def conduct_replacement(db, session, character, request):
    from services.exploration_activity_service import (activity_for, begin_activity, advance_activity,
        activity_timing, finish_activity)
    if not session:
        raise HTTPException(409, '请先进入战役，再举行影之书重造仪式。')
    resources = dict(character.class_resources or {})
    if request.mode == 'cancel':
        pending = resources.get(PENDING)
        if pending and pending['book_id'] != request.book_id:
            raise HTTPException(409, '仪式安排已改变，请刷新。')
        resources.pop(PENDING, None)
        character.class_resources = resources
        return {'status':'cancelled', 'elapsed_minutes':0, 'narration':'已取消下次休息时的重造安排。'}
    activity = activity_for(session, character.id, request.request_id, 'pact_tome')
    if activity is None:
        row = require_replacement(session, character, request.book_id)
        if resources.get(PENDING):
            raise HTTPException(409, '已有随休息进行的重造安排，请先取消再开始独立仪式。')
        pending = {'book_id':row.book_id, 'place':_place(session, character)}
        if request.mode == 'during_rest':
            character.class_resources = {**resources, PENDING:{'book_id':row.book_id}}
            return {'status':'scheduled', 'elapsed_minutes':0,
                    'narration':'已安排在下次短休或长休的第一小时重造影之书。'}
        from services.long_casting_action_service import stop_casting_for_activity
        await stop_casting_for_activity(db, session, character, activity='other_action')
        activity = begin_activity(session, character, request_id=request.request_id, kind='pact_tome',
            rounds=600, payload=request.model_dump(), context=pending)
    async def valid():
        try:
            require_replacement(session, character, activity.context['book_id'])
            return _place(session, character) == activity.context['place'] and not (character.class_resources or {}).get(PENDING)
        except HTTPException:
            return False
    if not await valid():
        finish_activity(session, activity, reason='ritual_invalid')
    else:
        activity = await advance_activity(db, session, activity, valid=valid, resting=True)
    if activity.phase == 'waiting':
        return {'status':'awaiting_spell_completion', **activity_timing(session, activity),
                'narration':'重造进度已保存，请先结算同伴的施法，再继续原仪式。'}
    result = await finish_replacement(db, session, character, activity.context, interrupted=activity.phase == 'interrupted')
    finish_activity(session, activity, reason='ritual_invalid' if result['status'] != 'completed' else None)
    timing = activity_timing(session, activity)
    narration = f"{character.name}重造影之书，经过{timing['elapsed_seconds']}秒游戏时间，" + (
        '新书已获得，旧书已销毁。' if result['status'] == 'completed' else '仪式中断，未获得新书。')
    db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration))
    return {**result, **timing, 'narration':narration}
