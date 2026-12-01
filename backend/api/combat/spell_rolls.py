"""
api.combat.spell_rolls — two-step spell roll and confirmation endpoints.
"""
from copy import deepcopy
from uuid import uuid4

from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_command_service import assert_no_pending_reaction
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Character, CombatState, GameLog
from api.deps import assert_can_act, assert_session_access, assert_character_in_session, get_session_or_404, get_user_id
from api.combat._shared import (
    _assert_expected_turn_token,
    _DEFAULT_TS,
    _broadcast_combat,
    _get_ts, _save_ts,
)
from services.combat_pending_spell_service import (
    find_pending_spell,
)
from api.combat.schemas import SpellConfirmRequest, SpellRollRequest
from services.combat_spell_confirm_service import confirm_pending_spell, spell_actor_class
from services.combat_spell_prepare_service import prepare_spell_roll
from services.combat_spell_roll_service import (
    CombatSpellRollError,
)
from services.combat_spell_resolution_service import (
    CombatSpellResolutionError,
)
from services.bardic_inspiration_service import BardicInspirationError
from services.combat_bardic_spell_save_reaction_service import (
    build_pending_bardic_spell_save_reaction,
    store_pending_bardic_spell_save_reaction,
)
from services.combat_narrator import narrate_action
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.spell_service import spell_service
from services.state_revision_service import commit_revisioned
from services.combat_command_service import (
    assert_no_pending_smite, assert_no_pending_attack, assert_no_pending_spell, remember_combat_response,
    replay_for_current_operator,
)
from services.combat_spell_application_service import roll_server_bardic_spell_save
from services.combat_spell_save_phase_service import SpellSavePending
from services.combat_spell_hit_reaction_service import SpellHitPending
from services.combat_banishment_return_ray_service import RayReturnPending, decorate_ray_return, ray_return_event
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/spell-roll", response_model=CombatActionResult)
async def spell_roll(
    session_id: str,
    req: SpellRollRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    两步施法 Step 1：验证法术/法术位/目标，返回将要掷的骰子信息。
    不实际掷伤害骰、不消耗法术位、不应用效果。
    将 pending_spell 存入 turn_states。
    """
    return await prepare_spell_command(session_id, req, db, user_id)


async def prepare_spell_command(session_id, req, db, user_id, *, direct=False):
    """Keep the original payload for replay; resolve references only for execution."""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    receipt_key = f"spell-roll:{req.request_id}"
    payload = req.model_dump(exclude={"d20_value", "second_d20_value"}
        | ({'ray_targeting'} if req.ray_targeting is None else set())
        | ({'spell_damage_type'} if req.spell_damage_type is None else set())
        | ({'area_include_origin'} if req.area_include_origin is None else set())
        | ({'area_face_offset_ft'} if req.area_face_offset_ft is None else set()))
    replay = await replay_for_current_operator(db, session, user_id, receipt_key, payload)
    if replay is not None:
        return replay
    from services.combat_boss_command_service import assert_no_pending_boss_window
    assert_no_pending_boss_window(session)
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")
    # 多人联机：校验该用户有权操作施法者
    await assert_can_act(session, user_id, req.caster_id, db)

    caster = await db.get(Character, req.caster_id)
    if not caster:
        raise HTTPException(404, "施法者不存在")
    from services.spell_reference_service import canonical_spell_name
    try:
        spell_name = canonical_spell_name(req.spell_name, caster)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    spell = spell_service.get(spell_name)
    if not spell:
        raise HTTPException(400, f"未知法术：{req.spell_name}")

    from services.combat_disguise_service import is_subtle_disguise
    private_disguise = is_subtle_disguise(spell, {'metamagic': req.metamagic})
    if direct:
        from services.combat_spell_roll_service import spell_requires_attack_roll
        if spell_requires_attack_roll(spell_name, spell) and not spell.get('aoe'):
            raise HTTPException(400, '该法术需要先进行法术攻击检定，请使用 spell-roll 流程')
    from services.combat_toll_the_dead_service import is_toll
    # Older clients submit level 1 even for a cantrip. Keep the original
    # request for receipt matching and use the actual level for execution.
    spell_level = 0 if is_toll(spell) else req.spell_level
    err = spell_service.validate_slot_level(spell_name, spell_level)
    if err:
        raise HTTPException(400, err)

    # ── 检查行动配额 ──
    await assert_character_in_session(caster, session, db)

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat_obj = combat_result.scalars().first()
    if not combat_obj:
        raise HTTPException(404, "战斗状态不存在")
    if str(combat_obj.id) != req.combat_id:
        raise HTTPException(409, "法术所属战斗已经变化，请刷新")
    _assert_expected_turn_token(combat_obj, req.expected_turn_token, detail_prefix="Spell roll")
    assert_no_pending_attack(combat_obj)
    assert_no_pending_smite(combat_obj)
    await assert_no_pending_reaction(db, combat_obj)
    assert_no_pending_spell(combat_obj)
    try:
        prepared = await prepare_spell_roll(
            db,
            combat_obj=combat_obj,
            session=session,
            caster=caster,
            caster_id=req.caster_id,
            spell_name=spell_name,
            spell_level=spell_level,
            spell=spell,
            target_id=req.target_id,
            target_ids=req.target_ids,
            aoe_center=req.aoe_center,
            illusion_placement=req.illusion_placement,
            disguise_cast=req.disguise_cast,
            area_include_origin=req.area_include_origin,
            area_face_offset_ft=req.area_face_offset_ft,
            destination=req.destination, metamagic=req.metamagic,
            ray_targeting=req.ray_targeting,
            **({'spell_damage_type': req.spell_damage_type} if req.spell_damage_type is not None else {}),
            enemies=list((session.game_state or {}).get("enemies", [])),
            d20_value=None,
            second_d20_value=None,
            default_turn_state=_DEFAULT_TS,
            get_turn_state=_get_ts,
            consume_slot=spell_service.consume_slot,
            calc_upcast_dice=spell_service.calc_upcast_dice,
        )
    except CombatSpellRollError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    prepared.pending_spell.update({"combat_id": str(combat_obj.id), "turn_token": req.expected_turn_token})
    if req.metamagic == 'subtle':
        from services.metamagic_service import SUBTLE_ROLL_ORIGIN
        prepared.pending_spell[SUBTLE_ROLL_ORIGIN] = {'key': receipt_key, 'payload': deepcopy(payload)}
    from services.combat_area_cast_service import is_thunderwave
    if is_thunderwave(spell):
        prepared.pending_spell['area_roll_origin'] = {'key': receipt_key, 'payload': deepcopy(payload)}
    elif prepared.pending_spell.get('area_plan'):
        prepared.pending_spell['area_absorb_roll_origin'] = {'key': receipt_key, 'payload': deepcopy(payload)}
    if spell.get('name_en') == 'Acid Splash':
        prepared.pending_spell['acid_absorb_roll_origin'] = {'key': receipt_key, 'payload': deepcopy(payload)}
    if prepared.pending_spell.get('ray_sequence'):
        prepared.pending_spell['ray_roll_origin'] = {'key': receipt_key, 'payload': deepcopy(payload)}
    _save_ts(combat_obj, req.caster_id, prepared.turn_state)
    spell_prepare_result = {
        "type": "spell_prepare",
        "actor_id": str(req.caster_id),
        "actor_name": caster.name,
        "spell_name": spell_name,
        "spell_level": spell_level,
        "spell_type": spell["type"],
        "damage_dice": prepared.damage_dice,
        "heal_dice": prepared.heal_dice,
        "save_type": prepared.save_type,
        "save_dc": prepared.spell_save_dc if prepared.save_type else None,
        "is_cantrip": prepared.is_cantrip,
        "is_aoe": prepared.is_aoe,
        "is_concentration": prepared.is_concentration,
        "target_count": len(prepared.targets),
        "spell_attack_required": prepared.spell_attack_required,
        "attack_roll": prepared.attack_roll_result,
        "hit": prepared.attack_roll_result.get("hit") if prepared.attack_roll_result else None,
        "is_crit": prepared.attack_roll_result.get("is_crit") if prepared.attack_roll_result else None,
    }
    if prepared.pending_spell.get("aoe_center") is not None:
        spell_prepare_result["aoe_center"] = prepared.pending_spell["aoe_center"]
    target_names = ", ".join(
        str(target.get("name"))
        for target in prepared.targets
        if isinstance(target, dict) and target.get("name")
    )
    narration = (
        f"{caster.name} prepares {spell_name} toward {target_names}."
        if target_names
        else f"{caster.name} prepares {spell_name}."
    )

    spell_log = GameLog(
        id=str(uuid4()),
        session_id=session_id,
        role="player" if caster.is_player else f"companion_{caster.name}",
        content=narration,
        log_type="combat",
        dice_result=spell_prepare_result,
        visibility={'visible_to_user_ids': [str(user_id)]} if private_disguise else None,
    )
    db.add(spell_log)
    response = {
        "log_id": spell_log.id,
        "log_role": spell_log.role,
        "combat_id": str(combat_obj.id),
        "combat_revision": int(session.combat_revision or 0) + 1,
        "action": "spell_roll",
        "narration": narration,
        "spell_name": req.spell_name,
        "spell_level": spell_level,
        "spell_type": spell["type"],
        "damage_dice": prepared.damage_dice,
        "heal_dice": prepared.heal_dice,
        "save_type": prepared.save_type,
        "save_dc": prepared.spell_save_dc if prepared.save_type else None,
        "is_cantrip": prepared.is_cantrip,
        "is_aoe": prepared.is_aoe,
        "is_concentration": prepared.is_concentration,
        "targets": prepared.targets,
        "pending_spell_id": prepared.pending_spell["pending_spell_id"],
        "turn_state": public_move_state(prepared.turn_state),
        "spell_attack_required": prepared.spell_attack_required,
        "attack_roll": prepared.attack_roll_result,
        "hit": prepared.attack_roll_result.get("hit") if prepared.attack_roll_result else None,
        "is_crit": prepared.attack_roll_result.get("is_crit") if prepared.attack_roll_result else None,
        "dice_result": spell_prepare_result,
        "special_action": spell_prepare_result,
    }
    remember_combat_response(session, key=receipt_key, combat_id=str(combat_obj.id),
                             actor_id=req.caster_id, payload=payload, response=response)
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)

    await _broadcast_combat(
        session,
        combat_obj,
        CombatUpdate() if private_disguise else CombatUpdate(
            log_id=spell_log.id,
            log_role=spell_log.role,
            actor_id=str(req.caster_id),
            actor_name=caster.name,
            narration=narration,
            action="spell_roll",
            dice_result=spell_prepare_result,
            special_action=spell_prepare_result,
        ),
        db=db,
    )

    from api.combat._shared import _project_combat_event_for_user
    return await _project_combat_event_for_user(db, session, user_id, response)


@router.post("/combat/{session_id}/spell-confirm", response_model=CombatActionResult)
async def spell_confirm(
    session_id: str,
    req: SpellConfirmRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    两步施法 Step 2：掷伤害/治疗骰，消耗法术位，应用效果。
    必须在 /spell-roll 之后调用。
    """
    return await confirm_spell_command(session_id, req, db, user_id)


async def confirm_spell_command(session_id, req, db, user_id, *, project_response=True):
    async def project(response):
        if not project_response:
            return response
        from api.combat._shared import _project_combat_event_for_user
        return await _project_combat_event_for_user(db, session, user_id, response)

    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    receipt_key = f"spell-confirm:{req.pending_spell_id}"
    # Keep preexisting receipt fingerprints when no completion aim was supplied.
    aim_fields = {'targets': 'completion_target_ids', 'center': 'completion_aoe_center',
        'destination': 'completion_destination', 'direction': 'completion_aoe_direction',
        'include_origin': 'completion_area_include_origin', 'face_offset_ft': 'completion_area_face_offset_ft'}
    aim = {key: getattr(req, field) for key, field in aim_fields.items()}
    payload = req.model_dump(exclude={"damage_values", "bardic_inspiration_roll",
        *(field for key, field in aim_fields.items() if aim[key] is None)})
    replay = await replay_for_current_operator(db, session, user_id, receipt_key, payload)
    if replay is not None:
        from services.enemy_area_push_feather_fall_service import require_waiting_direct_ally_origin

        await require_waiting_direct_ally_origin(db, session, req.pending_spell_id)
        return replay

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat_obj = combat_result.scalars().first()
    if not combat_obj:
        raise HTTPException(404, "战斗状态不存在")

    assert_no_pending_attack(combat_obj)
    assert_no_pending_smite(combat_obj)
    await assert_no_pending_reaction(db, combat_obj)
    await db.refresh(session)

    # ── 查找 pending_spell ──
    caster_entity_id, pending = find_pending_spell(
        dict(combat_obj.turn_states or {}),
        req.pending_spell_id,
    )

    from services.combat_slow_spell_delay_service import activate_delayed_spell, find_delayed_spell, requires_slow_spell_roll

    delayed = None
    if not pending:
        caster_entity_id, delayed = find_delayed_spell(combat_obj, req.pending_spell_id)
        if not delayed:
            raise HTTPException(404, "未找到待处理的施法，可能已过期或 ID 错误")

    # 多人联机：校验该用户有权操作 pending_spell 的施法者
    await assert_can_act(session, user_id, caster_entity_id, db, allow_incapacitated=True)
    caster = await db.get(Character, caster_entity_id)
    if not caster:
        raise HTTPException(404, "施法者不存在")
    await assert_character_in_session(caster, session, db)
    if not delayed and any(value is not None for value in aim.values()):
        raise HTTPException(400, '等待完成的延后法术才可重选目标和落点。')
    if delayed:
        assert_no_pending_spell(combat_obj)
        if 'ai_context' in delayed['cast']:
            from services.character_control_service import is_ai_controlled
            from api.combat.ai_turn_spell import finish_ai_slow_spell_as_player

            if is_ai_controlled(session, caster):
                raise HTTPException(409, '请由当前的AI托管回合完成原施法。')
            if req.use_bardic_inspiration or req.bardic_target_id:
                raise HTTPException(400, '完成原施法时，目标可通过自己的豁免窗口选择。')
            return await project(await finish_ai_slow_spell_as_player(db, session, combat_obj, caster, delayed,
                {'receipt_key': receipt_key, 'payload': payload}, user_id, **aim))
        pending = await activate_delayed_spell(db, session, combat_obj, caster, delayed, **aim)
    if pending.get("combat_id") and pending["combat_id"] != str(combat_obj.id):
        raise HTTPException(409, "待处理法术不属于当前战斗")
    _assert_expected_turn_token(combat_obj, pending.get("turn_token"), detail_prefix="Spell confirmation")
    from services.metamagic_service import require_subtle_roll_receipt
    require_subtle_roll_receipt(session, combat_obj, caster_entity_id, pending)
    if req.use_bardic_inspiration:
        bardic_target_id = req.bardic_target_id
        pending_targets = list(pending.get("target_ids") or [])
        if bardic_target_id is None and len(pending_targets) == 1:
            bardic_target_id = pending_targets[0]
        if bardic_target_id is not None and str(bardic_target_id) != str(caster_entity_id):
            await assert_can_act(
                session,
                user_id,
                str(bardic_target_id),
                db,
                require_current_turn=False,
                allow_incapacitated=True,
            )

    from services.combat_spell_reference_service import saved_spell_name
    from services.combat_blight_cast_service import saved_blight_cast
    from services.combat_toll_cast_service import saved_toll_cast
    toll_cast = saved_toll_cast(pending)
    original_cast = saved_blight_cast(pending) or toll_cast
    spell_name = saved_spell_name(pending,
        snapshot=original_cast['spell'] if original_cast else (pending.get('save_resolution') or pending.get('hit_resolution') or {}).get('spell'))

    spell = original_cast['spell'] if original_cast else spell_service.get(spell_name)
    if not spell:
        raise HTTPException(400, f"未知法术：{spell_name}")
    if pending.get('area_roll_origin'):
        from services.ready_weapon_shield_counterspell_service import require_area_weapon_roll_receipt
        require_area_weapon_roll_receipt(session, combat_obj, caster_entity_id, pending)
    if 'area_absorb_roll_origin' in pending:
        from services.enemy_spell_shield_counterspell_service import require_area_absorb_roll_receipt
        require_area_absorb_roll_receipt(session, str(combat_obj.id), str(caster_entity_id), pending)
    if 'acid_absorb_roll_origin' in pending:
        from services.enemy_spell_shield_counterspell_service import require_acid_absorb_roll_receipt
        require_acid_absorb_roll_receipt(session, str(combat_obj.id), str(caster_entity_id), pending)
    if pending.get('ray_roll_origin'):
        from services.enemy_spell_shield_counterspell_service import require_active_ray_roll_receipt
        require_active_ray_roll_receipt(session, str(combat_obj.id), str(caster_entity_id), pending)

    # Preserve the caster's exact confirmation choice while another controller decides.
    from services.rule_support_service import spell_admission_error
    unsupported = bool(spell_admission_error(spell_name, spell,
        has_illusion_placement='illusion_placement' in pending, has_disguise_cast='disguise_cast' in pending))
    check_slow_delay = requires_slow_spell_roll(caster, pending, spell)
    pending["confirmation_payload"] = payload
    _save_ts(combat_obj, caster_entity_id, {**_get_ts(combat_obj, caster_entity_id), "pending_spell": pending})
    if session.is_multiplayer and not req.use_bardic_inspiration and not unsupported and not toll_cast and not check_slow_delay:
        prompt = await build_pending_bardic_spell_save_reaction(
            db,
            session=session,
            caster=caster,
            caster_entity_id=str(caster_entity_id),
            pending=pending,
            spell=spell,
            damage_values=None,
            requesting_user_id=user_id,
        )
        if prompt:
            reactor_id = str(prompt["reactor_character_id"])
            turn_state = store_pending_bardic_spell_save_reaction(combat_obj, prompt)
            narration = (
                f"Waiting for {prompt.get('target_name') or 'the target'} to choose whether "
                f"to spend Bardic Inspiration on {spell_name}."
            )
            response = {
                "combat_id": str(combat_obj.id),
                "combat_revision": int(session.combat_revision or 0) + 1,
                "action": "reaction_prompt",
                "narration": narration,
                "pending_spell_id": req.pending_spell_id,
                "target_id": reactor_id,
                "target_name": prompt.get("target_name"),
                "player_can_react": False,
                "reaction_prompt": None,
                "turn_state": None,
            }
            remember_combat_response(session, key=receipt_key, combat_id=str(combat_obj.id),
                                     actor_id=caster_entity_id, payload=payload, response=response)
            await commit_revisioned(db, session, session_changed=False, combat_changed=True)
            await _broadcast_combat(
                session,
                combat_obj,
                CombatUpdate(
                    actor_id=str(caster_entity_id),
                    actor_name=caster.name,
                    narration=narration,
                    action="reaction_prompt",
                    target_id=reactor_id,
                    target_name=prompt.get("target_name"),
                    player_can_react=True,
                    reaction_prompt=prompt,
                ),
                db=db,
            )
            return response

    try:
        bardic_roll = None if unsupported or check_slow_delay else await roll_server_bardic_spell_save(db, target_ids=pending.get("target_ids") or [],
            spell=spell, use_bardic_inspiration=req.use_bardic_inspiration, bardic_target_id=req.bardic_target_id)
        confirmed = await confirm_pending_spell(
            db,
            session_id=session_id,
            combat_obj=combat_obj,
            caster=caster,
            caster_entity_id=caster_entity_id,
            pending=pending,
            spell=spell,
            state=session.game_state or {},
            enemies=list((session.game_state or {}).get("enemies", [])),
            damage_values=None,
            session=session,
            use_bardic_inspiration=req.use_bardic_inspiration,
            bardic_inspiration_roll=bardic_roll,
            bardic_target_id=req.bardic_target_id,
            spell_service_obj=spell_service,
            check_combat_outcome_func=check_and_cleanup_combat_outcome,
            save_origin={'source': 'spell_confirm', 'pending_spell_id': req.pending_spell_id,
                'receipt_key': receipt_key, 'payload': payload},
        )
    except RayReturnPending as waiting:
        response = waiting.response
        remember_combat_response(session, key=receipt_key, combat_id=str(combat_obj.id),
            actor_id=caster_entity_id, payload=payload, response=response)
        await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
        await _broadcast_combat(session, combat_obj, ray_return_event(caster, response), db=db)
        return await project(response)
    except (SpellSavePending, SpellHitPending) as waiting:
        from services.combat_confirmed_spell_response_service import build_waiting_spell_response
        from services.combat_area_spell_continuation_service import area_ready_shield_binder
        response, event = build_waiting_spell_response(session=session, combat=combat_obj, caster=caster,
            pending=pending, prompt=waiting.prompt)
        remember_combat_response(session, key=receipt_key, combat_id=str(combat_obj.id),
            actor_id=caster_entity_id, payload=payload, response=response)
        if bind := area_ready_shield_binder(waiting.prompt):
            bind(session, combat_obj, waiting.prompt)
        await commit_revisioned(db, session, session_changed=bool(pending.get('pending_enemy_spell_shield') or pending.get('pending_enemy_spell_absorb')),
            combat_changed=True)
        await _broadcast_combat(session, combat_obj, event, db=db)
        return await project(response)
    except CombatSpellResolutionError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except BardicInspirationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    from services.enemy_spell_shield_counterspell_service import attach_settled_shields, attach_settled_absorptions
    attach_settled_shields(confirmed, pending)
    attach_settled_absorptions(confirmed, pending)
    # LLM vivid narration for spells
    vivid = None if ('illusion_placement' in pending or 'disguise_cast' in pending
        or confirmed.cancelled or confirmed.dice_detail.get('slow_spell_delayed')
        or confirmed.dice_detail.get('spell_blocked') or confirmed.dice_detail.get('rays')) else await narrate_action(
        actor_name=caster.name,
        actor_class=spell_actor_class(caster),
        target_name=confirmed.spell_target,
        action_type="spell",
        spell_name=spell_name,
        damage=confirmed.damage,
        heal_amount=confirmed.heal,
        damage_type=spell.get("damage_type", ""),
    )
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response
    from services.combat_disguise_service import is_subtle_disguise
    private_disguise = is_subtle_disguise(spell, pending)
    response_payload, event = build_confirmed_spell_response(db, session=session, combat=combat_obj,
        caster=caster, confirmed=confirmed, narration_override=vivid,
        private_log_user_id=str(user_id) if private_disguise else None)
    from services.combat_banishment_return_spell_service import begin_spell_return
    response_payload, event = await begin_spell_return(db, session=session, combat=combat_obj, caster=caster,
        origin={'source': 'spell_confirm', 'pending_spell_id': req.pending_spell_id,
            'receipt_key': receipt_key, 'payload': payload}, response=response_payload, event=event)
    if pending.get('ray_sequence'):
        response_payload = await decorate_ray_return(db, session, combat_obj, pending, response_payload)

    remember_combat_response(session, key=receipt_key, combat_id=str(combat_obj.id),
                             actor_id=caster_entity_id, payload=payload, response=response_payload)
    await commit_revisioned(
        db,
        session,
        session_changed=bool(response_payload.get('combat_over') or pending.get('enemy_spell_shield_effects') or pending.get('enemy_spell_absorb_effects')),
        combat_changed=True,
    )
    await _broadcast_combat(session, combat_obj, event, db=db)


    return await project(response_payload)
