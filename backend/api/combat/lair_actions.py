"""Combat Lair Action endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from api.combat._shared import (
    _project_combat_event_for_user,
    _assert_ai_combat_driver,
    _broadcast_combat,
    _build_combat_snapshot,
    _clear_active_ai_control_prompt,
)
from api.combat.legendary_actions import _resolve_legendary_action_effect
from api.deps import assert_session_access, get_session_or_404, get_user_id
from database import get_db
from models import GameLog
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.combat_legendary_action_service import find_lair_action
from services.combat_service import CombatService
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_command_service import remember_combat_response
from services.combat_boss_command_service import (
    BossWindowRequest, prepare_boss_command, skip_boss_window, boss_command_key, boss_command_payload,
)
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


class LairActionRequest(BossWindowRequest):
    source_id: str | None = None
    action_id: str | None = None
    target_id: str | None = None
    target_ids: list[str] | None = None


@router.post("/combat/{session_id}/lair-action", response_model=CombatActionResult)
async def use_lair_action(
    session_id: str,
    req: LairActionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Resolve a round-start Lair Action window once per combat round."""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)
    combat, window, replay = await prepare_boss_command(db, session, req, kind="lair")
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)

    round_number = int(combat.round_number or 1)
    state = dict(session.game_state or {})
    if int(state.get("lair_action_used_round", 0) or 0) == round_number:
        raise HTTPException(400, "Lair Action has already been used this round")

    enemies = list(state.get("enemies") or [])
    found = find_lair_action(
        state,
        enemies,
        source_id=window.get("source_id") or window["actor_id"],
        action_id=window["selected_action_id"],
    )
    if not found:
        raise HTTPException(404, "Lair Action not found")

    source = found["source"]
    action = found["action"]
    source_id = str(source.get("id") or req.source_id or "lair")
    target_ids = window["selected_target_ids"]
    state["lair_action_used_round"] = round_number
    state["enemies"] = enemies
    session.game_state = state
    flag_modified(session, "game_state")

    from api.combat.legendary_actions import _is_attack_legendary_action, _is_save_legendary_action
    from services.combat_damage_origin_service import capture_enemy_attack_origin
    if _is_attack_legendary_action(action) and not _is_save_legendary_action(action):
        action = capture_enemy_attack_origin(source, action)
    spent = {'action': action, 'round_number': round_number}
    from services.combat_boss_save_damage_service import begin as begin_boss_save_damage
    saved_damage = await begin_boss_save_damage(db, session=session, combat=combat,
        req=req, actor=source, spent=spent, target_ids=target_ids, kind='lair', user_id=user_id)
    if saved_damage is not None:
        return saved_damage
    from services.combat_legendary_continuation_service import prepare_legendary_attack, track_legendary_effect
    effect = await prepare_legendary_attack(db, session=session, combat=combat, actor=source,
        req=req, spent=spent, target_ids=target_ids, kind='lair')
    if effect is None:
        effect = await _resolve_legendary_action_effect(
            db,
            session=session,
            session_id=session_id,
            combat=combat,
            actor=source,
            enemies=enemies,
            action=action,
            target_id=target_ids[0] if target_ids else None,
            target_ids=target_ids,
            boss_command={'kind': 'lair', 'request': req.model_dump(), 'spent': spent,
                'source_id': source_id, 'source': source},
        )
    await track_legendary_effect(db, combat, source_id, effect)
    return await _finish_lair_action(db, session=session, combat=combat, req=req,
        actor=source, spent=spent, effect=effect, user_id=user_id,
        waiting_for_shield=bool(effect['response'].get('pending_counterspell')))


