"""
api.combat.ready_actions — Ready action declaration endpoint.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from copy import deepcopy
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Character, CombatState, GameLog
from api.deps import assert_can_act, get_session_or_404, get_user_id
from api.combat._shared import (
    _assert_expected_turn_token,
    _broadcast_combat,
    _build_combat_snapshot,
    _get_ts,
    _save_ts,
)
from api.combat.schemas import ReadyActionRequest
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.combat_action_rules_service import (
    CombatActionRuleError,
    validate_can_take_action,
    validate_can_take_reaction,
)
from services.combat_ready_action_service import (
    READY_TRIGGER_MATCHES,
    build_ready_attack_payload,
    build_ready_move_payload,
    build_ready_spell_actor_state,
    build_ready_spell_payload, READY_TRIGGER_TARGET_DODGES, READY_TRIGGER_TARGET_MOVES,
    set_ready_spell_concentration_hold,
    validate_ready_spell,
)
from services.spell_service import spell_service
from services.state_revision_service import commit_revisioned

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/ready-action", response_model=CombatActionResult)
async def ready_action(
    session_id: str,
    req: ReadyActionRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    session = await get_session_or_404(session_id, db)
    from services.combat_command_service import replay_for_current_operator, remember_combat_response
    payload = req.model_dump(exclude_none=True)
    receipt_key = f'ready:{req.request_id}' if req.request_id else None
    if receipt_key:
        replay = await replay_for_current_operator(db, session, user_id, receipt_key, payload)
        if replay is not None:
            return replay
    from api.combat.mutation_route import require_completed_attack
    await require_completed_attack(session_id, request, db, user_id)
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")
    await assert_can_act(session, user_id, req.entity_id, db)

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")
    if req.combat_id and str(combat.id) != req.combat_id:
        raise HTTPException(409, '准备动作所属战斗已变更，请刷新。')
    _assert_expected_turn_token(combat, req.expected_turn_token, detail_prefix="Ready action")

    turn_order = combat.turn_order or []
    turn_index = combat.current_turn_index or 0
    current = turn_order[turn_index] if 0 <= turn_index < len(turn_order) else None
    current_id = current.get("character_id") if isinstance(current, dict) else None
    if current_id and str(current_id) != str(req.entity_id):
        raise HTTPException(400, "只能在当前角色回合准备动作")

    actor = await db.get(Character, req.entity_id)
    if not actor:
        raise HTTPException(404, "准备动作角色不存在")
    try:
        validate_can_take_action(actor)
        validate_can_take_reaction(actor)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    if req.action_type not in {"attack", "spell", "move"}:
        raise HTTPException(400, "当前仅支持准备攻击或准备法术")
    if req.metamagic == 'twinned' and (req.action_type != 'spell' or not receipt_key):
        raise HTTPException(400, '准备孪生法术需要可保存回执的准备施法。')
    if req.spell_damage_type is not None and req.action_type != 'spell':
        raise HTTPException(400, '只有准备繁彩球可以选择元素伤害类型。')
    dodge_trigger = req.trigger == READY_TRIGGER_TARGET_DODGES
    if req.trigger not in {READY_TRIGGER_TARGET_MOVES, READY_TRIGGER_TARGET_DODGES}:
        raise HTTPException(400, "请选择可识别的准备条件。")
    if dodge_trigger and (req.action_type != 'spell' or not receipt_key
            or req.trigger_match is not None or req.trigger_square is not None
            or req.target_id == req.entity_id):
        raise HTTPException(400, '完成闪避触发需要指定另一名生物，并使用能保存回执的准备施法。')
    if not req.target_id:
        raise HTTPException(400, "准备动作需要先选择目标")

    target_name = await _ready_target_name(db, session, req.target_id)
    if not target_name:
        raise HTTPException(404, "准备动作目标不存在")

    turn_state = _get_ts(combat, req.entity_id)
    from services.combat_action_rules_service import require_slow_action
    require_slow_action(actor, turn_state, 'action')
    if turn_state.get("action_used"):
        raise HTTPException(400, "本回合动作已使用")
    if turn_state.get("reaction_used"):
        raise HTTPException(400, "本回合反应已使用，无法准备动作")

    remaining_slots = None
    actor_state = None
    concentration_started = False
    concentration_spell_name = None
    concentration_effect_updates = []
    if req.action_type == "spell":
        from services.spell_reference_service import canonical_spell_name
        try:
            spell_name = canonical_spell_name(req.spell_name, actor)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        spell = validate_ready_spell(spell_name, req.spell_level)
        from services.combat_blight_service import is_blight, capture_blight_cast
        from services.combat_toll_the_dead_service import is_toll, capture_toll_cast
        from services.combat_area_cast_service import is_shatter, is_burning_hands, is_thunderwave, is_fireball, is_supported_area_spell, capture_area_cast, supports_ready_area_spell
        from services.combat_ice_storm_cast_service import is_ice_storm
        lightning_bolt = spell.get('name_en') == 'Lightning Bolt'
        from services.combat_color_spray_service import is_color_spray
        color_spray = is_color_spray(spell)
        directional_area = is_burning_hands(spell) or is_thunderwave(spell) or lightning_bolt or color_spray
        ice_storm = is_ice_storm(spell) and is_supported_area_spell(spell)
        from services.combat_confusion_cast_service import is_confusion, confusion_point
        from services.combat_slow_cast_service import is_slow, slow_placement
        confusion = is_confusion(spell)
        slow = is_slow(spell)
        from services.combat_core_spell_service import is_sleep
        sleep = is_sleep(spell)
        if req.aoe_center is not None and not (is_shatter(spell) or is_fireball(spell) or ice_storm or confusion or slow or sleep):
            raise HTTPException(400, '该准备法术不支持固定区域中心。')
        if (req.aoe_direction is not None and not directional_area
                or req.area_include_origin is not None and not (directional_area or slow)):
            raise HTTPException(400, '该准备法术不支持范围朝向及原点选择。')
        if req.area_face_offset_ft is not None and not is_thunderwave(spell):
            raise HTTPException(400, '只有雷鸣波可指定出发面偏移。')
        if is_thunderwave(spell):
            from services.combat_thunderwave_target_service import thunderwave_direction, thunderwave_offset
            thunderwave_direction(req.aoe_direction)
            thunderwave_offset(0 if req.area_face_offset_ft is None else req.area_face_offset_ft)
        if is_burning_hands(spell):
            from services.combat_burning_hands_target_service import burning_direction
            burning_direction(req.aoe_direction)
        if color_spray:
            from services.combat_burning_hands_target_service import burning_direction
            burning_direction(req.aoe_direction, name='七彩喷射')
        if lightning_bolt:
            from services.combat_lightning_bolt_target_service import lightning_bolt_direction
            lightning_bolt_direction(req.aoe_direction)
        if is_shatter(spell):
            from services.combat_area_target_service import area_point
            # Ready holds the paid spell. Range, paths and actual occupants are
            # checked on release; the caster can move after declaring it.
            area_point(req.aoe_center)
        if ice_storm:
            from services.combat_ice_storm_target_service import ice_storm_point
            ice_storm_point(req.aoe_center)
        if confusion:
            confusion_point(req.aoe_center)
        if sleep:
            from services.combat_area_target_service import sphere_point
            sphere_point(req.aoe_center, '睡眠术')
        if slow:
            slow_placement(req.aoe_center)
        if is_fireball(spell):
            from services.combat_fireball_target_service import fireball_point
            fireball_point(req.aoe_center)
        object_target_info = None
        if req.spell_target_id is not None:
            if is_blight(spell):
                from services.combat_blight_plant_service import prepare_blight_plant
                object_target_info = prepare_blight_plant(session, combat, actor, req.spell_target_id, validate_range=False)
            elif spell.get('name_en') == 'Fire Bolt':
                from services.combat_object_service import object_target
                object_target_info = object_target(session, combat, actor, req.spell_target_id, validate_range=False)
            else:
                raise HTTPException(400, '该准备法术不支持独立的场景目标。')
        if req.ray_targeting:
            from services.combat_ray_spell_service import is_ray_spell
            if not is_ray_spell(spell):
                raise HTTPException(400, '只有灼热射线可以选择逐束目标模式。')
        effective_spell_level = int(req.spell_level or int(spell.get("level", 0) or 0) or 0)
        if is_toll(spell):
            effective_spell_level = 0
        from services.combat_chromatic_orb_service import prepare_chromatic_orb_plan, bind_chromatic_orb_plan
        orb_plan = prepare_chromatic_orb_plan(spell, effective_spell_level, req.spell_damage_type)
        if orb_plan:
            spell = bind_chromatic_orb_plan(spell, orb_plan)
        from services.artificer_initiate_service import (
            READY_PAYMENT, SOURCE_ID as INITIATE_FREE, SLOT_SOURCE as INITIATE_SLOT,
            resource_result as initiate_resource_result, spend as spend_initiate, validate_action_selection,
        )
        initiate_source = req.spell_resource
        validate_action_selection(actor, spell, effective_spell_level, initiate_source)
        from services.third_caster_learning_service import third_caster_spell_access_error
        from services.rule_support_service import spell_admission_error
        from services.metamagic_service import metamagic_cost, spend_metamagic, tune_spell
        from services.combat_spell_roll_service import validate_spell_turn_state, CombatSpellRollError
        error = spell_admission_error(spell_name, spell, has_illusion_placement=req.illusion_placement is not None,
            has_disguise_cast=req.disguise_cast is not None) or (
                third_caster_spell_access_error(actor, spell_name, spell, effective_spell_level)
                if not initiate_source else None)
        if error:
            raise HTTPException(400, error)
        spell = tune_spell(actor, spell, req.metamagic, spell_level=effective_spell_level)
        from services.combat_core_spell_service import core_spell_kind
        if core_spell_kind(spell_name, spell) == 'stoneskin':
            from services.stoneskin_service import validate_stoneskin_willingness
            await validate_stoneskin_willingness(db, session=session, caster=actor, caster_id=actor.id,
                target_ids=[req.target_id], grid=combat.grid_data)
        try:
            validate_spell_turn_state(turn_state, is_cantrip=spell.get('level', 0) == 0)
        except CombatSpellRollError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        from services.spell_material_service import plan_session_spell_material, pay_spell_material, material_receipt
        from services.cantrip_source_service import bind_spell, CAST_KEY
        from services.cantrip_scaling_service import spell_damage_level
        spell = bind_spell(actor, spell, spell_name=spell_name, source_id=INITIATE_FREE if initiate_source else None)
        from services.combat_ready_illusion_service import capture_ready_illusion
        held_illusion = capture_ready_illusion(session, combat, actor, spell, req, effective_spell_level)
        if dodge_trigger and not held_illusion:
            raise HTTPException(400, '完成闪避触发目前只支持次级幻象和易容术。')
        if held_illusion and req.trigger_match is not None and req.trigger_match.strip().lower() not in READY_TRIGGER_MATCHES:
            raise HTTPException(400, '请选择可识别的准备条件。')
        trigger_square = req.trigger_square.model_dump() if req.trigger_square else None
        if trigger_square is not None:
            from services.combat_area_target_service import sphere_board_position
            if not held_illusion or not sphere_board_position(trigger_square):
                raise HTTPException(400, '请选择当前外观法术可使用的有效战场触发格。')
        from services.eldritch_invocation_service import MASK_OF_MANY_FACES
        disguise_resource = req.disguise_cast.resource if held_illusion and req.disguise_cast else None
        character_level = spell_damage_level(actor)
        native_frost = (receipt_key and spell.get('name_en') == 'Ray of Frost'
            and spell.get('rules_version', '5e_2014') == '5e_2014')
        if spell.get('name_en') == 'Fire Bolt':
            from services.combat_single_spell_service import bind_fire_bolt_damage
            spell = bind_fire_bolt_damage(spell, character_level)
        elif native_frost:
            from services.combat_single_spell_service import bind_ai_frost_damage
            spell = bind_ai_frost_damage(spell, character_level)
        single_snapshot = None
        area_snapshot = capture_area_cast(actor, spell, effective_spell_level) if supports_ready_area_spell(spell) else None
        blight_snapshot = capture_blight_cast(actor, spell, effective_spell_level) if is_blight(spell) else None
        toll_snapshot = capture_toll_cast(actor, spell, effective_spell_level) if is_toll(spell) else None
        if native_frost or spell.get('name_en') in {'Chromatic Orb', 'Ray of Sickness', 'Fire Bolt'}:
            from services.cantrip_source_service import spell_derived
            from services.combat_spell_resolution_service import build_spell_resolution_context
            original_derived = spell_derived(actor, spell)
            single_snapshot = {'spell': deepcopy(spell), 'derived': deepcopy(original_derived),
                'spell_context': build_spell_resolution_context(original_derived)}
        material_plan = await plan_session_spell_material(db, session, actor, spell, target_ids=[req.target_id],
            omit_verbal_somatic=req.metamagic == 'subtle', spell_resource=initiate_source or disguise_resource)
        if disguise_resource is not None and req.disguise_cast.appearance.item_changes:
            from services.disguise_belongings_service import validate_disguise_belongings
            appearance = validate_disguise_belongings(actor, req.disguise_cast.appearance, bind=True)
            held_illusion['ready_illusion_cast']['appearance'] = appearance.model_dump(mode='json')
        slot_already_consumed = False
        slot_key = None
        slots_remaining = None
        if initiate_source == INITIATE_FREE or disguise_resource == INITIATE_FREE:
            spend_initiate(actor, spell_name)
        elif disguise_resource == 'magic_initiate':
            from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
            consume_magic_initiate_spell_use(actor)
            remaining_slots = dict(actor.spell_slots or {})
        elif effective_spell_level > 0 and disguise_resource != MASK_OF_MANY_FACES:
            slot_key = spell_service.slot_key(effective_spell_level)
            new_slots, slot_error = spell_service.consume_slot(dict(actor.spell_slots or {}), effective_spell_level)
            if slot_error:
                raise HTTPException(400, slot_error)
            actor.spell_slots = new_slots
            remaining_slots = new_slots
            slots_remaining = int(new_slots.get(slot_key, 0) or 0)
            slot_already_consumed = True
        pay_spell_material(actor, material_plan, session=session)
        spend_metamagic(actor, req.metamagic, spell_level=effective_spell_level)
        concentration_spell_name, concentration_effect_updates = await set_ready_spell_concentration_hold(
            db,
            session,
            actor,
            spell_name=spell_name,
            caster_id=str(req.entity_id),
        )
        actor_state = build_ready_spell_actor_state(actor)
        if concentration_effect_updates:
            actor_state["concentration_effect_updates"] = concentration_effect_updates
        concentration_started = True
        ready_payload = build_ready_spell_payload(
            actor_id=req.entity_id,
            actor_name=actor.name,
            target_id=req.target_id,
            target_name=target_name,
            spell_name=spell_name,
            spell_level=effective_spell_level,
            condition_text=req.condition_text,
            slot_already_consumed=slot_already_consumed,
            slot_key=slot_key,
            slots_remaining=slots_remaining,
            concentration_spell_name=concentration_spell_name,
            trigger=req.trigger,
            trigger_match=req.trigger_match,
            trigger_square=trigger_square,
        )
        ready_payload.update(held_illusion)
        if initiate_source:
            from services.concentration_identity_service import INSTANCE_KEY
            paid = initiate_resource_result(actor) if initiate_source == INITIATE_FREE else {'resource_source': INITIATE_SLOT}
            ready_payload[READY_PAYMENT] = {**paid, 'spell_level': effective_spell_level,
                'hold_id': actor.class_resources[INSTANCE_KEY]['id']}
        if req.metamagic:
            ready_payload.update(metamagic=req.metamagic,
                sorcery_points_paid=metamagic_cost(req.metamagic, effective_spell_level))
        if req.metamagic == 'twinned':
            from services.combat_ready_spell_targets_service import capture_twinned_ready
            ready_payload.update(capture_twinned_ready(actor, spell))
        if material_plan:
            ready_payload['material_cost'] = material_receipt(material_plan)
        if area_snapshot:
            ready_payload.update(area_spell_policy=1, area_cast_snapshot=area_snapshot)
            if directional_area:
                ready_payload.update(aoe_direction=req.aoe_direction, area_include_origin=bool(req.area_include_origin))
                if is_thunderwave(spell):
                    ready_payload['area_face_offset_ft'] = 0 if req.area_face_offset_ft is None else req.area_face_offset_ft
            else:
                ready_payload['aoe_center'] = req.aoe_center
                if slow:
                    ready_payload['area_include_origin'] = bool(req.area_include_origin)
        if blight_snapshot:
            ready_payload.update(blight_spell_policy=1, blight_cast_snapshot=blight_snapshot)
        if toll_snapshot:
            ready_payload.update(toll_spell_policy=1, toll_cast_snapshot=toll_snapshot)
        if object_target_info:
            ready_payload['spell_target_id'] = req.spell_target_id
            ready_payload['spell_target_name'] = ('场景植物' if blight_snapshot and not object_target_info['public_visible']
                else object_target_info['name'])
        if orb_plan:
            ready_payload['chromatic_orb_plan'] = orb_plan
        if single_snapshot:
            ready_payload['single_spell_policy'] = 1
            ready_payload['single_cast_snapshot'] = single_snapshot
        ready_payload['character_level'] = character_level
        if CAST_KEY in spell:
            ready_payload[CAST_KEY] = spell[CAST_KEY]
        if req.ray_targeting:
            ready_payload['ray_targeting'] = req.ray_targeting
        narration = (f"{actor.name}准备了一道法术。" if dodge_trigger
            else f"{actor.name} 准备法术：{ready_payload['condition_text']}。")
        if object_target_info:
            action_label = '对场景植物施法' if blight_snapshot else '攻击物体'
            narration += f"释放时{action_label}{ready_payload['spell_target_name']}。"
        if area_snapshot:
            if is_thunderwave(spell):
                narration += f"释放时从施法者当时位置向{req.aoe_direction}方向形成15尺立方范围，侧向偏移{ready_payload['area_face_offset_ft']}尺。"
            elif lightning_bolt:
                narration += f"释放时从施法者当时位置向{req.aoe_direction}方向形成100尺直线，结算生物豁免与可燃物点燃。"
            elif sleep:
                narration += f'释放时验证固定球心{req.aoe_center}，按当时处于20尺内的生物结算生命池。'
            elif is_fireball(spell):
                narration += f"释放时瞄准固定位置{req.aoe_center}，根据当时的爆点和地形结算范围。"
            else:
                narration += (f"释放时从施法者当时位置向{req.aoe_direction}方向形成锥形，结算所有范围内生物并点燃合格可燃物。"
                    if is_burning_hands(spell) else f"释放时以固定位置{req.aoe_center}为中心，结算当时范围内所有生物和合格物体。")
    elif req.action_type == "move":
        from services.combat_ready_movement_service import plan_character_ready_move
        move_validation = await plan_character_ready_move(db, session=session, combat=combat, actor=actor,
            destination={'x': req.move_to_x, 'y': req.move_to_y}, evasive_footwork=bool(req.evasive_footwork))
        ready_payload = build_ready_move_payload(
            actor_id=req.entity_id,
            actor_name=actor.name,
            target_id=req.target_id,
            target_name=target_name,
            move_from=move_validation["from"],
            move_to=move_validation["to"],
            move_distance=len(move_validation['path']),
            condition_text=req.condition_text,
            trigger_match=req.trigger_match,
        )
        ready_payload['movement_budget_ft'] = move_validation['budget_ft']
        ready_payload['movement_cost_ft'] = move_validation['cost_ft']
        if req.evasive_footwork:
            ready_payload['evasive_footwork'] = True
        narration = f"{actor.name} \u51c6\u5907\u79fb\u52a8\uff1a{ready_payload['condition_text']}\u3002"
    else:
        if req.attack_maneuver:
            from services.combat_attack_maneuver_service import validate_declared_maneuver
            from services.combat_attack_roll_service import CombatAttackRollError
            try:
                validate_declared_maneuver(actor, req.attack_maneuver, is_ranged=req.is_ranged, combat=combat)
            except CombatAttackRollError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc
        ready_payload = build_ready_attack_payload(
            actor_id=req.entity_id,
            actor_name=actor.name,
            target_id=req.target_id,
            target_name=target_name,
            is_ranged=req.is_ranged,
            condition_text=req.condition_text,
            trigger_match=req.trigger_match,
            attack_maneuver=req.attack_maneuver,
        )
        narration = f"{actor.name} 准备攻击：{ready_payload['condition_text']}。"
        if req.attack_maneuver == 'lunging':
            narration += '仅在自己回合触发时使用突刺；其他回合或优势骰耗尽时按普通触及攻击。'
        elif req.attack_maneuver:
            narration += '触发攻击时预先使用精准攻击；届时无可用优势骰则进行普通攻击。'
    turn_state["action_used"] = True
    if req.action_type == 'spell' and effective_spell_level > 0:
        turn_state['leveled_action_spell_cast'] = True
    if req.action_type == 'spell' and receipt_key:
        from services.combat_ready_trigger_service import is_ordinary_ready_single_attack
        from services.combat_acid_splash_service import is_acid_splash

        if (held_illusion or req.spell_resource or req.metamagic in {'subtle', 'distant', 'twinned'}
                or spell.get('name_en') in {'Fire Bolt', 'Magic Missile', 'Scorching Ray'}
                or area_snapshot and spell.get('rules_version', '5e_2014') == '5e_2014'
                or is_acid_splash(spell) and spell.get('rules_version', '5e_2014') == '5e_2014'
                or not req.spell_target_id and is_ordinary_ready_single_attack(spell_name, spell)):
            ready_payload['ready_declaration_origin'] = {'key': receipt_key, 'payload': payload}
    if req.action_type == 'move' and receipt_key:
        ready_payload['ready_declaration_origin'] = {'key': receipt_key, 'payload': payload}
    if req.action_type == 'attack' and receipt_key:
        from services.battle_master_service import known_maneuvers

        if 'pushing' in known_maneuvers(actor):
            ready_payload['ready_declaration_origin'] = {'key': receipt_key, 'payload': payload}
    turn_state["ready_action"] = ready_payload
    _save_ts(combat, req.entity_id, turn_state)

    if req.action_type == 'spell':
        from services.ready_counterspell_service import stage
        from api.combat._shared import _project_combat_event_for_user
        response, event = await stage(db, session=session, combat=combat, caster=actor,
            ready=ready_payload, spell=spell, receipt_key=receipt_key, payload=payload,
            concentration_effect_updates=concentration_effect_updates)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        await _broadcast_combat(session, combat, event, db=db)
        return await _project_combat_event_for_user(db, session, user_id, response)

    dice_result = {"type": "ready_action_declared", "ready_action": ready_payload}
    if actor_state:
        dice_result["actor_state"] = actor_state
    if concentration_started:
        dice_result["concentration_started"] = True
        dice_result["concentration_spell_name"] = concentration_spell_name
        dice_result["concentration_effect_updates"] = concentration_effect_updates
    response_payload = {
        "action": "ready_action",
        "narration": narration,
        "ready_action": ready_payload,
        "remaining_slots": remaining_slots,
        "turn_state": turn_state,
        "actor_state": actor_state,
        "caster_state": actor_state,
        "concentration_started": concentration_started,
        "concentration_spell_name": concentration_spell_name,
        "concentration_effect_updates": concentration_effect_updates,
        "combat": await _build_combat_snapshot(db, session, combat, viewer_character_id=str(req.entity_id)),
        "combat_over": False,
        "outcome": None,
        "dice_result": dice_result,
        "special_action": dice_result,
    }

    db.add(GameLog(
        session_id=session_id,
        role="player",
        content=narration,
        log_type="combat",
        dice_result=dice_result,
    ))
    if receipt_key:
        remember_combat_response(session, key=receipt_key, combat_id=str(combat.id), actor_id=str(actor.id),
            payload=payload, response=response_payload)
    await commit_revisioned(db, session, session_changed=bool(receipt_key), combat_changed=True)
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=str(req.entity_id),
            actor_name=actor.name,
            narration=narration,
            action="ready_action",
            ready_action=ready_payload,
            remaining_slots=remaining_slots,
            actor_state=actor_state,
            caster_state=actor_state,
            concentration_started=concentration_started,
            concentration_spell_name=concentration_spell_name,
            concentration_effect_updates=concentration_effect_updates,
            dice_result=dice_result,
            special_action=dice_result,
        ),
        db=db,
    )

    if ready_payload.get('ready_declaration_origin'):
        from api.combat._shared import _project_combat_event_for_user

        return await _project_combat_event_for_user(db, session, user_id, response_payload)
    return response_payload


async def _ready_target_name(db, session, target_id: str) -> str:
    state = session.game_state or {}
    for enemy in state.get("enemies") or []:
        if str(enemy.get("id")) == str(target_id):
            return enemy.get("name") or str(target_id)
    character = await db.get(Character, target_id)
    if character and str(character.session_id) == str(session.id):
        return character.name
    return ""
