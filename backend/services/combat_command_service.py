"""Persist combat results in the same transaction as their mechanical effects.

Call under gameplay_session_lock. Full responses are bounded; compact tombstones
retain spent request identities so an evicted response can never execute again.
"""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException

from schemas.gameplay import CombatCommandReceipt
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def combat_command_fingerprint(payload: dict) -> str:
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def combat_receipt(session, key: str) -> CombatCommandReceipt | None:
    return read_gameplay_state(session).adjudication.combat_commands.get(key)


def replay_combat_response(record: CombatCommandReceipt, payload: dict) -> dict:
    if record.fingerprint != combat_command_fingerprint(payload):
        raise HTTPException(409, "同一战斗请求 ID 不能用于不同的行动")
    if record.response is None:
        raise HTTPException(409, "该行动已结算，详细回执已过期；请刷新战斗状态")
    return deepcopy(record.response)


def remember_combat_response(session, *, key: str, combat_id: str, actor_id: str, payload: dict, response: dict) -> None:
    state = read_gameplay_state(session)
    records = state.adjudication.combat_commands
    records[key] = CombatCommandReceipt(combat_id=str(combat_id), actor_character_id=str(actor_id),
                                        fingerprint=combat_command_fingerprint(payload), response=deepcopy(response))
    full = [record for record in records.values() if record.response is not None]
    for old in full[:-64]:
        old.response = None
    write_gameplay_state(session, state)


def assert_no_pending_attack(combat) -> None:
    for turn_state in (combat.turn_states or {}).values():
        pending = (turn_state or {}).get("pending_attack") or {}
        if pending.get("maneuver_prompt"):
            raise HTTPException(409, "请先完成本次攻击的战技选择")
        if pending.get("hit"):
            raise HTTPException(409, "请先完成已命中的攻击伤害结算")


def assert_no_pending_spell(combat) -> None:
    if any((state or {}).get("pending_spell") for state in (combat.turn_states or {}).values()):
        raise HTTPException(409, "请先完成待处理法术及其豁免选择")


def assert_no_pending_smite(combat) -> None:
    for state in (combat.turn_states or {}).values():
        pending = (state or {}).get("pending_smite")
        if isinstance(pending, dict) and not pending.get("used"):
            raise HTTPException(409, "请先选择使用或放弃本次命中的神圣斩击")


async def replay_for_current_operator(db, session, user_id, key, payload):
    from api.deps import assert_can_act
    record = combat_receipt(session, key)
    if record is None:
        return None
    await assert_can_act(session, user_id, record.actor_character_id, db,
                         require_current_turn=False, allow_incapacitated=True)
    from api.combat._shared import _project_combat_event_for_user
    response = replay_combat_response(record, payload)
    return await _project_combat_event_for_user(db, session, user_id, response)
