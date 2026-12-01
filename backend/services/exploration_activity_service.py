"""Pause a minute-sized activity at a peer spell's completion, then resume it.

The enclosing character command owns authorization, the campaign lock and commit.
Only six-second game intervals advance work. No wall timers, LLM callbacks or
client-provided elapsed time are accepted. Activities retain one active intent;
ordinary final receipts remain in the existing character command ledger.
"""
from hashlib import sha256
from copy import deepcopy

from fastapi import HTTPException

from schemas.exploration_activity import ExplorationActivity
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.combat_command_service import combat_command_fingerprint
from services.long_casting_clock_service import world_tick

ACTIVE = {'running', 'waiting'}


def current_activity(session):
    return read_gameplay_state(session).adjudication.exploration_activity if session else None


def activity_for(session, actor_id, request_id, kind):
    row = current_activity(session)
    return row if row and (row.character_id, row.request_id, row.kind) == (str(actor_id), request_id, kind) else None


def save_activity(session, row):
    state = read_gameplay_state(session)
    state.adjudication.exploration_activity = row
    write_gameplay_state(session, state)


def assert_activity_available(session, *, activity_id=None):
    row = current_activity(session)
    if row and row.phase in ACTIVE and row.id != activity_id:
        raise HTTPException(409, '队伍有未完成的耗时活动，请先继续或停止该活动；尚未推进时间。')


def needs_activity_clock(session, actor_id, request_id, kind):
    if activity_for(session, actor_id, request_id, kind):
        return True
    return any(row.phase in {'casting', 'ready'} and row.schedule is not None
               for row in read_gameplay_state(session).adjudication.long_castings.values())


def begin_activity(session, actor, *, request_id, kind, rounds, payload, context=None):
    if not request_id:
        raise HTTPException(422, '耗时活动需要原始请求编号。')
    row = activity_for(session, actor.id, request_id, kind)
    fingerprint = combat_command_fingerprint({'kind': kind, 'actor': str(actor.id), 'rounds': rounds, 'payload': payload})
    if row:
        if row.fingerprint != fingerprint:
            raise HTTPException(409, '不能更改已经开始的活动，请先停止原活动。')
        return row
    assert_activity_available(session)
    row = ExplorationActivity(id=sha256(f'{actor.id}:{request_id}:{kind}'.encode()).hexdigest(),
        character_id=str(actor.id), request_id=request_id, kind=kind, fingerprint=fingerprint,
        context=deepcopy(context or {}), started_at_tick=world_tick(session), last_world_tick=world_tick(session),
        required_rounds=rounds)
    save_activity(session, row)
    return row


def activity_summary(row):
    return {'id': row.id, 'kind': row.kind, 'character_id': row.character_id,
            'elapsed_seconds': row.elapsed_rounds * 6, 'remaining_seconds': (row.required_rounds - row.elapsed_rounds) * 6}


def activity_timing(session, row):
    return {'started_at_minute': row.started_at_tick // 10, 'elapsed_minutes': row.elapsed_rounds // 10,
            'elapsed_seconds': row.elapsed_rounds * 6, 'world_time_minutes': world_tick(session) // 10,
            'interrupted': row.phase == 'interrupted',
            'pending_activity': activity_summary(row) if row.phase == 'waiting' else None}


def finish_activity(session, row, *, reason=None):
    row.phase = 'interrupted' if reason else 'completed'
    row.interruption_reason = reason
    save_activity(session, row)


def interrupt_activity(session, *, reason):
    row = current_activity(session)
    if not row or row.phase not in ACTIVE:
        return
    finish_activity(session, row, reason=reason)
    if row.kind == 'narrative':
        from services.narrative_activity_service import finish_narrative_receipts, interrupted_response
        finish_narrative_receipts(session, row, interrupted_response(session, row))
        return
    # Terminalize the original pending receipt immediately, even if a later
    # activity replaces this single active slot before the old request replays.
    state = read_gameplay_state(session)
    key = f'character-command:{row.character_id}:{row.request_id}'
    receipt = state.adjudication.combat_commands.get(key)
    if receipt and receipt.response is not None:
        receipt.response = {**receipt.response, **activity_timing(session, row),
            'status': 'interrupted', 'narration': '活动已停止，已经经过的时间保留。'}
        state.adjudication.combat_commands.pop(key)
        state.adjudication.combat_commands[key] = receipt
        write_gameplay_state(session, state)


def attach_activity_command(session, actor_id, request_id, *, method, path, body):
    row = current_activity(session)
    if row and row.phase in ACTIVE and row.character_id == str(actor_id) and row.request_id == request_id:
        row.original_command = {'method': method, 'path': path, 'body': deepcopy(body)}
        save_activity(session, row)


async def pending_activity_command(db, session, actor, user_id):
    row = current_activity(session)
    if not row or row.phase not in ACTIVE or row.character_id != str(actor.id) or not row.original_command:
        return None
    from services.character_control_service import character_operator
    if await character_operator(db, session, actor) != user_id:
        return None
    return {**deepcopy(row.original_command), 'activity': activity_summary(row)}


async def advance_activity(db, session, row, *, valid=None, **time_options):
    from services.exploration_interval_service import advance_exploration_interval
    from services.exploration_reaction_service import feather_fall_expiration_pending
    if row.phase not in ACTIVE:
        return row
    if session.combat_active or row.last_world_tick != world_tick(session):
        finish_activity(session, row, reason='context_changed')
        return row
    # A resumed final interval must still wait for its reaction queue, even
    # though no further time remains and the loop below would be skipped.
    if feather_fall_expiration_pending(session) or any(
            cast.counter_window for cast in read_gameplay_state(session).adjudication.long_castings.values()):
        row.phase = 'waiting'
        save_activity(session, row)
        return row
    resolved_check_id = row.context.get('origin', {}).get('check_id') if row.kind == 'narrative' else None
    while row.elapsed_rounds < row.required_rounds:
        if valid is not None and not await valid():
            finish_activity(session, row, reason='activity_invalid')
            return row
        if any(cast.phase == 'ready' or cast.counter_window
                for cast in read_gameplay_state(session).adjudication.long_castings.values()):
            row.phase = 'waiting'
            save_activity(session, row)
            return row
        timing = await advance_exploration_interval(db, session, f'activity:{row.id}:{row.elapsed_rounds}',
                                                   activity_id=row.id, resolved_check_id=resolved_check_id, **time_options)
        row.elapsed_rounds += timing['elapsed_rounds']
        row.last_world_tick = world_tick(session)
        if timing['interrupted'] or valid is not None and not await valid():
            finish_activity(session, row, reason='world_event' if timing['interrupted'] else 'activity_invalid')
            return row
        save_activity(session, row)
        if feather_fall_expiration_pending(session) or any(
                cast.counter_window for cast in read_gameplay_state(session).adjudication.long_castings.values()):
            row.phase = 'waiting'
            save_activity(session, row)
            return row
    # The adapter revalidates its concrete effect and completes in this same
    # outer transaction. A peer reaching ready on the final interval remains
    # ready, but must not prevent the already-completed activity from finishing.
    row.phase = 'running'
    save_activity(session, row)
    return row
