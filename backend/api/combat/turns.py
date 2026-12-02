"""
api.combat.turns — 明确结束回合

从原 combat.py (单体 5368 行) 按功能域拆出，逻辑未改动。
"""
import uuid
import random
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import model_validator
from sqlalchemy.orm.attributes import flag_modified

from database import get_db
from services.combat_death_save_service import record_turn_start, death_save_due
from models import Character, Session, GameLog, CombatState, Module
from api.deps import (
    get_session_or_404, entity_snapshot, serialize_combat,
    get_user_id, assert_can_act, assert_session_access, broadcast_to_session, current_turn_user_id,
)
from services.combat_service import CombatService
from services.spell_service import spell_service
from services.dnd_rules import roll_dice, _normalize_class, get_incapacitating_reasons
from services.combat_narrator import narrate_action, narrate_batch
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.character_roster import CharacterRoster
from services.combat_turn_start_hazard_service import (
    begin_turn_start_hazard, has_feather_expiration, turn_start_hazard_narration, turn_start_wait_fields,
)
from services.combat_confusion_service import (
    build_confusion_end_save_log,
)
from services.combat_repeat_save_service import (
    build_condition_end_save_log,
)
from services.bardic_inspiration_service import BardicInspirationError
from services.combat_legendary_action_service import (
    build_lair_action_prompt,
    build_legendary_action_prompt,
    should_prompt_lair_action_for_turn_advance,
)
from services.combat_ready_action_service import (
    apply_ready_action_expiry_to_turn_state,
    build_ready_action_expiry,
    build_ready_action_expiry_log,
    clear_expired_ready_spell_concentration_hold,
)
from services.state_revision_service import commit_revisioned

from api.combat._shared import (
    _DEFAULT_TS, svc,
    _get_ts, _save_ts, _reset_ts,
    _broadcast_combat, _calc_entity_turn_limits,
    _assert_ai_combat_driver,
    _combat_turn_token, _get_turn_advance_lock,
    _project_ai_control_prompts_for_user,
    _set_active_ai_control_prompt,
    _chebyshev_dist, _check_attack_range, _ai_move_toward,
    _has_adjacent_enemy, _has_ally_adjacent_to,
    _do_concentration_check, _tick_conditions_char, _tick_conditions_enemy,
    _chebyshev, _resolve_opportunity_attacks,
)
from api.combat.schemas import (
    MoveRequest, ConditionRequest, CombatActionRequest, DeathSaveRequest,
    SmiteRequest, ClassFeatureRequest, ReactionRequest, GrappleShoveRequest,
    AttackRollRequest, DamageRollRequest, SpellRequest, SpellRollRequest,
    SpellConfirmRequest, ManeuverRequest,
)
from schemas.combat_responses import EndTurnResult
from schemas.combat_commands import CombatTurnCommand
from services.combat_turn_command_service import (
    prepare_turn_command, remember_turn_command, turn_command_key, turn_command_payload,
)

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


class EndTurnRequest(CombatTurnCommand):
    use_bardic_inspiration: bool = False
    bardic_inspiration_roll: int | None = None

    @model_validator(mode="after")
    def server_dice_only(self):
        if self.bardic_inspiration_roll is not None:
            raise ValueError("Bardic Inspiration dice are rolled by the server")
        return self


class DelayTurnRequest(CombatTurnCommand):
    after_entity_id: str | None = None


