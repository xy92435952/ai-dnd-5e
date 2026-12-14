"""One check audience for HTTP projections, persistent logs and live dice events."""
import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog, SessionMember, User
from schemas.gameplay import CheckHelpAssist, TableCheckCeremony, TableDiceReaction
from schemas.ws_events import CheckPendingCeremony, DiceReactionUpdated, DiceRollCeremony
from services.adjudication_service import check_prompt
from services.banishment_world_service import present_in_scene
from services.character_control_service import character_operator
from services.character_roster import CharacterRoster
from services.dnd_character_rules import is_incapacitated
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.gameplay_lock import gameplay_session_lock
from services.player_action_text import public_check_context
from services.ws_manager import ws_manager

logger = logging.getLogger(__name__)


def _groups(session):
    return ((session.game_state or {}).get("multiplayer") or {}).get("party_groups") or []


def _group_of(session, user_id):
    return next((g for g in _groups(session) if user_id in (g.get("member_user_ids") or [])), None)


def _audience(session, visibility, actor):
    """None means the whole room. Explicit restrictions intersect, never widen."""
    scope = visibility.get("scope") or "party"
    knowledge = visibility.get("knowledge_scope") or scope
    if any(value not in ("party", "public", "group") for value in (scope, knowledge)):
        return {actor}
    allowed = None
    if "visible_to_user_ids" in visibility:
        ids = visibility["visible_to_user_ids"]
        allowed = set(map(str, ids)) if isinstance(ids, list) else set()
    group_id = next((visibility[k] for k in ("group_id", "focus_group_id", "actor_group_id")
                     if visibility.get(k)), None)
    group = (next((g for g in _groups(session) if g.get("id") == group_id), None)
             if group_id else _group_of(session, actor))
    private_group = group and (group.get("private") or group.get("is_private")
                               or group.get("visibility") == "private")
    if "group" in (scope, knowledge) or private_group or (
        group_id and not visibility.get("scope") and not visibility.get("knowledge_scope")
    ):
        if group:
            members = set(map(str, group.get("member_user_ids") or []))
            allowed = members if allowed is None else allowed & members
        elif group_id or allowed is None:
            return {actor}
    return None if allowed is None else allowed | {actor}


def can_user_observe_check(session, record, viewer_user_id):
    if not viewer_user_id:
        return False
    actor, viewer = str(record.actor_user_id), str(viewer_user_id)
    if actor == viewer:
        return True
    if not session.is_multiplayer:
        return viewer == str(session.user_id)
    allowed = _audience(session, record.visibility or {}, actor)
    return allowed is None or viewer in allowed


def scoped_visibility(session, visibility, actor):
    """Freeze group membership for logs and streaming, including empty/private audiences."""
    if not session.is_multiplayer:
        return visibility
    visibility = dict(visibility or {})
    allowed = _audience(session, visibility, actor)
    if allowed is None:
        return visibility
    if allowed == {actor}:
        return {"scope": "private", "knowledge_scope": "actor", "visible_to_user_ids": [actor]}
    # Keep the room's delivery order for the original recipients.
    ordered = dict.fromkeys(str(uid) for uid in visibility.get("visible_to_user_ids") or [] if str(uid) in allowed)
    visibility["visible_to_user_ids"] = [*ordered, *sorted(allowed.difference(ordered))]
    return visibility


def table_snapshot(record, actor_name=None):
    result = None
    if record.phase != "pending":
        result = {key: record.result[key] for key in (
            "d20", "other_roll", "modifier", "condition_modifier", "total", "success", "proficient",
            "advantage", "disadvantage", "critical_outcomes", "lucky", "bardic_inspiration",
        ) if key in record.result}
    return TableCheckCeremony(
        check_id=record.id, actor_user_id=record.actor_user_id, actor_character_id=record.actor_character_id,
        actor_name=record.actor_name or actor_name or "队友", check_type=record.check_type, dc=record.dc,
        advantage=record.result.get("advantage", record.advantage),
        disadvantage=record.result.get("disadvantage", record.disadvantage),
        context=public_check_context(record.context), phase=record.phase, help_assist=record.help_assist,
        reactions=record.reactions, reaction_version=record.reaction_version, result=result,
    ).model_dump(mode="json")


def project_active_check(game_state, viewer_user_id, actor_names=None):
    # SessionDetail supplies a pending-control projection, which may differ from the stored operator.
    session = SimpleNamespace(game_state=game_state, is_multiplayer=True)
    state = read_gameplay_state(session).adjudication
    record = state.checks.get(state.active_check_id)
    if record and record.phase != "completed" and can_user_observe_check(session, record, viewer_user_id):
        return table_snapshot(record, (actor_names or {}).get(record.actor_character_id))
    return None


async def ceremony_recipients(db, session, record):
    members = await db.scalars(select(SessionMember.user_id).where(SessionMember.session_id == session.id))
    return [uid for uid in members if can_user_observe_check(session, record, uid)]


async def send_ceremony(session_id, recipients, snapshot, *, revision=None, reaction=False):
    """Best effort after commit. A disconnected browser can recover from SessionDetail."""
    try:
        if reaction:
            event = DiceReactionUpdated(check_id=snapshot["check_id"], reactions=snapshot["reactions"],
                                        reaction_version=snapshot["reaction_version"])
        elif snapshot["phase"] == "pending":
            event = CheckPendingCeremony(**snapshot, session_revision=revision)
        else:
            fields = {**snapshot, **snapshot["result"]}
            event = DiceRollCeremony(**{k: value for k, value in fields.items() if k in DiceRollCeremony.model_fields},
                                     session_revision=revision)
        await asyncio.gather(*(ws_manager.send_to_user(session_id, uid, event) for uid in recipients),
                             return_exceptions=True)
    except Exception:
        logger.exception("Failed to deliver table ceremony")


