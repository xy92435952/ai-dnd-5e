"""
api.combat.movement — 网格移动 + 借机攻击触发

从原 combat.py (单体 5368 行) 按功能域拆出，逻辑未改动。
"""
import uuid
import random
from copy import deepcopy
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from sqlalchemy.orm.attributes import flag_modified

from database import get_db
from models import Character, Session, GameLog, CombatState, Module
from services.combat_movement_actor_service import load_movement_actor, movement_value
from api.deps import (
    get_session_or_404, entity_snapshot, serialize_combat,
    get_user_id, assert_can_act, broadcast_to_session, current_turn_user_id,
)
from services.combat_service import CombatService
from services.spell_service import spell_service
from services.dnd_rules import roll_dice, _normalize_class
from services.combat_narrator import narrate_action, narrate_batch
from services.character_roster import CharacterRoster
from services.combat_hazard_service import (
    hazard_result_to_log_text,
)
from services.combat_movement_rules_service import (
    MovementRuleError,
    apply_stand_up_from_prone,
    has_condition_alias,
    validate_displacement_allowed,
    validate_frightened_movement,
)
from services.combat_movement_cost_service import build_movement_cost_breakdown
from services.combat_grapple_drag_service import (
    apply_grapple_drag_positions,
    build_grapple_drag_result,
)
from services.combat_ready_action_service import (
    matching_ready_action_actor_ids_for_movement,
    resolve_ready_actions_for_movement,
)
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.state_revision_service import commit_revisioned
from services.combat_evasive_service import movement_scope, start_evasive, stop_evasive, move_command_payload
from services.combat_banishment_return_move_service import ordinary_return_scope, ordinary_return_due, stage_move_return