async def _finish_lair_action(db, *, session, combat, req, actor, spent, effect, user_id,
        defer_returns=False, waiting_for_shield=False):
    """Publish the saved round's action without paying the round resource again."""
    session_id = str(session.id)
    action = spent['action']
    source_id = str(actor['id'])
    source_name = str(actor.get('name') or 'Lair')
    action_name = str(action.get('name') or 'Lair Action')
    description = str(action.get('description') or action.get('effect') or '').strip()
    round_number = spent['round_number']

    flag_modified(session, "game_state")
    _clear_active_ai_control_prompt(session)
    combat_over, outcome = False, None
    if not waiting_for_shield:
        combat_over, outcome = await check_and_cleanup_combat_outcome(db, session=session,
            session_id=session_id, enemies=list((session.game_state or {}).get("enemies", [])),
            check_combat_over=CombatService.check_combat_over)

    narration = _build_lair_action_narration(
        source_name=source_name,
        action_name=action_name,
        description=description,
        effect=effect,
    )
    target_state = effect.get("target_state")
    dice_result = {
        "type": "lair_action",
        "source_id": source_id,
        "source_name": source_name,
        "actor_id": source_id,
        "actor_name": source_name,
        "action_id": action.get("id"),
        "action_name": action_name,
        "round_number": round_number,
        "description": description,
        **effect.get("dice_result", {}),
    }
    if effect.get("target_id"):
        dice_result["target_id"] = effect["target_id"]
        dice_result["target_name"] = effect.get("target_name")

    if not waiting_for_shield:
        db.add(GameLog(
            session_id=session_id,
            role="system",
            content=narration,
            log_type="combat",
            dice_result=dice_result,
        ))
    if effect.get("concentration_log"):
        db.add(effect["concentration_log"])
    for concentration_log in effect.get("concentration_logs") or []:
        if concentration_log and concentration_log is not effect.get("concentration_log"):
            db.add(concentration_log)

    combat_snapshot = await _build_combat_snapshot(db, session, combat, viewer_character_id=set()) if not combat_over else None
    revision = combat_revision_after_commit(db, session)
    if combat_snapshot:
        combat_snapshot["combat_revision"] = revision
    response = {
        "success": True,
        "action": "lair_action",
        "actor_id": source_id,
        "actor_name": source_name,
        "source_id": source_id,
        "source_name": source_name,
        "round_number": round_number,
        "target_id": effect.get("target_id"),
        "target_name": effect.get("target_name"),
        "hp_before": effect.get("hp_before"),
        "target_new_hp": effect.get("target_new_hp"),
        "narration": narration,
        "log_msg": narration,
        "dice_result": dice_result,
        "special_action": dice_result,
        "target_state": target_state,
        "combat": combat_snapshot,
        "combat_over": combat_over, "outcome": outcome,
        "lair_action": dice_result,
    }
    response.update(effect.get("response", {}))
    response.update(window_id=req.window_id, combat_id=req.combat_id, combat_revision=revision)
    if not (defer_returns or waiting_for_shield):
        from services.combat_banishment_return_boss_service import begin_boss_return
        response = await begin_boss_return(db, session=session, combat=combat, req=req,
            kind='lair', actor_id=source_id, response=response)
    combat_over, outcome, combat_snapshot = response['combat_over'], response['outcome'], response['combat']
    dice_result, target_state = response['dice_result'], response['target_state']
    remember_combat_response(session, key=boss_command_key(req, "lair"), combat_id=req.combat_id,
        actor_id=source_id, payload=boss_command_payload(req, kind="lair", skip=False), response=response)
    await commit_revisioned(db, session, session_changed=bool(combat_over or waiting_for_shield), combat_changed=True)
    await db.refresh(session)

    response_fields = response
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            combat=combat_snapshot,
            combat_over=combat_over, outcome=outcome,
            actor_id=source_id,
            actor_name=source_name,
            narration=narration,
            action="lair_action",
            lair_action=dice_result,
            target_id=effect.get("target_id"),
            target_name=effect.get("target_name"),
            target_new_hp=effect.get("target_new_hp"),
            target_state=target_state,
            player_targeted=response_fields.get("player_targeted", False),
            player_can_react=response_fields.get("player_can_react", False),
            reaction_prompt=response_fields.get("reaction_prompt"),
            save=response_fields.get("save"),
            damage=response_fields.get("damage"),
            total_damage=response_fields.get("total_damage"),
            damage_roll=response_fields.get("damage_roll"),
            damage_type=response_fields.get("damage_type"),
            target_results=response_fields.get("target_results") or [],
            aoe_results=response_fields.get("aoe_results") or [],
            concentration_check=response_fields.get("concentration_check"),
            concentration_checks=response_fields.get("concentration_checks") or [],
            concentration_effect_updates=response_fields.get("concentration_effect_updates") or [],
            dice_result=dice_result,
            special_action=dice_result,
            **{key: response_fields[key] for key in ('pending_defense', 'pending_damage', 'pending_counterspell',
                'reaction_effect') if key in response_fields},
            **({name: response.get(name) for name in ('return_boss', 'banishment_return',
                'pending_save', 'awaiting_attack', 'awaiting_reaction')} if response.get('return_boss') else
                {key: response_fields[key] for key in ('pending_save', 'awaiting_reaction') if key in response_fields}),
        ),
        db=db,
    )

    return await _project_combat_event_for_user(db, session, user_id, response)


