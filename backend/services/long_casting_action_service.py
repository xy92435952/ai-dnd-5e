"""Authoritative action/time coordinator for long-casting executors.

No HTTP start route or spell admission is added here. Future audited adapters
call under gameplay_session_lock, pass their trusted final executor and commit
the whole command. Every replay is authorized against today's controller.
"""
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified
from copy import deepcopy

from api.deps import assert_can_act
from models import Character, CombatState, GameLog
from schemas.long_casting import LongCastingSchedule
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_command_service import (combat_command_fingerprint, combat_receipt, replay_combat_response, remember_combat_response,
    assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite)
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.exploration_interval_service import advance_exploration_interval, world_tick
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import save_schedule
from services.long_casting_service import (ACTIVE, reconcile_long_casting, cancel_long_casting,
    credit_long_casting_action, finish_long_casting, interrupt_long_casting)


def combat_casting_interval(combat, caster_id):
    # Delay/initiative changes and Action Surge cannot create another six seconds
    # in the same round. Combat identity keeps a later encounter distinct.
    return f'combat:{combat.id}:{combat.round_number}:{caster_id}'


def _response(record, *, elapsed_rounds=0, result=None):
    return {'casting_id': record.id, 'spell_name': record.spell_name, 'phase': record.phase,
        'credited_rounds': record.credited_rounds, 'required_rounds': record.required_rounds,
        'interruption_reason': record.interruption_reason, 'elapsed_seconds': elapsed_rounds * 6,
        'awaiting_reaction': record.counter_window is not None,
        'result': result}


def _remember(session, req, record, response):
    remember_combat_response(session, key=f'long-casting-step:{req.request_id}',
        combat_id=req.combat_id or 'exploration', actor_id=record.caster_id,
        payload=req.model_dump(), response=response)
    return response


def refresh_long_casting_step_receipt(session, step, record, *, result=None):
    from schemas.long_casting_command import LongCastingStep

    req = LongCastingStep.model_validate(step)
    if req.casting_id != record.id or req.character_id != record.caster_id:
        raise HTTPException(409, '原施法步骤所属角色或施法已改变。')
    original = combat_receipt(session, f'long-casting-step:{req.request_id}')
    if original and (original.actor_character_id != record.caster_id
            or original.combat_id != (req.combat_id or 'exploration')
            or original.fingerprint != combat_command_fingerprint(req.model_dump())):
        raise HTTPException(409, '原施法步骤的回执已改变。')
    paid_interval = f'exploration:{req.expected_world_tick}:{record.caster_id}'
    elapsed = int(req.mode == 'exploration' and paid_interval in record.action_credits)
    return _remember(session, req, record, _response(record, elapsed_rounds=elapsed, result=result))


