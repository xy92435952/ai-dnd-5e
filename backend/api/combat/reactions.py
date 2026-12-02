"""
api.combat.reactions — 反应类能力（盾击 / 迅闪 / 不意防御 / 地狱诅咒）

从原 combat.py (单体 5368 行) 按功能域拆出，逻辑未改动。
"""
import uuid
import random
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from sqlalchemy.orm.attributes import flag_modified

from database import get_db
from models import Character, Session, GameLog, CombatState, Module
from api.deps import (
    get_session_or_404, entity_snapshot, serialize_combat,
    get_user_id, assert_can_act,
    assert_character_in_session, assert_session_access,
    broadcast_to_session, current_turn_user_id,
)
from services.combat_service import CombatService
from services.spell_service import spell_service
from services.dnd_rules import roll_dice, _normalize_class
from services.combat_narrator import narrate_action, narrate_batch
from services.combat_reaction_service import (
    apply_absorb_elements_state,
    require_absorb_elements_damage,
    calculate_cutting_words_damage_prevention,
    calculate_cutting_words_prevention,
    calculate_shield_prevention,
    calculate_uncanny_dodge_prevention,
    choose_counterspell_slot,
    CuttingWordsError,
    resolve_counterspell_eligibility,
    resolve_counterspell_result,
    restore_prevented_damage,
    spend_cutting_words_resource,
)
from services.bardic_inspiration_service import BardicInspirationError
from services.combat_bardic_spell_save_reaction_service import (
    BARDIC_SPELL_SAVE_REACTION_TYPE,
    PENDING_BARDIC_SPELL_SAVE_REACTION_KEY,
)
from services.combat_pending_spell_service import find_pending_spell
from services.combat_spell_confirm_service import confirm_pending_spell, spell_actor_class
from services.combat_spell_resolution_service import CombatSpellResolutionError
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_ai_spell_models import ai_spell_slot_key
from services.combat_ai_spell_service import consume_ai_spell_slot, consume_named_spell_slot
from services.enemy_reaction_slot_service import record_enemy_spell_slot
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_reaction
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_incoming_attack_service import settle_incoming_hit
from services.character_roster import CharacterRoster
from services.state_revision_service import atomic_combat_batch, commit_revisioned
from services.combat_reaction_command_service import require_reaction_trigger, reaction_command_payload
from services.combat_command_service import remember_combat_response, replay_for_current_operator, assert_no_pending_spell, assert_no_pending_attack, assert_no_pending_smite
from services.combat_spell_application_service import roll_server_bardic_spell_save
from services.combat_spell_save_phase_service import SpellSavePending
from services.combat_spell_hit_reaction_service import SpellHitPending