async def announce_check(db, session, record):
    if not session.is_multiplayer:
        return
    try:
        recipients = await ceremony_recipients(db, session, record)
        await send_ceremony(session.id, recipients, table_snapshot(record), revision=session.session_revision)
    except Exception:
        logger.exception("Committed check could not be announced")


def visible_record(session, check_id, user_id):
    state = read_gameplay_state(session)
    record = state.adjudication.checks.get(check_id)
    if not record or not can_user_observe_check(session, record, user_id):
        raise HTTPException(404, "检定不存在")
    if not session.is_multiplayer:
        raise HTTPException(409, "仅限多人房间")
    return state, record


def _present(character, session):
    if not character or not present_in_scene(character, session):
        return False
    presence = getattr(character, "scene_presence", None) or {}
    return presence.get("present") is not False


async def assist_check(db, session, check_id, user_id, request):
    state, record = visible_record(session, check_id, user_id)
    if session.combat_active:
        raise HTTPException(409, "战斗中不能协助探索检定")
    if record.phase != "pending" or state.adjudication.active_check_id != check_id:
        raise HTTPException(409, "检定已投出或已结束")
    if record.actor_user_id == user_id:
        raise HTTPException(409, "不能自己协助自己")
    if record.help_assist:
        raise HTTPException(409, "已有队友协助本次检定")
    party = await CharacterRoster(db, session).party()
    actor = next((c for c in party if c.id == record.actor_character_id), None)
    helpers = [c for c in party if c.id != record.actor_character_id
               and (request.helper_character_id is None or c.id == request.helper_character_id)
               and await character_operator(db, session, c) == user_id]
    if not helpers:
        raise HTTPException(403, "只能使用自己操控的队伍角色协助")
    if not _present(actor, session) or _group_of(session, user_id) != _group_of(session, record.actor_user_id):
        raise HTTPException(409, "必须与检定者同队且同场")
    present = [c for c in helpers if _present(c, session)]
    if not present:
        raise HTTPException(409, "协助角色不在当前场景")
    helper = next((c for c in present if (c.hp_current or 0) > 0 and not is_incapacitated(c)
                   and not {"dead", "死亡", "失能", "昏迷", "麻痹", "石化", "震慑"}.intersection(c.conditions or [])), None)
    if not helper:
        raise HTTPException(409, "死亡或失能的角色不能协助")
    cancel = record.disadvantage and not record.advantage
    record.advantage, record.disadvantage = not cancel, False
    record.actor_name = actor.name
    record.help_assist = CheckHelpAssist(
        helper_user_id=user_id, helper_character_id=helper.id, helper_character_name=helper.name,
        reason=request.reason, applied_effect="canceled_disadvantage" if cancel else "granted_advantage",
    )
    write_gameplay_state(session, state)
    turn = dict(session.game_state.get("last_turn") or {})
    turn.update(needs_check=check_prompt(record), last_actor_user_id=record.actor_user_id)
    session.game_state = {**session.game_state, "last_turn": turn}
    flag_modified(session, "game_state")
    db.add(GameLog(
        session_id=session.id, role="system", log_type="system",
        visibility=scoped_visibility(session, record.visibility, record.actor_user_id),
        content=f"🤝 {helper.name} 上前协助 {actor.name} 的【{record.check_type}】检定：「{request.reason}」",
    ))
    return record


@dataclass
class _Narration:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    latest: TableCheckCeremony | None = None


# Like gameplay_session_lock, this is local to the single gameplay worker.
_narrating: dict[tuple[str, str], _Narration] = {}


def _save_reactions(session, record):
    # This side channel must never run time, resource or adjudication transitions.
    state = session.game_state
    game = state["gameplay"]
    adjudication = game["adjudication"]
    checks = adjudication["checks"]
    row = {**checks[record.check_id], "reaction_version": record.reaction_version,
           "reactions": [item.model_dump(mode="json") for item in record.reactions]}
    adjudication = {**adjudication, "checks": {**checks, record.check_id: row}}
    session.game_state = {**state, "gameplay": {**game, "adjudication": adjudication}}
    flag_modified(session, "game_state")


@asynccontextmanager
async def narrating_check(session, check_id):
    """While the action holds the session lock waiting for the model, admit only
    reactions to its committed roll. Merge them before any gameplay work resumes.
    Each reaction uses its own transaction, so a failed narration cannot undo it.
    """
    if not check_id or not session.is_multiplayer:
        yield
        return
    key = (session.id, check_id)
    window = _narrating[key] = _Narration()
    try:
        yield
    finally:
        _narrating.pop(key, None)
        async with window.lock:
            if window.latest:
                _save_reactions(session, window.latest)


@asynccontextmanager
async def reaction_lock(session_id, check_id):
    key = (session_id, check_id)
    window = _narrating.get(key)
    if window:
        async with window.lock:
            if _narrating.get(key) is window:
                yield window
                return
    async with gameplay_session_lock(session_id):
        yield None


async def react_to_check(db, session, check_id, user_id, request):
    _, record = visible_record(session, check_id, user_id)
    if record.phase == "pending":
        raise HTTPException(409, "请等待掷骰结果")
    user = await db.get(User, user_id)
    reaction = TableDiceReaction(user_id=user_id, display_name=user.display_name or user.username, emote=request.emote)
    record.reactions = [r for r in record.reactions if r.user_id != user_id] + [reaction]
    record.reaction_version += 1
    snapshot = TableCheckCeremony.model_validate(table_snapshot(record))
    _save_reactions(session, snapshot)
    return record, snapshot