async def resolve_long_casting_step(db, session, req, *, user_id, resolve=None):
    """Pay one real action/interval and, if due, finish in this same transaction.

    Mode switches are bridged at actual combat entry/exit. Unexpected clock
    gaps are rejected rather than silently pausing or accelerating casting.
    """
    caster = await db.get(Character, req.character_id)
    if caster is None:
        raise HTTPException(404, '施法角色不存在。')
    await assert_can_act(session, user_id, caster.id, db, require_current_turn=False, allow_incapacitated=True)
    old = combat_receipt(session, f'long-casting-step:{req.request_id}')
    if old is not None:
        # The request's actor and the saved actor must both be controlled now.
        await assert_can_act(session, user_id, old.actor_character_id, db,
            require_current_turn=False, allow_incapacitated=True)
        return replay_combat_response(old, req.model_dump())
    record = reconcile_long_casting(session, caster, req.casting_id)
    if record.phase not in ACTIVE:
        return _remember(session, req, record, _response(record))
    if (req.mode == 'combat') != bool(session.combat_active):
        raise HTTPException(409, '战斗状态已变化，请刷新后同步施法时段。')
    if record.schedule and record.schedule.mode != req.mode:
        raise HTTPException(409, '施法需要先同步战斗与探索时段；未消耗本次动作。')
    if record.execution is not None:
        from services.long_spell_execution_service import execution_error, resolve_long_spell
        if reason := await execution_error(db, session, caster, record):
            record = cancel_long_casting(session, caster, record.id, reason='spell_state_changed')
            return _remember(session, req, record, _response(record, result={'status': 'interrupted', 'reason': reason}))
        resolve = resolve_long_spell
    from services.combat_boss_command_service import assert_no_pending_boss_window
    assert_no_pending_boss_window(session)
    combat, interval, turn = None, None, None
    if req.mode == 'combat':
        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
                                 .order_by(CombatState.created_at.desc()))
        if (combat is None or str(combat.id) != req.combat_id or not combat.turn_order
                or not 0 <= (combat.current_turn_index or 0) < len(combat.turn_order)
                or turn_token(combat) != req.expected_turn_token
                or str(combat.turn_order[combat.current_turn_index or 0]['character_id']) != str(caster.id)):
            raise HTTPException(409, '当前施法回合已经变化；未消耗本次动作。')
        assert_no_pending_attack(combat)
        assert_no_pending_spell(combat)
        assert_no_pending_smite(combat)
        from services.combat_reaction_command_service import assert_no_pending_reaction
        await assert_no_pending_reaction(db, combat)
        if record.schedule and record.schedule.combat_id != str(combat.id):
            raise HTTPException(409, '这次施法需要先同步新的遭遇；未消耗本次动作。')
        interval = combat_casting_interval(combat, caster.id)
        if interval in record.action_credits:
            raise HTTPException(409, '本轮已经继续过施法，额外动作不能缩短施法时间。')
        if record.schedule and combat.round_number != record.schedule.last_combat_round + 1:
            record = cancel_long_casting(session, caster, record.id, reason='missed_casting_turn')
            return _remember(session, req, record, _response(record))
        turn = get_turn_state(combat, str(caster.id))
        from services.combat_action_rules_service import require_slow_action
        require_slow_action(caster, turn, 'action')
        if turn.get('bonus_spell_cast'):
            raise HTTPException(400, '本回合已施放附赠动作法术，不能开始或继续需要长时间施放的法术。')
        if turn.get('action_used') or int(turn.get('attacks_made', 0)) > 0:
            raise HTTPException(400, '继续施法需要一个完整动作；本回合动作已使用。')
    else:
        tick = world_tick(session)
        if req.expected_world_tick != tick or (record.schedule and record.schedule.last_world_tick != tick):
            raise HTTPException(409, '游戏时间已经变化，需先同步施法时段；未增加施法进度。')
        from services.adjudication_service import assert_no_pending_adjudication
        from services.exploration_activity_service import current_activity
        activity = current_activity(session)
        allowed_check = ((activity.context.get('origin') or {}).get('check_id')
                         if activity and activity.kind == 'narrative' and record.phase == 'ready' else None)
        assert_no_pending_adjudication(session,
            allow_activity_id=activity.id if activity and record.phase == 'ready' else None,
            allow_resolved_check_id=allowed_check)
        state = read_gameplay_state(session)
        if (state.adjudication.active_check_id and state.adjudication.active_check_id != allowed_check) or state.rests.pending:
            raise HTTPException(409, '请先完成当前检定或休息决定，再继续施法。')
        from services.banishment_world_service import present_in_scene
        if not present_in_scene(caster, session):
            raise HTTPException(409, '施法者不在当前场景，请先处理离场状态。')
        interval = f'exploration:{tick}:{caster.id}'
    if action_blocking_reasons(caster):
        record = cancel_long_casting(session, caster, record.id, reason='cannot_continue')
        return _remember(session, req, record, _response(record))
    if record.phase == 'ready':
        if req.mode != 'exploration' or resolve is None:
            raise HTTPException(409, '已有待结算的施法，请恢复原结算请求；不能再支付一个动作。')
        # Another party member may have advanced the shared exploration clock.
        # Finish only this actor's spell, with no second action or time payment.
        from services.database_savepoint_service import transactional_savepoint
        async with transactional_savepoint(db):
            result = await finish_long_casting(db, session, caster, record.id, resolve=resolve)
            record = reconcile_long_casting(session, caster, record.id)
            return _remember(session, req, record, _response(record, result=result))
    if len(record.action_credits) + 1 == record.required_rounds:
        if resolve is None:
            raise HTTPException(409, '这个法术的最终效果执行器尚未接入；未消耗本次动作。')
    from services.database_savepoint_service import transactional_savepoint
    async with transactional_savepoint(db):
        elapsed = 0
        if combat:
            turn['action_used'] = True
            turn['long_spell_cast'] = True
            save_turn_state(combat, str(caster.id), turn)
            schedule = LongCastingSchedule(mode='combat', combat_id=str(combat.id), last_combat_round=combat.round_number)
        else:
            timing = await advance_exploration_interval(db, session, f'casting:{req.request_id}', casting=True, casting_id=record.id)
            elapsed = timing['elapsed_rounds']
            schedule = LongCastingSchedule(mode='exploration', last_world_tick=timing['world_tick'])
            if timing['interrupted']:
                record = cancel_long_casting(session, caster, record.id, reason='world_event')
        if record.phase in ACTIVE:
            record = credit_long_casting_action(session, caster, record.id, interval_id=interval)
        save_schedule(session, record.id, schedule)
        result = None
        if combat and record.execution is not None and record.phase in ACTIVE:
            from services.long_casting_counterspell_service import open_counterspell_window
            record = reconcile_long_casting(session, caster, record.id)
            record = await open_counterspell_window(db, session, combat, caster, record, req)
        elif not combat and record.execution is not None and record.phase in ACTIVE:
            from services.exploration_counterspell_service import open_exploration_counterspells
            await open_exploration_counterspells(db, session, req=req)
            record = reconcile_long_casting(session, caster, record.id)
        from services.exploration_reaction_service import feather_fall_expiration_pending
        if record.phase == 'ready' and record.counter_window is None and not feather_fall_expiration_pending(session):
            result = await finish_long_casting(db, session, caster, record.id, resolve=resolve)
            record = reconcile_long_casting(session, caster, record.id)
        response = _remember(session, req, record, _response(record, elapsed_rounds=elapsed, result=result))
    return response


