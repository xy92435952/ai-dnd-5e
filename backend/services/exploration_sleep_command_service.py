"""A paid Sleep or Color Spray cast on authoritative exploration coordinates."""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from services.adjudication_service import assert_no_pending_adjudication
from services.banishment_continuation_service import scope
from services.cantrip_source_service import bind_spell
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from schemas.exploration_sleep import ExplorationColorSprayCommand
from services.combat_color_spray_service import is_color_spray, resolve_color_spray
from services.combat_core_spell_service import apply_core_spell, is_sleep
from services.exploration_interval_service import advance_exploration_interval
from services.exploration_sleep_service import exploration_area_aim, slot_access, spell_label
from services.exploration_world_npc_service import save_affected_world_npcs
from services.long_casting_action_service import stop_casting_for_activity
from services.long_casting_clock_service import interrupt_casts_for_events, world_tick
from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
from services.metamagic_service import spend_metamagic, tune_spell
from services.spell_material_service import pay_spell_material, plan_session_spell_material
from services.spell_service import spell_service
from services.state_revision_service import advance_revisions
from services.world_state_service import advance_world_time


def receipt_key(req):
    return f'{req.receipt_prefix}:{req.request_id}'


async def _aim(db, session, caster, req):
    if isinstance(req, ExplorationColorSprayCommand):
        return await exploration_area_aim(db, session, caster, req.direction, spell_name=req.spell_name,
            include_origin=req.include_origin)
    return await exploration_area_aim(db, session, caster, req.center, spell_name=req.spell_name)


async def _fresh_cast(db, session, caster, req):
    if session.combat_active or action_blocking_reasons(caster):
        raise HTTPException(409, '当前不能在探索中执行施法动作。')
    label = spell_label(req.spell_name)
    spell = spell_service.get(req.spell_name)
    recognized = is_color_spray(spell) if isinstance(req, ExplorationColorSprayCommand) else is_sleep(spell)
    if not recognized:
        raise HTTPException(409, f'当前没有核实的 2014 {label}。')
    learned, free = slot_access(caster, req.spell_level, req.spell_name)
    slots = None
    if req.resource == 'magic_initiate':
        if not free:
            raise HTTPException(400, f'没有可用的魔法学徒{label}次数。')
    else:
        if not learned:
            raise HTTPException(400, f'尚未准备或学习{label}。')
        slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), req.spell_level)
        if error:
            raise HTTPException(400, error)
    spell = bind_spell(caster, tune_spell(caster, spell, req.metamagic), spell_name=req.spell_name)
    plan = await _aim(db, session, caster, req)
    material = await plan_session_spell_material(db, session, caster, spell, omit_verbal_somatic=req.metamagic == 'subtle')
    return plan, material, slots


def _result(session, caster, req, status, narration, *, elapsed=0, center=None, rolls=(), affected=()):
    return {'request_id':req.request_id, 'status':status, 'narration':narration, 'world_tick':world_tick(session),
        'session_revision':int(session.session_revision or 0), 'elapsed_seconds':elapsed, 'actual_center':center,
        'rolls':list(rolls), 'affected_names':list(affected), 'remaining_slots':dict(caster.spell_slots or {})}


