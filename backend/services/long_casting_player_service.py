"""Operator-scoped previews and cancellation for registered long spell adapters."""
from fastapi import HTTPException

from services.gameplay_domain import read_gameplay_state
from services.long_casting_service import ACTIVE, _concentrating, _save, cancel_long_casting, reconcile_long_casting
from services.long_casting_action_service import combat_casting_interval, refresh_long_casting_step_receipt
from services.mending_service import SPELL_ID, SPELL, _snapshot


def knows_mending(caster):
    from services.mending_service import knows_mending as learned
    try:
        return learned(caster)
    except ValueError:
        return False


async def _blocked(db, session, caster, combat, user_id, row=None, metamagic=None, learning_source=None):
    from api.deps import assert_can_act
    from services.adjudication_service import assert_no_pending_adjudication
    from services.combat_boss_command_service import assert_no_pending_boss_window
    from services.combat_command_service import assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite
    from services.combat_reaction_command_service import assert_no_pending_reaction
    from services.combat_turn_state_service import get_turn_state
    from services.long_casting_clock_service import world_tick
    try:
        await assert_can_act(session, user_id, caster.id, db, require_current_turn=bool(combat))
        assert_no_pending_boss_window(session)
        if row and row.counter_window:
            return '正在等待反制选择，请先处理反应窗口。'
        if combat:
            assert_no_pending_attack(combat)
            assert_no_pending_spell(combat)
            assert_no_pending_smite(combat)
            await assert_no_pending_reaction(db, combat)
            turn = get_turn_state(combat, caster.id)
            if turn.get('bonus_spell_cast'):
                return '本回合已施放附赠动作法术，不能继续长时间施法。'
            if row and combat_casting_interval(combat, caster.id) in row.action_credits:
                return '本轮已进行施法，请在下一个自己的回合继续。'
            if turn.get('action_used') or int(turn.get('attacks_made', 0)) > 0:
                return '本回合的完整动作已使用。'
        else:
            from services.exploration_activity_service import current_activity
            activity = current_activity(session)
            ready = row and row.phase == 'ready'
            allowed_check = ((activity.context.get('origin') or {}).get('check_id')
                if activity and activity.kind == 'narrative' and ready else None)
            assert_no_pending_adjudication(session, allow_activity_id=activity.id if activity and ready else None,
                allow_resolved_check_id=allowed_check)
            state = read_gameplay_state(session)
            if state.rests.pending:
                return '请先完成队伍的休息决定。'
            if row and row.schedule and (row.schedule.mode != 'exploration' or row.schedule.last_world_tick != world_tick(session)):
                return '施法时段需要与当前场景同步，请刷新。'
            if any(other.phase == 'ready' and (not row or other.id != row.id) for other in state.adjudication.long_castings.values()):
                return '队伍有已完成计时的法术，请先由对应角色确认结果。'
        if not row:
            from services.mending_source_service import resolve_source
            source = resolve_source(caster, learning_source)
            from services.mending_metamagic_service import validate_metamagic
            validate_metamagic(caster, metamagic)
            from services.spell_material_service import plan_session_spell_material
            await plan_session_spell_material(db, session, caster, SPELL, omit_verbal_somatic=metamagic == 'subtle', learning_source=source)
    except HTTPException as exc:
        return str(exc.detail)
    return None