async def finish_long_casting_turn(db, session, combat, caster_id):
    """Called by both human and AI turn advancement, before leaving the turn."""
    raw = ((session.game_state or {}).get('gameplay') or {}).get('adjudication') or {}
    if not raw.get('long_castings'):
        return
    records = [record for record in read_gameplay_state(session).adjudication.long_castings.values()
               if record.caster_id == str(caster_id) and record.phase in ACTIVE]
    if not records:
        return
    caster = await db.get(Character, caster_id)
    enemies = None
    if caster is None:
        enemies = deepcopy((session.game_state or {}).get('enemies') or [])
        caster = next((enemy for enemy in enemies if str(enemy.get('id')) == str(caster_id)), None)
    for record in records:
        if caster:
            record = reconcile_long_casting(session, caster, record.id)
            if record.phase not in ACTIVE:
                continue
        interval = combat_casting_interval(combat, caster_id)
        if (record.phase == 'casting' and interval in record.action_credits
                and caster is not None and not action_blocking_reasons(caster)):
            continue
        if caster:
            cancel_long_casting(session, caster, record.id, reason='missed_casting_turn')
        else:
            interrupt_long_casting(session, caster_id, concentration_name=record.concentration_name, reason='missing_caster')
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=f'本回合未继续【{record.spell_name}】的施法，施法中断；未消耗法术位。',
            dice_result={'type': 'long_casting_interrupted', 'actor_id': str(caster_id),
                         'spell_name': record.spell_name, 'reason': 'missed_casting_turn'}))
    if isinstance(caster, dict):
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')


async def stop_casting_for_activity(db, session, caster, *, activity):
    """Explicit incompatible activities, never inferred from model prose."""
    raw = ((session.game_state or {}).get('gameplay') or {}).get('adjudication') or {}
    if not raw.get('long_castings'):
        return
    labels = {'rest': '开始休息', 'prepare_spells': '重新准备法术', 'other_action': '执行其他动作'}
    label = labels[activity]
    for record in read_gameplay_state(session).adjudication.long_castings.values():
        if record.caster_id != str(caster.id) or record.phase not in ACTIVE:
            continue
        cancel_long_casting(session, caster, record.id, reason=activity)
        db.add(GameLog(session_id=session.id, role='system', log_type='system',
            content=f'{caster.name}{label}，停止了【{record.spell_name}】的施法；未消耗该法术的法术位。',
            dice_result={'type': 'long_casting_interrupted', 'actor_id': str(caster.id),
                         'spell_name': record.spell_name, 'reason': activity}))
