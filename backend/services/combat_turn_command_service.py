"""Admission and receipts for actions bound to an existing combat turn.

Call inside gameplay_session_lock. A replay is authorized against the recorded
actor before checking the current turn's pending work; it never advances that work.
"""
from fastapi import HTTPException
from sqlalchemy import select

from api.deps import assert_can_act, assert_session_access
from models import Character, CombatState
from services.character_control_service import is_ai_controlled
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_command_service import (
    assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite,
    combat_receipt, replay_combat_response, remember_combat_response,
)
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.combat_death_save_service import turn_token


def turn_command_payload(req, kind):
    return {"kind": kind, **req.model_dump()}


def turn_command_key(req):
    return f"turn-command:{req.combat_id}:{req.request_id}"


async def prepare_turn_command(db, session, req, *, user_id, kind, allow_ai=False):
    await assert_session_access(session, user_id, db)
    record = combat_receipt(session, turn_command_key(req))
    if record is not None:
        actor = await db.get(Character, record.actor_character_id)
        if allow_ai and (actor is None or is_ai_controlled(session, actor)):
            from api.combat._shared import _assert_ai_combat_driver
            await _assert_ai_combat_driver(db, session, user_id)
        else:
            if actor is None:
                raise HTTPException(403, "原行动角色已不存在，无法重取回合结果")
            await assert_can_act(session, user_id, record.actor_character_id, db,
                                 require_current_turn=False, allow_incapacitated=True)
        from services.enemy_return_feather_fall_service import require_waiting_ally_return

        key = turn_command_key(req)
        response = replay_combat_response(record, turn_command_payload(req, kind))
        await require_waiting_ally_return(db, session, key, response)
        return None, response
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
                             .order_by(CombatState.created_at.desc()))
    if not session.combat_active or combat is None or str(combat.id) != req.combat_id:
        raise HTTPException(409, "行动所属战斗已经变化，请刷新战斗状态")
    if not combat.turn_order or not 0 <= (combat.current_turn_index or 0) < len(combat.turn_order):
        raise HTTPException(409, "当前战斗缺少有效回合，请刷新战斗状态")
    current = combat.turn_order[combat.current_turn_index or 0]
    if not isinstance(current, dict) or not current.get("character_id"):
        raise HTTPException(409, "当前战斗缺少有效行动者，请刷新战斗状态")
    if req.expected_turn_token != turn_token(combat):
        raise HTTPException(409, "Turn command token is stale; refresh combat state")
    assert_no_pending_boss_window(session)
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db, combat)
    return combat, None


def remember_turn_command(session, req, *, kind, actor_id, response):
    response.update(combat_id=req.combat_id, request_id=req.request_id,
                    combat_revision=int(session.combat_revision or 0) + 1)
    remember_combat_response(session, key=turn_command_key(req), combat_id=req.combat_id,
                             actor_id=actor_id, payload=turn_command_payload(req, kind), response=response)
