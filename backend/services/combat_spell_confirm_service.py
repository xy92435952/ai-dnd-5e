from dataclasses import dataclass, field
from copy import deepcopy
from typing import Any, Callable

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.concentration_identity_service import public_class_resources
from services.combat_pending_spell_service import complete_pending_spell
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.combat_concentration_end_service import end_concentration_for_entity
from services.combat_service import CombatService
from services.combat_spell_application_service import (
    apply_confirmed_spell_effects,
    validate_bardic_spell_save_request,
)
from services.combat_spell_resolution_service import (
    build_spell_mechanical_narration,
    build_spell_resolution_context,
    choose_spell_narration_target,
    consume_spell_slot_for_confirmation,
)
from services.combat_spell_target_service import collect_spell_target_names, validate_ordinary_healing_targets
from services.combat_wild_magic_service import (
    WildMagicResolution,
    apply_wild_magic_mechanical_effect,
    resolve_combat_wild_magic_for_cast,
)
from services.dnd_rules import _normalize_class, roll_dice, roll_wild_magic_surge
from services.eldritch_invocation_service import MASK_OF_MANY_FACES
from services.magic_initiate_spell_service import (
    MAGIC_INITIATE_RESOURCE_SOURCE,
    MagicInitiateSpellError,
    build_magic_initiate_resource_result,
    consume_magic_initiate_spell_use,
)
from services.spell_service import spell_service

svc = CombatService()


@dataclass
class ConfirmedSpellResult:
    narration: str
    mechanical_narration: str
    wild_magic_narration_append: str | None
    spell_target: str
    damage: int
    heal: int
    target_id: str | None
    target_new_hp: int | None
    target_state: dict[str, Any] | None
    aoe_results: list[dict[str, Any]]
    resurrection_results: list[dict[str, Any]]
    remaining_slots: dict[str, Any]
    dice_detail: dict[str, Any]
    turn_state: dict[str, Any]
    is_concentration: bool
    is_aoe: bool
    combat_over: bool
    outcome: str | None
    wild_magic_surge: dict[str, Any] | None
    wild_magic_check: dict[str, Any] | None
    log_dice_result: dict[str, Any]
    concentration_logs: list[Any] = field(default_factory=list)
    wild_magic_logs: list[GameLog] = field(default_factory=list)
    caster_state: dict[str, Any] | None = None
    concentration_effect_updates: list[dict[str, Any]] = field(default_factory=list)
    concentration_check: dict[str, Any] | None = None
    concentration_checks: list[dict[str, Any]] = field(default_factory=list)
    spell_resource: dict[str, Any] | None = None
    cancelled: bool = False
    target_results: list[dict[str, Any]] = field(default_factory=list)
    ready_contact: dict[str, Any] | None = None