@router.post("/combat/{session_id}/lair-action/skip", response_model=CombatActionResult)
async def skip_lair_action(
    session_id: str,
    req: BossWindowRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)
    return await skip_boss_window(db, session, req, kind="lair", user_id=user_id)


def _build_lair_action_narration(
    *,
    source_name: str,
    action_name: str,
    description: str,
    effect: dict,
) -> str:
    base = f"{source_name} uses Lair Action: {action_name}."
    resolution = effect.get("response", {}).get("resolution")
    if resolution == "save":
        target_results = effect.get("response", {}).get("target_results") or []
        if len(target_results) > 1:
            failed = int(effect.get("response", {}).get("save_failed_count", 0) or 0)
            saved = int(effect.get("response", {}).get("save_succeeded_count", 0) or 0)
            damage = effect.get("response", {}).get("total_damage", 0)
            damage_type = effect.get("response", {}).get("damage_type") or "damage"
            names = _target_summary(target_results)
            return (
                f"{base} {len(target_results)} targets affected ({failed} failed, "
                f"{saved} succeeded saves): {names}. Total damage {damage} {damage_type}."
            )
        save = effect.get("response", {}).get("save") or {}
        target_name = effect.get("target_name") or "target"
        outcome = "succeeds" if save.get("success") else "fails"
        damage = effect.get("response", {}).get("total_damage", 0)
        damage_type = effect.get("response", {}).get("damage_type") or "damage"
        return (
            f"{base} {target_name} {outcome} the {save.get('ability', 'save')} save "
            f"(DC{save.get('dc')}, total {save.get('total')}) and takes {damage} {damage_type} damage."
        )
    if resolution == "attack":
        attack = effect.get("response", {}).get("attack") or {}
        target_name = effect.get("target_name") or "target"
        compare = f"{attack.get('attack_total')} vs AC{attack.get('target_ac')}"
        if effect.get("response", {}).get("awaiting_reaction"):
            return f"{base} {source_name} hits {target_name} ({compare}); awaiting the defender’s reaction before damage."
        if attack.get("hit"):
            damage = effect.get("response", {}).get("total_damage", 0)
            damage_type = effect.get("response", {}).get("damage_type") or "damage"
            return f"{base} {source_name} hits {target_name} ({compare}) for {damage} {damage_type} damage."
        return f"{base} {source_name} misses {target_name} ({compare})."
    return f"{base} {description}".strip()


def _target_summary(target_results: list[dict[str, Any]]) -> str:
    names = [
        str(result.get("target_name") or result.get("target_id") or "target")
        for result in target_results
    ]
    if len(names) <= 3:
        return ", ".join(names)
    return f"{', '.join(names[:3])}, and {len(names) - 3} more"
