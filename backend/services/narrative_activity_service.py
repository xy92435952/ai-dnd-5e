"""Persist generated narrative before timed work, then apply its effects once.

Public resume commands identify the saved activity, never supply model output or
elapsed time. The caller holds the campaign lock and verifies current control.
"""
import json
from copy import deepcopy
from hashlib import sha256

from fastapi import HTTPException
from pydantic import ValidationError

from models import Module
from schemas.gameplay import WorldPatch
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.exploration_activity_service import (ACTIVE, current_activity, begin_activity, save_activity,
    advance_activity, activity_summary, activity_timing, finish_activity)
from services.combat_command_service import remember_combat_response, combat_receipt
from services.state_revision_service import commit_revisioned


def narrative_context(session):
    """World or scene changes invalidate a future result; ordinary clock/resource ticks do not."""
    state = read_gameplay_state(session)
    return sha256(json.dumps({'scene': session.current_scene,
        'location': (session.game_state or {}).get('location_graph'),
        'world': state.world.model_dump(mode='json', exclude={'clock'}),
        'campaign': session.campaign_state or {}}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def has_coordinated_casting(session):
    return any(cast.phase in {'casting', 'ready'} and cast.schedule is not None
               for cast in read_gameplay_state(session).adjudication.long_castings.values())


def receipt_key(row):
    return f'character-command:{row.character_id}:{row.request_id}'


def waiting_response(session, row):
    return {'type': 'activity_waiting', 'narrative': '行动进度已保存。请先结算同伴施法，再继续这次行动。',
        'status': 'awaiting_spell_completion', 'actor_character_id': row.character_id,
        **activity_timing(session, row), 'pending_activity': activity_summary(row)}


def interrupted_response(session, row):
    return {'type': 'activity_interrupted', 'status': 'interrupted', 'actor_character_id': row.character_id,
        'narrative': '这次行动已停止，已经经过的游戏时间保留；尚未落实的结果没有生效。',
        **activity_timing(session, row), 'pending_activity': None}


def remember_narrative_response(session, row, response):
    from schemas.game_responses import PlayerActionResponse
    from services.game_action_idempotency_service import mark_action_completed
    response = PlayerActionResponse.model_validate(response).model_dump(mode='json')
    remember_combat_response(session, key=receipt_key(row), combat_id='exploration', actor_id=row.character_id,
                             payload={'activity_id': row.id}, response=response)
    origin = row.context['origin']
    if origin['kind'] == 'action':
        mark_action_completed(session, key=origin['key'], fingerprint=origin['fingerprint'], response=response)
    else:
        state = read_gameplay_state(session)
        item = state.adjudication.takeovers.get(origin['key'])
        if item is None:
            raise HTTPException(409, '代演原请求已不存在，不能重新执行已保存的行动。')
        reaction = (session.game_state or {}).get('pending_exploration_reaction')
        item.update(response=response, phase='pending' if response.get('pending_activity') or reaction else 'completed',
                    pending_reaction_id=reaction.get('id') if reaction else None)
        write_gameplay_state(session, state)
    return response


def finish_narrative_receipts(session, row, response):
    """Also used by cancellation/combat interruption, without replaying buffered effects."""
    from services.adjudication_service import finish_check
    check_id = row.context['origin'].get('check_id')
    if check_id:
        state = read_gameplay_state(session)
        check = state.adjudication.checks.get(check_id)
        if check and check.actor_character_id == row.character_id:
            finish_check(session, check_id, response)
        # A resolved check's old prompt cannot block later actions after interruption.
        turn = deepcopy((session.game_state or {}).get('last_turn') or {})
        if (turn.get('needs_check') or {}).get('check_id') == check_id:
            from sqlalchemy.orm.attributes import flag_modified
            turn['needs_check'] = None
            session.game_state = {**session.game_state, 'last_turn': turn}
            flag_modified(session, 'game_state')
    row.context.pop('result_json', None)
    save_activity(session, row)
    return remember_narrative_response(session, row, response)


def assert_activity_time_paid(session, activity_id, result_json, minutes):
    row = current_activity(session)
    if (not row or row.id != activity_id or row.kind != 'narrative' or row.phase != 'completed'
            or row.elapsed_rounds != minutes * 10 or row.context.get('result_json') != result_json):
        raise HTTPException(409, '叙事活动的耗时凭据不匹配，不能应用保存结果。')


async def _broadcast_progress(db, session):
    if session.is_multiplayer:
        from api.deps import broadcast_to_session
        from schemas.ws_events import GameplayUpdated
        await broadcast_to_session(session, GameplayUpdated(reason='narrative_activity').with_revisions(
            session_revision=session.session_revision, combat_revision=session.combat_revision))
        from services.game_multiplayer_service import broadcast_multiplayer_room_state
        await broadcast_multiplayer_room_state(db=db, session=session)


async def stage_narrative_activity(*, db, session, actor, actor_user_id, dm_result, displayed_action,
        origin, multiplayer_visibility, multiplayer_table_reason, multiplayer_table_decision,
        room_decision, is_takeover, takeover_by_user_id, turn_user_id, before_commit):
    if session.combat_active or not has_coordinated_casting(session):
        return None
    from services.graphs.dm_agent_output_validator import validate_dm_output_adjudication
    from services.location_graph_service import build_location_graph_context
    try:
        data = json.loads(dm_result['result'])
        if not isinstance(data, dict):
            return None  # Existing writer reports malformed output.
        data, _ = validate_dm_output_adjudication(data, {'combat_active': False,
            'game_state': {'location_graph_context': build_location_graph_context(session.game_state)}})
        delta = data.get('state_delta') or {}
        minutes = delta.get('time_cost_minutes') or 0
        WorldPatch.model_validate(delta.get('world_changes') or {})
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 1440:
            raise ValueError('Invalid action time cost')
    except (ValueError, TypeError, ValidationError) as exc:
        raise HTTPException(502, 'DM 世界变化格式无效，当前行动未提交，请重试') from exc
    if not minutes:
        return None
    if not actor or not origin or not origin.get('key'):
        raise HTTPException(422, '与持续施法并行的行动需要可恢复的原请求编号。')
    from services.long_casting_action_service import stop_casting_for_activity
    await stop_casting_for_activity(db, session, actor, activity='other_action')
    request_id = sha256(json.dumps(origin, sort_keys=True).encode()).hexdigest()
    result_json = json.dumps(data, ensure_ascii=False)
    row = begin_activity(session, actor, request_id=request_id, kind='narrative', rounds=minutes * 10,
        payload=origin, context={'origin': deepcopy(origin), 'result_json': result_json,
            'world_context': narrative_context(session), 'displayed_action': displayed_action,
            'visibility': deepcopy(multiplayer_visibility), 'table_reason': multiplayer_table_reason,
            'table_decision': deepcopy(multiplayer_table_decision), 'room_decision': deepcopy(room_decision),
            'is_takeover': is_takeover, 'takeover_by_user_id': takeover_by_user_id, 'turn_user_id': turn_user_id})
    row.phase = 'waiting'
    row.original_command = {'method': 'post', 'path': 'narrative-activity', 'body': {'activity_id': row.id}}
    save_activity(session, row)
    response = waiting_response(session, row)
    if session.is_multiplayer:
        from services.dm_thinking_service import clear_dm_thinking_state
        clear_dm_thinking_state(session, actor_user_id=actor_user_id)
    if before_commit:
        await before_commit(response)
    remember_narrative_response(session, row, response)
    # Durable checkpoint BEFORE time or generated effects: retries can resume even
    # when the later transaction rolls back or the process stops after this commit.
    await commit_revisioned(db, session, session_changed=True, combat_changed=False)
    await _broadcast_progress(db, session)
    return await continue_narrative_activity(db, session, actor, row, user_id=actor_user_id)


async def continue_narrative_activity(db, session, actor, row, *, user_id):
    if row.phase not in ACTIVE:
        receipt = combat_receipt(session, receipt_key(row))
        if not receipt or receipt.response is None:
            raise HTTPException(409, '活动已经结束，详细回执已过期；请刷新查看当前结果。')
        from types import SimpleNamespace
        from services.character_control_service import pending_control_projection
        from services.exploration_reaction_service import project_saved_exploration_response
        # A replay is read-only, including after a pending reactor was handed off.
        view = SimpleNamespace(game_state=await pending_control_projection(db, session))
        return project_saved_exploration_response(view, receipt.response, viewer_user_id=user_id)
    from services.adjudication_service import assert_no_pending_adjudication
    assert_no_pending_adjudication(session, allow_activity_id=row.id,
                                  allow_resolved_check_id=row.context['origin'].get('check_id'))
    from services.banishment_world_service import present_in_scene
    from services.combat_action_rules_service import action_blocking_reasons
    async def valid():
        return (not action_blocking_reasons(actor) and present_in_scene(actor, session)
                and narrative_context(session) == row.context['world_context'])
    # A peer can alter the world at the final boundary, when no more intervals
    # remain. Revalidate even on that zero-time completion path.
    if not await valid():
        finish_activity(session, row, reason='activity_invalid')
    else:
        row = await advance_activity(db, session, row, valid=valid)
    if row.phase == 'interrupted':
        response = finish_narrative_receipts(session, row, interrupted_response(session, row))
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        await _broadcast_progress(db, session)
        return response
    if row.phase == 'waiting' or any(cast.phase == 'ready' for cast in read_gameplay_state(session).adjudication.long_castings.values()):
        row.phase = 'waiting'
        save_activity(session, row)
        response = remember_narrative_response(session, row, waiting_response(session, row))
        await commit_revisioned(db, session, session_changed=True, combat_changed=False)
        await _broadcast_progress(db, session)
        return response
    # Unfinished private narration follows the acting character's current
    # controller, just like an unresolved check. Historical logs are untouched.
    from services.character_control_service import _replace_visibility_operator
    visibility = _replace_visibility_operator(row.context['visibility'], row.context['origin']['user_id'], user_id)
    if visibility != row.context['visibility']:
        row.context['visibility'] = visibility
        data = json.loads(row.context['result_json'])
        data['visibility'] = visibility
        row.context['result_json'] = json.dumps(data, ensure_ascii=False)
    finish_activity(session, row)
    from services.game_exploration_service import apply_exploration_output
    from services.character_roster import CharacterRoster
    from services.game_multiplayer_service import apply_multiplayer_room_decision, broadcast_multiplayer_room_state
    from services.graphs.multiplayer_dm_state import MultiplayerDMDecision
    room_changed = False
    async def after_success():
        nonlocal room_changed
        if row.context['room_decision']:
            room_changed = await apply_multiplayer_room_decision(db=db, session=session, actor_user_id=user_id,
                multiplayer_decision=MultiplayerDMDecision.model_validate(row.context['room_decision']), commit=False, broadcast=False)
    async def after_commit():
        if room_changed:
            await broadcast_multiplayer_room_state(db=db, session=session)
    async def before_commit(response):
        response.update(status='completed', actor_character_id=row.character_id, **activity_timing(session, row))
        stored = finish_narrative_receipts(session, row, response)
        response.clear()
        response.update(stored)
    return await apply_exploration_output(db=db, session=session, module=await db.get(Module, session.module_id),
        characters=await CharacterRoster(db, session).party(), actor=actor, actor_user_id=user_id,
        dm_result={'result': row.context['result_json']}, displayed_action=row.context['displayed_action'],
        multiplayer_visibility=row.context['visibility'], multiplayer_table_reason=row.context['table_reason'],
        multiplayer_table_decision=row.context['table_decision'], is_takeover=row.context['is_takeover'],
        takeover_by_user_id=row.context['takeover_by_user_id'], turn_user_id=row.context['turn_user_id'],
        continuation_check_id=row.context['origin'].get('check_id'), time_paid_activity_id=row.id,
        after_success=after_success, after_commit=after_commit, before_commit=before_commit)