async def finish_area_cast(db, session, caster, req, saved, outcome):
    # Settle the six-second action before starting the newly applied effect.
    label = spell_label(req.spell_name)
    timing = await advance_exploration_interval(db, session, receipt_key(req), casting=True)
    elapsed = timing['elapsed_rounds'] * 6
    plan = None
    if outcome == 'resolved' and elapsed and not timing['interrupted'] and saved['anchor'] == scope(session):
        try:
            plan = await _aim(db, session, caster, req)
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise
        if plan and (plan.origin != saved['origin'] or plan.center != saved['actual_center']
                or action_blocking_reasons(caster)):
            plan = None
    if plan is None:
        status = 'countered' if outcome == 'countered' else 'interrupted'
        narration = f'{label}被反制。' if status == 'countered' else f'施法期间原场景或施法条件已变化，{label}未生效。'
        result = _result(session, caster, req, status, narration, elapsed=elapsed, center=saved['actual_center'])
    else:
        enemies = deepcopy((session.game_state or {}).get('enemies') or [])
        if isinstance(req, ExplorationColorSprayCommand):
            actors = {str(enemy['id']): enemy for enemy in enemies}
            targets = [actors.get(identity, actor) for identity, actor in plan.creatures.items()]
            now = world_tick(session)
            effect = resolve_color_spray(targets, caster_id=str(caster.id), spell_level=req.spell_level,
                clock={'mode':'world', 'origin':'exploration', 'action_id':receipt_key(req),
                    'world_handoff_tick':now, 'world_expires_at_tick':now + 1})
            affected_key, pool_label = 'applied', '生命池'
        else:
            effect = await apply_core_spell(db, kind='sleep', caster_id=str(caster.id), spell_level=req.spell_level,
                enemies=enemies, target_ids=list(plan.positions), session=session, caster=caster,
                exploration_sleep_positions=plan.positions,
                exploration_sleep_npcs={key:candidate.actor for key, (_, candidate) in plan.offboard_npcs.items()})
            affected_key, pool_label = 'sleep_applied', '睡眠生命池'
        if enemies:
            session.game_state = {**(session.game_state or {}), 'enemies':enemies}
        affected = [row['target_id'] for row in effect.aoe_results if row[affected_key]]
        save_affected_world_npcs(session, plan.offboard_npcs, set(affected))
        names = [plan.visible_names[identity] for identity in affected if identity in plan.visible_names]
        raw = effect.dice_detail['base_roll']
        narration = f'{caster.name}施放{label}，{pool_label} {raw["total"]}。'
        result = _result(session, caster, req, 'resolved', narration,
            elapsed=elapsed, center=plan.center, rolls=raw['rolls'], affected=names)
    db.add(GameLog(session_id=session.id, role='player', log_type='system', content=result['narration'],
        visibility={'scope':'characters','character_ids':[str(caster.id)]},
        dice_result={'type':req.counter_engine,'request_id':req.request_id,'status':result['status'],
            'rolls':result['rolls']}))
    return result


async def run_area_command(db, session, caster, req, user_id):
    from services.exploration_sleep_counterspell import begin_area_counterspell
    key, payload = receipt_key(req), req.model_dump()
    old = combat_receipt(session, key)
    if old is not None:
        if old.actor_character_id != str(caster.id) or old.combat_id != 'exploration':
            raise HTTPException(409, '此施法回执不属于所选角色。')
        return replay_combat_response(old, payload), False
    if (req.expected_session_revision != int(session.session_revision or 0)
            or req.expected_world_tick != world_tick(session)):
        raise HTTPException(409, '场景或游戏时间已变化，请更新瞄准后重试。')
    assert_no_pending_adjudication(session)
    assert_no_pending_boss_window(session)
    original, material, slots = await _fresh_cast(db, session, caster, req)
    anchor = scope(session)
    due = advance_world_time(session, 0, source_action_id=key, coordinated=True, casting=True)
    await interrupt_casts_for_events(db, session, due['event_ids'])
    current = None
    if not due['interrupted'] and anchor == scope(session):
        try:
            current, material, slots = await _fresh_cast(db, session, caster, req)
        except HTTPException as exc:
            if exc.status_code not in {400, 409} or not due['event_ids']:
                raise
    if current is None or current.origin != original.origin or current.center != original.center:
        result = _result(session, caster, req, 'interrupted', '施法前场景已变化，本次未支付施法资源。')
    else:
        await stop_casting_for_activity(db, session, caster, activity='other_action')
        if slots is None:
            consume_magic_initiate_spell_use(caster)
        else:
            caster.spell_slots = slots
        pay_spell_material(caster, material, session=session)
        spend_metamagic(caster, req.metamagic)
        saved = {'anchor':anchor, 'origin':current.origin, 'actual_center':current.center}
        window = await begin_area_counterspell(db, session, caster, req, user_id, saved)
        if window and window.reactor_id:
            result = _result(session, caster, req, 'pending_counterspell', f'{spell_label(req.spell_name)}已支付施法资源，等待反制选择。',
                center=current.center)
        else:
            result = await finish_area_cast(db, session, caster, req, saved, window.outcome if window else 'cancelled')
            if window:
                from services.instant_counterspell_service import record_resolution
                if result['status'] == 'interrupted':
                    window.outcome = 'cancelled'
                record_resolution(db, session, window)
    stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
    result['session_revision'] = stamp.session_revision
    remember_combat_response(session, key=key, combat_id='exploration', actor_id=str(caster.id),
        payload=payload, response=result)
    return result, True