async def confirm_pending_spell(
    db,
    *,
    session_id: str,
    combat_obj,
    caster,
    caster_entity_id: str,
    pending: dict[str, Any],
    spell: dict[str, Any],
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    damage_values: list[int] | None,
    session=None,
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    bardic_target_id: str | None = None,
    spell_service_obj=spell_service,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    roll_dice_func: Callable[[str], dict[str, Any]] = roll_dice,
    roll_wild_magic_surge_func: Callable[[], dict[str, Any]] = roll_wild_magic_surge,
    check_combat_outcome_func: Callable[..., Any] | None = None,
    complete_pending_spell_func: Callable[..., dict[str, Any]] = complete_pending_spell,
    save_origin: dict | None = None,
    defer_cast_completion: bool = False,
    resume_counterspell: bool = False,
) -> ConfirmedSpellResult:
    if pending.get('wild_magic_parent'):
        from services.combat_wild_magic_continuation_service import resume_wild_magic_fireball
        return await resume_wild_magic_fireball(db, session=session, combat=combat_obj,
            caster=caster, pending=pending, check_combat_outcome_func=check_combat_outcome_func)
    from services.metamagic_service import require_metamagic_roll_receipt
    require_metamagic_roll_receipt(session, combat_obj, caster_entity_id, pending)
    subtle = pending.get('metamagic') == 'subtle'
    from services.combat_ray_spell_service import is_ray_spell, confirm_ray_spell
    from services.combat_acid_splash_service import is_acid_splash, validate_first_cantrip_targets
    from services.combat_magic_missile_service import is_magic_missile, prepare_magic_missile_plan
    if is_ray_spell(spell) and not defer_cast_completion:
        return await confirm_ray_spell(db, session_id=session_id, combat_obj=combat_obj,
            caster=caster, caster_entity_id=caster_entity_id, pending=pending, spell=spell,
            state=state, enemies=enemies, damage_values=damage_values, session=session,
            use_bardic_inspiration=use_bardic_inspiration, bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id, spell_service_obj=spell_service_obj,
            flag_modified_func=flag_modified_func, roll_dice_func=roll_dice_func,
            roll_wild_magic_surge_func=roll_wild_magic_surge_func,
            check_combat_outcome_func=check_combat_outcome_func,
            complete_pending_spell_func=complete_pending_spell_func, save_origin=save_origin,
            resume_counterspell=resume_counterspell)
    from copy import deepcopy
    from services.combat_slow_spell_delay_service import delay_paid_spell, requires_slow_spell_roll, roll_slow_spell
    from services.combat_area_cast_service import require_area_cast, resolve_area_damage
    from services.combat_area_spell_service import require_area_plan
    from services.combat_toll_cast_service import saved_toll_cast, capture_toll_creature
    toll_cast = saved_toll_cast(pending)
    toll_facts = pending.get('toll_target_facts')
    if toll_cast:
        spell = deepcopy(toll_cast['spell'])
        targets = pending.get('target_ids') or []
        if (toll_cast['caster_id'] != str(caster_entity_id) or len(targets) != 1
                or (pending.get('single_attack') or {}).get('target_id') != str(targets[0])):
            raise HTTPException(409, '原亡者丧钟施法者或目标已改变，请刷新。')
        if toll_facts is not None:
            from services.combat_toll_the_dead_service import require_toll_target
            toll_facts = require_toll_target(toll_facts, target_id=targets[0])
        elif (pending.get('save_resolution') or {}).get('phase') or (pending.get('single_damage') or {}).get('rolled'):
            raise HTTPException(409, '原亡者丧钟缺少目标生命事实，请刷新。')
    from services.combat_blight_cast_service import saved_blight_cast, validate_blight_creature, capture_blight_creature, blight_save_disadvantage
    blight_cast = saved_blight_cast(pending)
    blight_facts = pending.get('blight_target_facts')
    blight_plant = pending.get('blight_plant_snapshot')
    if blight_cast:
        spell = deepcopy(blight_cast['spell'])
        if blight_plant and (pending.get('single_attack') or pending.get('target_ids') != [blight_plant.get('id')]):
            raise HTTPException(409, '原枯萎术的植物目标已经改变，请刷新。')
        if not (pending.get('single_attack') or blight_plant):
            raise HTTPException(409, '原枯萎术缺少目标路径，请刷新。')
        if blight_facts is not None:
            from services.combat_blight_service import require_blight_target
            blight_facts = require_blight_target(blight_facts, target_id=(pending.get('target_ids') or [None])[0])
        elif (pending.get('save_resolution') or {}).get('phase') or (pending.get('single_damage') or {}).get('rolled'):
            raise HTTPException(409, '原枯萎术缺少目标事实，请刷新。')
    area_plan = require_area_plan(pending) if any(key in pending for key in ('area_spell_policy', 'area_plan', 'area_cast_snapshot')) else None
    area_snapshot = require_area_cast(pending.get('area_cast_snapshot')) if area_plan else None
    from services.combat_color_spray_service import apply_color_spray, is_color_spray
    if is_color_spray(spell) and not area_plan:
        raise HTTPException(409, '七彩喷射缺少原方向和范围计划。')
    if area_snapshot:
        if pending.get('spell_level') != area_snapshot['spell_level']:
            raise HTTPException(409, '原碎裂术环位已改变。')
        spell = deepcopy(area_snapshot['spell'])
    if spell.get('name_en') in {'Fire Bolt', 'Ray of Frost'} and (
            pending.get('single_attack') or pending.get('fire_bolt_object_plan')):
        from services.combat_spell_prepare_service import require_single_cast_snapshot
        require_single_cast_snapshot(pending.get('single_cast_snapshot'))
    from services.cantrip_scaling_service import spell_damage_level
    character_level = pending.get('character_level') or spell_damage_level(caster)
    pending['character_level'] = character_level
    resolution = deepcopy(pending.get('temporary_hp_resolution') or pending.get('save_resolution') or pending.get('hit_resolution'))
    if pending.get('single_cast_snapshot'):
        spell = deepcopy(pending['single_cast_snapshot']['spell'])
    slow_resume = pending.get('_slow_spell_resume')
    if slow_resume:
        spell = deepcopy(slow_resume['spell'])
    if resolution:
        spell = deepcopy(resolution['spell'])
        use_bardic_inspiration = resolution['bardic']['use']
        bardic_inspiration_roll = resolution['bardic']['roll']
        bardic_target_id = resolution['bardic']['target']
        save_origin = resolution['origin']
    from services.combat_spell_reference_service import saved_spell_name
    runtime_spell_name = saved_spell_name(pending, snapshot=spell)
    spell_name = pending['spell_name']
    if pending.get('chromatic_orb_plan'):
        from services.combat_chromatic_orb_service import bind_chromatic_orb_plan
        spell = bind_chromatic_orb_plan(spell, pending['chromatic_orb_plan'])
    object_plan = pending.get('fire_bolt_object_plan')
    from services.combat_minor_illusion_service import (
        apply_minor_illusion, is_minor_illusion, require_illusion_placement, validate_illusion_placement,
    )
    minor_illusion = is_minor_illusion(spell)
    illusion_placement = None
    from services.combat_disguise_service import (
        apply_battle_disguise, is_disguise_self, paid_disguise_dc, require_disguise_cast, validate_disguise_battle,
    )
    disguise_self = is_disguise_self(spell)
    disguise_cast = None
    from services.disguise_belongings_service import validate_disguise_belongings
    paid_disguise = (resolution or pending.get('cast_costs_paid') or pending.get('slot_already_consumed')
        or pending.get('ready_illusion_cast'))
    from services.artificer_initiate_service import (
        SOURCE_ID as INITIATE_FREE, SLOT_SOURCE as INITIATE_SLOT, resource_result as initiate_resource_result,
        spend as spend_initiate, validate_action_selection,
    )
    initiate_source = pending.get('artificer_action_source')
    from services.rule_support_service import spell_admission_error
    from services.third_caster_learning_service import third_caster_spell_access_error
    support_error = spell_admission_error(runtime_spell_name, spell,
        has_illusion_placement='illusion_placement' in pending, has_disguise_cast='disguise_cast' in pending) or (
        third_caster_spell_access_error(caster, runtime_spell_name, spell, pending['spell_level'])
        if not resolution and not initiate_source and not pending.get('cast_costs_paid')
            and not pending.get('slot_already_consumed') else None)
    from services.combat_core_spell_service import validate_core_spell
    resolved_core_targets = pending.get('target_ids', [])
    core_error = None
    if not support_error and not resolution and not pending.get('slot_already_consumed'):
        from services.combat_spell_roll_service import spell_requires_attack_roll, spell_timing_error
        from services.combat_turn_state_service import get_turn_state
        core_error = spell_timing_error(get_turn_state(combat_obj, caster_entity_id),
            is_cantrip=pending.get('is_cantrip', False), action_cost=pending.get('action_cost', 'action'),
            actor=caster, makes_attack=spell_requires_attack_roll(runtime_spell_name, spell)
                and not (pending.get('ray_sequence') or {}).get('index'))
        support_error = core_error
    from services.combat_spell_target_service import single_target_damage_error
    if not support_error:
        core_error = single_target_damage_error(spell, resolved_core_targets,
            magic_missile_plan=pending.get('magic_missile_plan'))
        support_error = core_error
    if not support_error:
        try:
            if minor_illusion:
                illusion_placement = require_illusion_placement(pending)
                validate_illusion_placement(session, combat_obj, caster, illusion_placement,
                    target_ids=resolved_core_targets, destination=pending.get('destination'), aoe_center=pending.get('aoe_center'))
            if disguise_self:
                disguise_cast = require_disguise_cast(pending)
                validate_disguise_battle(session, combat_obj, caster,
                    target_ids=resolved_core_targets, destination=pending.get('destination'), aoe_center=pending.get('aoe_center'))
                pending['disguise_save_dc'] = paid_disguise_dc(caster, spell, pending, disguise_cast)
                if not paid_disguise:
                    validate_disguise_belongings(caster, disguise_cast.appearance)
            if not resolution and not pending.get('cast_costs_paid') and not pending.get('slot_already_consumed'):
                resolved_core_targets = await validate_first_cantrip_targets(db, spell=spell,
                    session=session, caster=caster, caster_id=caster_entity_id,
                    target_ids=resolved_core_targets, enemies=enemies,
                    positions=dict(getattr(combat_obj, 'entity_positions', None) or {}),
                    grid=dict(getattr(combat_obj, 'grid_data', None) or {}))
                from services.combat_control_rules_service import spell_control_rule, validate_control_targets
                if spell_control_rule(spell):
                    await validate_control_targets(db, spell=spell, spell_level=pending['spell_level'], session=session, combat=combat_obj,
                        caster=caster, caster_id=caster_entity_id, targets=resolved_core_targets, enemies=enemies)
                if is_magic_missile(spell_name, spell):
                    pending['magic_missile_plan'] = await prepare_magic_missile_plan(db,
                        session=session, caster=caster, caster_id=caster_entity_id,
                        spell_level=pending['spell_level'], target_ids=resolved_core_targets, enemies=enemies,
                        positions=dict(getattr(combat_obj, 'entity_positions', None) or {}),
                        grid=dict(getattr(combat_obj, 'grid_data', None) or {}))
                if blight_plant:
                    from services.combat_blight_plant_service import prepare_blight_plant
                    blight_plant = prepare_blight_plant(session, combat_obj, caster, resolved_core_targets[0])
                    pending['blight_plant_snapshot'] = blight_plant
                elif blight_cast:
                    await validate_blight_creature(db, session=session, combat=combat_obj, caster=caster,
                        caster_id=caster_entity_id, target_ids=resolved_core_targets, enemies=enemies)
                elif pending.get('single_attack'):
                    from services.combat_spell_target_service import validate_creature_spell_targets
                    await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_entity_id,
                        target_ids=resolved_core_targets, enemies=enemies,
                        positions=dict(getattr(combat_obj, 'entity_positions', None) or {}),
                        grid=dict(getattr(combat_obj, 'grid_data', None) or {}), spell_range=spell['range'],
                        require_visible=bool(toll_cast) or spell.get('name_en') == 'Chromatic Orb')
                if object_plan:
                    from services.combat_object_service import prepare_fire_bolt_object
                    object_plan = prepare_fire_bolt_object(session, combat_obj, caster, resolved_core_targets[0])
                    pending['fire_bolt_object_plan'] = object_plan
                if area_plan:
                    from services.combat_area_target_service import prepare_area_spell
                    area_plan = await prepare_area_spell(db, spell=spell, session=session, combat=combat_obj,
                        caster=caster, caster_id=caster_entity_id, center=pending.get('aoe_center'), enemies=enemies,
                        direction=area_plan.get('direction'), include_origin=area_plan.get('include_origin', False),
                        face_offset_ft=area_plan.get('face_offset_ft'), spell_level=area_snapshot['spell_level'],
                        selected_ids=resolved_core_targets)
                    pending['area_plan'] = area_plan
                    resolved_core_targets = list(area_plan['creature_ids'])
            from services.cantrip_source_service import bind_spell, CAST_KEY
            paid_cast = bool(resolution or pending.get('cast_costs_paid') or pending.get('slot_already_consumed'))
            if not paid_cast:
                validate_action_selection(caster, spell, pending['spell_level'], initiate_source)
            spell = bind_spell(caster, spell, spell_name=runtime_spell_name, saved=pending.get(CAST_KEY),
                paid=paid_cast, source_id=INITIATE_FREE if initiate_source else None)
            if CAST_KEY in spell:
                pending[CAST_KEY] = spell[CAST_KEY]
            from services.combat_presence_service import require_present, require_entity_ids_present
            # Initial Counterspell has paid costs and a cast frame, but no
            # formed effect. Only saved spell sequences/injuries bypass live presence.
            saved_acid = bool((is_acid_splash(spell) or area_plan) and (pending.get('acid_sequence') or pending.get('area_sequence')
                or resolution and resolution.get('phase')))
            saved_missile = ((pending.get('magic_missile_plan') or {}).get('version') == 2
                and (pending.get('missile_sequence') or {}).get('version') == 2)
            saved_single = bool((pending.get('single_damage') or {}).get('application'))
            if not (saved_acid or saved_missile or saved_single or blight_facts or toll_facts):
                require_present(caster)
            if session is not None and not (saved_acid or saved_missile or saved_single or blight_facts or toll_facts):
                await require_entity_ids_present(db, session, enemies, resolved_core_targets)
            from services.metamagic_service import distant_touch_spell, tune_spell, twinned_cure_wounds
            if not resolution and not pending.get('cast_costs_paid'):
                spell = tune_spell(caster, spell, pending.get('metamagic'), spell_level=pending['spell_level'])
                if subtle:
                    from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
                    try:
                        validate_can_take_action(caster)
                    except CombatActionRuleError as exc:
                        raise HTTPException(exc.status_code, exc.detail) from exc
            elif pending.get('metamagic') == 'distant':
                spell = distant_touch_spell(spell)
            elif pending.get('metamagic') == 'twinned':
                spell = twinned_cure_wounds(spell)
            resolved_core_targets = await validate_core_spell(db, session=session, name=runtime_spell_name, spell=spell, caster=caster,
                caster_id=caster_entity_id, positions=dict(getattr(combat_obj, 'entity_positions', None) or {}),
                grid=dict(getattr(combat_obj, 'grid_data', None) or {}), enemies=enemies,
                target_ids=resolved_core_targets, aoe_center=pending.get('aoe_center'), destination=pending.get('destination'), spell_level=pending['spell_level'],
                check_casting=not (resolution or pending.get('cast_costs_paid') or pending.get('slot_already_consumed')),
                omit_verbal_somatic=subtle)
        except HTTPException as exc:
            core_error = str(exc.detail)
            support_error = core_error
    from services.spell_material_service import plan_session_spell_material, pay_spell_material, material_receipt
    material_plan = None
    if not support_error and not resolution and not pending.get('cast_costs_paid') and not pending.get('slot_already_consumed'):
        try:
            material_plan = await plan_session_spell_material(db, session, caster, spell, enemies=enemies,
                target_ids=resolved_core_targets, omit_verbal_somatic=subtle,
                spell_resource=initiate_source or (disguise_cast.resource if disguise_cast else
                    'magic_initiate' if pending.get('resource_source') == MAGIC_INITIATE_RESOURCE_SOURCE else None))
        except HTTPException as exc:
            core_error = support_error = str(exc.detail)
    if support_error:
        # A saved proposal from before a rules update must not lock its owner
        # into an unresolvable turn. Confirmation records a no-cost cancellation
        # through the normal receipt/transaction path; it never refunds a prior
        # payment whose original amount is unknown.
        slots = dict(caster.spell_slots or {})
        if pending.get('temporary_hp_decision'):
            from services.combat_temporary_hp_choice_service import complete_temporary_hp_choice
            decision = pending['temporary_hp_decision']
            complete_temporary_hp_choice(combat_obj, decision['recipient_id'], decision['pending_reaction_id'])
        turn_state = complete_pending_spell_func(combat_obj, caster_entity_id,
            is_cantrip=pending.get('is_cantrip', False), action_cost='none')
        from services.rule_support_service import spell_support
        message = f"已取消待处理的{spell_name}：{core_error or spell_support(spell_name, spell)['summary']} 本次未新增消耗，可以选择其他行动。"
        return ConfirmedSpellResult(narration=message, mechanical_narration=message,
            wild_magic_narration_append=None, spell_target='', damage=0, heal=0,
            target_id=None, target_new_hp=None, target_state=None, aoe_results=[],
            resurrection_results=[], remaining_slots=slots, dice_detail={'cancelled': True},
            turn_state=turn_state, is_concentration=False, is_aoe=False,
            combat_over=False, outcome=None, wild_magic_surge=None, wild_magic_check=None,
            log_dice_result={'cancelled': True, 'damage': 0, 'heal': 0},
            caster_state=_build_caster_state(caster, caster_entity_id=caster_entity_id, spell_slots=slots),
            cancelled=True)
    spell_level = pending["spell_level"]
    target_ids = resolved_core_targets
    pending['target_ids'] = list(target_ids)
    is_cantrip = pending["is_cantrip"]
    is_aoe = pending["is_aoe"]
    spell_type = pending["spell_type"]
    action_cost = pending.get("action_cost", "action")

    if spell_type == "damage" and not is_aoe and not target_ids:
        raise HTTPException(400, "请选择一个法术目标")
    if not saved_acid and not saved_missile and not object_plan and not blight_plant:
        await collect_spell_target_names(db, target_ids, enemies, session=session)
    if spell_type == "heal":
        await validate_ordinary_healing_targets(db, target_ids, enemies, session=session)
    check_slow = (save_origin and save_origin.get('source') == 'spell_confirm'
        and combat_obj is not None and session is not None and requires_slow_spell_roll(caster, pending, spell))
    resolved_bardic_target_id = bardic_target_id if resolution else await validate_bardic_spell_save_request(
        db,
        target_ids=target_ids,
        spell=spell,
        use_bardic_inspiration=use_bardic_inspiration,
        bardic_inspiration_roll=1 if check_slow and bardic_inspiration_roll is None else bardic_inspiration_roll,
        bardic_target_id=bardic_target_id,
    )

    if disguise_cast is not None and not paid_disguise and disguise_cast.appearance.item_changes:
        appearance = validate_disguise_belongings(caster, disguise_cast.appearance, bind=True)
        disguise_cast = disguise_cast.model_copy(update={'appearance': appearance})
        pending['disguise_cast'] = disguise_cast.model_dump(mode='json')
    spell_resource = (resolution or slow_resume or {}).get('spell_resource')
    at_will_disguise = disguise_cast is not None and disguise_cast.resource == MASK_OF_MANY_FACES
    if (pending.get("slot_already_consumed") or (disguise_self and pending.get('ready_illusion_cast'))
            or at_will_disguise):
        new_slots = dict(caster.spell_slots or {})
    elif initiate_source == INITIATE_FREE or (disguise_cast is not None and disguise_cast.resource == INITIATE_FREE):
        spend_initiate(caster, runtime_spell_name)
        new_slots = dict(caster.spell_slots or {})
        spell_resource = initiate_resource_result(caster)
    elif pending.get("resource_source") == MAGIC_INITIATE_RESOURCE_SOURCE:
        try:
            consume_magic_initiate_spell_use(caster, flag_modified_func=flag_modified_func)
        except MagicInitiateSpellError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        new_slots = dict(caster.spell_slots or {})
        spell_resource = build_magic_initiate_resource_result(caster)
    else:
        new_slots = consume_spell_slot_for_confirmation(
            current_slots=caster.spell_slots,
            spell_level=spell_level,
            is_cantrip=is_cantrip,
            consume_slot=spell_service_obj.consume_slot,
        )
        caster.spell_slots = new_slots
        if initiate_source == INITIATE_SLOT:
            spell_resource = {'resource_source': INITIATE_SLOT}

    pay_spell_material(caster, material_plan, session=session)
    if material_plan:
        pending['material_cost'] = material_receipt(material_plan)
    if check_slow:
        pending['_slow_spell_roll'] = roll_slow_spell(db, session_id, caster, spell_name)
        if use_bardic_inspiration and bardic_inspiration_roll is None and pending['_slow_spell_roll'] <= 10:
            from services.combat_spell_application_service import roll_server_bardic_spell_save
            bardic_inspiration_roll = await roll_server_bardic_spell_save(db, target_ids=target_ids, spell=spell,
                use_bardic_inspiration=True, bardic_target_id=resolved_bardic_target_id)
    delaying = pending.get('_slow_spell_roll', 0) >= 11 and not slow_resume
    concentration_effect_updates: list[dict[str, Any]] = resolution.get('concentration_effect_updates', []) if resolution else []
    if spell.get("concentration") and not resolution:
        if delaying:
            ended = await end_concentration_for_entity(db, session, caster,
                reason='new_concentration_spell', enemies=enemies)
            concentration_effect_updates = ended.concentration_effect_updates
        else:
            concentration_effect_updates = await set_concentration_with_cleanup(
                db, session, caster, spell_name, caster_id=caster_entity_id, spell=spell,
            )

    from services.metamagic_service import spend_metamagic
    if not resolution and not pending.get('cast_costs_paid'):
        spend_metamagic(caster, pending.get('metamagic'), spell_level=spell_level)
    if defer_cast_completion:
        pending['cast_costs_paid'] = True
        pending['slot_already_consumed'] = True
        if action_cost == 'bonus':
            from services.combat_turn_state_service import get_turn_state, save_turn_state
            paid_state = get_turn_state(combat_obj, caster_entity_id)
            paid_state['bonus_spell_cast'] = True
            save_turn_state(combat_obj, caster_entity_id, paid_state)
    from services.dnd_rules import get_effective_derived
    from services.cantrip_source_service import spell_derived
    spell_context = build_spell_resolution_context(spell_derived(caster, spell))
    if area_snapshot:
        spell_context = deepcopy(area_snapshot['spell_context'])
    if blight_cast:
        spell_context = deepcopy(blight_cast['spell_context'])
    if pending.get('single_cast_snapshot'):
        spell_context = deepcopy(pending['single_cast_snapshot']['spell_context'])
    if slow_resume:
        spell_context = deepcopy(slow_resume['spell_context'])
    if resolution and resolution.get('spell_context'):
        spell_context = resolution['spell_context']
    if toll_cast:
        spell_context = deepcopy(toll_cast['spell_context'])
    if save_origin and not delaying and (caster.derived or {}).get('subclass_effects', {}).get('wild_magic'):
        pending.setdefault('wild_magic_cast_state', {
            'origin': deepcopy(save_origin), 'spell': deepcopy(spell),
            'derived': deepcopy(spell_derived(caster, spell)), 'spell_context': deepcopy(spell_context)})
    if (not resolution and not pending.get('counterspell_checked') and save_origin
            and save_origin.get('source') == 'spell_confirm' and combat_obj is not None and session is not None):
        from services.instant_counterspell_service import stage
        cancelled = await stage(db, session=session, combat=combat_obj, caster=caster,
            pending=pending, cast_state={'origin': deepcopy(save_origin), 'phase': None,
                'spell': deepcopy(spell), 'spell_resource': spell_resource, 'spell_context': spell_context,
                'concentration_effect_updates': concentration_effect_updates,
                'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll,
                    'target': resolved_bardic_target_id}})
        if cancelled is not None:
            return cancelled
        # Automatic counters can change enemy slots and the private ledger.
        # Never write the pre-reaction snapshot back during damage application.
        state = session.game_state or {}
        enemies = list(state.get('enemies', []))
        new_slots = dict(caster.spell_slots or {})
    if delaying:
        turn_state = delay_paid_spell(combat_obj, caster_entity_id, pending,
            {'spell': spell, 'spell_context': spell_context, 'spell_resource': spell_resource})
        narration = f"迟缓延后了{caster.name}的{spell_name}。下个回合需要用动作完成。"
        detail = {'slow_spell_delayed': True, 'slow_spell_roll': pending['_slow_spell_roll']}
        caster_state = _build_caster_state(caster, caster_entity_id=caster_entity_id, spell_slots=new_slots)
        log_detail = dict(detail)
        if concentration_effect_updates:
            caster_state['concentration_effect_updates'] = concentration_effect_updates
            log_detail['concentration_effect_updates'] = concentration_effect_updates
        return ConfirmedSpellResult(narration=narration, mechanical_narration=narration,
            wild_magic_narration_append=None, spell_target='', damage=0, heal=0,
            target_id=None, target_new_hp=None, target_state=None, aoe_results=[], resurrection_results=[],
            remaining_slots=new_slots, dice_detail=detail, turn_state=turn_state, is_concentration=False,
            is_aoe=is_aoe, combat_over=False, outcome=None, wild_magic_surge=None, wild_magic_check=None,
            log_dice_result=log_detail, spell_resource=spell_resource, caster_state=caster_state,
            concentration_effect_updates=concentration_effect_updates)
    if pending.get('attack_roll_deferred') and pending.get('attack_roll') is None:
        # Costs and the entire casting counter chain precede the attack.
        # Legacy pending spells retain their already-persisted attack exactly.
        if object_plan:
            from services.combat_object_service import prepare_fire_bolt_object
            pending['fire_bolt_object_plan'] = prepare_fire_bolt_object(session, combat_obj, caster, target_ids[0])
        from services.combat_spell_roll_service import build_spell_ability_context
        from services.combat_spell_prepare_service import roll_spell_attack
        pending['attack_roll'] = await roll_spell_attack(db, combat_obj=combat_obj,
            session=session, caster=caster, caster_id=caster_entity_id, spell=spell,
            target_id=target_ids[0], enemies=enemies,
            ability_context=build_spell_ability_context((pending.get('single_cast_snapshot') or {}).get('derived')
                or spell_derived(caster, spell)))
        pending.update(hit=pending['attack_roll']['hit'], is_crit=pending['attack_roll']['is_crit'])
    if (not area_plan and not object_plan and not pending.get('magic_missile_plan') and (not resolution or resume_counterspell)
            and save_origin and combat_obj is not None and session is not None):
        from services.combat_spell_hit_reaction_service import stage_spell_hit
        await stage_spell_hit(db, session=session, combat=combat_obj, caster=caster,
            pending=pending, spell=spell, cast_state={'origin': deepcopy(save_origin),
                'spell': deepcopy(spell), 'spell_resource': spell_resource, 'spell_context': spell_context,
                'concentration_effect_updates': concentration_effect_updates,
                'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll,
                    'target': resolved_bardic_target_id}})
        if save_origin.get('source') == 'spell_confirm' or pending.get('enemy_spell_shield_effects'):
            # Shield may replace the attack result and enemy resource snapshot.
            state = session.game_state or {}
            enemies = list(state.get('enemies', enemies))
            new_slots = dict(caster.spell_slots or {})
    attack_roll = pending.get('attack_roll')
    attack_hit = attack_roll.get('hit') if isinstance(attack_roll, dict) else None
    is_crit = bool(attack_roll.get('is_crit')) if isinstance(attack_roll, dict) else False
    if blight_cast and not blight_plant and blight_facts is None:
        blight_facts = await capture_blight_creature(db, session=session, combat=combat_obj, caster=caster,
            caster_id=caster_entity_id, target_ids=target_ids, enemies=enemies)
        pending['blight_target_facts'] = blight_facts
    if toll_cast and toll_facts is None:
        pending['toll_target_facts'] = await capture_toll_creature(db, session=session, combat=combat_obj,
            caster=caster, caster_id=caster_entity_id, target_ids=target_ids, enemies=enemies)
    blight_has_save = not blight_plant and (not blight_facts or blight_facts['branch'] != 'unaffected')
    resolved_saves = None
    if save_origin and combat_obj is not None and session is not None and spell.get('save') and blight_has_save and not (pending.get('ready_damage') or {}).get('rolled'):
        from services.combat_spell_save_phase_service import (
            advance_spell_save_phase, needs_human_spell_save_phase, SpellSavePending,
        )
        from services.combat_control_rules_service import uses_initial_bardic_choice
        if area_plan or blight_cast or toll_cast or is_acid_splash(spell) or resolution or await needs_human_spell_save_phase(db, session, target_ids,
                include_bardic=save_origin.get('source') == 'ready_spell' or check_slow or uses_initial_bardic_choice(spell)):
            if not resolution:
                resolution = {'origin': deepcopy(save_origin), 'phase': None, 'spell_resource': spell_resource,
                    'spell_context': deepcopy(spell_context),
                    'spell': deepcopy(spell),
                    'concentration_effect_updates': concentration_effect_updates,
                    'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll,
                        'target': resolved_bardic_target_id}}
            phase, prompt = await advance_spell_save_phase(db, session=session, combat=combat_obj,
                caster_id=caster_entity_id, spell_name=spell_name, spell=spell, target_ids=target_ids,
                spell_save_dc=spell_context['spell_save_dc'], origin=save_origin, phase=resolution['phase'],
                use_bardic_inspiration=use_bardic_inspiration, bardic_inspiration_roll=bardic_inspiration_roll,
                bardic_target_id=resolved_bardic_target_id, enemies=enemies,
                shatter_inorganic_ids=area_plan['inorganic_ids'] if area_plan else None,
                area_save_cover=area_plan.get('save_cover') if area_plan else None,
                additional_disadvantage=blight_save_disadvantage(blight_facts))
            resolution['phase'] = phase
            pending['save_resolution'] = resolution
            pending['slot_already_consumed'] = True
            if prompt:
                if save_origin.get('source') == 'ready_spell':
                    from services.combat_spell_hit_reaction_service import stage_spell_hit
                    await stage_spell_hit(db, session=session, combat=combat_obj, caster=caster,
                        pending=pending, spell=spell, cast_state=resolution, after_prompt=prompt)
                from services.combat_pending_spell_service import store_pending_spell
                from services.combat_turn_state_service import get_turn_state
                store_pending_spell(combat_obj, caster_entity_id, get_turn_state(combat_obj, caster_entity_id), pending)
                raise SpellSavePending(prompt)
            resolved_saves = phase['results']
    if save_origin and combat_obj is not None and session is not None:
        from services.combat_spell_temporary_hp_service import stage_spell_temporary_hp_choice
        await stage_spell_temporary_hp_choice(db, session=session, combat=combat_obj, caster=caster,
            pending=pending, spell=spell, cast_state=resolution or {
                'origin': deepcopy(save_origin), 'spell': deepcopy(spell),
                'spell_resource': spell_resource, 'spell_context': deepcopy(spell_context),
                'concentration_effect_updates': concentration_effect_updates,
                'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll,
                    'target': resolved_bardic_target_id}})
    damage_checkpoint, before_damage, after_damage = None, None, None
    from services.combat_ready_spell_damage_service import supports_ready_damage
    ready_damage = bool(not area_plan and not object_plan and not pending.get('single_attack') and save_origin and save_origin.get('source') == 'ready_spell'
        and supports_ready_damage(combat_obj, save_origin.get('ready_action'), spell))
    if ready_damage and 'ready_contact' not in pending:
        from services.combat_ready_contact_service import capture_ready_contact
        pending['ready_contact'] = await capture_ready_contact(db, session, caster_entity_id,
            target_ids[0] if target_ids else None, spell, attack_roll)
    if (pending.get('ray_sequence') or ready_damage) and save_origin and combat_obj is not None and session is not None:
        damage_checkpoint = pending.setdefault('ready_damage' if ready_damage else 'ray_damage', {})
        checkpoint_cast_state = resolution or {'origin': deepcopy(save_origin), 'spell': deepcopy(spell),
            'spell_resource': spell_resource, 'spell_context': spell_context,
            'concentration_effect_updates': concentration_effect_updates,
            'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll,
                'target': resolved_bardic_target_id}}
        if pending.get('ray_sequence'):
            pending['ray_cast_state'] = deepcopy(checkpoint_cast_state)
        async def before_damage(checkpoint):
            from services.combat_spell_hit_reaction_service import stage_spell_hit
            await stage_spell_hit(db, session=session, combat=combat_obj, caster=caster,
                pending=pending, spell=spell, damage_checkpoint=checkpoint,
                cast_state=checkpoint_cast_state)
        if pending.get('ray_sequence'):
            async def after_damage(checkpoint, application):
                from services.combat_ray_concentration_service import advance_character_ray_after_damage
                await advance_character_ray_after_damage(db, session=session, combat=combat_obj, caster=caster,
                    pending=pending, spell=spell, cast_state=checkpoint_cast_state,
                    checkpoint=checkpoint, application=application)
    apply_effects = apply_confirmed_spell_effects
    if minor_illusion:
        async def apply_effects(db, **arguments):
            return apply_minor_illusion(session, combat_obj, caster_entity_id, pending, illusion_placement,
                (pending.get('ready_illusion_cast') or {}).get('dc', arguments['spell_save_dc']))
    elif disguise_self:
        async def apply_effects(db, **arguments):
            return apply_battle_disguise(session, caster_entity_id, pending, disguise_cast)
    elif is_color_spray(spell):
        async def apply_effects(db, **arguments):
            return await apply_color_spray(db, session=session, combat=combat_obj, caster=caster,
                caster_id=caster_entity_id, spell_level=area_snapshot['spell_level'], plan=area_plan, enemies=enemies)
    elif area_plan and spell_type == 'damage':
        from services.combat_area_spell_service import apply_area_targets
        async def apply_effects(db, **arguments):
            return await apply_area_targets(db, pending=pending, cast_state=resolution, caster=caster, **arguments)
    elif object_plan:
        from services.combat_fire_bolt_object_spell_service import apply_object_spell
        async def apply_effects(db, **arguments):
            return await apply_object_spell(db, pending=pending, **arguments)
    elif blight_plant:
        from services.combat_blight_cast_service import apply_blight_plant_effect
        async def apply_effects(db, **arguments):
            return apply_blight_plant_effect(session, combat_obj, pending=pending, cast=blight_cast)
    elif is_acid_splash(spell):
        from services.combat_acid_splash_service import apply_acid_targets
        async def apply_effects(db, **arguments):
            return await apply_acid_targets(db, pending=pending, cast_state=resolution,
                caster=caster, **arguments)
    elif pending.get('magic_missile_plan'):
        from services.combat_magic_missile_continuation_service import apply_character_missiles
        missile_cast_state = resolution or {'origin': deepcopy(save_origin), 'spell': deepcopy(spell),
            'spell_resource': spell_resource, 'spell_context': deepcopy(spell_context),
            'concentration_effect_updates': concentration_effect_updates,
            'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll,
                'target': resolved_bardic_target_id}}
        async def apply_effects(db, **arguments):
            return await apply_character_missiles(db, pending=pending, cast_state=missile_cast_state,
                caster=caster, **arguments)
    elif pending.get('single_attack'):
        from services.combat_single_spell_service import apply_character_single
        single_cast_state = resolution or {'origin': deepcopy(save_origin), 'spell': deepcopy(spell),
            'spell_resource': spell_resource, 'spell_context': deepcopy(spell_context),
            'concentration_effect_updates': concentration_effect_updates,
            'bardic': {'use': use_bardic_inspiration, 'roll': bardic_inspiration_roll, 'target': resolved_bardic_target_id}}
        async def apply_effects(db, **arguments):
            return await apply_character_single(db, pending=pending, cast_state=single_cast_state,
                caster=caster, **arguments)
    spell_application = await apply_effects(
        db,
        session=session,
        combat=combat_obj,
        destination=pending.get('destination'),
        session_id=session_id,
        caster_id=caster_entity_id,
        enemies=enemies,
        target_ids=target_ids,
        is_aoe=is_aoe,
        spell_type=spell_type,
        spell_name=spell_name,
        spell_level=spell_level,
        spell_mod=spell_context["spell_mod"],
        bonus_healing=spell_context["bonus_healing"],
        spell=spell,
        damage_values=damage_values,
        spell_save_dc=spell_context["spell_save_dc"],
        is_crit=is_crit,
        attack_hit=attack_hit,
        attack_roll=attack_roll,
        use_bardic_inspiration=use_bardic_inspiration,
        bardic_inspiration_roll=bardic_inspiration_roll,
        bardic_target_id=resolved_bardic_target_id,
        resolve_damage=lambda _name, *args: resolve_area_damage(area_snapshot) if area_plan else spell_service_obj.resolve_damage(runtime_spell_name, *args, character_level=character_level),
        resolve_heal=lambda _name, *args: spell_service_obj.resolve_heal(runtime_spell_name, *args),
        resolved_saves=resolved_saves,
        damage_checkpoint=damage_checkpoint,
        before_damage=before_damage,
        after_damage=after_damage,
        defer_control_damage_save=bool(pending.get('ray_sequence')),
        temporary_hp_decision=pending.get('temporary_hp_decision'),
        defer_concentration=bool(not pending.get('ray_sequence') and save_origin
            and supports_ready_damage(combat_obj, save_origin.get('ready_action'), spell)),
    )
    if pending.get('temporary_hp_decision'):
        from services.combat_temporary_hp_choice_service import complete_temporary_hp_choice
        decision = pending['temporary_hp_decision']
        complete_temporary_hp_choice(combat_obj, decision['recipient_id'], decision['pending_reaction_id'])
    if (not (pending.get('area_sequence') or pending.get('ray_sequence') or pending.get('acid_sequence') or pending.get('missile_sequence')) and spell_application.target_state
            and 'damage' in spell_application.target_state):
        spell_application.result_damage = spell_application.target_state['damage']
    if spell_application.enemies_changed:
        state["enemies"] = enemies
        if session is not None:
            session.game_state = {**(session.game_state or state), 'enemies': enemies}
            flag_modified_func(session, "game_state")

    if defer_cast_completion:
        return spell_application
    if pending.get('missile_sequence') and save_origin and save_origin.get('source') == 'spell_confirm':
        new_slots = dict(caster.spell_slots or {})
    return await finish_pending_spell(db, session_id=session_id, session=session, combat_obj=combat_obj,
        caster=caster, caster_entity_id=caster_entity_id, pending=pending, spell=spell,
        spell_application=spell_application, enemies=enemies, new_slots=new_slots,
        spell_resource=spell_resource, concentration_effect_updates=concentration_effect_updates,
        complete_pending_spell_func=complete_pending_spell_func,
        roll_dice_func=roll_dice_func, roll_wild_magic_surge_func=roll_wild_magic_surge_func,
        check_combat_outcome_func=check_combat_outcome_func)


