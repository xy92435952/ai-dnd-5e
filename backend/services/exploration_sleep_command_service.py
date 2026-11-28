"""An ordinary paid Sleep cast on authoritative exploration coordinates."""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from services.adjudication_service import assert_no_pending_adjudication
from services.banishment_continuation_service import scope
from services.cantrip_source_service import bind_spell
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_core_spell_service import apply_core_spell, is_sleep
from services.exploration_interval_service import advance_exploration_interval
from services.exploration_sleep_service import SPELL_NAME, sleep_aim, slot_access
from services.long_casting_action_service import stop_casting_for_activity
from services.long_casting_clock_service import interrupt_casts_for_events, world_tick
from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
from services.metamagic_service import spend_metamagic, tune_spell
from services.spell_material_service import pay_spell_material, plan_session_spell_material
from services.spell_service import spell_service
from services.state_revision_service import advance_revisions
from services.world_state_service import advance_world_time


def receipt_key(request_id):
    return f'exploration-sleep:{request_id}'


async def _fresh_cast(db, session, caster, req):
    if session.combat_active or action_blocking_reasons(caster):
        raise HTTPException(409, '当前不能在探索中执行施法动作。')
    spell = spell_service.get(SPELL_NAME)
    if not is_sleep(spell):
        raise HTTPException(409, '当前没有核实的 2014 睡眠术。')
    learned, free = slot_access(caster, req.spell_level)
    slots = None
    if req.resource == 'magic_initiate':
        if not free:
            raise HTTPException(400, '没有可用的魔法学徒睡眠术次数。')
    else:
        if not learned:
            raise HTTPException(400, '尚未准备或学习睡眠术。')
        slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), req.spell_level)
        if error:
            raise HTTPException(400, error)
    spell = bind_spell(caster, tune_spell(caster, spell, req.metamagic), spell_name=SPELL_NAME)
    plan = await sleep_aim(db, session, caster, req.center)
    material = await plan_session_spell_material(db, session, caster, spell, omit_verbal_somatic=req.metamagic == 'subtle')
    return plan, material, slots


def _result(session, caster, req, status, narration, *, elapsed=0, center=None, rolls=(), affected=()):
    return {'request_id':req.request_id, 'status':status, 'narration':narration, 'world_tick':world_tick(session),
        'session_revision':int(session.session_revision or 0), 'elapsed_seconds':elapsed, 'actual_center':center,
        'rolls':list(rolls), 'affected_names':list(affected), 'remaining_slots':dict(caster.spell_slots or {})}


async def finish_sleep_cast(db, session, caster, req, saved, outcome):
    # Resolve the ordinary six-second action before starting the new one-minute duration.
    timing = await advance_exploration_interval(db, session, receipt_key(req.request_id), casting=True)
    elapsed = timing['elapsed_rounds'] * 6
    plan = None
    if outcome == 'resolved' and elapsed and not timing['interrupted'] and saved['anchor'] == scope(session):
        try:
            plan = await sleep_aim(db, session, caster, req.center)
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise
        if plan and (plan.origin != saved['origin'] or plan.center != saved['actual_center']
                or action_blocking_reasons(caster)):
            plan = None
    if plan is None:
        status = 'countered' if outcome == 'countered' else 'interrupted'
        narration = '睡眠术被反制。' if status == 'countered' else '施法期间原场景或施法条件已变化，睡眠术未生效。'
        result = _result(session, caster, req, status, narration, elapsed=elapsed, center=saved['actual_center'])
    else:
        enemies = deepcopy((session.game_state or {}).get('enemies') or [])
        effect = await apply_core_spell(db, kind='sleep', caster_id=str(caster.id), spell_level=req.spell_level,
            enemies=enemies, target_ids=list(plan.positions), session=session, caster=caster,
            exploration_sleep_positions=plan.positions,
            exploration_sleep_npcs={key:candidate.actor for key, (_, candidate) in plan.offboard_npcs.items()})
        if enemies:
            session.game_state = {**(session.game_state or {}), 'enemies':enemies}
        if plan.offboard_npcs:
            from services.exploration_world_npc_service import save_world_npc_sleep
            save_world_npc_sleep(session, plan.offboard_npcs,
                {row['target_id'] for row in effect.aoe_results if row['sleep_applied']})
        names = [plan.visible_names[row['target_id']] for row in effect.aoe_results
            if row['sleep_applied'] and row['target_id'] in plan.visible_names]
        raw = effect.dice_detail['base_roll']
        narration = f'{caster.name}施放睡眠术，睡眠生命池 {raw["total"]}。'
        result = _result(session, caster, req, 'resolved', narration,
            elapsed=elapsed, center=plan.center, rolls=raw['rolls'], affected=names)
    db.add(GameLog(session_id=session.id, role='player', log_type='system', content=result['narration'],
        visibility={'scope':'characters','character_ids':[str(caster.id)]},
        dice_result={'type':'exploration_sleep','request_id':req.request_id,'status':result['status'],
            'rolls':result['rolls']}))
    return result


async def run_sleep_command(db, session, caster, req, user_id):
    from services.exploration_sleep_counterspell import begin_sleep_counterspell
    key, payload = receipt_key(req.request_id), req.model_dump()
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
        window = await begin_sleep_counterspell(db, session, caster, req, user_id, saved)
        if window and window.reactor_id:
            result = _result(session, caster, req, 'pending_counterspell', '睡眠术已支付施法资源，等待反制选择。',
                center=current.center)
        else:
            result = await finish_sleep_cast(db, session, caster, req, saved, window.outcome if window else 'cancelled')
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