from api.combat._shared import (
    _DEFAULT_TS, svc, _assert_expected_turn_token,
    _get_ts, _save_ts, _reset_ts,
    _broadcast_combat, _calc_entity_turn_limits, _project_combat_event_for_user,
    _project_ai_control_prompts_for_user,
    _chebyshev_dist, _check_attack_range, _ai_move_toward,
    _has_adjacent_enemy, _has_ally_adjacent_to,
    _do_concentration_check, _tick_conditions_char, _tick_conditions_enemy,
    _chebyshev, _resolve_opportunity_attacks,
)
from api.combat.ai_turn_utils import advance_ai_turn, build_deferred_lair_action_prompt
from api.combat.schemas import (
    MoveRequest, ConditionRequest, CombatActionRequest, DeathSaveRequest,
    SmiteRequest, ClassFeatureRequest, ReactionRequest, GrappleShoveRequest,
    AttackRollRequest, DamageRollRequest, SpellRequest, SpellRollRequest,
    SpellConfirmRequest, ManeuverRequest,
)
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post('/combat/{session_id}/reaction-move-preview')
async def reaction_move_preview(session_id: str, req: ReactionRequest,
        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await assert_can_act(session, user_id, req.character_id, db, require_current_turn=False, allow_incapacitated=True)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    if not combat or not session.combat_active:
        raise HTTPException(409, '战斗已经结束。')
    actor = await db.get(Character, req.character_id)
    if not actor:
        raise HTTPException(404, '移动角色不存在。')
    await assert_character_in_session(actor, session, db)
    from services.combat_maneuvering_service import preview_maneuver_movement
    return await preview_maneuver_movement(db, session=session, combat=combat, character=actor, req=req)


def _actor_snapshot_for_attack_reaction(player, pending_reaction: dict):
    if not pending_reaction or pending_reaction.get("trigger") != "incoming_attack":
        return player
    hp_before = pending_reaction.get("target_hp_before_damage")
    if not isinstance(hp_before, int):
        hp_before = getattr(player, "hp_current", 0)
    return {
        "hp_current": hp_before,
        "death_saves": None,
        "conditions": pending_reaction.get(
            "target_conditions_before_damage",
            getattr(player, "conditions", None) or [],
        ),
    }


def _has_pending_attack_reaction(ts: dict) -> bool:
    return (ts.get("pending_attack_reaction") or {}).get("trigger") == "incoming_attack"


def _has_pending_spell_reaction(ts: dict) -> bool:
    return (ts.get("pending_spell_reaction") or {}).get("trigger") == "spell_cast"


def _has_pending_bardic_spell_save_reaction(ts: dict) -> bool:
    return (
        ts.get(PENDING_BARDIC_SPELL_SAVE_REACTION_KEY) or {}
    ).get("trigger") == "spell_save"


def _extract_spell_save_bardic(response_dice_result: dict | None) -> dict | None:
    save_result = (response_dice_result or {}).get("save_result")
    if isinstance(save_result, dict) and save_result.get("bardic_inspiration"):
        return save_result["bardic_inspiration"]
    target_state = (response_dice_result or {}).get("target_state")
    if isinstance(target_state, dict):
        save = target_state.get("save")
        if isinstance(save, dict) and save.get("bardic_inspiration"):
            return save["bardic_inspiration"]
    return None


async def _resolve_bardic_spell_save_reaction(
    *,
    session_id: str,
    req: ReactionRequest,
    db: AsyncSession,
    session: Session,
    combat: CombatState,
    player: Character,
    player_id: str,
    ts: dict,
    user_id: str | None,
    use_bardic_inspiration: bool,
) -> dict:
    pending_reaction = ts.get(PENDING_BARDIC_SPELL_SAVE_REACTION_KEY) or {}
    if pending_reaction.get("trigger") != "spell_save":
        raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")
    if not req.pending_spell_id or req.pending_spell_id != pending_reaction.get("pending_spell_id"):
        raise HTTPException(409, "豁免选择不属于当前待处理法术，请刷新")
    if req.target_id and str(req.target_id) != str(pending_reaction.get("target_id")):
        raise HTTPException(400, "Bardic spell-save reaction target mismatch.")

    caster_entity_id, pending = find_pending_spell(
        dict(combat.turn_states or {}),
        pending_reaction.get("pending_spell_id"),
    )
    if not pending:
        ts.pop(PENDING_BARDIC_SPELL_SAVE_REACTION_KEY, None)
        _save_ts(combat, player_id, ts)
        await db.commit()
        raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")
    if str(caster_entity_id) != str(pending_reaction.get("caster_id")):
        raise HTTPException(400, "Bardic spell-save reaction caster mismatch.")
    if pending.get("combat_id") and pending["combat_id"] != str(combat.id):
        raise HTTPException(409, "待处理法术不属于当前战斗")
    _assert_expected_turn_token(combat, pending.get("turn_token"), detail_prefix="Spell save decision")

    caster = await db.get(Character, caster_entity_id)
    if not caster:
        raise HTTPException(404, "Spell caster not found")
    await assert_character_in_session(caster, session, db)

    from services.combat_spell_reference_service import saved_spell_name
    from services.combat_blight_cast_service import saved_blight_cast
    blight_cast = saved_blight_cast(pending)
    spell_name = saved_spell_name(pending,
        snapshot=blight_cast['spell'] if blight_cast else (pending.get('save_resolution') or pending.get('hit_resolution') or {}).get('spell'))
    spell = blight_cast['spell'] if blight_cast else spell_service.get(spell_name)
    if not spell:
        raise HTTPException(400, f"Unknown spell: {spell_name}")

    confirmation_payload = pending.get('confirmation_payload')
    save_origin = {'source': 'spell_confirm', 'pending_spell_id': req.pending_spell_id,
        'receipt_key': f'spell-confirm:{req.pending_spell_id}', 'payload': confirmation_payload,
        'bardic_receipt': {'key': f'spell-reaction:{req.pending_spell_id}:{player_id}',
            'actor_id': str(player_id), 'payload': spell_reaction_payload(req), 'used': use_bardic_inspiration}
        } if isinstance(confirmation_payload, dict) else None
    from services.combat_area_spell_continuation_service import (
        bind_area_shield_after_choices, require_area_ready_confirmed_receipts,
    )
    require_area_ready_confirmed_receipts(session, combat, str(caster_entity_id), pending, save_origin)
    ts.pop(PENDING_BARDIC_SPELL_SAVE_REACTION_KEY, None)
    _save_ts(combat, player_id, ts)
    try:
        from services.rule_support_service import spell_admission_error
        bardic_roll = None if spell_admission_error(spell_name, spell) else await roll_server_bardic_spell_save(db, target_ids=pending.get("target_ids") or [],
            spell=spell, use_bardic_inspiration=use_bardic_inspiration, bardic_target_id=str(player_id))
        confirmed = await confirm_pending_spell(
            db,
            session_id=session_id,
            combat_obj=combat,
            caster=caster,
            caster_entity_id=caster_entity_id,
            pending=pending,
            spell=spell,
            state=session.game_state or {},
            enemies=list((session.game_state or {}).get("enemies", [])),
            damage_values=None,
            session=session,
            use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_roll,
            bardic_target_id=str(player_id) if use_bardic_inspiration else None,
            spell_service_obj=spell_service,
            check_combat_outcome_func=check_and_cleanup_combat_outcome,
            save_origin=save_origin,
        )
    except (SpellSavePending, SpellHitPending) as waiting:
        from services.combat_confirmed_spell_response_service import build_waiting_spell_response
        from services.combat_spell_save_decision_service import remember_bardic_spell_response
        caster_response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=waiting.prompt)
        remember_combat_response(session, key=save_origin['receipt_key'], combat_id=str(combat.id),
            actor_id=str(caster_entity_id), payload=save_origin['payload'], response=caster_response)
        response = await remember_bardic_spell_response(db, session=session, combat=combat, origin=save_origin,
            caster_response=caster_response, prompt=waiting.prompt)
        bind_area_shield_after_choices(session, combat, waiting.prompt, [save_origin['bardic_receipt']])
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        await _broadcast_combat(session, combat, event, db=db)
        from services.combat_area_spell_continuation_service import area_ready_shield_binder
        if area_ready_shield_binder(waiting.prompt):
            return await _project_combat_event_for_user(db, session, user_id, response)
        return response
    except CombatSpellResolutionError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except BardicInspirationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    vivid = None if confirmed.cancelled else await narrate_action(
        actor_name=caster.name,
        actor_class=spell_actor_class(caster),
        target_name=confirmed.spell_target,
        action_type="spell",
        spell_name=spell_name,
        damage=confirmed.damage,
        heal_amount=confirmed.heal,
        damage_type=spell.get("damage_type", ""),
    )
    narration = vivid if vivid else confirmed.narration
    response_narration = narration
    if confirmed.wild_magic_narration_append:
        response_narration += f"\n\n{confirmed.wild_magic_narration_append}"

    db.add(GameLog(
        session_id=session_id,
        role="player" if caster.is_player else f"companion_{caster.name}",
        content=narration,
        log_type="combat",
        dice_result=confirmed.log_dice_result,
    ))
    for concentration_log in confirmed.concentration_logs:
        db.add(concentration_log)
    for wild_magic_log in confirmed.wild_magic_logs:
        db.add(wild_magic_log)

    ts = _get_ts(combat, player_id)
    response_dice_result = dict(confirmed.log_dice_result or {})
    response_dice_result.setdefault("total", confirmed.damage or confirmed.heal or 0)
    bardic = _extract_spell_save_bardic(response_dice_result)
    reaction_effect = {
        "spell_name": spell_name,
        "pending_spell_id": pending_reaction.get("pending_spell_id"),
        "target_id": str(player_id),
        "target_name": player.name,
        "used_bardic_inspiration": bool(use_bardic_inspiration),
    }
    if bardic:
        reaction_effect["bardic_inspiration"] = bardic
        reaction_effect["class_resources"] = player.class_resources or {}

    response_payload = {
        "combat_id": str(combat.id),
        "combat_revision": int(session.combat_revision or 0) + 1,
        "action": "spell",
        "reaction_type": BARDIC_SPELL_SAVE_REACTION_TYPE,
        "reaction_effect": reaction_effect,
        "narration": response_narration,
        "damage": confirmed.damage,
        "heal": confirmed.heal,
        "target_id": confirmed.target_id,
        "target_new_hp": confirmed.target_new_hp,
        "target_state": confirmed.target_state,
        "actor_state": confirmed.caster_state,
        "caster_state": confirmed.caster_state,
        "class_resources": (
            confirmed.target_state.get("class_resources")
            if isinstance(confirmed.target_state, dict)
            else None
        ),
        "spell_resource": confirmed.spell_resource,
        "aoe_results": confirmed.aoe_results,
        "resurrection_results": confirmed.resurrection_results,
        "concentration_effect_updates": confirmed.concentration_effect_updates,
        "remaining_slots": confirmed.remaining_slots,
        "dice_detail": confirmed.dice_detail,
        "dice_result": response_dice_result,
        "log_dice_result": response_dice_result,
        "turn_state": ts,
        "_turn_state_owner_id": str(player_id),
        "caster_turn_state": confirmed.turn_state,
        "_caster_turn_state_owner_id": str(caster_entity_id),
        "is_concentration": confirmed.is_concentration,
        "is_aoe": confirmed.is_aoe,
        "concentration_check": confirmed.concentration_check,
        "concentration_checks": confirmed.concentration_checks,
        "combat_over": confirmed.combat_over,
        "outcome": confirmed.outcome,
        "wild_magic_surge": confirmed.wild_magic_surge,
        "wild_magic_check": confirmed.wild_magic_check,
    }

    caster_response = {**response_payload, "turn_state": confirmed.turn_state,
        "class_resources": (confirmed.caster_state or {}).get("class_resources")}
    for field in ("reaction_type", "reaction_effect", "caster_turn_state",
                  "_caster_turn_state_owner_id", "_turn_state_owner_id"):
        caster_response.pop(field, None)
    from services.combat_banishment_return_spell_service import begin_spell_return, spell_return_fields
    caster_response, _ = await begin_spell_return(db, session=session, combat=combat, caster=caster,
        origin=save_origin, response=caster_response, event=None)
    event_updates = {}
    if caster_response.get('return_spell'):
        event_updates = {**spell_return_fields(caster_response), **{key: caster_response.get(key)
            for key in ('actor_state', 'caster_state', 'target_state', 'target_new_hp', 'aoe_results', 'resurrection_results', 'remaining_slots',
                'concentration_effect_updates')}}
        response_payload.update(event_updates, caster_turn_state=caster_response['turn_state'],
            remaining_slots=dict(player.spell_slots or {}))
    remember_combat_response(session, key=f"spell-reaction:{req.pending_spell_id}:{player_id}",
        combat_id=str(combat.id), actor_id=player_id, payload=spell_reaction_payload(req), response=response_payload)
    confirmation_payload = pending.get("confirmation_payload")
    if confirmation_payload:
        # The caster may reconnect after another player answered. Its original
        # confirm request now returns the final result rather than a stale wait.
        remember_combat_response(session, key=f"spell-confirm:{req.pending_spell_id}",
            combat_id=str(combat.id), actor_id=caster_entity_id, payload=confirmation_payload, response=caster_response)

    await commit_revisioned(
        db,
        session,
        session_changed=bool(caster_response.get('combat_over')),
        combat_changed=True,
    )
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=str(caster_entity_id),
            actor_name=caster.name,
            narration=response_narration,
            action="spell",
            reaction_type=BARDIC_SPELL_SAVE_REACTION_TYPE,
            reaction_effect=reaction_effect,
            target_id=confirmed.target_id,
            target_new_hp=confirmed.target_new_hp,
            target_state=confirmed.target_state,
            actor_state=confirmed.caster_state,
            caster_state=confirmed.caster_state,
            concentration_effect_updates=confirmed.concentration_effect_updates,
            resurrection_results=confirmed.resurrection_results,
            damage=confirmed.damage,
            heal=confirmed.heal,
            dice_result=response_dice_result,
            spell_result=response_dice_result,
            aoe_results=confirmed.aoe_results,
            remaining_slots=confirmed.remaining_slots,
            spell_resource=confirmed.spell_resource,
            concentration_check=confirmed.concentration_check,
            concentration_checks=confirmed.concentration_checks,
            wild_magic_surge=confirmed.wild_magic_surge,
            wild_magic_check=confirmed.wild_magic_check,
            combat_over=confirmed.combat_over,
            outcome=confirmed.outcome,
        ).model_copy(update=event_updates),
        db=db,
    )

    return await _project_ai_control_prompts_for_user(db, session, user_id, response_payload)