async def finish_pending_spell(db, *, session_id, session, combat_obj, caster, caster_entity_id,
        pending, spell, spell_application, enemies, new_slots, spell_resource=None,
        concentration_effect_updates=None, complete_pending_spell_func=complete_pending_spell,
        roll_dice_func=roll_dice, roll_wild_magic_surge_func=roll_wild_magic_surge,
        check_combat_outcome_func=None, wild_magic_resolution=None, wild_magic_child=None):
    """Finalize one cast after all its attacks, including reactions, have settled."""
    concentration_effect_updates = concentration_effect_updates or []
    spell_name, spell_level = pending['spell_name'], pending['spell_level']
    blight_plant = pending.get('blight_plant_snapshot')
    target_ids = [] if blight_plant and not blight_plant['public_visible'] else pending['target_ids']
    is_cantrip, is_aoe = pending['is_cantrip'], pending['is_aoe']
    spell_type, action_cost = pending['spell_type'], pending.get('action_cost', 'action')
    attack_roll = pending.get('attack_roll')
    mechanical_narration = build_spell_mechanical_narration(
        caster_name=caster.name,
        spell_name=spell_name,
        spell_level=spell_level,
        is_cantrip=is_cantrip,
        is_aoe=is_aoe,
        aoe_results=spell_application.aoe_results,
        resurrection_results=spell_application.resurrection_results,
        result_damage=spell_application.result_damage,
        result_heal=spell_application.result_heal,
        spell_type=spell_type,
        save_detail=spell_application.save_detail,
        condition_name=spell_application.condition_name,
    )
    spell_target = choose_spell_narration_target(
        is_aoe=is_aoe,
        aoe_results=spell_application.aoe_results,
        target_ids=target_ids,
    )
    if spell_application.dice_detail.get('mechanical_summary'):
        mechanical_narration = f"{caster.name}施放{spell_name}。{spell_application.dice_detail['mechanical_summary']}"

    cast_state = pending.get('wild_magic_cast_state') or {}
    wild_magic = wild_magic_resolution
    if wild_magic is None:
        if pending.get('wild_magic_declared'):
            wild_magic = WildMagicResolution(**{
                **(pending.get('wild_magic_deferred_resolution') or {}), 'updated_class_resources': None,
            })
        else:
            wild_magic = resolve_combat_wild_magic_for_cast(
                caster=caster, spell=cast_state.get('spell') or spell, spell_level=spell_level,
                combat=combat_obj, derived=cast_state.get('derived') or caster.derived,
                resource_source=pending.get('resource_source'), roll_dice=roll_dice_func,
                roll_wild_magic_surge=roll_wild_magic_surge_func)
    if wild_magic.updated_class_resources is not None and wild_magic_resolution is None:
        caster.class_resources = wild_magic.updated_class_resources
    from services.combat_wild_magic_continuation_service import is_fireball_surge, begin_wild_magic_fireball
    from services.combat_area_cast_service import is_supported_area_spell
    if (wild_magic_resolution is None and is_fireball_surge(wild_magic.surge)
            and is_supported_area_spell({'name_en': 'Fireball'})
            and ((pending.get('wild_magic_cast_state') or {}).get('origin') or {}).get('source') == 'spell_confirm'):
        return await begin_wild_magic_fireball(db, session=session, combat=combat_obj, caster=caster,
            pending=pending, spell=spell, application=spell_application, wild_magic=wild_magic,
            spell_resource=spell_resource, concentration_effect_updates=concentration_effect_updates,
            check_combat_outcome_func=check_combat_outcome_func)
    from services.combat_disguise_service import is_subtle_disguise
    if wild_magic.surge and is_subtle_disguise(spell, pending):
        mechanical_narration = f'{caster.name}触发了狂野魔法。'
    if wild_magic_child is not None:
        child_result = {'spell_name': '火球术', 'spell_level': 3,
            'damage': wild_magic_child.result_damage, 'target_results': deepcopy(wild_magic_child.aoe_results),
            'dice': deepcopy(wild_magic_child.dice_detail)}
        spell_application.dice_detail['wild_magic_fireball'] = child_result
        wild_magic.surge = {**wild_magic.surge, 'fireball_result': deepcopy(child_result)}

    turn_state = complete_pending_spell_func(
        combat_obj,
        caster_entity_id,
        is_cantrip=is_cantrip,
        action_cost=action_cost,
    )
    from services.eldritch_knight_service import record_war_magic
    from services.combat_turn_state_service import save_turn_state
    record_war_magic(caster, turn_state, is_cantrip=is_cantrip, action_cost=action_cost)
    if combat_obj is not None and turn_state.get('war_magic_ready'):
        save_turn_state(combat_obj, caster_entity_id, turn_state)

    wild_magic_logs: list[GameLog] = []
    if wild_magic.log_content:
        log_kwargs = {
            "session_id": session_id,
            "role": "system",
            "content": wild_magic.log_content,
            "log_type": "system",
        }
        if wild_magic.log_dice_result:
            log_kwargs["dice_result"] = wild_magic.log_dice_result
        wild_magic_logs.append(GameLog(**log_kwargs))
    apply_wild_magic_mechanical_effect(
        caster=caster,
        surge=wild_magic.surge,
        roll_dice=roll_dice_func,
    )

    combat_over = False
    outcome = None
    if check_combat_outcome_func is not None and session is not None:
        combat_over, outcome = await check_combat_outcome_func(
            db,
            session=session,
            session_id=session_id,
            enemies=enemies,
            check_combat_over=svc.check_combat_over,
        )
    elif check_combat_outcome_func is not None:
        maybe_result = check_combat_outcome_func()
        combat_over, outcome = await maybe_result if hasattr(maybe_result, "__await__") else maybe_result

    caster_state = _build_caster_state(
        caster,
        caster_entity_id=caster_entity_id,
        spell_slots=new_slots,
    )
    if concentration_effect_updates:
        caster_state["concentration_effect_updates"] = concentration_effect_updates

    projected_area_targets = pending.get('area_plan') or pending.get('acid_sequence') or pending.get('missile_sequence')
    target_results = deepcopy(spell_application.aoe_results) if projected_area_targets else spell_application.target_results
    confirmed = ConfirmedSpellResult(
        narration=mechanical_narration,
        mechanical_narration=mechanical_narration,
        wild_magic_narration_append=wild_magic.narration_append,
        spell_target=spell_target if isinstance(spell_target, str) else str(spell_target),
        damage=spell_application.result_damage,
        heal=spell_application.result_heal,
        target_id=target_ids[0] if target_ids else None,
        target_new_hp=spell_application.target_new_hp,
        target_state=spell_application.target_state,
        target_results=target_results,
        aoe_results=spell_application.aoe_results,
        resurrection_results=spell_application.resurrection_results,
        remaining_slots=new_slots,
        dice_detail=spell_application.dice_detail,
        turn_state=turn_state,
        is_concentration=spell.get("concentration", False),
        is_aoe=is_aoe,
        combat_over=combat_over,
        outcome=outcome,
        wild_magic_surge=wild_magic.surge,
        wild_magic_check=wild_magic.check,
        log_dice_result={
            "dice": spell_application.dice_detail,
            "damage": spell_application.result_damage,
            "heal": spell_application.result_heal,
            "aoe": spell_application.aoe_results,
            **({'target_results': deepcopy(target_results)} if projected_area_targets or target_results else {}),
            "target_state": spell_application.target_state,
            "save_result": (
                (spell_application.target_state or {}).get("save")
                or spell_application.save_detail
            ),
            "resurrection": spell_application.resurrection_results,
            "attack": attack_roll,
            "concentration_effect_updates": concentration_effect_updates,
        },
        concentration_logs=spell_application.concentration_logs,
        wild_magic_logs=wild_magic_logs,
        caster_state=caster_state,
        concentration_effect_updates=concentration_effect_updates,
        spell_resource=spell_resource,
        ready_contact=deepcopy(pending.get('ready_contact')),
    )
    if any(effect.get('source') == 'enemy_ready_spell' or 'ray_index' in effect
            for effect in pending.get('enemy_spell_shield_effects', [])):
        from services.enemy_spell_shield_counterspell_service import attach_settled_shields
        attach_settled_shields(confirmed, pending)
    if pending.get('enemy_spell_absorb_effects'):
        from services.enemy_spell_shield_counterspell_service import attach_settled_absorptions
        attach_settled_absorptions(confirmed, pending)
    return confirmed


def spell_actor_class(caster) -> str:
    return _normalize_class(caster.char_class)


def _build_caster_state(caster, *, caster_entity_id: str, spell_slots: dict[str, Any]) -> dict[str, Any]:
    return {
        "target_id": str(caster_entity_id),
        "entity_id": str(caster_entity_id),
        "target_name": getattr(caster, "name", ""),
        "spell_slots": spell_slots,
        "class_resources": public_class_resources(caster),
        "concentration": getattr(caster, "concentration", None),
    }