async def long_casting_view(db, session, caster, combat, *, user_id, offset=0, limit=50, metamagic=None, learning_source=None):
    from services.combat_death_save_service import turn_token
    from services.long_casting_clock_service import world_tick
    from services.mending_candidate_service import mending_candidates
    rows = [row for row in read_gameplay_state(session).adjudication.long_castings.values()
        if row.caster_id == str(caster.id) and row.spell_id == SPELL_ID]
    row = next((row for row in reversed(rows) if row.phase in ACTIVE or row.counter_window), rows[-1] if rows else None)
    current = row if row and (row.phase in ACTIVE or row.counter_window) else None
    known = knows_mending(caster)
    reason = await _blocked(db, session, caster, combat, user_id, current, metamagic, learning_source)
    start_reason = ('请先继续或停止当前施法。' if current else None) or reason or (None if known else '该角色尚未学习修复术。')
    from services.mending_metamagic_service import range_feet
    from services.metamagic_learning_service import known_options, OPTIONS
    from services.metamagic_service import points
    try:
        learned = known_options(caster.char_class, caster.level, caster.class_resources)
    except HTTPException:
        learned = []  # Corrupt learning must not reveal extra targets or grant a cast.
    choices = [{'id': option, 'label': OPTIONS[option]['label']} for option in ('distant', 'subtle') if option in learned]
    qualified = metamagic is None or metamagic in learned
    targets, next_offset = await mending_candidates(db, session, caster, combat=combat, offset=offset, limit=limit,
        range_feet=range_feet(metamagic)) if known and not current and qualified else ([], None)
    progress = None
    from services.mending_source_service import source_options, source_label
    try:
        sources = source_options(caster)
    except (ValueError, TypeError):
        sources = []
    if row:
        progress = {key: value for key, value in _snapshot(row).items() if key != 'result'}
        progress['spell_name'] = '修复术'
        progress['metamagic'] = row.execution.metamagic if row.execution else None
        progress['sorcery_points_paid'] = row.execution.sorcery_points_paid if row.execution else 0
        progress['learning_source_label'] = source_label(row.execution.learning_source) if row.execution else None
        progress['touch_confirmed'] = bool(row.execution and row.execution.version >= 5 and row.execution.contacts)
        if current and current.execution and current.execution.learning_source and not current.counter_window:
            from services.mending_source_service import validate_source
            try:
                validate_source(caster, current.execution.learning_source)
            except HTTPException:
                progress['interruption_reason'] = 'learning_source_lost'
                reason = None  # Explicit confirmation, no new interval or cost.
        if current and current.phase in ACTIVE and not current.counter_window:
            from services.armor_proficiency_service import armor_casting_block_reason
            if armor_casting_block_reason(caster):
                progress['interruption_reason'] = 'armor_proficiency_lost'
                reason = None  # Explicit command confirms failure before paying any new cost.
        # A read never reconciles or commits a lost hold. The next explicit
        # command records interruption; do not expose private execution metadata.
        if current and current.phase in ACTIVE and not _concentrating(caster, current):
            progress['interruption_reason'] = 'concentration_ended'
            if not current.counter_window:
                reason = None  # Explicit continue records the loss without spending an action.
        if row.receipt and row.phase == 'completed':
            progress['target_name'] = row.receipt.get('item_name')
    from services.exploration_counterspell_service import exploration_counter_view, pending_window
    reaction = await exploration_counter_view(db, session, caster) if not combat else None
    pending = pending_window(session) if not combat else None
    from services.mending_touch_service import touch_block_reason
    touch_reason = await touch_block_reason(db, session, caster, combat, user_id)
    search_reason = touch_reason
    if not search_reason:
        from services.tactile_search_service import search_geometry
        try:
            search_geometry(session, caster, combat)
        except HTTPException as exc:
            search_reason = str(exc.detail)
    return {'character_id': str(caster.id), 'known': known,
        'learning_source': learning_source, 'learning_source_options': sources,
        'metamagic': metamagic, 'metamagic_options': choices, 'sorcery_points': points(caster) if learned else 0,
        'session_revision': int(session.session_revision or 0), 'combat_revision': int(session.combat_revision or 0),
        'clock': {'mode': 'combat' if combat else 'exploration', 'combat_id': str(combat.id) if combat else None,
            'expected_turn_token': turn_token(combat) if combat else None, 'expected_world_tick': None if combat else world_tick(session)},
        'targets': targets, 'next_offset': next_offset, 'casting': progress, 'reaction': reaction,
        'reaction_actor_id': pending.counter_window.reactor_id if pending else None,
        'start_disabled_reason': start_reason, 'continue_disabled_reason': reason,
        'touch_disabled_reason': touch_reason, 'search_disabled_reason': search_reason}


async def cancel_casting_command(db, session, caster, combat, req):
    from services.combat_command_service import combat_receipt, replay_combat_response, remember_combat_response
    key = f'long-casting-cancel:{req.request_id}'
    old = combat_receipt(session, key)
    if old:
        if old.actor_character_id != str(caster.id):
            raise HTTPException(409, '同一停止请求不能用于另一个角色。')
        return replay_combat_response(old, req.model_dump())
    row = reconcile_long_casting(session, caster, req.casting_id)
    window = row.counter_window
    if window and window.mode == 'exploration':
        from services.long_casting_counterspell_service import _close
        from services.exploration_counter_context import ExplorationCounterContext
        row = _close(db, session, ExplorationCounterContext(session), caster, row, reason='cancelled')
        from services.exploration_counterspell_service import pump
        await pump(db, session, finish=True)
    elif window and combat and str(combat.id) == window.combat_id:
        from services.long_casting_counterspell_service import _close
        row = _close(db, session, combat, caster, row, reason='cancelled')
    else:
        row = cancel_long_casting(session, caster, row.id)
        row.counter_window = None
        _save(session, row)
    if window:
        from services.long_casting_counterspell_service import refresh_long_counterspell_receipts

        if window.step_request:
            refresh_long_casting_step_receipt(session, window.step_request, row)
        refresh_long_counterspell_receipts(session, window, row)
    result = _snapshot(row)
    remember_combat_response(session, key=key, combat_id=str(combat.id) if combat else 'exploration',
        actor_id=str(caster.id), payload=req.model_dump(), response=result)
    return result
