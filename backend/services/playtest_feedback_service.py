"""A feedback report is an observation, never a gameplay command."""
from datetime import timezone

from fastapi import HTTPException
from sqlalchemy import literal_column, select

from api.deps import (assert_session_access, can_user_see_log, can_user_see_log_visibility,
                      get_session_or_404, serialize_log)
from models import CombatState, GameLog, Module, PlaytestFeedback
from schemas.feedback import FeedbackReportReceipt
from services.campaign_visibility_service import public_game_state, public_log_entry, public_text
from services.character_control_service import character_operator, pending_control_projection
from services.character_roster import CharacterRoster


def receipt(report: PlaytestFeedback) -> FeedbackReportReceipt:
    snapshot = report.server_snapshot
    return FeedbackReportReceipt(
        id=report.id, session_id=report.session_id, category=report.category,
        comment=report.comment, target_log_id=report.target_log_id,
        session_revision=snapshot.get('session_revision'), combat_revision=snapshot.get('combat_revision'),
        captured_log_count=len(snapshot.get('logs', [])),
        created_at=report.created_at.replace(tzinfo=timezone.utc) if report.created_at.tzinfo is None else report.created_at,
    )


async def accessible_session(db, session_id, user_id):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    return session


async def _visible_logs(db, session, user_id, controlled, target_id):
    target = None
    if target_id:
        target = await db.scalar(select(GameLog).where(
            GameLog.session_id == session.id, GameLog.id == target_id))
        if not target or not can_user_see_log(target, user_id):
            raise HTTPException(404, '找不到该条日志。')

    order = literal_column('game_logs.rowid') if db.bind.dialect.name == 'sqlite' else GameLog.id
    query = select(GameLog).where(GameLog.session_id == session.id).order_by(
        GameLog.created_at.desc(), order.desc()).execution_options(yield_per=32)
    stream = await db.stream_scalars(query)
    recent = []
    try:
        async for log in stream:
            if can_user_see_log(log, user_id):
                recent.append(log)
                if len(recent) == 5:
                    break
    finally:
        await stream.close()
    if target and target not in recent:
        recent.append(target)

    summaries = []
    for log in reversed(recent):
        entry = public_log_entry(serialize_log(log), session.campaign_state, viewer_character_id=controlled)
        summaries.append({'id': log.id, 'role': entry.get('role'), 'log_type': entry.get('log_type'),
                          'content': (entry.get('content') or '')[:500]})
    return summaries


async def _combat_summary(db, session, user_id):
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
                             .order_by(CombatState.created_at.desc()).limit(1))
    if not combat:
        return None
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    actor = order[index] if 0 <= index < len(order) else {}
    result = {'round_number': combat.round_number}
    if isinstance(actor, dict) and not actor.get('hidden') and can_user_see_log_visibility(actor.get('visibility'), user_id):
        result['actor'] = {key: actor[key] for key in ('character_id', 'id', 'is_player', 'is_enemy') if key in actor}
        result['actor']['name'] = public_text(actor.get('name'), session.campaign_state)
    return result


async def _pending_summary(db, session, user_id, controlled):
    projected = await pending_control_projection(db, session)
    turn = projected.get('last_turn') or {}
    check = turn.get('needs_check') or {}
    if not isinstance(check, dict) or not check.get('required'):
        return None
    # Generic world projection hides even party-scoped records. Resolve the two
    # audience gates first, then sanitize only this operator's public check text.
    if (turn.get('last_actor_user_id') not in (None, user_id)
            or check.get('character_id') and check['character_id'] not in controlled):
        return None
    for row in (turn, check):
        audience = row.get('visibility') or {}
        if not isinstance(audience, dict) or not can_user_see_log_visibility(audience, user_id):
            return None
        row.pop('visibility', None)
    state = public_game_state({'last_turn': turn}, session.campaign_state,
                              viewer_character_id=controlled, viewer_user_id=user_id)
    check = (state.get('last_turn') or {}).get('needs_check') or {}
    if not check.get('required'):
        return None
    prompt = {key: check[key] for key in ('check_type', 'ability', 'dc', 'phase', 'character_id') if key in check}
    prompt['context'] = public_text(check.get('context'), session.campaign_state)[:240]
    return prompt


async def capture_snapshot(db, session, user_id, target_id):
    controlled = {c.id for c in await CharacterRoster(db, session).party()
                  if await character_operator(db, session, c) == user_id}
    logs = await _visible_logs(db, session, user_id, controlled, target_id)
    module = await db.get(Module, session.module_id)
    return {
        'session_revision': session.session_revision, 'combat_revision': session.combat_revision,
        'combat_active': session.combat_active, 'module_id': session.module_id,
        'module_name': module.name if module else None, 'current_scene': public_text(session.current_scene, session.campaign_state),
        'pending_check': await _pending_summary(db, session, user_id, controlled), 'logs': logs,
        'combat': await _combat_summary(db, session, user_id) if session.combat_active else None,
    }
