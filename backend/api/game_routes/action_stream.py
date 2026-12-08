"""The streaming transport for the ordinary, locked action transaction."""

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import asdict
from uuid import uuid4

from anyio import CancelScope
from fastapi.responses import StreamingResponse

from schemas.action_stream import StageCue, StreamFinal, StreamNarrativeBeat
from schemas.ws_events import DMStreamAbort, DMStreamBeat, DMThinkingStart
from services.gameplay_lock import gameplay_session_lock


logger = logging.getLogger(__name__)
current_action_stream = ContextVar('current_action_stream', default=None)


class ActionStream:
    def __init__(self, session_id, user_id):
        self.session_id = session_id
        self.user_id = user_id
        self.id = str(uuid4())
        self.frames = asyncio.Queue()
        self.started = False
        self.sent_beats = False
        self.thinking_started = False
        self.multiplayer = False
        self.visibility = {}
        self.history = []

    def cue(self, *, session, actor, continuation, scene, focus):
        self.started = True
        self.multiplayer = session.is_multiplayer
        self.frames.put_nowait(StageCue(
            phase='resolve_check' if continuation else 'explore',
            actor_character_id=str(actor.id), actor_name=actor.name, scene_name=scene,
            focus_speaker_name=focus,
            cue_text=(f'{scene} · 接续{actor.name}已完成的检定' if continuation
                      else f'{scene} · 镜头转向{focus}'),
        ))

    async def load_committed_history(self, db, visibility):
        from langchain_core.messages import AIMessage, HumanMessage
        from sqlalchemy import literal_column, select

        from api.deps import can_user_see_log
        from models import GameLog

        self.visibility = visibility or {}
        recipients = self.visibility.get('visible_to_user_ids') or []
        viewers = ([self.user_id, *recipients] if recipients else [None]) if self.multiplayer else [self.user_id]
        tie_breaker = literal_column('game_logs.rowid') if db.bind.dialect.name == 'sqlite' else GameLog.id
        with db.no_autoflush:
            rows = (await db.scalars(select(GameLog)
                .where(GameLog.session_id == self.session_id, GameLog.role.in_(('player', 'dm', 'companion')))
                .order_by(GameLog.created_at.desc(), tie_breaker.desc()).limit(30))).all()
        # Every recipient must be able to read a history entry before it becomes
        # context for the common draft. Skill whispers never enter this query.
        def visible_to_everyone(log):
            scope = log.visibility or {}
            if scope.get('scope') in {'private', 'group'} and not scope.get('visible_to_user_ids'):
                return False
            return all(can_user_see_log(log, viewer) for viewer in viewers)

        self.history = [(HumanMessage if log.role == 'player' else AIMessage)(content=log.content)
                        for log in reversed(rows) if log.content and visible_to_everyone(log)][-20:]

    async def beat(self, beat):
        frame = StreamNarrativeBeat(**asdict(beat))
        self.frames.put_nowait(frame)
        self.sent_beats = True
        if self.multiplayer:
            await self._broadcast(DMStreamBeat(
                by_user_id=self.user_id, stream_id=self.id, visibility=self.visibility, **asdict(beat),
            ))

    async def announce(self):
        if self.multiplayer:
            self.thinking_started = True
            await self._broadcast(DMThinkingStart(by_user_id=self.user_id, action_text='', stream_id=self.id))

    async def abort(self):
        if self.multiplayer and (self.sent_beats or self.thinking_started):
            await self._broadcast(DMStreamAbort(
                by_user_id=self.user_id, stream_id=self.id, visibility=self.visibility,
            ))

    async def _broadcast(self, event):
        from services.game_multiplayer_service import send_visible_dm_event
        try:
            await send_visible_dm_event(self.session_id, event, self.visibility, exclude_user_id=self.user_id)
        except Exception:
            logger.warning('Could not deliver %s to action stream observers', event.type)


async def _stop_worker(worker):
    with CancelScope(shield=True):
        if not worker.done():
            worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


class ActionStreamingResponse(StreamingResponse):
    media_type = 'application/x-ndjson'

    def __init__(self, content, worker):
        self.worker = worker
        super().__init__(content, headers={'Cache-Control': 'no-store, no-transform', 'X-Accel-Buffering': 'no'})

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _stop_worker(self.worker)


async def stream_player_action(req, db, user_id, run_action):
    from services.exploration_reaction_service import project_exploration_logs
    from services.game_exploration_service import _build_llm_failure_response

    stream = ActionStream(req.session_id, user_id)

    async def produce():
        async with gameplay_session_lock(req.session_id):
            token = current_action_stream.set(stream)
            try:
                response = await run_action(req, db, user_id)
                if response.get('retryable'):
                    await stream.abort()
                projected = project_exploration_logs(response, viewer_user_id=user_id)
                stream.frames.put_nowait(StreamFinal(response=projected))
            except asyncio.CancelledError:
                await stream.abort()
                raise
            except Exception as error:
                if stream.started:
                    logger.warning('Action stream failed after cue (%s)', type(error).__name__)
                    await stream.abort()
                    stream.frames.put_nowait(StreamFinal(response=_build_llm_failure_response(
                        'Exploration could not be completed.',
                    )))
                else:
                    stream.frames.put_nowait(error)
            finally:
                current_action_stream.reset(token)

    worker = asyncio.create_task(produce())
    try:
        first = await stream.frames.get()
        if isinstance(first, Exception):
            raise first
    except BaseException:
        await _stop_worker(worker)
        raise

    async def frames():
        frame = first
        while not isinstance(frame, StreamFinal):
            yield frame.model_dump_json() + '\n'
            frame = await stream.frames.get()
        yield frame.model_dump_json() + '\n'

    return ActionStreamingResponse(frames(), worker)
