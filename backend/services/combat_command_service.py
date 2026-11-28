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


def without_closed_move_spell_prompt(response: dict) -> dict:
    """Keep the recorded move outcome without its ended spell decision."""
    if response.get('combat_over') is not True:
        return response
    movement = response.get('movement_result')
    if isinstance(movement, dict):
        closed = without_closed_move_spell_prompt(movement)
        if closed is not movement:
            response = {**response, 'movement_result': closed}
    if (response.get('movement_stop') or {}).get('reason') != 'combat_ended':
        return response
    turn_state = response.get('turn_state')
    if not isinstance(turn_state, dict) or 'pending_spell_reaction' not in turn_state:
        return response
    return {**response, 'turn_state': {key: value for key, value in turn_state.items()
        if key != 'pending_spell_reaction'}}


def replay_combat_response(record: CombatCommandReceipt, payload: dict) -> dict:
    if record.fingerprint != combat_command_fingerprint(payload):
        raise HTTPException(409, "同一战斗请求 ID 不能用于不同的行动")
    if record.response is None:
        raise HTTPException(409, "该行动已结算，详细回执已过期；请刷新战斗状态")
    return deepcopy(without_closed_move_spell_prompt(record.response))


def remember_combat_response(session, *, key: str, combat_id: str, actor_id: str, payload: dict, response: dict,
                             follow_spell_receipt: str | None = None) -> None:
    state = read_gameplay_state(session)
    records = state.adjudication.combat_commands
    # A continuation's final receipt is recent even when its start was old.
    records.pop(key, None)
    records[key] = CombatCommandReceipt(combat_id=str(combat_id), actor_character_id=str(actor_id),
                                        fingerprint=combat_command_fingerprint(payload), response=deepcopy(response),
                                        follow_spell_receipt=follow_spell_receipt)
    activity = state.adjudication.exploration_activity
    pinned = (f'character-command:{activity.character_id}:{activity.request_id}'
              if activity and activity.phase in {'running', 'waiting'} else None)
    pinned_count = int(pinned in records and records[pinned].response is not None)
    full = [record for record_key, record in records.items() if record.response is not None and record_key != pinned]
    for old in full[:-(64 - pinned_count)]:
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
    if any((state or {}).get("pending_spell") or (state or {}).get('pending_ready_cast') or (state or {}).get('pending_defense_cast')
           for state in (combat.turn_states or {}).values()):
        raise HTTPException(409, "请先完成待处理法术及其豁免选择")


def assert_no_pending_smite(combat) -> None:
    for state in (combat.turn_states or {}).values():
        pending = (state or {}).get("pending_smite")
        if isinstance(pending, dict) and not pending.get("used"):
            raise HTTPException(409, "请先选择使用或放弃本次命中的神圣斩击")


async def replay_for_current_operator(db, session, user_id, key, payload, *, refresh_response=None):
    """Authenticate the original request and update its receipt before viewer projection."""
    from api.deps import assert_can_act
    record = combat_receipt(session, key)
    if record is None:
        return None
    await assert_can_act(session, user_id, record.actor_character_id, db,
                         require_current_turn=False, allow_incapacitated=True)
    from api.combat._shared import _project_combat_event_for_user
    response = replay_combat_response(record, payload)
    from services.enemy_return_feather_fall_service import require_waiting_ally_return

    from services.reaction_move_feather_fall_counterspell_service import require_confusion_fall_replay

    await require_waiting_ally_return(db, session, key, response)
    await require_confusion_fall_replay(db, session, record.combat_id, response)
    if key.startswith('move:') or (key.startswith('reaction:') and payload.get('reaction_type') in
            {'pushing_attack', 'opportunity_attack', 'ready_attack'}):
        from services.linked_pushing_feather_fall_counterspell_service import require_waiting_ally_linked_replay

        await require_waiting_ally_linked_replay(db, session, key, response)
    if key.startswith('move:') or (key.startswith('reaction:') and payload.get('reaction_type') == 'ready_spell'):
        from services.enemy_ready_area_feather_fall_service import require_waiting_ready_ally_origin

        await require_waiting_ready_ally_origin(db, session, key, response)
    if key.startswith('move:'):
        from services.enemy_move_feather_fall_service import require_waiting_ally_move

        await require_waiting_ally_move(db, session, key, response)
    if key.startswith('move:') or (key.startswith('reaction:') and payload.get('reaction_type') in
            {'maneuver_move', 'ready_move'}):
        from services.enemy_reaction_move_feather_fall_service import require_waiting_ally_replay

        await require_waiting_ally_replay(db, session, key, response)
    if response.get('pending_movement') and response.get('pending_counterspell'):
        from services.enemy_movement_sweep_absorb_service import require_waiting_replay

        await require_waiting_replay(db, session, key, response)
    if record.follow_spell_receipt:
        from services.instant_counterspell_service import replay_following_spell
        response = await replay_following_spell(db, session, record, response)
    from services.move_feather_fall_counterspell_service import refresh_replayed_move_counter_prompts

    if refresh_response is not None:
        response = await refresh_response(db, session, response)
    refresh_replayed_move_counter_prompts(session, record.combat_id, response)
    return await _project_combat_event_for_user(db, session, user_id, response)