from api.combat._shared import (
    _assert_expected_turn_token,
    _DEFAULT_TS, svc,
    _get_ts, _save_ts, _reset_ts,
    _broadcast_combat, _calc_entity_turn_limits,
    _chebyshev_dist, _check_attack_range, _ai_move_toward,
    _has_adjacent_enemy, _has_ally_adjacent_to,
    _do_concentration_check, _tick_conditions_char, _tick_conditions_enemy,
    _chebyshev, _resolve_opportunity_attacks,
    _build_combat_snapshot,
)
from api.combat.schemas import (
    MoveRequest, ConditionRequest, CombatActionRequest, DeathSaveRequest,
    SmiteRequest, ClassFeatureRequest, ReactionRequest, GrappleShoveRequest,
    AttackRollRequest, DamageRollRequest, SpellRequest, SpellRollRequest,
    SpellConfirmRequest, ManeuverRequest,
)
from schemas.combat_responses import MoveResult

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/move", response_model=MoveResult)
async def combat_move(session_id: str, req: MoveRequest,
    db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from api.deps import assert_session_access
    from api.combat._shared import _project_ai_control_prompts_for_user
    from services.combat_command_service import replay_for_current_operator,remember_combat_response
    from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit
    session=await get_session_or_404(session_id,db)
    await assert_session_access(session,user_id,db)
    key=f'move:{req.request_id}' if req.request_id else None
    if key:
        replay=await replay_for_current_operator(db,session,user_id,key,move_command_payload(req))
        if replay is not None:return await _project_ai_control_prompts_for_user(db,session,user_id,replay)
    # Same guards as the old route dependency, after replay admission.
    from services.combat_command_service import assert_no_pending_attack,assert_no_pending_spell,assert_no_pending_smite
    from services.combat_reaction_command_service import assert_no_pending_reaction
    from services.combat_boss_command_service import assert_no_pending_boss_window
    combat=await db.scalar(select(CombatState).where(CombatState.session_id==session_id))
    assert_no_pending_boss_window(session)
    if combat:
        assert_no_pending_attack(combat);assert_no_pending_spell(combat);assert_no_pending_smite(combat)
        await assert_no_pending_reaction(db,combat)
        if req.combat_id and str(req.combat_id)!=str(combat.id):raise HTTPException(409,'战斗已改变，请刷新。')
    if not key:
        response = await _execute_combat_move(session_id,req,db,user_id)
        return await _project_ai_control_prompts_for_user(db,session,user_id,response)
    combat_id=str(combat.id) if combat else req.combat_id
    with atomic_combat_batch(db):
        response=await _execute_combat_move(session_id,req,db,user_id,voluntary_command=True)
        # Even a same-cell command persists a receipt. Stamp that transaction's
        # revision before saving the response, so HTTP, replay and WS agree.
        response['combat_revision']=combat_revision_after_commit(db,session)
        if response.get('combat'):
            response['combat']['combat_revision']=response['combat_revision']
        remember_combat_response(session,key=key,combat_id=combat_id,actor_id=req.entity_id,payload=move_command_payload(req),response=response)
    await commit_revisioned(db,session,session_changed=bool(response.get('combat_over')),combat_changed=True)
    from schemas.ws_events import CombatUpdate
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as ENEMY_READY_SPELL_SHIELD
    prompt = response.get('reaction_prompt') or {}
    waiting_fields = {}
    from services.combat_opportunity_control_save_service import is_opportunity_control_prompt
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    if is_opportunity_control_prompt(prompt) or is_hazard_control_prompt(prompt):
        waiting_fields = {'reaction_prompt': prompt, 'player_can_react': True,
            'entity_positions': response.get('entity_positions'), 'pending_movement': True,
            'pending_after_damage': True, 'pending_save': True}
    elif prompt.get(ENEMY_READY_SPELL_SHIELD) and prompt.get('voluntary_drag_pending'):
        waiting_fields = {'reaction_prompt': prompt, 'player_can_react': True,
            'entity_positions': response.get('entity_positions'),
            **{key: response[key] for key in ('pending_movement', 'pending_counterspell',
                'pending_defense', 'pending_save', 'pending_damage') if key in response}}
    await _broadcast_combat(session,None if response.get('combat_over') else combat,CombatUpdate(
        actor_id=req.entity_id,action='move',narration=response.get('narration'),
        combat_over=response.get('combat_over',False),outcome=response.get('outcome'),
        dice_result=response.get('movement'), **waiting_fields),db=db)
    return await _project_ai_control_prompts_for_user(db,session,user_id,response)


@movement_scope
async def _execute_combat_move(
    session_id: str, req: MoveRequest, db: AsyncSession, user_id: str,
    continuation: dict | None = None,
    *, ai_controlled: bool = False, voluntary_command: bool = False,
):
    from services.combat_move_route_service import execute_move_route
    if (continuation and continuation.get('return_displaced')
            and not any(row.get('awaiting_return') for row in continuation.get('ready_actions', []))):
        from services.combat_banishment_return_move_service import stop_displaced_return_route
        session = await get_session_or_404(session_id, db)
        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
        result = await stop_displaced_return_route(db, session, combat, req, continuation)
    else:
        result = await execute_move_route(session_id, req, db, user_id,
            continuation=continuation, execute_segment=_execute_combat_move_segment,
            ai_controlled=ai_controlled, voluntary_command=voluntary_command)
    from services.combat_banishment_return_move_service import finish_move_return_result
    session = await get_session_or_404(session_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    return await finish_move_return_result(db, session, combat, req, result) if combat else result


@movement_scope
@ordinary_return_scope
async def _execute_combat_move_segment(
    session_id: str, req: MoveRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
    continuation: dict | None = None,
    route_context: dict | None = None,
):
    """在战斗格子上移动实体（每回合最多 6 格 = 30ft）"""
    session = await get_session_or_404(session_id, db)
    from services.combat_enemy_weapon_service import enemy_inventory_snapshot
    enemy_inventory_before = enemy_inventory_snapshot(session)
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")
    if not continuation and not (route_context or {}).get('authorized_resume'):
        from services.combat_control_rules_service import control_allows_movement
        actor = await load_movement_actor(db, session, req.entity_id)
        await assert_can_act(session, user_id, req.entity_id, db,
            allow_incapacitated=control_allows_movement(actor))
    else:
        # A different character's authorized child decision can resume only the
        # exact saved move, without giving that user control of the mover.
        from api.deps import assert_session_access
        await assert_session_access(session, user_id, db)

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")
    if continuation:
        from services.combat_death_save_service import turn_token
        from services.combat_movement_frame_service import movement_origin_matches
        if (MoveRequest.model_validate(continuation['request']).model_dump() != req.model_dump() or continuation['turn_token'] != turn_token(combat)
                or not movement_origin_matches(combat, req.entity_id, continuation)):
            raise HTTPException(409, '待恢复移动的请求、位置或回合已经改变，请刷新。')

    _assert_expected_turn_token(combat, req.expected_turn_token, detail_prefix="Move")
    if not continuation:
        from services.combat_presence_service import require_present
        require_present(await load_movement_actor(db, session, req.entity_id))

    if not (0 <= req.to_x < 20 and 0 <= req.to_y < 12):
        raise HTTPException(400, "目标格子超出地图范围（20×12）")

    positions = dict(combat.entity_positions or {})
    from services.combat_movement_cost_service import movement_blocked_cells
    if not (continuation and continuation.get('phase') in {'ready', 'hazard'}):
        if movement_blocked_cells(combat.grid_data, positions.get(str(req.entity_id)),
                                  {'x': req.to_x, 'y': req.to_y}):
            raise HTTPException(400, '移动路线被障碍阻挡，请选择途经点绕行')
        for eid, pos in positions.items():
            if eid != req.entity_id and pos.get("x") == req.to_x and pos.get("y") == req.to_y and not (route_context or {}).get('pass_through'):
                raise HTTPException(400, "目标格子已有其他实体")

    # ── 使用回合状态追踪移动力 ────────────────────────────
    ts  = _get_ts(combat, req.entity_id)
    from services.combat_death_save_service import turn_token
    if not continuation and ts.get('sentinel_stop_turn_token') == turn_token(combat):
        raise HTTPException(400, '哨兵攻击令你的速度降为0，持续至当前回合结束。')
    from services.combat_turn_limits_service import refresh_form_turn_limits
    ts = await refresh_form_turn_limits(db, session, combat, req.entity_id, ts)
    if continuation:
        from services.combat_movement_rules_service import StandUpResult
        saved_stand = continuation['stand']
        mover = await load_movement_actor(db, session, req.entity_id)
        stand_result = StandUpResult(turn_state=ts, conditions=list(movement_value(mover, 'conditions', []) or []),
            stood_up=saved_stand['stood_up'], movement_cost=saved_stand['movement_cost'])
    else:
        origin = positions.get(str(req.entity_id))
        moving = bool(origin and (origin['x'], origin['y']) != (req.to_x, req.to_y))
        stand_result = await _apply_stand_up_for_moving_entity(db, session, req.entity_id, ts,
            allow_laughter_crawl=moving and not req.jump_mode,
            continue_crawling=bool(moving and (route_context or {}).get('continue_crawling')))
    ts = stand_result.turn_state
    cur = positions.get(str(req.entity_id))
    if req.jump_mode and not cur and not continuation:
        raise HTTPException(400, '缺少角色起点，无法跳远。')
    resume_ready = bool(continuation and continuation.get('phase') in {'ready', 'hazard'})
    if resume_ready:
        cur = continuation['movement_start']
    evasive = None
    if (route_context or {}).get('evasive'):
        from services.combat_evasive_service import restore_evasive
        evasive = route_context['evasive']
        restore_evasive(req.entity_id, evasive)
    if not continuation and req.evasive_footwork and (not cur or (cur['x'], cur['y']) == (req.to_x, req.to_y)):
        raise HTTPException(400, '闪避步法需要实际离开当前格，不能仅原地起身。')
    opp_results = []
    movement_stop = None
    moved_distance = 0
    movement_cost = 0
    movement_cost_breakdown = None
    grapple_drag = None
    ready_action_results = []
    destination = {"x": req.to_x, "y": req.to_y}
    from services.banishment_return_geometry_service import occupancy_position
    # An airborne leg is a level projection, so it retains the saved layer.
    if occupancy_position(cur) and (cur.get('z', 0) or (req.jump_mode and 'z' in cur)):
        destination['z'] = cur['z']
    air_step = (route_context or {}).get('air_step')
    jump_contact = bool(req.jump_mode and (air_step or {}).get('last', True))
    from services.combat_ice_storm_terrain_service import sync_ice_storm_terrain
    sync_ice_storm_terrain(session, combat)
    entity_name = await _get_entity_name(db, session, req.entity_id)
    condition_durations = await _get_moving_condition_durations(db, session, req.entity_id)
    if cur and not resume_ready:
        # Chebyshev 距离（对角移动和直线移动同等消耗，符合 5e 标准规则）
        dist      = max(abs(cur["x"] - req.to_x), abs(cur["y"] - req.to_y))
        if continuation:
            from services.combat_evasive_service import restore_evasive
            evasive = continuation['evasive']
            restore_evasive(req.entity_id, evasive)
            opp_results = [entry for entry in continuation['opportunities']
                if not entry['result'].get('awaiting_attack')]
            movement_cost = continuation['movement_cost']
            movement_cost_breakdown = continuation['movement_cost_breakdown']
            grapple_drag = continuation['grapple_drag']
        else:
            try:
                validate_displacement_allowed(stand_result.conditions, dist, condition_durations)
                validate_frightened_movement(stand_result.conditions, condition_durations, cur, destination, positions)
            except MovementRuleError as exc:
                raise HTTPException(400, _movement_rule_error_detail(exc)) from exc
            grapple_drag = build_grapple_drag_result(
                actor_id=str(req.entity_id), actor_from=cur, actor_to=destination, positions=positions,
                targets=await _get_grapple_drag_candidates(db, session, req.entity_id, positions),
                grid_data=dict(combat.grid_data or {}))
            if grapple_drag and not grapple_drag.get('applied'):
                raise HTTPException(400, _grapple_drag_error_detail(grapple_drag))
            base_movement_cost = int(grapple_drag.get('movement_cost', dist) if grapple_drag else dist)
            movement_cost_breakdown = build_movement_cost_breakdown(
                dict(combat.grid_data or {}), cur, destination, base_cost=base_movement_cost,
                crawling=has_condition_alias(stand_result.conditions, 'prone'),
                ignore_difficult_terrain=bool(ts.get('mobile_ignores_difficult_terrain')))
            if req.jump_mode:
                from services.combat_jump_service import plan_long_jump
                mover = await db.get(Character, req.entity_id)
                if not mover:
                    raise HTTPException(400, '当前跳远入口需要角色实体。')
                movement_cost_breakdown = (route_context or {}).get('jump_breakdown') or plan_long_jump(mover, req.jump_mode, cur, destination,
                    dict(combat.grid_data or {}), positions,
                    ignore_difficult=bool(ts.get('mobile_ignores_difficult_terrain')), dragging=bool(grapple_drag))
            if (route_context or {}).get('occupied_difficult') and not ts.get('mobile_ignores_difficult_terrain') and not movement_cost_breakdown['difficult_terrain_extra']:
                movement_cost_breakdown = {**movement_cost_breakdown,
                    'movement_cost': movement_cost_breakdown['movement_cost'] + 1,
                    'difficult_terrain_extra': 1,
                    'difficult_terrain_cells': [{'cell': f'{req.to_x}_{req.to_y}', 'terrain': 'occupied', 'label': 'Creature space', 'extra_cost': 1}]}
            movement_cost = int(movement_cost_breakdown.get('movement_cost', base_movement_cost) or base_movement_cost)
            remaining = ts['movement_max'] - ts['movement_used']
            if movement_cost > remaining:
                raise HTTPException(400, f'移动消耗 {movement_cost} 格超出剩余移动力（剩余 {remaining} 格）')
            if req.evasive_footwork:
                evasive = start_evasive(await db.get(Character, req.entity_id))
        _save_ts(combat, req.entity_id, ts)

        # ── 借机攻击检查（移动前，使用旧位置计算相邻性）────
        # 脱离接战的实体不触发借机攻击
        ready_reaction_actor_ids = matching_ready_action_actor_ids_for_movement(
            combat,
            moving_id=str(req.entity_id),
            old_pos=cur,
            new_pos=destination,
        )
        mover = await load_movement_actor(db, session, req.entity_id)
        from services.combat_ai_movement_service import actor_ignores_opportunity_attacks
        ignores_opportunities = isinstance(mover, dict) and actor_ignores_opportunity_attacks(mover)
        from services.combat_action_rules_service import incapacitating_reasons
        from services.combat_control_rules_service import control_allows_movement
        crawling = has_condition_alias(stand_result.conditions, 'prone') and control_allows_movement(mover)
        previously_stopped = any((entry.get('result') or {}).get('movement_stop') for entry in opp_results)
        if dist > 0 and not ignores_opportunities and not previously_stopped and (crawling or not incapacitating_reasons(mover)):
            new_opportunities = await _resolve_opportunity_attacks(
                db       = db,
                session  = session,
                combat   = combat,
                moving_id = str(req.entity_id),
                old_pos  = cur,
                new_pos  = {"x": req.to_x, "y": req.to_y},
                positions = apply_grapple_drag_positions(
                    {**positions, str(req.entity_id): destination},
                    grapple_drag,
                ) if grapple_drag else positions,
                excluded_actor_ids=ready_reaction_actor_ids,
                allow_incoming_reactions=True, offer_opportunity_control_save=True,
            )
        else:
            new_opportunities = []
        from services.combat_movement_protection_service import clear_unavailable_movement_attacks
        clear_unavailable_movement_attacks(db, session, combat, req.entity_id, source='opportunity')
        for opp in new_opportunities:
            if opp.get("log"):
                db.add(opp["log"])
        opp_results = [*opp_results, *new_opportunities]
        ts = _get_ts(combat, req.entity_id)
        pending_prompt = next((entry.get('reaction_prompt') for entry in new_opportunities if entry.get('reaction_prompt')), None)
        if pending_prompt:
            from services.combat_move_continuation_service import pause_move
            return await pause_move(db, session, combat, req, entity_name=entity_name,
                pending_prompt=pending_prompt, enemy_inventory_before=enemy_inventory_before,
                turn_state=ts, stand_result=stand_result, evasive=evasive,
                opp_results=opp_results, movement_cost=movement_cost,
                movement_cost_breakdown=movement_cost_breakdown, grapple_drag=grapple_drag, movement_start=cur)

        if ordinary_return_due(combat, req):
            return stage_move_return(session, combat, req, turn_state=ts, stand_result=stand_result, evasive=evasive,
                opp_results=opp_results, movement_cost=movement_cost, movement_cost_breakdown=movement_cost_breakdown,
                grapple_drag=grapple_drag, movement_start=cur)

        movement_stop = next(
            (
                (opp.get("result") or {}).get("movement_stop")
                for opp in opp_results
                if (opp.get("result") or {}).get("movement_stop")
            ),
            None,
        )
        if movement_stop and movement_stop.get('type') == 'sentinel':
            ts['sentinel_stop_turn_token'] = turn_token(combat)
        mover=await load_movement_actor(db,session,req.entity_id)
        if mover:
            from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
            try:validate_can_take_action(mover)
            except CombatActionRuleError:
                if not (crawling and control_allows_movement(mover)):
                    movement_stop={'reason':'incapacitated','to':dict(cur)}
            from services.dnd_rules import normalize_conditions
            if (not movement_stop and 'prone' in normalize_conditions(movement_value(mover, 'conditions', []) or [])
                    and 'prone' not in normalize_conditions(stand_result.conditions)):
                # Match the route's existing post-trigger interruption policy,
                # but do not enter this square when the hit occurred before leaving.
                movement_stop = {'reason': 'prone', 'to': dict(cur)}
            ts=await refresh_form_turn_limits(db,session,combat,req.entity_id,ts)
            if req.jump_mode and not movement_stop and not ((route_context or {}).get('air_step') or {}).get('index'):
                from services.combat_jump_service import jump_profile
                latest_jump = jump_profile(mover)
                planned_jump = movement_cost_breakdown['jump']
                if (not latest_jump or planned_jump['jump_distance_feet'] > latest_jump[f'{req.jump_mode}_long_jump_feet']):
                    movement_stop = {'reason': 'jump_capacity_changed', 'to': dict(cur)}
            if not movement_stop and movement_cost > ts['movement_max']-ts['movement_used']:
                movement_stop={'reason':'speed_changed','to':dict(cur)}
        if movement_stop:
            destination = dict(movement_stop.get("to") or cur)
            grapple_drag = None
            if route_context is not None:
                movement_cost = 0
                if movement_stop.get('type') == 'sentinel':
                    # Speed is zero for this turn; do not pretend that the
                    # untraversed route was spent to make the HUD show zero.
                    ts['movement_max'] = 0
                    ts['base_movement_max'] = 0
            elif movement_stop.get('reason') != 'jump_capacity_changed':
                ts["movement_used"] = max(
                    int(ts.get("movement_used", 0) or 0),
                    int(ts.get("movement_max", 0) or 0),
                )
            else:
                movement_cost = 0
            moved_distance = 0
        else:
            ts["movement_used"] += movement_cost
            moved_distance = dist
        _save_ts(combat, req.entity_id, ts)
    elif resume_ready:
        from services.combat_evasive_service import restore_evasive
        evasive = continuation['evasive']
        restore_evasive(req.entity_id, evasive)
        opp_results = continuation['opportunities']
        movement_cost = continuation['movement_cost']
        movement_cost_breakdown = continuation['movement_cost_breakdown']
        grapple_drag = continuation['grapple_drag']
        moved_distance = continuation['moved_distance']
        movement_stop = continuation['movement_stop']
        ready_action_results = [{key: value for key, value in entry.items() if key != 'reaction_prompt'}
            for entry in continuation['ready_actions'] if not entry.get('awaiting_attack') and not entry.get('awaiting_return')]
    elif stand_result.stood_up:
        _save_ts(combat, req.entity_id, ts)

    if not resume_ready:
        positions = apply_grapple_drag_positions(positions, grapple_drag)
        positions[str(req.entity_id)] = destination
        from services.mending_contact_events_service import forget_displaced_contacts
        if not req.jump_mode:
            from services.mending_contact_walk_service import walk_contacts
            walk_contacts(session, actor_id=str(req.entity_id), before=combat.entity_positions,
                after=positions, grid=combat.grid_data or {}, path=[destination])
        else:
            forget_displaced_contacts(session, combat.entity_positions, positions)
        combat.entity_positions = positions
        flag_modified(combat, 'entity_positions')
        if air_step and moved_distance > 0:
            ts = _get_ts(combat, req.entity_id)
            if air_step['last']:
                ts.pop('jump_in_flight', None)
            else:
                ts['jump_in_flight'] = {'distance_feet': (air_step['index'] + 1) * 5,
                    'position': dict(destination)}
            _save_ts(combat, req.entity_id, ts)
        if jump_contact and moved_distance > 0:
            from services.combat_fall_move_service import authored_drop_at
            from services.combat_jump_service import settle_jump_landing

            if not authored_drop_at(combat, destination):
                mover = await db.get(Character, req.entity_id)
                await settle_jump_landing(db, session, combat, mover, movement_cost_breakdown['jump'])
                stand_result.conditions = list(mover.conditions or [])

    # Resume the exact participant whose Ready trigger is waiting. Earlier
    # participants have already completed this square; later ones are unvisited.
    ready_triggers = (continuation or {}).get('ready_triggers')
    if ready_triggers is None:
        ready_triggers = ([{'target_id': str(req.entity_id), 'from': dict(cur), 'to': dict(destination)},
            *[{'target_id': entry['target_id'], 'from': dict(entry['from']), 'to': dict(entry['to'])}
                for entry in (grapple_drag or {}).get('targets', []) if entry.get('applied')]]
            if moved_distance > 0 and cur else [])
    if not resume_ready and not req.jump_mode and ready_triggers:
        from services.exploration_illusion_service import mark_combat_image_contacts
        mark_combat_image_contacts(session, combat, ready_triggers)
    trigger_index = (continuation or {}).get('ready_trigger_index', 0)
    from services.combat_move_continuation_service import jump_contact_payload, pause_move, save_paused_move
    from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
    from services.combat_reaction_command_service import strip_nested_ready_prompts
    from services.combat_ready_trigger_service import held_ordinary_ready_area, shield_ready_spell
    voluntary_request = (route_context or {}).get('voluntary_drag_request')
    drag_request = (route_context or {}).get('drag_fall_request')
    drag = grapple_drag or {}
    enemy_ids = {str(entry.get('character_id')) for entry in combat.turn_order or [] if entry.get('is_enemy')}
    dragged_enemies = {row['target_id'] for row in drag.get('targets') or []
        if row.get('applied') and not row.get('rescue') and row['target_id'] in enemy_ids}
    drag_fall = bool(drag_request and drag.get('applied') and dragged_enemies and drag.get('actor_id') == req.entity_id)
    native_drag = bool(voluntary_request and drag_fall)
    for index in range(trigger_index, len(ready_triggers)):
        trigger = ready_triggers[index]
        # Nested movement may have displaced a participant; never restore its
        # old location or evaluate a stale departure/arrival at the new square.
        displaced = (combat.entity_positions or {}).get(trigger['target_id']) != trigger['to']
        frame_args = {'stand_result': stand_result, 'evasive': evasive, 'opp_results': opp_results,
            'movement_cost': movement_cost, 'movement_cost_breakdown': movement_cost_breakdown,
            'grapple_drag': grapple_drag, 'phase': 'ready', 'movement_start': cur, 'moved_distance': moved_distance,
            'movement_stop': movement_stop, 'ready_trigger_index': index, 'ready_triggers': ready_triggers}
        provisional = None
        if native_drag and trigger['target_id'] in dragged_enemies and not displaced and not movement_frame(combat, req.entity_id, 0):
            matching = matching_ready_action_actor_ids_for_movement(combat, moving_id=trigger['target_id'],
                old_pos=trigger['from'], new_pos=trigger['to'])
            held_actions = (_get_ts(combat, actor_id).get('ready_action') or {} for actor_id in matching)
            if any(shield_ready_spell(held) or held_ordinary_ready_area(held) for held in held_actions):
                full_request = MoveRequest.model_validate(voluntary_request)
                save_paused_move(combat, full_request, turn_state=ts, ready_action_results=ready_action_results, **frame_args)
                provisional = movement_frame(combat, req.entity_id, 0)
                provisional['voluntary_drag_move'] = True
                save_movement_frame(combat, req.entity_id, provisional)
        try:
            new_ready_results = await resolve_ready_actions_for_movement(
                db=db, session=session, combat=combat,
                moving_id=trigger['target_id'], old_pos=trigger['from'], new_pos=trigger['to'],
                released_only=displaced,
                combat_service=svc, has_ally_adjacent_to=_has_ally_adjacent_to,
                resolve_opportunity_attacks=_resolve_opportunity_attacks,
                allow_incoming_reactions=True, movement_owner_id=str(req.entity_id),
            )
        finally:
            if provisional and movement_frame(combat, req.entity_id, 0) == provisional:
                take_movement_frame(combat, req.entity_id, 0)
        ready_action_results = [*ready_action_results, *new_ready_results]
        from services.combat_movement_protection_service import clear_unavailable_movement_attacks
        clear_unavailable_movement_attacks(db, session, combat, req.entity_id, source='ready')
        ts = _get_ts(combat, req.entity_id)
        positions = dict(combat.entity_positions or positions)
        pending_prompt = next((entry.get('reaction_prompt') for entry in new_ready_results if entry.get('reaction_prompt')), None)
        if native_drag:
            for entry in new_ready_results:
                strip_nested_ready_prompts(entry)
        if pending_prompt:
            response = await pause_move(db, session, combat, req, entity_name=entity_name,
                pending_prompt=pending_prompt, enemy_inventory_before=enemy_inventory_before,
                turn_state=ts, ready_action_results=ready_action_results, **frame_args)
            if native_drag:
                frame = movement_frame(combat, req.entity_id, 0)
                frame['voluntary_drag_move'] = True
                save_movement_frame(combat, req.entity_id, frame)
            return response

        if ordinary_return_due(combat, req):
            return stage_move_return(session, combat, req, turn_state=ts, stand_result=stand_result, evasive=evasive,
                opp_results=opp_results, movement_cost=movement_cost, movement_cost_breakdown=movement_cost_breakdown,
                grapple_drag=grapple_drag, phase='ready', movement_start=cur, moved_distance=moved_distance,
                movement_stop=movement_stop, ready_action_results=ready_action_results,
                ready_trigger_index=index, ready_triggers=ready_triggers)

    from services.combat_fall_move_service import GROUP, TRIGGER as FALL_TRIGGER, start_move_participant_fall
    from services.combat_hazard_decision_service import movement_hazard_with_choice
    owner_id = str(req.entity_id)
    hazard_targets = (continuation or {}).get('hazard_targets')
    hazard_results = dict((continuation or {}).get('hazard_results') or {})
    fall_group = deepcopy((continuation or {}).get(GROUP))
    if hazard_targets is None:
        hazard_targets = []
        if (moved_distance > 0 and positions.get(owner_id) == destination
                and (air_step or {}).get('last', True)):
            hazard_targets.append(owner_id)
        if moved_distance > 0:
            hazard_targets.extend(dragged['target_id'] for dragged in (grapple_drag or {}).get('targets', [])
                if dragged.get('applied') and positions.get(dragged['target_id']) == dragged['to'])
    entered = {trigger['target_id']: trigger['to'] for trigger in ready_triggers if trigger['from'] != trigger['to']}
    for identity in hazard_targets:
        if identity in hazard_results or identity not in positions:
            continue
        hazard = prompt = None
        handled = False
        if (not req.jump_mode or jump_contact) and (fall_group is not None or positions[identity] == entered.get(identity)):
            participants = {target: entered[target] for target in hazard_targets
                if target not in hazard_results and target in entered and positions.get(target) == entered[target]}
            if moved_distance != 1:
                participants = {identity: participants[identity]} if identity in participants else {}
            drag_motion = None
            if drag_fall and moved_distance == 1 and positions.get(owner_id) == entered.get(owner_id):
                drag_motion = {'request': drag_request, 'route_stamp': route_context['drag_fall_route'],
                    'ai_move': route_context['ai_drag_move'],
                    'owner_from': cur, 'owner_to': positions[owner_id], 'movement_cost': movement_cost,
                    'movement_used': _get_ts(combat, owner_id)['movement_used'],
                    'targets': {row['target_id']: row for row in drag['targets']
                        if row['target_id'] in dragged_enemies}}
            handled, hazard, prompt, fall_group = await start_move_participant_fall(db, session, combat,
                owner_id=owner_id, target_id=identity, position=positions[identity], participants=participants,
                fall_group=fall_group, request_id=req.request_id, drag_motion=drag_motion)
            if handled and jump_contact:
                movement_cost_breakdown['jump'].update(
                    landing_model='authored_drop', fall_entry=deepcopy(entered[identity]))
        if not handled and identity in positions:
            hazard, prompt = await movement_hazard_with_choice(db, session=session, combat=combat,
                entity_id=identity, position=positions[identity], owner_id=owner_id,
                request_id=req.request_id)
        positions = dict(combat.entity_positions or {})
        if prompt:
            response = await pause_move(db, session, combat, req, entity_name=entity_name,
                pending_prompt=prompt, enemy_inventory_before=enemy_inventory_before,
                turn_state=_get_ts(combat, req.entity_id), stand_result=stand_result, evasive=evasive,
                opp_results=opp_results, movement_cost=movement_cost, movement_cost_breakdown=movement_cost_breakdown,
                grapple_drag=grapple_drag, phase='hazard', movement_start=cur, moved_distance=moved_distance,
                movement_stop=movement_stop, ready_action_results=ready_action_results,
                ready_trigger_index=len(ready_triggers), ready_triggers=ready_triggers,
                hazard_targets=hazard_targets, hazard_results=hazard_results, fall_group=fall_group)
            if drag_fall:
                response['grapple_drag'] = deepcopy(grapple_drag)
            if native_drag:
                frame = movement_frame(combat, owner_id, 0)
                frame['voluntary_drag_move'] = True
                save_movement_frame(combat, owner_id, frame)
            return response
        hazard_results[identity] = hazard
        if hazard and not hazard.get('protected'):
            db.add(GameLog(session_id=session_id, role='system', content=hazard_result_to_log_text(hazard),
                log_type='combat', dice_result={'hazard': hazard}))
        if ordinary_return_due(combat, req):
            return stage_move_return(session, combat, req, turn_state=_get_ts(combat, req.entity_id),
                stand_result=stand_result, evasive=evasive, opp_results=opp_results, movement_cost=movement_cost,
                movement_cost_breakdown=movement_cost_breakdown, grapple_drag=grapple_drag, phase='hazard',
                movement_start=cur, moved_distance=moved_distance, movement_stop=movement_stop,
                ready_action_results=ready_action_results, ready_trigger_index=len(ready_triggers),
                ready_triggers=ready_triggers, hazard_targets=hazard_targets, hazard_results=hazard_results,
                fall_group=fall_group)
    falls = {identity: hazard for identity, hazard in hazard_results.items()
        if (hazard or {}).get('trigger') == FALL_TRIGGER}
    if falls:
        from services.combat_pushing_service import _release_separated_grapples

        # Compare the final elevations only after every creature on this step
        # has landed or begun its protected descent.
        enemies = list((session.game_state or {}).get('enemies') or [])
        released = {}
        for identity in falls:
            updates = await _release_separated_grapples(db, session, combat, enemies, identity, include_altitude=True)
            released.update((entry['target_id'], entry) for entry in updates)
        if released:
            session.game_state = {**session.game_state, 'enemies': enemies}
            flag_modified(session, 'game_state')
            for identity in falls.keys() & released.keys():
                hazard = falls[identity]
                conditions = released[identity]['conditions']
                hazard['conditions'] = deepcopy(conditions)
                if hazard.get('target_state'):
                    hazard['target_state']['conditions'] = deepcopy(conditions)
        if owner_id in falls:
            destination = positions.get(owner_id, destination)
        if owner_id in falls or owner_id in released:
            mover = await load_movement_actor(db, session, owner_id)
            stand_result.conditions = list(movement_value(mover, 'conditions', []) or [])

    hazard_result = next((hazard_results[identity] for identity in hazard_targets if hazard_results.get(identity)), None)
    for dragged in (grapple_drag or {}).get('targets', []):
        identity = dragged['target_id']
        if hazard_results.get(identity):
            dragged['hazard_result'] = hazard_results[identity]
        if identity in falls and identity in positions:
            dragged['to'] = deepcopy(positions[identity])

    if jump_contact and moved_distance > 0 and not (hazard_result or {}).get('protected'):
        from services.combat_jump_service import settle_unconscious_landing
        mover = await db.get(Character, req.entity_id)
        if settle_unconscious_landing(mover, movement_cost_breakdown['jump']):
            stand_result.conditions = list(mover.conditions or [])
            if hazard_result:
                hazard_result['conditions'] = list(mover.conditions or [])

    from services.combat_rescue_service import release_rescue, rescue_candidate
    moving_character = await db.get(Character, req.entity_id)
    rescued = await rescue_candidate(db, moving_character, positions)
    if rescued and (owner_id in falls or str(rescued.id) in falls):
        reach = max(5, int((moving_character.derived or {}).get('grapple_reach_ft', 5)))
        height = abs(positions[owner_id].get('z', 0) - positions[str(rescued.id)].get('z', 0))
        if height > reach:
            release_rescue(moving_character, rescued)

    stop_evasive(req.entity_id)
    # 借机攻击后检查战斗是否结束
    opp_combat_over, opp_outcome = False, None
    from services.encounter_objectives import automatic_objective
    if route_context is None and (opp_results or hazard_result or ready_action_results or automatic_objective(combat)):
        opp_state   = session.game_state or {}
        opp_enemies = list(opp_state.get("enemies", []))
        opp_combat_over, opp_outcome = await check_and_cleanup_combat_outcome(
            db,
            session=session,
            session_id=session_id,
            enemies=opp_enemies,
            check_combat_over=svc.check_combat_over,
        )

    movement_payload = _build_movement_payload(
        entity_id=str(req.entity_id),
        entity_name=entity_name,
        start=cur,
        destination=destination,
        moved_distance=moved_distance,
        movement_cost=movement_cost,
        movement_cost_breakdown=movement_cost_breakdown,
        movement_stop=movement_stop,
        stand_result=stand_result,
        turn_state=ts,
        grapple_drag=grapple_drag,
    )
    if evasive:
        movement_payload['evasive_footwork'] = {**evasive, 'ended': True}
    if (movement_cost_breakdown or {}).get('jump'):
        jump = movement_cost_breakdown['jump']
        movement_payload['jump'] = jump_contact_payload(jump, destination, moved=moved_distance > 0)
    movement_narration = _format_movement_narration(movement_payload)
    jump = movement_payload.get('jump')
    if jump and jump['landed']:
        movement_narration += f" {'助跑' if jump['mode'] == 'running' else '立定'}跳远{jump['jump_distance_feet']}尺。"
        landing = jump.get('landing_check')
        if landing:
            movement_narration += f" 落地杂技{landing['total']}对DC10，{'站稳' if landing['success'] else '倒地'}。"
    elif jump and (movement_stop or {}).get('reason') == 'jump_capacity_changed':
        movement_narration += ' 跳跃能力已改变，起跳取消；未消耗本段移动力。'
    if evasive:
        movement_narration += f" 闪避步法：本次移动期间AC+{evasive['ac_bonus']}，现已随停步结束。"
    if route_context is None and (moved_distance > 0 or stand_result.stood_up or movement_stop or grapple_drag):
        db.add(GameLog(
            session_id=session_id,
            role="system",
            content=movement_narration,
            log_type="combat",
            dice_result=movement_payload,
        ))

    combat_changed = bool(
        cur is None
        or destination != cur
        or stand_result.stood_up
        or movement_stop
        or grapple_drag
        or opp_results
        or ready_action_results
        or hazard_result
        or opp_combat_over
    )
    if combat_changed:
        await commit_revisioned(
            db,
            session,
            session_changed=bool(opp_combat_over) or enemy_inventory_snapshot(session) != enemy_inventory_before,
            combat_changed=True,
        )
    else:
        # JSON helpers may assign normalized values even for an exact same-cell
        # request. Discard those transient assignments before any later query
        # can autoflush them.
        from services.state_revision_service import COMBAT_BATCH_KEY
        if db.sync_session.info.get(COMBAT_BATCH_KEY):
            await db.flush()
        else:
            await db.rollback()
        await db.refresh(session)
        await db.refresh(combat)
        positions = dict(combat.entity_positions or {})
        destination = dict(positions.get(str(req.entity_id)) or destination)
        ts = _get_ts(combat, req.entity_id)

    combat_snapshot = None
    if not opp_combat_over:
        combat_snapshot = await _build_combat_snapshot(
            db,
            session,
            combat,
            viewer_character_id=str(req.entity_id),
        )

    opportunity_attacks = [
        {"attacker": o["attacker"], "target": o["target"], **o["result"]}
        for o in opp_results
    ]
    # 多人联机：广播位置变更
    from schemas.ws_events import CombatUpdate, EntityMoved
    if opp_combat_over:
        await _broadcast_combat(
            session,
            combat,
            CombatUpdate(
                combat=None,
                actor_id=str(req.entity_id),
                actor_name=entity_name,
                action="movement",
                narration=movement_narration,
                entity_positions=positions,
                movement=movement_payload,
                dice_result=movement_payload,
                special_action=movement_payload,
                hazard_result=hazard_result,
                ready_action_results=ready_action_results,
                opportunity_attacks=opportunity_attacks,
                combat_over=True,
                outcome=opp_outcome,
            ),
            db=db,
        )
    elif combat_changed:
        await _broadcast_combat(session, combat, EntityMoved(
            entity_id=req.entity_id,
            position=destination,
            narration=movement_narration,
            movement=movement_payload,
            dice_result=movement_payload,
            special_action=movement_payload,
            hazard_result=hazard_result,
            ready_action_results=ready_action_results,
            opportunity_attacks=opportunity_attacks,
            combat_over=False,
            outcome=None,
        ), db=db)
        for dragged in (grapple_drag or {}).get("targets") or []:
            if not dragged.get("applied"):
                continue
            await _broadcast_combat(session, combat, EntityMoved(
                entity_id=dragged["target_id"],
                position=dict(dragged["to"]),
                hazard_result=None,
            ), db=db)
    return {
        "session_revision":        int(session.session_revision or 0),
        "combat_revision":         int(session.combat_revision or 0),
        "entity_id":               req.entity_id,
        "x":                       destination["x"],
        "y":                       destination["y"],
        "positions":               positions,
        "entity_positions":        positions,
        "combat":                  combat_snapshot,
        "hazard_result":           hazard_result,
        "hazard_results":          [hazard_results[identity] for identity in hazard_targets if hazard_results.get(identity)],
        "turn_state":              ts,
        "movement_used":           ts["movement_used"],
        "movement_max":            ts["movement_max"],
        "stood_up":                stand_result.stood_up,
        "stand_up_cost":           stand_result.movement_cost,
        "conditions":              stand_result.conditions,
        "narration":               movement_narration,
        "movement":                movement_payload,
        "dice_result":             movement_payload,
        "special_action":          movement_payload,
        "movement_stop":           movement_stop,
        "movement_cost":           movement_cost,
        "movement_steps":          (movement_cost_breakdown or {}).get("steps", moved_distance),
        "movement_path":           (movement_cost_breakdown or {}).get("path", []),
        "difficult_terrain_extra": (movement_cost_breakdown or {}).get("difficult_terrain_extra", 0),
        "difficult_terrain_cells": (movement_cost_breakdown or {}).get("difficult_terrain_cells", []),
        "ignores_difficult_terrain": (movement_cost_breakdown or {}).get("ignores_difficult_terrain", False),
        "grapple_drag":            grapple_drag,
        "ready_action_results":    ready_action_results,
        "opportunity_attacks":     opportunity_attacks,
        "combat_over":             opp_combat_over,
        "outcome":                 opp_outcome,
    }


async def _apply_stand_up_for_moving_entity(db, session, entity_id: str, turn_state: dict, *,
        allow_laughter_crawl=False, continue_crawling=False):
    state = session.game_state or {}
    for enemy in state.get("enemies", []) or []:
        if str(enemy.get("id")) != str(entity_id):
            continue
        try:
            result = apply_stand_up_from_prone(
                turn_state,
                enemy.get("conditions", []),
                enemy.get("condition_durations") or {},
                allow_laughter_crawl=allow_laughter_crawl,
                continue_crawling=continue_crawling,
            )
        except MovementRuleError as exc:
            raise HTTPException(400, _movement_rule_error_detail(exc)) from exc
        if result.stood_up:
            enemy["conditions"] = result.conditions
            session.game_state = dict(state)
            flag_modified(session, "game_state")
        return result

    character = await db.get(Character, entity_id)
    if not character:
        return apply_stand_up_from_prone(turn_state, [])
    try:
        result = apply_stand_up_from_prone(
            turn_state,
            character.conditions or [],
            getattr(character, "condition_durations", None) or {},
            allow_laughter_crawl=allow_laughter_crawl,
            continue_crawling=continue_crawling,
        )
    except MovementRuleError as exc:
        raise HTTPException(400, _movement_rule_error_detail(exc)) from exc
    if result.stood_up:
        character.conditions = result.conditions
        flag_modified(character, 'conditions')
    return result


async def _get_moving_condition_durations(db, session, entity_id: str) -> dict:
    state = session.game_state or {}
    for enemy in state.get("enemies", []) or []:
        if str(enemy.get("id")) == str(entity_id):
            return dict(enemy.get("condition_durations") or {})
    character = await db.get(Character, entity_id)
    if not character:
        return {}
    return dict(character.condition_durations or {})


async def _get_grapple_drag_candidates(db, session, actor_id: str, positions=None) -> list[dict]:
    state = session.game_state or {}
    candidates: list[dict] = []
    for enemy in state.get("enemies", []) or []:
        if str(enemy.get("id")) == str(actor_id):
            continue
        candidates.append({
            "id": str(enemy.get("id")),
            "name": enemy.get("name") or "Target",
            "conditions": list(enemy.get("conditions") or []),
            "condition_durations": dict(enemy.get("condition_durations") or {}),
            "is_enemy": True,
        })

    result = await db.execute(
        select(Character).where(Character.session_id == str(session.id))
    )
    for character in result.scalars().all():
        if str(character.id) == str(actor_id):
            continue
        candidates.append({
            "id": str(character.id),
            "name": character.name,
            "conditions": list(character.conditions or []),
            "condition_durations": dict(character.condition_durations or {}),
            "is_enemy": False,
        })
    from services.combat_rescue_service import rescue_candidate
    actor=await db.get(Character,actor_id)
    target=await rescue_candidate(db,actor,positions)
    if target:
        candidates=[c for c in candidates if c['id']!=str(target.id)]
        candidates.append({'id':str(target.id),'name':target.name,'conditions':['grappled'],
            'condition_durations':{'grappled':{'source_id':str(actor_id)}},'rescue':True})
    return candidates


async def _get_entity_name(db, session, entity_id: str) -> str:
    state = session.game_state or {}
    for enemy in state.get("enemies", []) or []:
        if str(enemy.get("id")) == str(entity_id):
            return str(enemy.get("name") or entity_id)
    character = await db.get(Character, entity_id)
    if character:
        return character.name
    return str(entity_id)


def _build_movement_payload(
    *,
    entity_id: str,
    entity_name: str,
    start: dict | None,
    destination: dict,
    moved_distance: int,
    movement_cost: int,
    movement_cost_breakdown: dict | None,
    movement_stop: dict | None,
    stand_result,
    turn_state: dict,
    grapple_drag: dict | None,
) -> dict:
    movement_used = int(turn_state.get("movement_used", 0) or 0)
    movement_max = int(turn_state.get("movement_max", 0) or 0)
    movement_steps = int((movement_cost_breakdown or {}).get("steps", moved_distance) or 0)
    payload = {
        "type": "movement",
        "entity_id": str(entity_id),
        "entity_name": entity_name,
        "from": dict(start) if start else None,
        "to": dict(destination),
        "position": dict(destination),
        "steps": moved_distance,
        "distance_ft": moved_distance * 5,
        "movement_cost": int(movement_cost or 0),
        "movement_steps": movement_steps,
        "movement_path": list((movement_cost_breakdown or {}).get("path", [])),
        "difficult_terrain_extra": int((movement_cost_breakdown or {}).get("difficult_terrain_extra", 0) or 0),
        "difficult_terrain_cells": list((movement_cost_breakdown or {}).get("difficult_terrain_cells", [])),
        "ignores_difficult_terrain": bool((movement_cost_breakdown or {}).get("ignores_difficult_terrain", False)),
        "movement_stop": movement_stop,
        "stood_up": bool(getattr(stand_result, "stood_up", False)),
        "stand_up_cost": int(getattr(stand_result, "movement_cost", 0) or 0),
        "conditions": list(getattr(stand_result, "conditions", []) or []),
        "movement_used": movement_used,
        "movement_max": movement_max,
        "movement_remaining": max(0, movement_max - movement_used),
    }
    if grapple_drag:
        payload["grapple_drag"] = grapple_drag
    return payload


def _format_movement_narration(movement: dict) -> str:
    actor = movement.get("entity_name") or movement.get("entity_id") or "A combatant"
    start = movement.get("from") or {}
    destination = movement.get("to") or {}
    if movement.get("stood_up") and not movement.get("steps"):
        return f"{actor} stands up."
    route = ""
    if start.get("x") is not None and destination.get("x") is not None:
        route = f" from ({start.get('x')},{start.get('y')}) to ({destination.get('x')},{destination.get('y')})"
    distance = movement.get("distance_ft") or 0
    cost = movement.get("movement_cost")
    cost_text = f", costing {cost} movement" if cost else ""
    stop = movement.get("movement_stop")
    stop_text = " and is stopped" if isinstance(stop, dict) and stop.get("applied") else ""
    return f"{actor} moves {distance} ft{route}{cost_text}{stop_text}."


def _grapple_drag_error_detail(drag_result: dict | None) -> str:
    reason = (drag_result or {}).get("blocked_reason") or ""
    if reason == "occupied":
        return "Cannot drag grappled target into an occupied space"
    if reason == "blocked_terrain":
        return "Cannot drag grappled target through blocking terrain"
    if reason == "out_of_bounds":
        return "Cannot drag grappled target out of bounds"
    return "Cannot drag grappled target"


def _movement_rule_error_detail(exc: MovementRuleError) -> str:
    if str(exc) == 'hideous_laughter_blocks_standing':
        return '塔莎狂笑术期间不能起身或跳跃，可以匍匐移动。'
    if str(exc).startswith("speed_zero_condition_blocks"):
        return "Cannot stand up or move while speed is 0"
    if str(exc).startswith("frightened_source_blocks"):
        return "Cannot move closer to the source of fear while frightened"
    return "Not enough movement to stand up from prone"


# ── 法术 ─────────────────────────────────────────────────
