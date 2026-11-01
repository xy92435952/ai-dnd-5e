"""Persistent Mending executor: one authored break on a physical object/construct.

Used by the dedicated public minute-casting commands, not instant spell casts.
It never infers damage from prose, heals hit points, or
restores an item's magic. Call under the campaign lock and outer transaction.
"""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from schemas.physical_damage import MendingWorldTarget
from schemas.long_casting import LongCastingExecution
from schemas.long_casting_command import LongCastingStep
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_service import begin_long_casting, reconcile_long_casting
from services.spell_reference_service import character_spell_index
from services.mending_target_service import locate_mending_target

SPELL_ID = '5e_2014:spell:mending'
SPELL = {'name': '修复术', 'name_en': 'Mending', 'level': 0, 'rules_version': '5e_2014'}


def knows_mending(caster):
    from services.mending_source_service import source_options
    return bool(source_options(caster))


async def validate_mending(db, session, caster, target, *, require_touch=True, metamagic=None, paid=False,
                          learning_source=None, contact_context=None):
    from services.banishment_world_service import present_in_scene
    from services.spell_material_service import plan_session_spell_material
    from services.combat_action_rules_service import action_blocking_reasons
    if str(caster.session_id) != str(session.id) or not present_in_scene(caster, session):
        raise HTTPException(409, '施法者不在当前场景，不能继续修复。')
    if action_blocking_reasons(caster):
        raise HTTPException(400, '角色已无法继续施法。')
    try:
        known = knows_mending(caster)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not known:
        raise HTTPException(400, '尚未学习修复术，请检查已知戏法。')
    if learning_source is not None:
        from services.mending_source_service import validate_source
        validate_source(caster, learning_source)
    from services.mending_metamagic_service import validate_metamagic, range_feet
    validate_metamagic(caster, metamagic, paid=paid)
    await locate_mending_target(db, session, caster, target, require_touch=require_touch,
        range_feet=range_feet(metamagic), contact_context=contact_context)
    return await plan_session_spell_material(db, session, caster, SPELL, omit_verbal_somatic=metamagic == 'subtle', learning_source=learning_source)


async def resolve_mending(db, session, caster, record):
    """Called only by the typed dispatcher after current target validation."""
    from services.spell_material_service import pay_spell_material
    from services.mending_metamagic_service import range_feet
    option = record.execution.metamagic
    from services.mending_contact_service import for_execution
    contacts = for_execution(record.execution)
    plan = await validate_mending(db, session, caster, record.execution.target, metamagic=option, paid=True,
        learning_source=record.execution.learning_source, contact_context=contacts)
    located = await locate_mending_target(db, session, caster, record.execution.target,
        range_feet=range_feet(option), contact_context=contacts)
    # Mending has no slot cost and its two lodestones are not consumed.
    pay_spell_material(caster, plan, session=session)
    located.repair(session)
    if located.fracture.required_part_ids:
        from services.mending_part_service import join_parts
        await join_parts(db, session, caster, record.execution.target, located.fracture.required_part_ids,
            range_feet=range_feet(option), contact_context=contacts)
    target = record.execution.target
    identity = {'entity_id': target.entity_id, 'target_kind': 'world'} if isinstance(target, MendingWorldTarget) else {'item_id': target.item_id}
    result = {'status': 'completed', 'spell_id': SPELL_ID, **identity,
              'break_id': located.fracture.id, 'item_name': located.name, 'repaired': True,
              'magic_restored': False, 'hp_restored': 0}
    # Only this physical fracture is changed; flags, enchantments, charges,
    # damage elsewhere, ownership and item identity retain their original values.
    db.add(GameLog(session_id=session.id, role='system', log_type='system',
        content=f'{caster.name}完成修复术，修好了{result["item_name"]}的一处破损；没有恢复魔力。',
        visibility={'scope': 'characters', 'character_ids': [str(caster.id)]},
        dice_result={'type': 'mending', 'casting_id': record.id, 'actor_id': str(caster.id)}))
    return result


def _snapshot(record):
    return {'casting_id': record.id, 'phase': record.phase, 'credited_rounds': record.credited_rounds,
            'required_rounds': record.required_rounds, 'interruption_reason': record.interruption_reason,
            'awaiting_reaction': record.counter_window is not None,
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
    from services.mending_metamagic_service import original_request, range_feet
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
        if old.execution is None or old.execution.original_request != original_request(req):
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
    from services.mending_source_service import resolve_source
    source = resolve_source(caster, req.learning_source)
    from services.mending_contact_service import preparation_context, ContactContext
    prepared = preparation_context(session, caster, req.target)
    await validate_mending(db, session, caster, req.target, metamagic=req.metamagic,
        learning_source=source, contact_context=prepared)
    async with transactional_savepoint(db):
        row = await begin_long_casting(db, session, caster, SPELL, request_id=req.request_id,
            spell_level=0, target_ids=[req.target.entity_id if isinstance(req.target, MendingWorldTarget) else req.target.item_id])
        # Replacing concentration can change the world. Record actual contact
        # with the same post-cleanup target snapshot, never the preflight state.
        contacts = ContactContext(known=preparation_context(session, caster, req.target).known,
            captured=[] if req.metamagic != 'distant' else None)
        located = await locate_mending_target(db, session, caster, req.target,
            range_feet=range_feet(req.metamagic), contact_context=contacts)
        if req.metamagic:
            from services.metamagic_service import points
            caster.class_resources = {**(caster.class_resources or {}), 'sorcery_points': points(caster) - 1}
        state = read_gameplay_state(session)
        state.adjudication.long_castings[row.id].execution = LongCastingExecution(
            kind='mending', version=5, learning_source=source, metamagic=req.metamagic,
            contacts=contacts.captured or [], sorcery_points_paid=1 if req.metamagic else 0,
            target=req.target, target_snapshot=located.fracture.model_dump(),
            original_request=original_request(req))
        write_gameplay_state(session, state)
        step = LongCastingStep(**req.model_dump(exclude={'spell_name', 'target', 'metamagic', 'learning_source'}), casting_id=row.id)
        await resolve_long_casting_step(db, session, step, user_id=user_id)
        return _snapshot(reconcile_long_casting(session, caster, row.id))