@router.post("/combat/{session_id}/end-turn", response_model=EndTurnResult)
async def end_player_turn(
    session_id: str,
    req: EndTurnRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    玩家明确结束回合。
    - 对当前实体执行条件倒计时
    - 推进 current_turn_index
    - 重置下一实体的回合状态
    """
    session = await get_session_or_404(session_id, db)
    async with _get_turn_advance_lock(session_id):
        return await _end_player_turn_locked(session_id, req, db, user_id, session)


@router.post("/combat/{session_id}/delay-turn", response_model=EndTurnResult)
async def delay_player_turn(
    session_id: str,
    req: DelayTurnRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    session = await get_session_or_404(session_id, db)
    async with _get_turn_advance_lock(session_id):
        return await _end_player_turn_locked(
            session_id,
            req,
            db,
            user_id,
            session,
            delay_current_turn=True,
        )


async def _end_player_turn_locked(
    session_id: str,
    req: EndTurnRequest | DelayTurnRequest,
    db: AsyncSession,
    user_id: str,
    session,
    *,
    delay_current_turn: bool = False,
    resume_saves: dict | None = None,
    combat=None,
):
    if resume_saves is None:
        await db.refresh(session)
    command_kind = "delay_turn" if delay_current_turn else "end_turn"
    if resume_saves is None:
        combat, replay = await prepare_turn_command(db, session, req, user_id=user_id,
                                                   kind=command_kind, allow_ai=delay_current_turn)
        if replay is not None:
            return await _project_ai_control_prompts_for_user(db, session, user_id, replay)

    turn_order = combat.turn_order or []
    if not turn_order:
        raise HTTPException(400, "先攻顺序为空")

    turn_index = combat.current_turn_index or 0
    current    = turn_order[turn_index]
    expected_token = req.expected_turn_token
    current_token = _combat_turn_token(combat, current)
    if expected_token and expected_token != current_token:
        raise HTTPException(409, "End turn token is stale; refresh combat state")
    current_cid = current.get("character_id") if isinstance(current, dict) else None
    current_character = await db.get(Character, current_cid) if current_cid else None
    if current_character:
        from services.character_control_service import is_ai_controlled
        current = {**current, "is_player": not is_ai_controlled(session, current_character)}
    delay_after_entity_id = getattr(req, "after_entity_id", None) if delay_current_turn else None
    delay_after_target_index = None
    if delay_current_turn:
        delay_after_target_index = _validate_delay_after_target(
            turn_order,
            turn_index,
            delay_after_entity_id,
        )
        _assert_delay_turn_unspent(combat, current_cid)

    # 多人联机：必须由当前回合归属玩家本人结束（AI 托管角色由 ai-turn 推进）
    if current_cid:
        if current.get("is_player") is not True:
            await assert_session_access(session, user_id, db)
            # A saved human end-turn may now belong to the AI driver. Only the
            # validated Indomitable continuation supplies resume_saves; new AI
            # turns still enter through /ai-turn.
            if not delay_current_turn and resume_saves is None:
                raise HTTPException(400, "AI-controlled turns must be advanced through /ai-turn")
            from api.combat._shared import _assert_ai_combat_driver
            await _assert_ai_combat_driver(db, session, user_id)
        else:
            await assert_can_act(
                session,
                user_id,
                current_cid,
                db,
                allow_incapacitated=True,
            )
        if delay_current_turn:
            await _assert_delay_actor_can_choose_delay(db, session, current)

    # ── 当前实体条件倒计时 ────────────────────────────────
    if death_save_due(session, combat, await db.get(Character, current_cid)):
        raise HTTPException(409, "请先完成本回合的死亡豁免")
    from services.long_casting_action_service import finish_long_casting_turn
    await finish_long_casting_turn(db, session, combat, current_cid)
    if not delay_current_turn:
        from services.combat_slow_spell_delay_service import expire_delayed_spell
        expire_delayed_spell(db, session, combat, current_cid)
    tick_logs = []
    end_save_logs = []
    confusion_end_save = None
    condition_end_saves = []
    # Keep the original saved save phase, logs and clock even after AI handoff.
    if current.get("is_player") or resume_saves is not None:
        player = await db.get(Character, current_cid)
        if player:
            from services.eldritch_knight_service import load_spell_sources
            spell_sources = await load_spell_sources(db, session, player, (session.game_state or {}).get('enemies', []))
            from services.combat_end_save_decision_service import resolve_player_end_saves
            try:
                phase, prompt = resolve_player_end_saves(player, combat, req, spell_sources=spell_sources,
                    delay=delay_current_turn, resume=resume_saves)
            except BardicInspirationError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc
            if prompt:
                response = {'pending_save': True, 'reaction_prompt': prompt,
                    'next_turn_index': turn_index, 'round_number': combat.round_number,
                    'narration': prompt['context'], 'class_resources': dict(player.class_resources or {}),
                    'turn_state': _get_ts(combat, player.id)}
                remember_turn_command(session, req, kind=command_kind, actor_id=current_cid, response=response)
                if resume_saves is None:
                    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
                    from schemas.ws_events import CombatUpdate
                    await _broadcast_combat(session, combat, CombatUpdate(action='saving_throw',
                        actor_id=str(player.id), actor_name=player.name, reaction_prompt=prompt), db=db)
                return await _project_ai_control_prompts_for_user(db, session, user_id, response)
            confusion_end_save = next((r for r in phase['results'] if r['type'] == 'confusion_end_save'), None)
            condition_end_saves = [r for r in phase['results'] if r['type'] == 'condition_end_save']
            from services.combat_control_rules_service import end_control_concentration_after_saves
            await end_control_concentration_after_saves(db, session, condition_end_saves)
            for result in phase['results']:
                formatter = build_confusion_end_save_log if result['type'] == 'confusion_end_save' else build_condition_end_save_log
                log = GameLog(id=str(uuid.uuid4()), session_id=session_id, role='system', log_type='combat',
                    content=formatter(player.name, result), dice_result=result)
                tick_logs.append(log)
                end_save_logs.append({'id': log.id, 'role': log.role, 'content': log.content,
                    'log_type': log.log_type, 'dice_result': result})
            from services.combat_absorb_elements_service import advance_absorb_elements
            advance_absorb_elements(player, combat, phase='end')
            from services.condition_period_service import combat_period
            removed = _tick_conditions_char(player, period=combat_period(combat))
            from services.stoneskin_service import advance_stoneskin_clock
            await advance_stoneskin_clock(db, session, player)
            for c in removed:
                tick_logs.append(GameLog(
                    session_id=session_id, role="system",
                    content=f"[{player.name}] 的【{c}】状态到期解除",
                    log_type="system",
                ))

    # ── 推进回合 ──────────────────────────────────────────
    from services.combat_source_maneuver_service import expire_source_maneuvers
    await expire_source_maneuvers(db, session, combat, source_id=current_cid)
    from services.combat_chill_touch_service import advance_chill_touch_caster_turn
    from services.combat_caster_end_condition_service import advance_caster_end_turn
    await advance_chill_touch_caster_turn(db, session, combat, caster_id=current_cid, phase='end')
    await advance_caster_end_turn(db, session, combat, caster_id=current_cid, phase='end')
    from services.combat_ice_storm_terrain_service import advance_ice_storm_terrain_turn
    advance_ice_storm_terrain_turn(session, combat, caster_id=current_cid, phase='end')
    delayed_turn = None
    lair_turn_order = list(turn_order)
    lair_current_index = turn_index
    lair_next_index = None
    if delay_current_turn:
        delayed_turn = _delay_current_turn_to_round_end(
            combat,
            turn_order,
            turn_index,
            after_entity_id=delay_after_entity_id,
            after_target_index=delay_after_target_index,
        )
        turn_order = combat.turn_order or turn_order

    if delayed_turn and delayed_turn.get("moved"):
        next_index = int(delayed_turn["next_turn_index"])
        round_started = False
        next_lair_entity_id = _entry_entity_id(turn_order[next_index]) if turn_order else None
        if next_lair_entity_id:
            lair_next_index = _find_turn_entry_index(lair_turn_order, next_lair_entity_id)
    else:
        next_index = (combat.current_turn_index + 1) % max(len(turn_order), 1)
        round_started = next_index == 0
    if lair_next_index is None:
        lair_next_index = next_index
    from services.combat_legendary_turn_boundary_service import stage_legendary_turn_boundary
    origin = {'key': turn_command_key(req), 'actor_id': str(current_cid),
        'payload': turn_command_payload(req, command_kind)}
    legendary = None
    if not delay_current_turn:
        legendary = await stage_legendary_turn_boundary(db, session, combat, next_index=next_index,
            round_started=round_started, origin=origin, lair_order=lair_turn_order, lair_next_index=lair_next_index)
    if legendary:
        for log in tick_logs:
            db.add(log)
        response_payload = {
            'next_turn_index': turn_index, 'round_number': combat.round_number,
            'legendary_action_prompt': legendary,
            'expired_conditions': [log.content for log in tick_logs if getattr(log, 'log_type', '') == 'system'],
            'confusion_end_save': confusion_end_save, 'condition_end_saves': condition_end_saves,
            'end_save_logs': end_save_logs, 'combat_over': False, 'outcome': None,
        }
        if delayed_turn:
            response_payload.update(turn_order_delayed=bool(delayed_turn.get("moved")), delayed_turn=delayed_turn)
        remember_turn_command(session, req, kind=command_kind, actor_id=current_cid, response=response_payload)
        if resume_saves is not None:
            return response_payload
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        from schemas.ws_events import TurnChanged
        await _broadcast_combat(session, combat, TurnChanged(**response_payload), db=db)
        return await _project_ai_control_prompts_for_user(db, session, user_id, response_payload)

    combat.current_turn_index = next_index
    if round_started:
        combat.round_number += 1
        from services.long_casting_clock_service import advance_combat_clock
        await advance_combat_clock(db, session, combat, previous_round=combat.round_number - 1)
        from services.stoneskin_presence_service import advance_offboard_stoneskin_round
        await advance_offboard_stoneskin_round(db, session, combat)
    from services.combat_banishment_hooks import on_banishment_turn_start
    await on_banishment_turn_start(db, session, combat)

    # ── 重置下一实体的回合状态（根据角色实际数据）────────
    next_entity_id = None
    expired_ready_action = None
    confusion_turn_result = None
    turn_start_recovery = None
    if turn_order:
        next_turn = turn_order[next_index]
        next_entity_id = next_turn["character_id"]
        from services.ray_of_frost_service import expire_ray_of_frost_source
        await expire_ray_of_frost_source(db, session, combat, source_id=next_entity_id)
        await advance_chill_touch_caster_turn(db, session, combat, caster_id=next_entity_id, phase='start')
        await advance_caster_end_turn(db, session, combat, caster_id=next_entity_id, phase='start')
        advance_ice_storm_terrain_turn(session, combat, caster_id=next_entity_id, phase='start')
        from services.combat_shocking_grasp_service import advance_shocking_grasp_target_start
        await advance_shocking_grasp_target_start(db, session, combat, target_id=next_entity_id)
        await expire_source_maneuvers(db, session, combat, source_id=next_entity_id, phase="start")
        expired_ready_action = build_ready_action_expiry(combat, str(next_entity_id))
        next_atk_max, next_move_max = await _calc_entity_turn_limits(db, session, next_entity_id)
        _reset_ts(combat, next_entity_id, attacks_max=next_atk_max, movement_max=next_move_max)
        turn_start_recovery = record_turn_start(combat, await db.get(Character, next_entity_id), db=db, session_id=session_id)

    turn_start_logs = []
    turn_start_hazard = None
    hazard_prompt = None
    turn_start_hazard_log = ""
    ready_action_expired_log = ""
    if next_entity_id:
        if expired_ready_action:
            await clear_expired_ready_spell_concentration_hold(db, str(next_entity_id), expired_ready_action, session=session)
            apply_ready_action_expiry_to_turn_state(combat, str(next_entity_id), expired_ready_action)
            ready_log = build_ready_action_expiry_log(session_id, expired_ready_action)
            ready_action_expired_log = ready_log.content
            turn_start_logs.append(ready_log)
        turn_start_hazard, hazard_prompt = await begin_turn_start_hazard(
            db=db,
            session=session,
            combat=combat,
            entity_id=str(next_entity_id),
            after={'turn_order': lair_turn_order, 'current_index': lair_current_index,
                'next_index': lair_next_index, 'round_started': round_started,
                'origin': {'key': turn_command_key(req), 'actor_id': str(current_cid),
                    'payload': turn_command_payload(req, command_kind)}},
        )
        confusion_turn_result = _get_ts(combat, str(next_entity_id)).get('confusion_turn')
        turn_start_hazard_log = '' if hazard_prompt else turn_start_hazard_narration(turn_start_hazard)
        if turn_start_hazard_log:
            turn_start_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=turn_start_hazard_log,
                log_type="combat",
                dice_result={"hazard": turn_start_hazard},
            ))


    # ── 检查战斗结束 ──────────────────────────────────────
    state   = session.game_state or {}
    enemies = list(state.get("enemies", []))
    combat_over, outcome = False, None
    has_expiration = has_feather_expiration({'turn_start_hazard': turn_start_hazard})
    from services.combat_turn_start_effect_service import waiting_confusion_hit

    if not (hazard_prompt and (has_expiration or waiting_confusion_hit(combat, hazard_prompt))):
        combat_over, outcome = await check_and_cleanup_combat_outcome(
            db,
            session=session,
            session_id=session_id,
            enemies=enemies,
            check_combat_over=svc.check_combat_over,
        )

    lair_action_prompt = None
    legendary_action_prompt = None
    if not combat_over and not hazard_prompt:
        roster = CharacterRoster(db, session)
        legendary_target_candidates = [
            entity_snapshot(character, is_enemy=False)
            for character in await roster.party()
            if character and int(character.hp_current or 0) > 0
        ]
        lair_timing_reached = should_prompt_lair_action_for_turn_advance(
            lair_turn_order,
            current_index=lair_current_index,
            next_index=lair_next_index,
            round_started=round_started,
        )
        if (
            lair_timing_reached
            and int(state.get("lair_action_prompted_round", 0) or 0) != int(combat.round_number or 0)
            and int(state.get("lair_action_used_round", 0) or 0) != int(combat.round_number or 0)
        ):
            lair_action_prompt = build_lair_action_prompt(
                state,
                enemies,
                round_number=int(combat.round_number or 1),
                timing="initiative_count_20",
                trigger_entity_id=current_cid,
                trigger_entity_name=current.get("name"),
                positions=dict(combat.entity_positions or {}),
                target_candidates=legendary_target_candidates,
            )
            if lair_action_prompt:
                state["lair_action_prompted_round"] = int(combat.round_number or 1)

        if not lair_action_prompt:
            legendary_action_prompt = build_legendary_action_prompt(
                enemies,
                trigger_entity_id=current_cid,
                trigger_entity_name=current.get("name"),
                positions=dict(combat.entity_positions or {}),
                target_candidates=legendary_target_candidates,
            )

        if lair_action_prompt or legendary_action_prompt:
            state["enemies"] = enemies
            session.game_state = dict(state)
            flag_modified(session, "game_state")
    _set_active_ai_control_prompt(
        session,
        combat=combat,
        lair_action_prompt=lair_action_prompt,
        legendary_action_prompt=legendary_action_prompt,
    )

    for tl in [*tick_logs, *turn_start_logs]:
        db.add(tl)
    response_payload = {
        **turn_start_wait_fields(hazard_prompt),
        "next_turn_index":    next_index,
        "round_number":       combat.round_number,
        "expired_conditions": [tl.content for tl in tick_logs if getattr(tl, "log_type", "") == "system"],
        "turn_start_hazard":  turn_start_hazard,
        "turn_start_recovery": turn_start_recovery,
        "turn_start_hazard_log": turn_start_hazard_log,
        "expired_ready_action": expired_ready_action,
        "ready_action_expired_log": ready_action_expired_log,
        "confusion_end_save": confusion_end_save,
        "condition_end_saves": condition_end_saves,
        "end_save_logs":      end_save_logs,
        "confusion_turn":      confusion_turn_result,
        "lair_action_prompt": (session.game_state or {}).get("active_lair_action_prompt"),
        "legendary_action_prompt": (session.game_state or {}).get("active_legendary_action_prompt"),
        "combat_over":        combat_over,
        "outcome":            outcome,
    }
    if delayed_turn:
        response_payload["turn_order_delayed"] = bool(delayed_turn.get("moved"))
        response_payload["delayed_turn"] = delayed_turn
    remember_turn_command(session, req, kind=command_kind, actor_id=current_cid, response=response_payload)
    if resume_saves is not None:
        return response_payload
    await commit_revisioned(
        db,
        session,
        session_changed=bool(combat_over),
        combat_changed=True,
    )
    # 多人联机：广播回合切换 + 最新战斗状态
    from schemas.ws_events import CombatUpdate, TurnChanged
    turn_changed_payload = {
        'end_save_logs': end_save_logs,
        'reaction_prompt': hazard_prompt, 'player_can_react': bool(hazard_prompt),
        "turn_start_recovery": turn_start_recovery,
        "round_number": combat.round_number,
        "next_turn_index": next_index,
        "lair_action_prompt": lair_action_prompt,
        "legendary_action_prompt": legendary_action_prompt,
    }
    if delayed_turn:
        turn_changed_payload["turn_order_delayed"] = bool(delayed_turn.get("moved"))
        turn_changed_payload["delayed_turn"] = delayed_turn
    if has_expiration or response_payload.get('pending_after_damage'):
        turn_changed_payload.update(turn_start_hazard=turn_start_hazard,
            turn_start_hazard_log=turn_start_hazard_log, pending_save=response_payload['pending_save'])
    if response_payload.get('pending_after_damage'):
        turn_changed_payload['pending_after_damage'] = True
    if combat_over:
        await _broadcast_combat(
            session,
            combat,
            CombatUpdate(
                combat=None,
                combat_over=True,
                outcome=outcome,
                round_number=combat.round_number,
                next_turn_index=next_index,
            ),
            db=db,
        )
    else:
        await _broadcast_combat(session, combat, TurnChanged(**turn_changed_payload), db=db)

    return await _project_ai_control_prompts_for_user(db, session, user_id, response_payload)


def _entry_entity_id(entry: dict | None) -> str | None:
    if not isinstance(entry, dict):
        return None
    entity_id = entry.get("character_id") or entry.get("id")
    return str(entity_id) if entity_id is not None else None


def _normalized_delay_after_entity_id(after_entity_id: str | None) -> str | None:
    if after_entity_id is None:
        return None
    normalized = str(after_entity_id).strip()
    return normalized or None


def _find_turn_entry_index(turn_order: list, entity_id: str) -> int | None:
    for index, entry in enumerate(turn_order):
        if _entry_entity_id(entry) == entity_id:
            return index
    return None


def _turn_state_int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _assert_delay_turn_unspent(combat: CombatState, actor_id: str | None) -> None:
    if not actor_id:
        return
    turn_state = _get_ts(combat, str(actor_id))
    spent = []
    action_used = bool(turn_state.get("action_used") or turn_state.get("actions_completed") or turn_state.get("action_surge_used_this_turn"))
    if action_used:
        spent.append("action")
    if turn_state.get("bonus_action_used"):
        spent.append("bonus action")
    if turn_state.get('object_interaction_used'):
        spent.append('object interaction')
    if _turn_state_int(turn_state.get("movement_used")) > 0:
        spent.append("movement")
    if not action_used and _turn_state_int(turn_state.get("attacks_made")) > 0:
        spent.append("attack")
    if spent:
        raise HTTPException(
            400,
            "Cannot delay after spending this turn's action economy: " + ", ".join(spent),
        )


async def _assert_delay_actor_can_choose_delay(db: AsyncSession, session: Session, turn_entry: dict | None) -> None:
    if not isinstance(turn_entry, dict):
        return
    actor_id = _entry_entity_id(turn_entry)
    if not actor_id:
        return
    if turn_entry.get("is_enemy"):
        state = session.game_state or {}
        actor_state = next(
            (enemy for enemy in state.get("enemies", []) or [] if str(enemy.get("id")) == str(actor_id)),
            None,
        )
    else:
        actor_state = await db.get(Character, actor_id)
    reasons = get_incapacitating_reasons(actor_state)
    if reasons:
        raise HTTPException(
            400,
            "Cannot delay while incapacitated: " + ", ".join(reasons),
        )


def _validate_delay_after_target(
    turn_order: list,
    current_index: int,
    after_entity_id: str | None,
) -> int | None:
    normalized = _normalized_delay_after_entity_id(after_entity_id)
    if not normalized:
        return None
    if len(turn_order) <= 1:
        raise HTTPException(400, "Cannot delay after another combatant in a one-actor turn order")
    target_index = _find_turn_entry_index(turn_order, normalized)
    if target_index is None:
        raise HTTPException(400, "Delay target is not in current turn order")
    if target_index == current_index:
        raise HTTPException(400, "Cannot delay after the current actor")
    if target_index < current_index:
        raise HTTPException(400, "Delay target has already acted this round")
    return target_index


def _delay_current_turn_to_round_end(
    combat: CombatState,
    turn_order: list,
    current_index: int,
    *,
    after_entity_id: str | None = None,
    after_target_index: int | None = None,
) -> dict:
    current_turn = turn_order[current_index]
    actor_id = _entry_entity_id(current_turn)
    normalized_after_entity_id = _normalized_delay_after_entity_id(after_entity_id)
    if normalized_after_entity_id and after_target_index is None:
        after_target_index = _validate_delay_after_target(
            turn_order,
            current_index,
            normalized_after_entity_id,
        )
    after_target = turn_order[after_target_index] if after_target_index is not None else None
    payload = {
        "actor_id": actor_id,
        "actor_name": current_turn.get("name"),
        "after_entity_id": normalized_after_entity_id,
        "after_entity_name": after_target.get("name") if isinstance(after_target, dict) else None,
        "from_index": current_index,
        "to_index": current_index,
        "next_turn_index": (current_index + 1) % max(len(turn_order), 1),
        "moved": False,
        "placement": "after_target" if normalized_after_entity_id else "round_end",
        "reason": (
            "already_at_round_end"
            if len(turn_order) <= 1 or current_index >= len(turn_order) - 1
            else "delayed_to_round_end"
        ),
    }
    if len(turn_order) <= 1 or current_index >= len(turn_order) - 1:
        return payload

    reordered = list(turn_order)
    delayed = reordered.pop(current_index)
    if after_target_index is not None:
        insert_index = after_target_index
        reordered.insert(insert_index, delayed)
        payload["reason"] = "delayed_after_target"
    else:
        reordered.append(delayed)
        insert_index = len(reordered) - 1
    combat.turn_order = reordered
    flag_modified(combat, "turn_order")

    payload["to_index"] = insert_index
    payload["next_turn_index"] = current_index
    payload["moved"] = True
    return payload



# ── 反应 (Reaction System, P0-6) ─────────────────────────
