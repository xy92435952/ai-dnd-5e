"""Compatibility action endpoint; every weapon attack uses the shared command flow."""
from contextlib import nullcontext
from hashlib import sha256

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Character, CombatState
from api.deps import assert_can_act, assert_session_access, get_session_or_404, get_user_id
from api.combat._shared import _assert_expected_turn_token, _broadcast_combat, _project_combat_event_for_user, svc
from api.combat.attack_actions import is_wake_action, maybe_handle_pre_attack_action
from api.combat.attack_rolls import attack_roll, damage_roll
from api.combat.schemas import AttackRollRequest, CombatActionRequest, DamageRollRequest
from api.combat.mutation_route import CombatMutationRoute
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.combat_command_service import (
    assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite, combat_receipt,
    replay_for_current_operator, remember_combat_response,
)
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


def basic_action_text(text):
    lowered = text.lower()
    return is_wake_action(text) or any(word in lowered for word in ("闪避", "dodge", "冲刺", "dash", "脱离", "disengage", "协助", "help", "rescue_drag", "release_rescue"))


@router.post("/combat/{session_id}/action", response_model=CombatActionResult)
async def combat_action(session_id: str, req: CombatActionRequest,
                        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    is_offhand = req.is_offhand or "副手" in req.action_text or "offhand" in req.action_text.lower()
    explicit_wake = is_wake_action(req.action_text)
    if explicit_wake:
        if not (req.request_id and req.combat_id and req.expected_turn_token and req.target_id):
            raise HTTPException(422, '唤醒需要请求 ID、战斗 ID、回合令牌和目标，请刷新战斗页面。')
        if req.is_ranged or is_offhand:
            raise HTTPException(400, '唤醒需要一个动作接触目标。')
    basic = not is_offhand and basic_action_text(req.action_text)
    if req.non_lethal and (req.is_ranged or basic):
        raise HTTPException(400, '只有近战攻击可以宣告非致命击倒')
    basic_key = f'basic:{req.request_id}' if basic and req.request_id else None
    if basic_key:
        replay = await replay_for_current_operator(db, session, user_id, basic_key, req.model_dump())
        if replay is not None:
            return replay
    command_id = f"legacy:{sha256(req.request_id.encode()).hexdigest()}" if req.request_id else None
    record = combat_receipt(session, f"attack:{command_id}") if command_id and not basic else None
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id)
                             .order_by(CombatState.created_at.desc()))
    order = combat.turn_order or [] if combat else []
    index = combat.current_turn_index or 0 if combat else 0
    current = order[index] if 0 <= index < len(order) else {}
    actor_id = req.entity_id or (record.actor_character_id if record else current.get("character_id")) or session.player_character_id
    if not basic:
        if not req.request_id or not req.combat_id or not req.expected_turn_token:
            raise HTTPException(422, "攻击需要请求 ID、战斗 ID 和回合令牌，请刷新战斗页面")
        from services.combat_banishment_service import is_banished
        from services.world_entity_reconciliation import enemy_is_combatant
        target_id = req.target_id
        if target_id is None:
            target_id = (record.response or {}).get("dice_result", {}).get("target_id") if record else next((
                enemy.get("id") for enemy in (session.game_state or {}).get("enemies", [])
                if enemy_is_combatant(enemy) and not is_banished(enemy)), None)
        if not target_id:
            raise HTTPException(400, "没有可攻击的目标")
        completed = record and ((not (record.response or {}).get("hit") and not (record.response or {}).get('pending_maneuver') and not (record.response or {}).get('awaiting_attack')) or combat_receipt(
            session, f"damage:{(record.response or {}).get('pending_attack_id')}"))
        with atomic_combat_batch(db):
            attack = await attack_roll(session_id, AttackRollRequest(
                request_id=command_id, combat_id=req.combat_id, expected_turn_token=req.expected_turn_token,
                entity_id=actor_id, target_id=target_id, action_type="ranged" if req.is_ranged else "melee",
                is_offhand=is_offhand, weapon_name=req.weapon_name, non_lethal=req.non_lethal,
            ), db, user_id)
            waiting = bool(attack.get('pending_maneuver') or attack.get('pending_save') or attack.get('awaiting_attack'))
            damage = await damage_roll(session_id, DamageRollRequest(pending_attack_id=attack["pending_attack_id"]), db, user_id) if attack["hit"] and not waiting else {}
        response = {**attack, **damage, "action": "offhand_attack" if is_offhand else "attack",
                "target_id": attack.get('target_id') or attack["dice_result"].get("target_id"),
                "attack_result": attack["dice_result"]["attack"], "damage": damage.get("total_damage", 0),
                "combat_over": damage.get("combat_over", False), "outcome": damage.get("outcome"),
                "narration": damage.get("narration") or attack.get("narration") or "攻击未命中"}
        if not completed and not (record and waiting):
            await commit_revisioned(db, session, session_changed=response["combat_over"], combat_changed=True)
            try:
                await _broadcast_combat(session, combat, CombatUpdate(
                    actor_id=str(actor_id), actor_name=attack["attacker_name"],
                    **{key: response[key] for key in (
                        "action", "narration", "target_id", "target_name", "target_new_hp", "target_state",
                        "attack_result", "damage", "total_damage", "damage_roll", "damage_type", "crit_extra",
                        "sneak_attack", "sneak_attack_damage", "extra_damage_notes", "weapon_resource",
                        "defender_interception", "concentration_check", "combat_over", "outcome",
                        "reaction_effect", "reaction_prompt", "pending_attack_id", "pending_damage", "encounter_result",
                        "pending_save", "pending_defense", "pending_counterspell",
                    ) if key in response}), db=db)
            except Exception:
                pass
        return response

    if not session.combat_active or not combat:
        raise HTTPException(400, "当前不在战斗中")
    if req.combat_id and str(req.combat_id) != str(combat.id):
        raise HTTPException(409,'战斗已改变，请刷新。')
    _assert_expected_turn_token(combat, req.expected_turn_token, detail_prefix="Combat action")
    await assert_can_act(session, user_id, actor_id, db)
    assert_no_pending_boss_window(session)
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db, combat)
    player = await db.get(Character, actor_id)
    if explicit_wake and player is None:
        raise HTTPException(403, '只能用当前控制的角色唤醒生物。')
    # Text declarations already own the commit for all successfully executed steps.
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await maybe_handle_pre_attack_action(
            session_id=session_id, action_text=req.action_text, target_id=req.target_id, db=db,
            session=session, combat=combat, player=player, player_id=actor_id,
            player_name=player.name if player else "你", state=session.game_state or {},
            enemies=list((session.game_state or {}).get("enemies", [])),
        )
        if response and response.get('action') == 'dodge' and player is not None:
            from services.combat_dodge_ready_service import after_dodge

            ready_results = await after_dodge(db, session, combat, player, svc)
            if ready_results:
                response.update(actor_id=str(actor_id), ready_action_results=ready_results)
        if basic_key:
            remember_combat_response(session, key=basic_key, combat_id=str(combat.id), actor_id=str(actor_id),
                payload=req.model_dump(), response=response)
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(actor_id=str(actor_id),
        actor_name=player.name if player else "你", narration=response.get("narration"),
        action=response.get("action"), target_id=response.get("target_id"),
        ready_action_results=response.get("ready_action_results", [])), db=db)
    if response.get('ready_action_results'):
        return await _project_combat_event_for_user(db, session, user_id, response)
    return response