def spell_reaction_payload(req):
    return reaction_command_payload(req, spell_save=True)


@router.post("/combat/{session_id}/reaction", response_model=CombatActionResult)
async def use_reaction(
    session_id: str, req: ReactionRequest,
    db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id),
):
    """Resolve a saved combat reaction or saving throw and continue its interrupted action."""
    from services.combat_active_protection_service import finish_active_protection
    from services.combat_active_miss_service import finish_active_miss
    from services.combat_active_after_damage_service import finish_active_after_damage
    from services.combat_riposte_protection_service import finish_riposte_protection
    from services.combat_ray_aftermath_service import finish_ray_aftermath
    async def resolve_with_ray(session_id, req, db, user_id):
        return await finish_ray_aftermath(db, session_id=session_id, req=req, user_id=user_id,
            resolve_reaction=_use_reaction, resolve_other=_use_reaction)
    async def resolve_with_riposte(session_id, req, db, user_id):
        return await finish_riposte_protection(session_id, req, db, user_id, resolve_reaction=resolve_with_ray)
    async def resolve_with_protection(session_id, req, db, user_id):
        return await finish_active_protection(db, session_id=session_id, req=req,
            user_id=user_id, resolve_reaction=resolve_with_riposte)
    async def resolve_with_miss(session_id, req, db, user_id):
        return await finish_active_miss(db, session_id=session_id, req=req,
            user_id=user_id, resolve_reaction=resolve_with_protection)
    async def resolve_with_damage(session_id, req, db, user_id):
        return await finish_active_after_damage(db, session_id=session_id, req=req,
            user_id=user_id, resolve_reaction=_use_reaction, resolve_other=resolve_with_miss)
    from services.combat_banishment_return_boss_service import finish_boss_return_reaction
    return await finish_boss_return_reaction(db, session_id=session_id, req=req,
        user_id=user_id, resolve_reaction=resolve_with_damage)


async def _resolve_recharge_reaction(db, session, combat, player, req, incoming, user_id, *, control_prompt=None):
    from api.combat.ai_turn import _broadcast_ai_turn_result
    from services.combat_move_continuation_service import public_move_state
    from services.combat_recharge_receipt_service import refresh_recharge_result, remember_recharge_choice
    from services.combat_recharge_sequence_service import get_recharge_frame

    frame = get_recharge_frame(combat)
    try:
        with atomic_combat_batch(db):
            if control_prompt:
                from services.combat_hazard_control_save_service import resolve_hazard_control_save
                result = await resolve_hazard_control_save(db, session=session, combat=combat, character=player,
                    req=req, prompt=control_prompt, user_id=user_id)
            elif incoming.get('recharge_absorb'):
                from services.combat_recharge_absorb_service import resolve
                result = await resolve(db, session, combat, player, req, incoming)
            elif incoming.get('recharge_fall'):
                from services.combat_recharge_feather_fall_counterspell_service import resolve_recharge_fall
                result = await resolve_recharge_fall(db, session, combat, player, req, incoming)
            else:
                from services.combat_indomitable_decision_service import resolve_indomitable_decision
                result = await resolve_indomitable_decision(
                    db, session=session, combat=combat, character=player, req=req, user_id=user_id)
            effect = result.pop('reaction_effect', None)
            result.pop('reaction_type', None)
            result = await refresh_recharge_result(db, session, combat, frame, result)
            response = {**result, 'reaction_type': req.reaction_type, 'reaction_resolved': True,
                'pending_reaction_id': req.pending_reaction_id, 'reaction_effect': effect,
                'remaining_slots': dict(player.spell_slots or {}),
                'turn_state': public_move_state(_get_ts(combat, player.id))}
            response = await remember_recharge_choice(db, session, combat, frame, player.id, req, response)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    except BaseException:
        await db.rollback()
        raise
    await _broadcast_ai_turn_result(session, None if result.get('combat_over') else combat, db, result)
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)


