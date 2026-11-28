"""One command (use or skip) per persisted monster-control window."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from models import CombatState
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, replay_combat_response,
    assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite,
    remember_combat_response,
)
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import assert_no_pending_reaction


class BossWindowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    combat_id: str = Field(min_length=1, max_length=128)
    window_id: str = Field(min_length=1, max_length=128)


def identify_boss_prompt(prompt, *, session_id, combat=None):
    if not isinstance(prompt, dict):
        return None
    value = deepcopy(prompt)
    if not value.get("window_id"):
        value["window_id"] = (str(uuid4()) if combat is not None else
            "legacy-" + combat_command_fingerprint({"session_id": str(session_id), "prompt": prompt})[:40])
    if combat is not None:
        value.update(combat_id=str(combat.id), turn_token=turn_token(combat))
    return value


def assert_no_pending_boss_window(session):
    state = session.game_state or {}
    if state.get("active_lair_action_prompt") or state.get("active_legendary_action_prompt"):
        raise HTTPException(409, "请先使用或跳过当前的传奇／巢穴动作窗口")


def boss_command_payload(req, *, kind, skip):
    return {"kind": kind, "skip": bool(skip), **req.model_dump()}


def boss_command_key(req, kind):
    return f"boss-window:{req.combat_id}:{kind}:{req.window_id}"


async def prepare_boss_command(db, session, req, *, kind, skip=False):
    """Caller must authorize the current AI driver before replay or execution."""
    payload = boss_command_payload(req, kind=kind, skip=skip)
    key = boss_command_key(req, kind)
    record = combat_receipt(session, key)
    if record is not None:
        from services.combat_boss_feather_fall_counterspell_service import require_waiting_enemy_replay as require_fall_replay
        from services.combat_enemy_boss_absorb_service import require_waiting_enemy_replay as require_absorb_replay

        from services.combat_enemy_boss_shield_service import require_waiting_enemy_replay as require_shield_replay
        from services.enemy_riposte_weapon_absorb_service import require_boss_replay

        response = replay_combat_response(record, payload)
        await require_boss_replay(db, session, req.combat_id, key, response)
        await require_fall_replay(db, session, req.combat_id, key, response)
        await require_absorb_replay(db, session, req.combat_id, key, response)
        await require_shield_replay(db, session, req.combat_id, key, response)
        return None, None, response
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
                             .order_by(CombatState.created_at.desc()))
    if not session.combat_active or combat is None or str(combat.id) != req.combat_id:
        raise HTTPException(409, "动作窗口所属战斗已经变化，请刷新")
    state = session.game_state or {}
    prompt = identify_boss_prompt(state.get(f"active_{kind}_action_prompt"), session_id=session.id)
    if not prompt or prompt["window_id"] != req.window_id:
        raise HTTPException(409, "动作窗口已经关闭或变化，请刷新")
    if (prompt.get("combat_id", req.combat_id) != req.combat_id
            or prompt.get("turn_token", turn_token(combat)) != turn_token(combat)):
        raise HTTPException(409, "动作窗口所属回合已经变化，请刷新")
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db, combat)
    if skip:
        return combat, prompt, None
    actor = getattr(req, "actor_id", None) if kind == "legendary" else getattr(req, "source_id", None)
    expected_actor = prompt.get("source_id") or prompt.get("actor_id")
    if actor is not None and str(actor) != str(expected_actor):
        raise HTTPException(409, "动作来源与当前窗口不一致")
    choices = prompt.get("actions") or []
    action_id = req.action_id or (choices[0].get("id") if choices else None)
    option = next((item for item in choices if str(item.get("id")) == str(action_id)), None)
    if option is None:
        raise HTTPException(409, "当前窗口未提供该动作")
    targets = [str(value) for value in (option.get("target_ids") or ([option["target_id"]] if option.get("target_id") else []))]
    requested = [str(value) for value in (req.target_ids or ([req.target_id] if req.target_id else []))]
    if requested and requested != targets:
        raise HTTPException(409, "动作目标与服务端窗口不一致")
    from services.combat_presence_service import require_entity_ids_present
    await require_entity_ids_present(db, session, state.get('enemies') or [], [expected_actor, *targets])
    return combat, {**prompt, "selected_action_id": action_id, "selected_target_ids": targets}, None


async def skip_boss_window(db, session, req, *, kind, user_id):
    from api.combat._shared import (
        _build_combat_snapshot, _clear_active_ai_control_prompt, _broadcast_combat,
        _project_combat_event_for_user,
    )
    from schemas.ws_events import CombatUpdate
    from services.state_revision_service import commit_revisioned
    combat, prompt, replay = await prepare_boss_command(db, session, req, kind=kind, skip=True)
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    _clear_active_ai_control_prompt(session)
    start = {}
    if kind == 'legendary':
        from services.combat_legendary_turn_boundary_service import finish_legendary_turn_boundary
        start = await finish_legendary_turn_boundary(db, session, combat, req.window_id)
    over = bool(start.get('combat_over'))
    revision = int(session.combat_revision or 0) + 1
    snapshot = None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=set())
    if snapshot:
        snapshot["combat_revision"] = revision
    response = {"success": True, "action": f"{kind}_action_skip", "window_id": req.window_id,
        "combat_id": req.combat_id, "combat_revision": revision,
        "narration": f"{kind.title()} Action skipped.", "combat": snapshot,
        "legendary_action_prompt": None, "lair_action_prompt": None, **start}
    remember_combat_response(session, key=boss_command_key(req, kind), combat_id=req.combat_id,
        actor_id=prompt.get("actor_id") or prompt.get("source_id"),
        payload=boss_command_payload(req, kind=kind, skip=True), response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(**response), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
