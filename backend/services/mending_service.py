"""First real long-spell executor: one authored break on a carried physical item.

Server-only adapter pending public counterspell/start and target UI integration.
It never installs a catalog entry, infers damage from prose, heals hit points, or
restores an item's magic. Call under the campaign lock and outer transaction.
"""
from copy import deepcopy

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from schemas.physical_damage import PhysicalDamage
from schemas.long_casting import LongCastingExecution
from schemas.long_casting_command import LongCastingStep
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_service import begin_long_casting, reconcile_long_casting
from services.spell_reference_service import character_spell_index

SPELL_ID = '5e_2014:spell:mending'
SPELL = {'name': '修复术', 'name_en': 'Mending', 'level': 0, 'rules_version': '5e_2014'}


def _target(caster, target):
    equipment = caster.equipment or {}
    found = []
    for bucket in ('gear', 'weapons'):
        for index, item in enumerate(equipment.get(bucket) or []):
            if isinstance(item, dict) and item.get('instance_id') == target.item_id:
                found.append((bucket, index, item))
    for bucket in ('armor', 'shield'):
        item = equipment.get(bucket)
        if isinstance(item, dict) and item.get('instance_id') == target.item_id:
            found.append((bucket, None, item))
    if len(found) != 1:
        raise HTTPException(409, '修复目标已不在身边或物品编号不唯一，请重新选择。')
    bucket, index, item = found[0]
    if type(item.get('quantity', 1)) is not int or item.get('quantity', 1) != 1:
        raise HTTPException(409, '修复目标必须是一件有独立编号的物品。')
    try:
        damage = PhysicalDamage.model_validate(item.get('physical_damage'))
    except ValidationError as exc:
        raise HTTPException(409, '该物品没有可核实的破损记录，不能从描述猜测修复结果。') from exc
    fracture = next((row for row in damage.breaks if row.id == target.break_id), None)
    if fracture is None or fracture.repaired:
        raise HTTPException(409, '所选破损不存在或已经修复。')
    if max(fracture.dimensions_inches) > 12 or not fracture.parts_present:
        raise HTTPException(400, '修复术只能修复各方向均不超过1尺、所需部分齐全的一处破损。')
    return bucket, index, item, damage, fracture


async def validate_mending(db, session, caster, target):
    from services.banishment_world_service import present_in_scene
    from services.spell_material_service import plan_session_spell_material
    from services.combat_action_rules_service import action_blocking_reasons
    if str(caster.session_id) != str(session.id) or not present_in_scene(caster, session):
        raise HTTPException(409, '施法者不在当前场景，不能继续修复。')
    if action_blocking_reasons(caster):
        raise HTTPException(400, '角色已无法继续施法。')
    try:
        index = character_spell_index(caster)
        known = {index.identity_id(name) for name in caster.cantrips or []}
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if SPELL_ID not in known:
        raise HTTPException(400, '尚未学习修复术，请检查已知戏法。')
    _target(caster, target)
    return await plan_session_spell_material(db, session, caster, SPELL)


async def resolve_mending(db, session, caster, record):
    """Called only by the typed dispatcher after current target validation."""
    from services.spell_material_service import pay_spell_material
    plan = await validate_mending(db, session, caster, record.execution.target)
    bucket, index, item, damage, fracture = _target(caster, record.execution.target)
    # Mending has no slot cost and its two lodestones are not consumed.
    pay_spell_material(caster, plan)
    fracture.repaired = True
    equipment = deepcopy(caster.equipment or {})
    repaired = {**item, 'physical_damage': damage.model_dump(mode='json')}
    if index is None:
        equipment[bucket] = repaired
    else:
        equipment[bucket][index] = repaired
    caster.equipment = equipment
    flag_modified(caster, 'equipment')
    result = {'status': 'completed', 'spell_id': SPELL_ID, 'item_id': record.execution.target.item_id,
              'break_id': fracture.id, 'item_name': item.get('name', '物品'), 'repaired': True,
              'magic_restored': False, 'hp_restored': 0}
    # Only this physical fracture is changed; flags, enchantments, charges,
    # damage elsewhere, ownership and item identity retain their original values.
    db.add(GameLog(session_id=session.id, role='system', log_type='system',
        content=f'{caster.name}完成修复术，修好了{result["item_name"]}的一处破损；没有恢复魔力。',
        dice_result={'type': 'mending', 'casting_id': record.id, 'actor_id': str(caster.id)}))
    return result


def _snapshot(record):
    return {'casting_id': record.id, 'phase': record.phase, 'credited_rounds': record.credited_rounds,
            'required_rounds': record.required_rounds, 'interruption_reason': record.interruption_reason,
            'result': deepcopy(record.receipt)}


async def start_mending(db, session, req, *, user_id):
    """Validate a real spell then pay its first action/interval atomically.

    Start replay returns today's saved cast, including a terminal result. It
    never restarts the spell or validates old targets/components again.
    """
    from api.deps import assert_can_act
    from models import Character
    from services.long_casting_action_service import resolve_long_casting_step
    from services.database_savepoint_service import transactional_savepoint
    caster = await db.get(Character, req.character_id)
    if caster is None:
        raise HTTPException(404, '施法角色不存在。')
    await assert_can_act(session, user_id, caster.id, db, require_current_turn=False, allow_incapacitated=True)
    old = read_gameplay_state(session).adjudication.long_castings.get(req.request_id)
    if old:
        if old.caster_id != str(caster.id):
            raise HTTPException(409, '同一施法请求编号不能用于另一个角色。')
        if old.archived_rounds is not None:
            raise HTTPException(409, '这次施法已经结束，详细回执已过期；请刷新当前状态，不会再次修复。')
        if old.execution is None or old.execution.original_request != req.model_dump():
            raise HTTPException(409, '同一施法请求编号不能更改法术、目标或原时段。')
        old = reconcile_long_casting(session, caster, old.id)
        if old.receipt_evicted:
            raise HTTPException(409, '本次施法已完成，详细回执已过期；不会再次修复。')
        return _snapshot(old)
    try:
        identity = character_spell_index(caster).identity_id(req.spell_name)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if identity != SPELL_ID:
        raise HTTPException(400, '此执行器仅接受已核实的2014修复术。')
    await validate_mending(db, session, caster, req.target)
    async with transactional_savepoint(db):
        row = await begin_long_casting(db, session, caster, SPELL, request_id=req.request_id,
            spell_level=0, target_ids=[req.target.item_id])
        state = read_gameplay_state(session)
        state.adjudication.long_castings[row.id].execution = LongCastingExecution(
            kind='mending', target=req.target, target_snapshot=_target(caster, req.target)[4].model_dump(),
            original_request=req.model_dump())
        write_gameplay_state(session, state)
        step = LongCastingStep(**req.model_dump(exclude={'spell_name', 'target'}), casting_id=row.id)
        await resolve_long_casting_step(db, session, step, user_id=user_id)
        return _snapshot(reconcile_long_casting(session, caster, row.id))