async def _use_reaction(
    session_id: str,
    req: ReactionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
    *, active_after_damage=False, ray_after_damage=False,
):
    """
    Player uses reaction during enemy turn.
    reaction_type: "shield" | "counterspell" | "decline" | "uncanny_dodge" | "hellish_rebuke" | "absorb_elements"
    Called by frontend when an enemy attack or spell cast offers a reaction prompt.
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    reaction_payload = reaction_command_payload(req)
    receipt_key = f"reaction:{req.pending_reaction_id}"
    if not req.pending_spell_id:
        from services.combat_weapon_dice_choice_service import refresh_active_choice_response

        replay = await replay_for_current_operator(db, session, user_id, receipt_key, reaction_payload,
            refresh_response=refresh_active_choice_response)
        if replay is not None:
            return replay
    if req.pending_spell_id:
        if not req.character_id:
            raise HTTPException(422, "豁免选择必须指定角色")
        replay = await replay_for_current_operator(db, session, user_id,
            f"spell-reaction:{req.pending_spell_id}:{req.character_id}", spell_reaction_payload(req))
        if replay is not None:
            return replay
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")

    player_id = req.character_id
    await assert_can_act(
        session,
        user_id,
        player_id,
        db,
        require_current_turn=False,
        allow_incapacitated=True,
    )

    player = await db.get(Character, player_id)
    if not player:
        raise HTTPException(404, "玩家角色不存在")

    await assert_character_in_session(player, session, db)
    ts = _get_ts(combat, player_id)
    from services.combat_control_damage_choice_service import KIND as CONTROL_DAMAGE_SAVE, KEYS as CONTROL_DAMAGE_CHOICES
    for key in CONTROL_DAMAGE_CHOICES.values():
        prompt = ts.get(key) or {}
        choice = prompt.get('continuation') or {}
        if choice.get('kind') != CONTROL_DAMAGE_SAVE:
            continue
        if choice.get('source') == 'missile_spell_damage':
            from services.combat_magic_missile_continuation_service import resolve_missile_control_save
            resolve_control_save = resolve_missile_control_save
        elif choice.get('source') == 'single_spell_damage':
            from services.combat_single_spell_service import resolve_single_control_save
            resolve_control_save = resolve_single_control_save
        elif choice.get('source') == 'ray_spell_damage':
            from services.combat_ray_concentration_service import resolve_ray_control_save
            resolve_control_save = resolve_ray_control_save
        elif choice.get('source') == 'hazard_damage':
            source = (choice.get('hazard_parent') or {}).get('source')
            if source == 'boss_fall_damage':
                from services.combat_boss_save_damage_service import resolve_reaction
                return await resolve_reaction(db, session, combat, player, req, {}, user_id, control_prompt=prompt)
            if source == 'ai_recharge_fall':
                return await _resolve_recharge_reaction(db, session, combat, player, req, {}, user_id,
                    control_prompt=prompt)
            from services.combat_hazard_control_save_service import resolve_hazard_control_save
            resolve_control_save = resolve_hazard_control_save
        elif choice.get('source') == 'opportunity_damage':
            from services.combat_opportunity_control_save_service import resolve_opportunity_control_save
            resolve_control_save = resolve_opportunity_control_save
        elif choice.get('source') == 'ai_weapon_damage':
            from services.combat_ai_weapon_control_save_service import resolve_weapon_control_save
            resolve_control_save = resolve_weapon_control_save
        elif choice.get('source') in {'area_spell_damage', 'acid_spell_damage'}:
            from services.combat_shared_spell_damage_service import resolve_shared_control_save
            resolve_control_save = resolve_shared_control_save
        else:
            continue
        return await resolve_control_save(
            db, session=session, combat=combat, character=player, req=req, prompt=prompt, user_id=user_id)
    if req.feather_fall_target_ids is not None:
        fall_prompt = ts.get('pending_attack_reaction') or {}
        if (fall_prompt.get('trigger') != 'fall_damage' or not fall_prompt.get('_combat_fall_event')
                or (not fall_prompt.get('boss_fall_group')
                    and req.feather_fall_target_ids != [fall_prompt.get('target_id')])):
            raise HTTPException(409, '所选目标不属于当前坠落事件，请刷新。')
    if (ts.get('pending_spell_reaction') or {}).get('instant_spell_id'):
        from services.instant_counterspell_service import resolve
        return await resolve(db, session, combat, player, req, user_id=user_id)
    if (ts.get('pending_spell_reaction') or {}).get('long_casting_id'):
        from services.long_casting_counterspell_service import resolve_long_counterspell
        return await resolve_long_counterspell(db, session, combat, player, req, user_id=user_id)
    if ts.get('pending_temporary_hp_choice') or req.reaction_type == 'temporary_hp_replace':
        from services.combat_temporary_hp_choice_service import accept_temporary_hp_choice
        decision = accept_temporary_hp_choice(combat, player, req)
        if decision['origin'].get('source') == 'ready_spell':
            from services.combat_ready_spell_temporary_hp_service import resume_ready_temporary_hp_choice
            response = await resume_ready_temporary_hp_choice(db, session=session, combat=combat,
                character=player, req=req, decision=decision)
        else:
            from services.combat_spell_temporary_hp_service import resolve_spell_temporary_hp_choice
            response = await resolve_spell_temporary_hp_choice(db, session=session, combat=combat,
                character=player, req=req, decision=decision)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if ts.get('pending_rally_choice') or req.reaction_type == 'rally_replace':
        from services.combat_rally_choice_service import resolve_rally_choice
        return await resolve_rally_choice(db, session=session, combat=combat, character=player, req=req)
    if ts.get('pending_weapon_dice'):
        if ts['pending_weapon_dice'].get('weapon_dice_parent'):
            from services.combat_reaction_weapon_dice_service import resolve_reaction_weapon_dice
            return await resolve_reaction_weapon_dice(db, session, combat, player, req)
        from services.combat_weapon_dice_choice_service import resolve_active_choice
        response = await resolve_active_choice(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if (ts.get('pending_attack_reaction') or {}).get('trigger') == 'area_shared_damage':
        from services.combat_area_cutting_words_service import resolve_area_shared_damage
        response = await resolve_area_shared_damage(db, session=session, combat=combat,
            character=player, req=req, user_id=user_id)
        return await _project_combat_event_for_user(db, session, user_id, response)
    if (ts.get('pending_attack_reaction') or {}).get('trigger') == 'ray_target_choice':
        from services.combat_ray_target_service import resolve_ray_target_choice
        response = await resolve_ray_target_choice(db, session=session, combat=combat,
            character=player, req=req, user_id=user_id)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    incoming = ts.get('pending_attack_reaction') or {}
    if incoming.get('trigger') == 'fall_damage' and incoming.get('_combat_fall_event'):
        if incoming.get('boss_fall'):
            from services.combat_boss_save_damage_service import resolve_reaction
            return await resolve_reaction(db, session, combat, player, req, incoming, user_id)
        if incoming.get('recharge_fall'):
            return await _resolve_recharge_reaction(db, session, combat, player, req, incoming, user_id)
        if incoming.get('arcane_charge_fall_owner_id'):
            from services.arcane_charge_feather_fall_counterspell_service import resolve_charge_fall
            response = await resolve_charge_fall(db, session, combat, player, req, incoming)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        if incoming.get('return_fall_event_id'):
            from services.combat_banishment_return_fall_reaction_service import resolve_return_fall
            response = await resolve_return_fall(db, session, combat, player, req, incoming)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        if incoming.get('linked_pushing_fall'):
            from services.combat_linked_pushing_fall_service import resolve_linked_pushing_fall
            return await resolve_linked_pushing_fall(db, session=session, combat=combat, caster=player,
                req=req, pending=incoming)
        if incoming.get('area_push_fall'):
            from services.combat_area_push_fall_service import resolve_area_push_fall
            return await resolve_area_push_fall(db, session=session, combat=combat, caster=player,
                req=req, pending=incoming)
        if incoming.get('reaction_move_fall'):
            from services.combat_reaction_move_fall_service import resolve_reaction_move_fall
            return await resolve_reaction_move_fall(db, session=session, combat=combat,
                caster=player, req=req, pending=incoming)
        if incoming.get('shove_fall_owner_id'):
            from services.combat_shove_fall_service import resolve_shove_fall
            response = await resolve_shove_fall(db, session, combat, player, req, incoming)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        if incoming.get('active_aftermath_owner_id'):
            from services.combat_pushing_fall_service import resolve_pushing_fall
            response = await resolve_pushing_fall(db, session, combat, player, req, incoming)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        from services.combat_fall_move_service import resolve_move_fall
        return await resolve_move_fall(db, session, combat, player, req, incoming)
    recharge_save = ((ts.get('pending_indomitable') or {}).get('continuation') or {}).get('source')
    if incoming.get('boss_save_absorb') or recharge_save in {'boss_save_damage', 'boss_fall_damage'}:
        from services.combat_boss_save_damage_service import resolve_reaction
        return await resolve_reaction(db, session, combat, player, req, incoming, user_id)
    if incoming.get('recharge_absorb') or recharge_save in {'ai_recharge_damage', 'ai_recharge_fall'}:
        return await _resolve_recharge_reaction(db, session, combat, player, req, incoming, user_id)
    if incoming.get('trigger') == 'hazard_absorb':
        from services.combat_hazard_absorb_service import resolve_hazard_absorption
        response = await resolve_hazard_absorption(db, session=session, combat=combat,
            character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if req.automatic_reaction:
        from services.combat_ai_reaction_policy_service import require_automatic_riposte
        await require_automatic_riposte(db, session, combat, player, req, ts.get('pending_riposte'))
    from services.combat_reaction_spell_timing_service import SPELL_REACTIONS, require_reaction_spell_timing, record_reaction_spell
    from services.combat_incoming_attack_service import incoming_attack_absent
    cancel_incoming = await incoming_attack_absent(db, session, player, ts.get('pending_attack_reaction') or {}, combat=combat)
    from services.combat_rebuke_absence_service import rebuke_trigger_absent
    cancel_rebuke = await rebuke_trigger_absent(db, session, player, ts.get('pending_attack_reaction') or {})
    cancel_reaction = cancel_incoming or cancel_rebuke
    if req.reaction_type in SPELL_REACTIONS and not cancel_reaction:
        require_reaction_spell_timing(combat, player_id, ts)
        from services.combat_reaction_component_service import REACTION_COMPONENT_SPELLS, require_reaction_components
        if req.reaction_type in REACTION_COMPONENT_SPELLS:
            from services.spell_component_service import session_component_others
            require_reaction_components(player, req.reaction_type, metamagic=req.metamagic, session=session,
                others=await session_component_others(db, session), spell_resource=req.absorb_elements_source)
    if ((ts.get('pending_indomitable') or {}).get('continuation') or {}).get('source') in {'active_attack', 'pushing'}:
        from services.combat_indomitable_decision_service import resolve_indomitable_decision
        return await resolve_indomitable_decision(db, session=session, combat=combat, character=player, req=req, user_id=user_id)
    if (ts.get('pending_attack_reaction') or {}).get('active_damage_owner_id'):
        from services.combat_active_damage_service import resolve_active_damage
        response = await resolve_active_damage(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if (ts.get('pending_attack_reaction') or {}).get('active_aftermath_owner_id'):
        from services.combat_active_retaliation_service import resolve_active_retaliation
        response = await resolve_active_retaliation(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if (ts.get('pending_attack_reaction') or {}).get('ready_spell_hit_owner_id'):
        from services.combat_ready_spell_hit_service import resolve_ready_spell_hit
        response = await resolve_ready_spell_hit(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if (ts.get('pending_attack_reaction') or {}).get('ai_spell_hit_owner_id'):
        from services.combat_ai_spell_hit_service import resolve_ai_spell_hit
        response = await resolve_ai_spell_hit(db, session=session, combat=combat, character=player, req=req, user_id=user_id)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if (ts.get('pending_attack_reaction') or {}).get('spell_hit_owner_id'):
        from services.combat_spell_hit_reaction_service import resolve_spell_hit
        response = await resolve_spell_hit(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    from services.combat_turn_start_effect_service import waiting_confusion_hit

    if incoming.get('confusion_damage') or (incoming.get('resolution_stage') == 'before_hit_confirmation'
            and waiting_confusion_hit(combat, {'pending_reaction_id': req.pending_reaction_id})):
        from services.combat_confusion_shield_service import resolve_confusion_defense

        response = await resolve_confusion_defense(db, session, combat, player, req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if incoming.get('resolution_stage') == 'before_hit_confirmation':
        if incoming.get('movement_hit_confirmation'):
            from services.combat_ready_hit_maneuver_service import resolve_ready_hit_confirmation
            response = await resolve_ready_hit_confirmation(db, session=session, combat=combat, character=player, req=req)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        from services.combat_active_hit_service import resolve_active_hit
        response = await resolve_active_hit(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if ts.get('pending_opportunity_trigger') or req.reaction_type == 'opportunity_attack':
        from services.combat_opportunity_trigger_service import resolve_opportunity_trigger
        return await resolve_opportunity_trigger(db, session=session, combat=combat, character=player, req=req)
    if ts.get('pending_movement_maneuver'):
        from services.combat_movement_precision_service import resolve_movement_precision
        return await resolve_movement_precision(db, session=session, combat=combat, character=player, req=req)
    if ts.get('pending_ready_trigger') or req.reaction_type in {'ready_attack', 'ready_spell', 'ready_move'}:
        from services.combat_dodge_ready_service import is_dodge_ready_prompt, resolve_dodge_ready
        from services.combat_ready_trigger_service import resolve_ready_trigger

        if is_dodge_ready_prompt(ts.get('pending_ready_trigger')):
            with atomic_combat_batch(db):
                response = await resolve_dodge_ready(db, session, combat, player, req, svc)
                remember_combat_response(session, key=receipt_key, combat_id=str(combat.id),
                    actor_id=str(player.id), payload=reaction_payload, response=response)
            await commit_revisioned(db, session, session_changed=False, combat_changed=True)
            await _broadcast_combat(session, combat, CombatUpdate(actor_id=str(player.id),
                actor_name=player.name, narration=response['narration'], action='reaction',
                ready_action_results=response['ready_action_results'], ai_turn_resumable=response.get('ai_turn_resumable')), db=db)
            return await _project_combat_event_for_user(db, session, user_id, response)
        return await resolve_ready_trigger(db, session=session, combat=combat, character=player, req=req)
    if ts.get('pending_protection') or req.reaction_type == 'protection':
        from services.combat_protection_service import resolve_protection
        response = await resolve_protection(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if ts.get('pending_commanders_attack') or req.reaction_type in {'commanders_melee', 'commanders_ranged'}:
        from services.combat_commanders_service import resolve_commanders_attack
        return await resolve_commanders_attack(db, session=session, combat=combat, character=player, req=req)
    if ts.get('pending_riposte') or req.reaction_type == 'riposte':
        from services.combat_riposte_service import resolve_riposte
        response = await resolve_riposte(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if ts.get('pending_reaction_save') or req.reaction_type == 'bardic_reaction_save':
        from services.combat_reaction_spell_save_service import resolve_reaction_save_choice
        response = await resolve_reaction_save_choice(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if ts.get('pending_maneuver_move') or req.reaction_type == 'maneuver_move':
        from services.combat_maneuvering_service import resolve_maneuver_movement
        result = await resolve_maneuver_movement(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, result)
    if any(state.get('pending_maneuver_move') for state in (combat.turn_states or {}).values()):
        raise HTTPException(409, '请等待受益角色完成机动攻击的移动选择。')
    assert_no_pending_smite(combat)
    if (ts.get('pending_attack') or {}).get('maneuver_prompt') or req.reaction_type in {'maneuvering_attack', 'precision_attack', 'sweeping_attack', 'distracting_attack', 'trip_attack', 'goading_attack', 'menacing_attack', 'pushing_attack', 'disarm_attack'}:
        from services.combat_precision_attack_service import resolve_precision_attack
        response = await resolve_precision_attack(db, session=session, combat=combat, character=player, req=req)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)
    if ts.get('pending_maneuver_save') or req.reaction_type == 'bardic_maneuver_save':
        from services.combat_maneuver_save_service import resolve_maneuver_bardic_choice
        return await resolve_maneuver_bardic_choice(db, session=session, combat=combat, character=player, req=req)
    if ((ts.get('pending_indomitable') or {}).get('continuation') or {}).get('kind') == 'maneuver_save':
        from services.combat_indomitable_decision_service import resolve_indomitable_decision
        return await resolve_indomitable_decision(db, session=session, combat=combat, character=player, req=req, user_id=user_id)
    from services.combat_area_push_continuation_service import resolving_area_push_child, allows_area_push_defense
    area_push_child = resolving_area_push_child(combat, req) or await allows_area_push_defense(db, session, combat, ts, req)
    from services.combat_pushing_move_continuation_service import resolving_pushing_child
    from services.movement_defense_counterspell_service import allows_paid_pushing_attack
    from services.movement_rebuke_counterspell_service import allows_paid_pushing_rebuke
    if (not active_after_damage and not ray_after_damage and not resolving_pushing_child(combat, req)
            and not area_push_child
            and not await allows_paid_pushing_attack(db, session, combat, ts, req)
            and not await allows_paid_pushing_rebuke(db, session, combat, ts, req)):
        assert_no_pending_attack(combat)
    bardic_continuation = (ts.get('pending_bardic_spell_save_reaction') or {}).get('continuation') or {}
    if bardic_continuation.get('kind') == 'spell_save' and bardic_continuation.get('choice') == 'bardic':
        from services.combat_ready_bardic_save_service import resolve_spell_bardic_save
        return await resolve_spell_bardic_save(db, session=session, combat=combat, character=player, req=req, user_id=user_id)
    if ts.get('pending_indomitable') or req.reaction_type == 'indomitable':
        from services.combat_indomitable_decision_service import resolve_indomitable_decision
        return await resolve_indomitable_decision(db, session=session, combat=combat, character=player, req=req, user_id=user_id)
    pending_reaction = ts.get("pending_attack_reaction") or {}
    pending_spell_reaction = ts.get("pending_spell_reaction") or {}
    pending_bardic_spell_save_reaction = ts.get(PENDING_BARDIC_SPELL_SAVE_REACTION_KEY) or {}
    if req.reaction_type in {'shield','counterspell','hellish_rebuke','absorb_elements','feather_fall'} and not cancel_reaction:
        from services.metamagic_service import tune_spell
        tune_spell(player, {})
    is_bardic_spell_save = req.reaction_type == BARDIC_SPELL_SAVE_REACTION_TYPE
    is_bardic_spell_save_decline = (
        req.reaction_type == "decline"
        and pending_bardic_spell_save_reaction.get("trigger") == "spell_save"
    )
    if req.pending_spell_id and not (is_bardic_spell_save or is_bardic_spell_save_decline):
        raise HTTPException(409, "未找到该法术的待处理豁免选择")
    is_legacy_counterspell_decline = False
    if not (is_bardic_spell_save or is_bardic_spell_save_decline):
        if not ray_after_damage and not area_push_child:
            assert_no_pending_spell(combat)
        if req.reaction_type != "decline" and not cancel_reaction:
            try:
                validate_can_take_reaction(player if req.reaction_type == "hellish_rebuke"
                    else _actor_snapshot_for_attack_reaction(player, pending_reaction))
            except CombatActionRuleError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc
        bound_reaction, bound_target_id = require_reaction_trigger(combat, player_id, req, ts)
        req.target_id = bound_target_id
        is_legacy_counterspell_decline = (
            req.reaction_type == 'decline'
            and bound_reaction is pending_spell_reaction
            and pending_spell_reaction.get('trigger') == 'spell_cast'
            and not pending_reaction
        )
        if cancel_incoming and req.reaction_type not in {'decline', 'shield', 'parry', 'uncanny_dodge',
                'absorb_elements', 'cutting_words', 'cutting_words_damage'}:
            raise HTTPException(409, '所选反应不属于当前已中断的攻击。')
        if (cancel_incoming and pending_reaction.get('damage_source') == 'hellish_rebuke'
                and req.reaction_type not in {'decline', 'absorb_elements', 'cutting_words_damage'}):
            raise HTTPException(409, '所选反应不属于当前已中断的斥责伤害。')

    if ts.get("reaction_used") and not (
        cancel_reaction or is_bardic_spell_save or is_bardic_spell_save_decline or is_legacy_counterspell_decline
        or ((active_after_damage or ray_after_damage) and req.reaction_type == 'decline')
    ):
        raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")

    p_class = _normalize_class(player.char_class)
    p_level = player.level
    derived = player.derived or {}
    attack_reaction_types = {
        "parry",
        "shield",
        "uncanny_dodge",
        "hellish_rebuke",
        "absorb_elements",
        "cutting_words",
        "cutting_words_damage",
    }
    if req.reaction_type in attack_reaction_types and not _has_pending_attack_reaction(ts):
        raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")
    if req.reaction_type == "counterspell" and not _has_pending_spell_reaction(ts):
        raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")
    if is_bardic_spell_save and not _has_pending_bardic_spell_save_reaction(ts):
        raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")

    state = session.game_state or {}
    enemies = list(state.get("enemies", []))
    narration = ""
    reaction_effect = {}
    reaction_target_name = ""
    damaged_enemy_state = None
    settled_incoming = None
    next_prompt = None
    advance_result = {}
    combat_over, outcome = False, None
    lair_action_prompt = None
    legendary_action_prompt = None

    if is_bardic_spell_save or is_bardic_spell_save_decline:
        return await _resolve_bardic_spell_save_reaction(
            session_id=session_id,
            req=req,
            db=db,
            session=session,
            combat=combat,
            player=player,
            player_id=player_id,
            ts=ts,
            user_id=user_id,
            use_bardic_inspiration=is_bardic_spell_save,
        )

    if req.reaction_type == "decline" or cancel_reaction:
        if not pending_reaction and not pending_spell_reaction:
            raise HTTPException(409, "反应已经结束，请使用原触发事件的选择取回回执")
        if pending_reaction and pending_reaction.get("resolution_stage") != "before_damage":
            lair_action_prompt = await build_deferred_lair_action_prompt(
                combat,
                session,
                db,
                combat.turn_order or [],
                pending_reaction.get("deferred_lair_action"),
            )
            if lair_action_prompt:
                legendary_action_prompt = None
        if pending_spell_reaction:
            ts["resume_spell_reaction"] = pending_spell_reaction
            ts.pop("pending_spell_reaction", None)
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)
        if cancel_rebuke:
            narration = '地狱斥责的参与者已离场，反应机会结束；此前伤害保留，未发动斥责或消耗反应、法术位。'
            reaction_effect = {'type': 'reaction', 'reaction_type': 'hellish_rebuke', 'cancelled': True,
                'cancellation_reason': 'participant_absent', 'cast_not_started': True, 'damage_dealt': 0}
            db.add(GameLog(session_id=session_id, role='system', content=narration, log_type='combat',
                dice_result=reaction_effect))
        if pending_reaction.get("resolution_stage") == "before_damage":
            settled_incoming = await settle_incoming_hit(db, session, combat, player, pending_reaction,
                continuation_origin={'key': receipt_key, 'payload': reaction_payload})
            next_prompt = settled_incoming.pop("reaction_prompt", None)
            ts = _get_ts(combat, player_id)
            enemies = list((session.game_state or {}).get("enemies", []))
            if not next_prompt:
                combat_over, outcome = await check_and_cleanup_combat_outcome(db, session=session,
                    session_id=session_id, enemies=enemies, check_combat_over=svc.check_combat_over)
                if not combat_over:
                    lair_action_prompt = await build_deferred_lair_action_prompt(combat, session, db,
                        combat.turn_order or [], pending_reaction.get('deferred_lair_action'))
                    if lair_action_prompt:
                        legendary_action_prompt = None
            narration = f"{player.name} 放弃本次防御反应，承受 {settled_incoming['damage']} 点伤害。"
            if settled_incoming.get('cancelled'):
                narration = ('地狱斥责的参与者已离场，未结算伤害取消；保留已付反应、法术位，未消耗减伤资源。'
                    if pending_reaction.get('damage_source') == 'hellish_rebuke' else
                    '攻击者或目标已离场，本次未结算的攻击取消；未消耗防御反应或资源。')
            db.add(GameLog(session_id=session_id, role="system", content=narration, log_type="combat",
                dice_result={"type": "incoming_attack", **settled_incoming}))
        response = {
            "action": "reaction_declined",
            "pending_save": bool(ts.get('pending_indomitable')), "reaction_prompt": next_prompt,
            "pending_reaction_id": req.pending_reaction_id,
            "combat_id": str(combat.id),
            "combat_revision": int(session.combat_revision or 0) + 1,
            "reaction_type": req.reaction_type,
            "narration": narration,
            "turn_state": ts,
            "target_state": settled_incoming["target_state"] if settled_incoming else None,
            "actor_state": settled_incoming["target_state"] if settled_incoming else None,
            "reaction_effect": {"incoming_attack": settled_incoming} if settled_incoming else reaction_effect or None,
            "combat_over": combat_over,
            "outcome": outcome,
            "lair_action_prompt": lair_action_prompt,
            "legendary_action_prompt": legendary_action_prompt,
        }
        if cancel_rebuke:
            response.update(actor_state=build_character_target_state(player), remaining_slots=dict(player.spell_slots or {}),
                dice_result=reaction_effect)
        from services.ai_agathys_absorb_parent_service import (
            agathys_wait_fields, bind_paid_agathys_parent, refresh_paid_agathys_after_hit,
        )
        from services.combat_banishment_return_ai_service import tag_ai_return_reaction
        from services.combat_ai_weapon_control_save_service import bind_weapon_save_wait
        weapon_save_wait = bind_weapon_save_wait(session, combat, settled_incoming, next_prompt, response)
        response.update(agathys_wait_fields(next_prompt))
        await tag_ai_return_reaction(db, session, combat, pending_reaction, response)
        remember_combat_response(session, key=receipt_key, combat_id=str(combat.id), actor_id=player_id,
                                 payload=reaction_payload, response=response)
        if settled_incoming:
            bind_paid_agathys_parent(session, combat, next_prompt, settled=settled_incoming,
                continuation_origin={'key': receipt_key, 'payload': reaction_payload})
        elif pending_reaction.get('resolution_stage') == 'after_damage':
            refresh_paid_agathys_after_hit(session, combat, pending_reaction, player_id, response)
        await commit_revisioned(db, session, session_changed=bool(combat_over), combat_changed=True)
        await _broadcast_combat(
            session,
            combat,
            CombatUpdate(
                actor_id=str(player_id),
                actor_name=player.name,
                action="reaction_declined", reaction_prompt=next_prompt,
                reaction_type=req.reaction_type,
                target_id=req.target_id,
                narration=narration,
                reaction_effect=response.get('reaction_effect'), dice_result=response.get('dice_result'),
                target_state=settled_incoming["target_state"] if settled_incoming else None,
                actor_state=settled_incoming["target_state"] if settled_incoming else None,
                combat_over=combat_over,
                outcome=outcome,
                lair_action_prompt=lair_action_prompt,
                legendary_action_prompt=legendary_action_prompt,
                pending_after_damage=weapon_save_wait, **agathys_wait_fields(next_prompt),
            ),
            db=db,
        )
        return await _project_ai_control_prompts_for_user(db, session, user_id, response)

    if req.reaction_type in {'shield', 'absorb_elements'} and not active_after_damage and not ray_after_damage:
        from services.defense_counterspell_service import stage, supports
        if supports(pending_reaction, combat):
            response, event = await stage(db, session, combat, player, req, pending_reaction, reaction_payload)
            await commit_revisioned(db, session, session_changed=True, combat_changed=True)
            await _broadcast_combat(session, combat, event, db=db)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)

    if req.reaction_type == "shield":
        # Shield spends the chosen slot; its AC bonus does not scale with level.
        from services.combat_reaction_service import character_knows_shield
        if req.shield_source is None and not character_knows_shield(player):
            raise HTTPException(400, "你没有学会「护盾术」")
        from services.combat_reaction_service import apply_shield_spell
        shield_slot = apply_shield_spell(player, combat, slot_level=req.spell_slot_level,
            shield_source=req.shield_source, metamagic=req.metamagic, session=session)
        record_reaction_spell(combat, player_id, ts)

        old_ac = derived.get("ac", 10)
        new_ac = old_ac + 5
        shield_result = calculate_shield_prevention(pending_reaction)
        hp_result = restore_prevented_damage(
            player,
            pending_reaction,
            shield_result["damage_prevented"],
        )
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)

        narration = f"🛡️ {player.name} 用反应施放「护盾术」！AC {old_ac} → {new_ac}（持续至下回合）"
        if hp_result["hp_restored"] > 0:
            narration += f" 护盾让 {shield_result['blocked_attacks']} 次攻击落空，恢复 {hp_result['hp_restored']} 点已结算伤害。"
        reaction_effect = {
            "ac_bonus": 5,
            "new_ac": new_ac,
            **shield_slot,
            **shield_result,
            **hp_result,
        }

    elif req.reaction_type == 'parry':
        from services.combat_parry_service import resolve_parry
        reaction_effect = resolve_parry(player, pending_reaction)
        ts['reaction_used'] = True
        ts.pop('pending_attack_reaction', None)
        _save_ts(combat, player_id, ts)
        details = reaction_effect['parry']
        reaction_target_name = pending_reaction.get('attacker_name') or '攻击者'
        narration = (f"{player.name}使用招架：优势骰{details['total']}{details['dex_modifier']:+d}，"
            f"本次伤害由{reaction_effect['damage_before_reaction']}降为{reaction_effect['damage_after_reaction']}。")

    elif req.reaction_type == "uncanny_dodge":
        # Rogue 5+: halve incoming damage
        if p_class != "Rogue":
            raise HTTPException(400, "只有游荡者可以使用灵巧闪避")
        if p_level < 5:
            raise HTTPException(400, "需要游荡者5级以上才能使用灵巧闪避")

        dodge_result = calculate_uncanny_dodge_prevention(pending_reaction)
        hp_result = restore_prevented_damage(
            player,
            pending_reaction,
            dodge_result["damage_prevented"],
        )
        ts["reaction_used"] = True
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)

        narration = f"⚡ {player.name} 使用「灵巧闪避」！本次受到的伤害减半！"
        if hp_result["hp_restored"] > 0:
            narration += f" 恢复 {hp_result['hp_restored']} 点已结算伤害。"
        reaction_effect = {"damage_halved": True, **dodge_result, **hp_result}

    elif req.reaction_type == "absorb_elements":
        absorb_result = require_absorb_elements_damage(pending_reaction, player, req, missing_status=400)

        from services.combat_reaction_component_service import pay_absorb_elements
        from services.spell_component_service import session_component_others
        payment = pay_absorb_elements(player, slot_level=req.spell_slot_level,
            absorb_elements_source=req.absorb_elements_source, metamagic=req.metamagic, session=session,
            component_others=await session_component_others(db, session))
        hp_result = restore_prevented_damage(
            player,
            pending_reaction,
            absorb_result["damage_prevented"],
        )
        absorb_state = apply_absorb_elements_state(
            player,
            absorb_result["damage_type"],
            payment['slot_level'], combat=combat,
        )

        record_reaction_spell(combat, player_id, ts)
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)

        reaction_target_name = pending_reaction.get("attacker_name") or "attacker"
        narration = (
            f"{player.name} uses Absorb Elements, bracing against "
            f"{absorb_result['damage_type']} damage."
        )
        if hp_result["hp_restored"] > 0:
            narration += f" Restored {hp_result['hp_restored']} already-applied damage."
        reaction_effect = {
            **payment,
            **absorb_result,
            **absorb_state,
            **hp_result,
        }

    elif req.reaction_type == "cutting_words":
        try:
            cutting_words = spend_cutting_words_resource(
                player,
                cutting_words_roll=None,
            )
        except CuttingWordsError as exc:
            raise HTTPException(400, str(exc)) from exc

        cutting_result = calculate_cutting_words_prevention(
            pending_reaction,
            cutting_words_roll=cutting_words["roll"],
        )
        hp_result = restore_prevented_damage(
            player,
            pending_reaction,
            cutting_result["damage_prevented"],
        )
        ts["reaction_used"] = True
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)

        reaction_target_name = pending_reaction.get("attacker_name") or "attacker"
        if cutting_result["blocked_attack"]:
            narration = (
                f"{player.name} uses Cutting Words ({cutting_words['die']}={cutting_words['roll']}), "
                f"turning {reaction_target_name}'s attack from "
                f"{cutting_result['attack_total_before']} to {cutting_result['attack_total_after']} "
                f"against AC{cutting_result['target_ac']}."
            )
        else:
            narration = (
                f"{player.name} uses Cutting Words ({cutting_words['die']}={cutting_words['roll']}), "
                f"but {reaction_target_name}'s attack still lands at "
                f"{cutting_result['attack_total_after']} against AC{cutting_result['target_ac']}."
            )
        if hp_result["hp_restored"] > 0:
            narration += f" Restored {hp_result['hp_restored']} already-applied damage."
        reaction_effect = {
            "cutting_words": cutting_words,
            **cutting_result,
            **hp_result,
            "class_resources": player.class_resources or {},
        }

    elif req.reaction_type == "cutting_words_damage":
        try:
            cutting_words = spend_cutting_words_resource(
                player,
                cutting_words_roll=None,
            )
        except CuttingWordsError as exc:
            raise HTTPException(400, str(exc)) from exc

        cutting_result = calculate_cutting_words_damage_prevention(
            pending_reaction,
            cutting_words_roll=cutting_words["roll"],
        )
        hp_result = restore_prevented_damage(
            player,
            pending_reaction,
            cutting_result["damage_prevented"],
        )
        ts["reaction_used"] = True
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)

        reaction_target_name = pending_reaction.get("attacker_name") or "attacker"
        narration = (
            f"{player.name} uses Cutting Words ({cutting_words['die']}={cutting_words['roll']}), "
            f"reducing {reaction_target_name}'s damage roll from "
            f"{cutting_result['damage_roll_before']} to {cutting_result['damage_roll_after']}."
        )
        if hp_result["hp_restored"] > 0:
            narration += f" Restored {hp_result['hp_restored']} already-applied damage."
        reaction_effect = {
            "cutting_words": cutting_words,
            **cutting_result,
            **hp_result,
            "class_resources": player.class_resources or {},
        }

    elif req.reaction_type == "hellish_rebuke":
        from services.hellish_rebuke_service import knows_rebuke, has_infernal_rebuke, choose_rebuke_slot, pay_rebuke, rebuke_save_dc, resolve_paid_enemy_rebuke
        if not knows_rebuke(player) and not has_infernal_rebuke(player):
            raise HTTPException(400, "You have not learned Hellish Rebuke")
        from services.combat_incoming_attack_service import incoming_damage_source
        attacker = await incoming_damage_source(db, session, req.target_id)
        attacker_hp = attacker.get('hp_current', 0) if isinstance(attacker, dict) else getattr(attacker, 'hp_current', 0)
        if not attacker or int(attacker_hp or 0) <= 0 or str(req.target_id) == str(player.id):
            raise HTTPException(400, "Hellish Rebuke requires its living attacker")
        eligibility = resolve_counterspell_eligibility(reactor=player, caster_id=req.target_id,
            combat=combat, caster_conditions=(attacker.get('conditions', []) if isinstance(attacker, dict) else attacker.conditions or []))
        if not eligibility["can_counterspell"]:
            raise HTTPException(400, "Hellish Rebuke requires seeing the attacker within 60 feet")
        choose_rebuke_slot(player, req.spell_slot_level, source=req.rebuke_source)
        if isinstance(attacker, dict):
            from services.rebuke_counterspell_service import stage, supports_incoming
            from services.movement_rebuke_counterspell_service import supports as supports_movement
            from services.ray_rebuke_counterspell_service import supports as supports_ray
            from services.legendary_rebuke_counterspell_service import supports as supports_boss
            from services.ai_return_rebuke_counterspell_service import owns as owns_ai
            if (supports_incoming(pending_reaction, combat) or supports_movement(pending_reaction, combat)
                    or supports_ray(pending_reaction, combat) or supports_boss(pending_reaction, combat)
                    or owns_ai(pending_reaction)):
                response = await stage(db, session, combat, player, attacker, req, pending_reaction, reaction_payload)
                await commit_revisioned(db, session, session_changed=True, combat_changed=True)
                await _broadcast_combat(session, combat, CombatUpdate(**response), db=db)
                return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        if isinstance(attacker, Character):
            from services.combat_reaction_spell_save_service import start_character_rebuke
            from services.movement_rebuke_counterspell_service import supports as supports_movement
            from services.ray_rebuke_counterspell_service import supports as supports_ray
            from services.rebuke_counterspell_service import supports_incoming
            from services.maneuver_rebuke_counterspell_service import supports as supports_maneuver
            staged_rebuke = (supports_movement(pending_reaction, combat) or supports_ray(pending_reaction, combat)
                or supports_incoming(pending_reaction, combat) or supports_maneuver(pending_reaction, combat))
            response = await start_character_rebuke(db, session=session, combat=combat, caster=player,
                target=attacker, req=req, pending=pending_reaction, command_payload=reaction_payload)
            if staged_rebuke:
                await commit_revisioned(db, session, session_changed=True, combat_changed=True)
                await _broadcast_combat(session, combat, CombatUpdate(**response), db=db)
            return await _project_ai_control_prompts_for_user(db, session, user_id, response)
        rebuke_payment = pay_rebuke(player, req.spell_slot_level, source=req.rebuke_source,
            metamagic=req.metamagic, session=session)

        record_reaction_spell(combat, player_id, ts)
        ts.pop("pending_attack_reaction", None)
        _save_ts(combat, player_id, ts)

        reaction_effect, damaged_enemy_state, rebuke_dice, narration = await resolve_paid_enemy_rebuke(
            db, session, player, req.target_id, slot_level=rebuke_payment['slot_level'],
            spell_save_dc=rebuke_save_dc(player, rebuke_payment))
        reaction_effect.update(rebuke_payment)
        reaction_target_name = reaction_effect['target']
        enemies = list((session.game_state or {}).get('enemies', []))

        combat_over, outcome = await check_and_cleanup_combat_outcome(db, session=session,
            session_id=session_id, enemies=enemies, check_combat_over=svc.check_combat_over)

    elif req.reaction_type == "counterspell":
        if req.metamagic is not None:
            raise HTTPException(409, "此旧反制窗口没有精妙选项，请按当前窗口选择。")
        if pending_spell_reaction.get("trigger") != "spell_cast":
            raise HTTPException(400, "No spell is pending Counterspell")
        from services.combat_reaction_command_service import legacy_counterspell_choices

        _, eligibility_error = await legacy_counterspell_choices(db, session, combat, player, pending_spell_reaction)
        if eligibility_error:
            raise HTTPException(400, eligibility_error)
        spell_level = int(pending_spell_reaction.get("spell_level") or 0)
        slot_choice = choose_counterspell_slot(player.spell_slots or {}, spell_level)
        if req.spell_slot_level is not None:
            from services.combat_reaction_service import SLOT_LEVELS
            slot_choice = next(((key, level) for key, level in SLOT_LEVELS.items()
                if level == req.spell_slot_level and level >= 3 and int((player.spell_slots or {}).get(key) or 0) > 0), None)
        if not slot_choice:
            raise HTTPException(400, "No available 3rd-level or higher spell slot")
        slot_key, slot_level = slot_choice

        caster_id = pending_spell_reaction.get("caster_id")

        counter_result = await resolve_counterspell_result(
            db, session, combat, caster=player,
            countered_spell_level=spell_level,
            counterspell_slot_level=slot_level,
            roll_dice_func=roll_dice,
        )
        consume_named_spell_slot(player, slot_key)

        record_reaction_spell(combat, player_id, ts)
        ts.pop("pending_spell_reaction", None)
        if not counter_result["success"]:
            ts["resume_spell_reaction"] = pending_spell_reaction
        else:
            ts.pop("resume_spell_reaction", None)
        _save_ts(combat, player_id, ts)
        if counter_result["success"]:
            for enemy in enemies:
                if str(enemy.get("id")) == str(caster_id):
                    paid = spell_level > 0 and consume_ai_spell_slot(enemy, spell_level)
                    state["enemies"] = enemies
                    session.game_state = dict(state)
                    flag_modified(session, "game_state")
                    if paid:
                        record_enemy_spell_slot(session, enemy, ai_spell_slot_key(spell_level))
                    break
            turn_order = combat.turn_order or []
            if turn_order:
                next_index = ((combat.current_turn_index or 0) + 1) % max(len(turn_order), 1)
                advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index,
                    origin={'key': receipt_key, 'payload': reaction_payload, 'actor_id': player_id})
                lair_action_prompt = advance_result.get("lair_action_prompt")
                legendary_action_prompt = advance_result.get("legendary_action_prompt")
                next_prompt = advance_result.get('reaction_prompt')

        caster_name = pending_spell_reaction.get("caster_name") or "caster"
        spell_name = pending_spell_reaction.get("spell_name") or "spell"
        caster_id = pending_spell_reaction.get("caster_id")
        reaction_target_name = caster_name
        if counter_result["success"]:
            narration = (
                f"{player.name} uses Counterspell and cancels "
                f"{caster_name}'s {spell_name}."
            )
        else:
            narration = (
                f"{player.name} uses Counterspell against {caster_name}'s {spell_name}, "
                f"but the check fails."
            )
        reaction_effect = {
            "spell_cancelled": counter_result["success"],
            "countered_spell": spell_name,
            "countered_spell_level": spell_level,
            "caster_id": caster_id,
            "caster_name": caster_name,
            "slot_used": slot_key,
            "slot_level": slot_level,
            "check": counter_result,
        }

    else:
        raise HTTPException(400, f"未知反应类型：{req.reaction_type}")

    if pending_reaction.get("resolution_stage") == "before_damage":
        settled_incoming = await settle_incoming_hit(db, session, combat, player, pending_reaction,
            damage_prevented=reaction_effect.get("damage_prevented", 0),
            reaction_type=req.reaction_type, continuation_origin={'key': receipt_key, 'payload': reaction_payload},
            hit_blocked=bool(reaction_effect.get("blocked_attacks") or reaction_effect.get("blocked_attack")))
        next_prompt = settled_incoming.pop("reaction_prompt", None)
        reaction_effect["incoming_attack"] = settled_incoming
        enemies = list((session.game_state or {}).get("enemies", []))
        if not next_prompt:
            combat_over, outcome = await check_and_cleanup_combat_outcome(db, session=session,
                session_id=session_id, enemies=enemies, check_combat_over=svc.check_combat_over)

    # LLM vivid narration for reactions
    vivid = await narrate_action(
        actor_name=player.name, actor_class=p_class,
        target_name=reaction_target_name,
        action_type="reaction",
        extra_details=narration,
    )
    if vivid:
        narration = vivid

    if not lair_action_prompt and pending_reaction and not next_prompt:
        lair_action_prompt = await build_deferred_lair_action_prompt(
            combat,
            session,
            db,
            combat.turn_order or [],
            pending_reaction.get("deferred_lair_action"),
        )
        if lair_action_prompt:
            legendary_action_prompt = None

    reaction_result = {
        "type": "reaction",
        "reaction_type": req.reaction_type,
        **reaction_effect,
    }

    db.add(GameLog(
        session_id=session_id, role="player",
        content=narration, log_type="combat",
        dice_result=reaction_result,
    ))
    target_state = build_character_target_state(player)
    if settled_incoming:
        target_state = settled_incoming["target_state"]
    target_state["target_name"] = player.name
    ts = _get_ts(combat, player_id)
    actor_state = target_state
    if damaged_enemy_state:
        target_state = damaged_enemy_state
    # 反应骰子动画
    reaction_dice = None
    if req.reaction_type == 'parry':
        die = reaction_effect['parry']
        reaction_dice = {'faces': die['faces'], 'result': die['total'], 'rolls': die['rolls'],
            'label': '招架优势骰', 'count': 1}
    if req.reaction_type == "hellish_rebuke":
        reaction_dice = rebuke_dice

    if req.reaction_type in {"cutting_words", "cutting_words_damage"}:
        cutting_words = reaction_effect.get("cutting_words") or {}
        try:
            faces = int(str(cutting_words.get("die") or "d6").lstrip("dD"))
        except (TypeError, ValueError):
            faces = 6
        reaction_dice = {
            "faces": faces,
            "result": cutting_words.get("roll"),
            "rolls": [cutting_words.get("roll")],
            "label": "Cutting Words",
            "count": 1,
        }

    response = {
        "action": "reaction",
        "pending_save": bool(ts.get('pending_indomitable')), "reaction_prompt": next_prompt,
        "pending_reaction_id": req.pending_reaction_id,
        "combat_id": str(combat.id),
        "combat_revision": int(session.combat_revision or 0) + 1,
        "reaction_type": req.reaction_type,
        "narration": narration,
        "turn_state": ts,
        "reaction_effect": reaction_effect,
        "target_state": target_state,
        "actor_state": actor_state,
        "combat_over": combat_over,
        "outcome": outcome,
        "remaining_slots": player.spell_slots or {},
        "dice_result": reaction_result,
        "special_action": reaction_result,
        "dice_roll": reaction_dice,
        **advance_result,
        "lair_action_prompt": lair_action_prompt,
        "legendary_action_prompt": legendary_action_prompt,
    }
    from services.ai_agathys_absorb_parent_service import (
        agathys_wait_fields, bind_paid_agathys_parent, refresh_paid_agathys_after_hit,
    )
    from services.combat_banishment_return_ai_service import tag_ai_return_reaction
    from services.combat_ai_weapon_control_save_service import bind_weapon_save_wait
    weapon_save_wait = bind_weapon_save_wait(session, combat, settled_incoming, next_prompt, response)
    response.update(agathys_wait_fields(next_prompt))
    await tag_ai_return_reaction(db, session, combat, pending_reaction, response)
    remember_combat_response(session, key=receipt_key, combat_id=str(combat.id), actor_id=player_id,
                             payload=reaction_payload, response=response)
    if settled_incoming:
        bind_paid_agathys_parent(session, combat, next_prompt, settled=settled_incoming,
            continuation_origin={'key': receipt_key, 'payload': reaction_payload})
    elif pending_reaction.get('resolution_stage') == 'after_damage':
        refresh_paid_agathys_after_hit(session, combat, pending_reaction, player_id, response)
    await commit_revisioned(db, session, session_changed=bool(combat_over), combat_changed=True)
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=str(player_id),
            actor_name=player.name,
            narration=narration,
            action="reaction", reaction_prompt=next_prompt,
            reaction_type=req.reaction_type,
            reaction_effect=reaction_effect,
            target_id=req.target_id,
            target_name=reaction_target_name,
            target_state=target_state,
            actor_state=actor_state,
            combat_over=combat_over,
            outcome=outcome,
            remaining_slots=player.spell_slots or {},
            dice_result=reaction_result,
            special_action=reaction_result,
            lair_action_prompt=lair_action_prompt,
            legendary_action_prompt=legendary_action_prompt,
            pending_after_damage=weapon_save_wait, **agathys_wait_fields(next_prompt),
        ),
        db=db,
    )

    return await _project_ai_control_prompts_for_user(db, session, user_id, response)


# ── 擒抱/推撞 (Grapple/Shove, P1-4) ────────────────────────

