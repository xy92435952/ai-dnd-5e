from dataclasses import dataclass
from typing import Any, Callable
from copy import deepcopy
from fastapi import HTTPException

from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_charmed_service import (
    CHARMED_HARMFUL_SPELL_ERROR,
    charmed_harmful_spell_target_id,
)
from services.combat_pending_spell_service import build_pending_spell, store_pending_spell
from services.combat_spell_roll_service import (
    CombatSpellRollError,
    build_spell_ability_context,
    build_spell_roll_preview,
    spell_attack_is_ranged,
    spell_action_cost,
    spell_requires_attack_roll,
    validate_spell_turn_state,
)
from services.combat_spell_target_service import (
    collect_spell_target_ids,
    collect_spell_target_names,
    validate_spell_range,
)
from services.combat_temporary_hp_service import is_armor_of_agathys
from services.dnd_rules import roll_attack
from services.eldritch_invocation_service import MASK_OF_MANY_FACES
from services.magic_initiate_spell_service import magic_initiate_spell_resource
from services.third_caster_learning_service import third_caster_spell_access_error
from services.dnd_rules import get_effective_derived


@dataclass
class PreparedSpellRoll:
    turn_state: dict[str, Any]
    pending_spell: dict[str, Any]
    damage_dice: str | None
    heal_dice: str | None
    save_type: str | None
    spell_save_dc: int
    is_cantrip: bool
    is_aoe: bool
    targets: list[dict[str, Any]]
    is_concentration: bool
    attack_roll_result: dict[str, Any] | None = None
    spell_attack_required: bool = False


def require_single_cast_snapshot(snapshot):
    """Read paid P3 facts; never fill missing fields from today's catalog/stats."""
    from services.combat_single_spell_service import is_single_spell
    from services.combat_spell_resolution_service import build_spell_resolution_context
    import re
    value = snapshot if isinstance(snapshot, dict) else {}
    spell, derived, context = (value.get(key) for key in ('spell', 'derived', 'spell_context'))
    name = spell.get('name_en') if isinstance(spell, dict) else None
    cantrip = name in {'Fire Bolt', 'Ray of Frost'}
    valid = (isinstance(spell, dict) and (is_single_spell(spell) or name == 'Ray of Frost') and spell.get('type') == 'damage'
        and type(spell.get('level')) is int and spell['level'] == (0 if cantrip else 1)
        and type(spell.get('range')) is int and spell['range'] > 0
        and all(isinstance(spell.get(key), str) and re.fullmatch(r'[1-9]\d*d[1-9]\d*(?:[+-]\d+)?', spell[key])
            for key in (('damage_dice',) if cantrip else ('damage_dice', 'upcast_dice')))
        and isinstance(spell.get('damage_type'), str) and bool(spell['damage_type'])
        and isinstance(derived, dict) and type(derived.get('spell_attack_bonus')) is int
        and type(derived.get('spell_save_dc')) is int and derived['spell_save_dc'] > 0
        and isinstance(context, dict) and type(context.get('spell_mod')) is int
        and type(context.get('spell_save_dc')) is int and context['spell_save_dc'] == derived['spell_save_dc'])
    if valid:
        if name == 'Fire Bolt':
            from services.combat_single_spell_service import require_fire_bolt_damage
            require_fire_bolt_damage(spell)
        elif name == 'Ray of Frost':
            from services.combat_single_spell_service import require_ai_frost_damage
            require_ai_frost_damage(spell)
        expected = build_spell_resolution_context(derived)
        valid = all(key in context and context[key] == val for key, val in expected.items())
    if not valid:
        raise HTTPException(409, '原准备法术缺少完整的施法快照，不能从当前目录或属性补齐。')
    return deepcopy(value)


async def prepare_spell_roll(
    db,
    *,
    combat_obj,
    session,
    caster,
    caster_id: str,
    spell_name: str,
    spell_level: int,
    spell: dict[str, Any],
    target_id: str | None,
    target_ids: list[str] | None,
    aoe_center: dict[str, Any] | None = None,
    illusion_placement=None,
    disguise_cast=None,
    spell_resource=None,
    destination: str | None = None,
    metamagic: str | None = None,
    ray_targeting: str | None = None,
    enemies: list[dict[str, Any]],
    d20_value: int | None = None,
    second_d20_value: int | None = None,
    default_turn_state: dict[str, Any],
    get_turn_state: Callable[[Any, str], dict[str, Any]],
    consume_slot: Callable[[dict, int], tuple[dict, str | None]],
    calc_upcast_dice: Callable[[str, int], str | None],
    skip_turn_state_validation: bool = False,
    skip_slot_validation: bool = False,
    store_pending_spell_result: bool = True,
    release_readied_spell: bool = False,
    magic_missile_policy: dict | None = None,
    spell_damage_type: str | None = None,
    chromatic_orb_plan: dict | None = None,
    single_spell_policy: int | None = None,
    single_cast_snapshot: dict | None = None,
    area_include_origin: bool | None = None,
    area_face_offset_ft: float | None = None,
    aoe_direction: str | dict | None = None,
    area_spell_policy: int | None = None,
    area_cast_snapshot: dict | None = None,
    blight_spell_policy: int | None = None,
    blight_cast_snapshot: dict | None = None,
    blight_plant_target: bool = False,
    saved_toll: dict | None = None,
    completing_paid_spell: bool = False,
) -> PreparedSpellRoll:
    paid_cast = release_readied_spell or completing_paid_spell
    from services.combat_blight_cast_service import saved_blight_cast, validate_blight_creature
    from services.combat_blight_service import is_blight, capture_blight_cast
    saved_blight = None
    if paid_cast and (blight_spell_policy is not None or blight_cast_snapshot is not None):
        saved_blight = saved_blight_cast({'blight_spell_policy': blight_spell_policy,
            'blight_cast_snapshot': blight_cast_snapshot, 'spell_level': spell_level})
        spell = deepcopy(saved_blight['spell'])
    new_blight = bool(saved_blight or (not paid_cast and is_blight(spell)))
    from services.combat_toll_the_dead_service import is_toll, capture_toll_cast
    if saved_toll:
        spell = deepcopy(saved_toll['spell'])
    new_toll = bool(saved_toll or (not paid_cast and is_toll(spell)))
    from services.combat_area_cast_service import is_supported_area_spell, require_area_cast, capture_area_cast
    saved_area = require_area_cast(area_cast_snapshot) if paid_cast and area_spell_policy == 1 else None
    if saved_area:
        spell = deepcopy(saved_area['spell'])
        if spell_level != saved_area['spell_level']:
            raise HTTPException(409, '原准备范围法术环位已改变。')
    saved_single = (require_single_cast_snapshot(single_cast_snapshot)
        if paid_cast and single_spell_policy == 1 else None)
    ready_frost = bool(saved_single and saved_single['spell'].get('name_en') == 'Ray of Frost')
    if saved_single:
        spell = deepcopy(saved_single['spell'])
    if paid_cast and is_supported_area_spell(spell) and not saved_area:
        raise HTTPException(409, '原准备范围法术缺少完整的施法快照。')
    from services.spell_reference_service import canonical_spell_name
    try:
        spell_name = canonical_spell_name(spell_name, None if paid_cast else caster)
    except ValueError as exc:
        raise CombatSpellRollError(409, str(exc)) from exc
    from services.combat_minor_illusion_service import is_minor_illusion, validate_illusion_placement
    if illusion_placement is not None:
        if not is_minor_illusion(spell):
            raise HTTPException(400, '幻象落点仅用于次级幻象。')
        if spell_level != 0:
            raise HTTPException(400, '次级幻象的环级必须为0。')
        validate_illusion_placement(session, combat_obj, caster, illusion_placement,
            target_ids=target_ids or ([target_id] if target_id else []), destination=destination, aoe_center=aoe_center)
    if disguise_cast is not None:
        from services.combat_disguise_service import is_disguise_self, validate_disguise_battle, validate_disguise_resource
        if not is_disguise_self(spell):
            raise HTTPException(400, '外观选择仅用于易容术。')
        validate_disguise_battle(session, combat_obj, caster,
            target_ids=[*(target_ids or []), *([target_id] if target_id is not None else [])],
            destination=destination, aoe_center=aoe_center)
        if not paid_cast:
            from services.disguise_belongings_service import validate_disguise_belongings
            validate_disguise_resource(caster, spell_level, disguise_cast.resource)
            validate_disguise_belongings(caster, disguise_cast.appearance)
    from services.artificer_initiate_service import validate_action_selection
    if not paid_cast:
        validate_action_selection(caster, spell, spell_level, spell_resource)
    from services.rule_support_service import spell_admission_error
    support_error = spell_admission_error(spell_name, spell, has_illusion_placement=illusion_placement is not None,
        has_disguise_cast=disguise_cast is not None) or (
        third_caster_spell_access_error(caster, spell_name, spell, spell_level) if not paid_cast and not spell_resource else None)
    if support_error:
        raise CombatSpellRollError(400, support_error)
    try:
        if not paid_cast:
            validate_can_take_action(caster)
    except CombatActionRuleError as exc:
        raise CombatSpellRollError(exc.status_code, exc.detail) from exc

    from services.metamagic_service import tune_spell
    direct_frost = (not paid_cast and spell.get('name_en') == 'Ray of Frost'
        and spell.get('rules_version', '5e_2014') == '5e_2014')
    subtle = not paid_cast and metamagic == 'subtle'
    if not paid_cast:
        spell = tune_spell(caster, spell, metamagic, spell_level=spell_level)
        if spell.get('name_en') == 'Fire Bolt':
            from services.combat_single_spell_service import bind_fire_bolt_damage
            from services.cantrip_scaling_service import spell_damage_level
            spell = bind_fire_bolt_damage(spell, spell_damage_level(caster))
        elif direct_frost:
            from services.combat_single_spell_service import bind_ai_frost_damage
            from services.cantrip_scaling_service import spell_damage_level
            spell = bind_ai_frost_damage(spell, spell_damage_level(caster))
    is_cantrip = spell["level"] == 0
    from services.combat_chromatic_orb_service import prepare_chromatic_orb_plan, bind_chromatic_orb_plan
    orb_plan = chromatic_orb_plan if paid_cast else prepare_chromatic_orb_plan(spell, spell_level, spell_damage_type)
    if paid_cast and spell.get('name_en') == 'Chromatic Orb' and not orb_plan:
        raise HTTPException(409, '原准备繁彩球缺少已保存的元素，不能从当前目录补齐。')
    if orb_plan:
        spell = bind_chromatic_orb_plan(spell, orb_plan)
    action_cost = spell_action_cost(spell)
    spell_turn_state = get_turn_state(combat_obj, caster_id) if combat_obj else dict(default_turn_state)
    if not skip_turn_state_validation:
        spell_turn_state = validate_spell_turn_state(
            spell_turn_state,
            is_cantrip=is_cantrip,
            action_cost=action_cost,
            actor=caster,
            makes_attack=spell_requires_attack_roll(spell_name, spell),
        )

    magic_initiate_resource = None
    use_magic_initiate_resource = False
    from services.artificer_initiate_service import RESOURCE_KEY as INITIATE_KEY, SOURCE_ID as INITIATE_FREE
    free_initiate = spell_resource == INITIATE_FREE or (disguise_cast is not None and disguise_cast.resource == INITIATE_FREE)
    uses_slot_or_feat = (not is_cantrip and not skip_slot_validation
        and not free_initiate and (disguise_cast is None or disguise_cast.resource != MASK_OF_MANY_FACES))
    if uses_slot_or_feat and spell_resource is None:
        magic_initiate_resource = magic_initiate_spell_resource(
            caster,
            spell_name=spell_name,
            spell=spell,
            spell_level=spell_level,
        )
        use_magic_initiate_resource = bool(
            magic_initiate_resource
            and magic_initiate_resource.get("uses_remaining", 0) > 0
            and (disguise_cast is None or disguise_cast.resource == 'magic_initiate')
        )

    if uses_slot_or_feat and not use_magic_initiate_resource:
        current_slots = dict(caster.spell_slots or {})
        _, slot_error = consume_slot(dict(current_slots), spell_level)
        if slot_error:
            raise CombatSpellRollError(400, slot_error)

    is_aoe = spell.get("aoe", False)
    effective_target_id = target_id
    effective_target_ids = target_ids
    if is_armor_of_agathys(spell_name, spell) and not target_id and not target_ids:
        effective_target_id = caster_id

    raw_ids = collect_spell_target_ids(effective_target_id, effective_target_ids, enemies, is_aoe=is_aoe)
    if metamagic == 'twinned' and target_id and raw_ids and raw_ids[0] != target_id:
        raise HTTPException(400, '所选首个孪生目标与原目标不一致。')
    area_plan = None
    if area_face_offset_ft is not None and spell.get('name_en') != 'Thunderwave':
        raise HTTPException(400, '只有雷鸣波可指定出发面偏移。')
    if (area_include_origin is not None or aoe_direction is not None) and spell.get('name_en') not in {
            'Burning Hands', 'Thunderwave', 'Lightning Bolt', 'Slow', 'Color Spray'}:
        raise HTTPException(400, '该法术不能指定范围原点或朝向。')
    if is_supported_area_spell(spell) and (not paid_cast or area_spell_policy == 1):
        from services.combat_area_target_service import prepare_area_spell
        area_plan = await prepare_area_spell(db, spell=spell, session=session, combat=combat_obj, caster=caster,
            caster_id=caster_id, center=aoe_center, enemies=enemies, direction=aoe_direction, spell_level=spell_level,
            include_origin=bool(area_include_origin), face_offset_ft=area_face_offset_ft,
            selected_ids=target_ids if target_ids is not None else ([target_id] if target_id else None))
        raw_ids = list(area_plan['creature_ids'])
    from services.combat_magic_missile_service import is_magic_missile, prepare_magic_missile_plan
    missile_plan = None
    if is_magic_missile(spell_name, spell) and (not paid_cast or magic_missile_policy == {
            'version': 2, 'damage': 'shared_1d4_plus_1', 'events': 'each_dart'}):
        missile_plan = await prepare_magic_missile_plan(db, session=session, caster=caster,
            caster_id=caster_id, spell_level=spell_level, target_ids=raw_ids, enemies=enemies,
            positions=dict(combat_obj.entity_positions or {}) if combat_obj else {},
            grid=dict(getattr(combat_obj, 'grid_data', None) or {}))
    from services.combat_acid_splash_service import validate_first_cantrip_targets
    raw_ids = await validate_first_cantrip_targets(db, spell=spell, session=session,
        caster=caster, caster_id=caster_id, target_ids=raw_ids, enemies=enemies,
        positions=dict(combat_obj.entity_positions or {}) if combat_obj else {},
        grid=dict(getattr(combat_obj, 'grid_data', None) or {}))
    from services.combat_single_spell_service import is_single_spell
    from services.combat_fire_bolt_object_spell_service import is_object_target
    object_plan = None
    plant_plan = None
    if spell.get('name_en') == 'Fire Bolt' and len(raw_ids) == 1 and is_object_target(session, raw_ids[0], combat_obj):
        from services.combat_object_service import prepare_fire_bolt_object
        object_plan = prepare_fire_bolt_object(session, combat_obj, caster, raw_ids[0])
    if new_toll or (is_single_spell(spell) and not object_plan):
        from services.combat_spell_target_service import validate_creature_spell_targets
        await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=raw_ids, enemies=enemies, positions=dict(combat_obj.entity_positions or {}),
            grid=dict(combat_obj.grid_data or {}), spell_range=spell['range'],
            require_visible=new_toll or spell.get('name_en') == 'Chromatic Orb')
    if new_blight:
        if len(raw_ids) == 1 and (blight_plant_target or is_object_target(session, raw_ids[0])):
            from services.combat_blight_plant_service import prepare_blight_plant
            plant_plan = prepare_blight_plant(session, combat_obj, caster, raw_ids[0])
        else:
            await validate_blight_creature(db, session=session, combat=combat_obj, caster=caster,
                caster_id=caster_id, target_ids=raw_ids, enemies=enemies)
    from services.combat_control_rules_service import spell_control_rule, validate_control_targets
    if spell_control_rule(spell):
        await validate_control_targets(db, spell=spell, spell_level=spell_level, session=session, combat=combat_obj,
            caster=caster, caster_id=caster_id, targets=raw_ids, enemies=enemies)
    from services.combat_ray_spell_service import ray_targets
    if ray_targeting and spell.get('name_en') != 'Scorching Ray':
        raise CombatSpellRollError(400, '只有灼热射线可以选择逐束目标模式。')
    if ray_targeting == 'sequential' and len(raw_ids) != 1:
        raise CombatSpellRollError(400, '逐束选择时只提交第一束的目标。')
    planned_rays = ray_targets(spell, spell_level, raw_ids)
    if planned_rays is not None:
        raw_ids = planned_rays
    from services.combat_core_spell_service import validate_core_spell, core_spell_kind
    raw_ids = await validate_core_spell(db, session=session, name=spell_name, spell=spell, caster=caster,
        caster_id=caster_id, positions=dict(combat_obj.entity_positions or {}) if combat_obj else {},
        grid=dict(getattr(combat_obj, 'grid_data', None) or {}), enemies=enemies,
        target_ids=raw_ids, aoe_center=aoe_center, destination=destination, spell_level=spell_level,
        check_casting=not paid_cast, omit_verbal_somatic=subtle)
    if spell.get("type") == "damage" and not is_aoe and not raw_ids:
        raise CombatSpellRollError(400, "请选择一个法术目标")
    from services.combat_spell_target_service import single_target_damage_error
    if target_error := single_target_damage_error(spell, raw_ids, magic_missile_plan=missile_plan):
        raise CombatSpellRollError(400, target_error)
    if (completing_paid_spell and raw_ids and not is_aoe and not is_single_spell(spell)
            and not object_plan and not plant_plan and not missile_plan and planned_rays is None
            and not core_spell_kind(spell_name, spell)):
        from services.combat_spell_target_service import validate_creature_spell_targets
        await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=raw_ids, enemies=enemies, positions=combat_obj.entity_positions or {},
            grid=combat_obj.grid_data or {}, spell_range=spell.get('range'), max_targets=len(raw_ids))
    blocked_charmer_id = charmed_harmful_spell_target_id(
        getattr(caster, "conditions", None) or [],
        getattr(caster, "condition_durations", None) or {},
        spell_name=spell_name,
        spell=spell,
        target_ids=raw_ids,
    )
    if blocked_charmer_id:
        raise CombatSpellRollError(400, CHARMED_HARMFUL_SPELL_ERROR)
    target_names = ([plant_plan['name']] if plant_plan else [object_plan['target_snapshot']['name']] if object_plan
        else await collect_spell_target_names(db, raw_ids, enemies, session=session))
    if not paid_cast:
        from services.spell_material_service import plan_session_spell_material
        await plan_session_spell_material(db, session, caster, spell, enemies=enemies, target_ids=raw_ids,
            omit_verbal_somatic=subtle, spell_resource=spell_resource or (disguise_cast.resource if disguise_cast else
                'magic_initiate' if use_magic_initiate_resource else None))

    if planned_rays is not None:
        from services.combat_ray_spell_service import validate_ray_targets
        await validate_ray_targets(db, caster=caster, caster_id=caster_id, session=session,
            combat=combat_obj, enemies=enemies, targets=planned_rays, check_casting=not paid_cast,
            omit_verbal_somatic=subtle)

    positions = dict(combat_obj.entity_positions or {}) if combat_obj else {}
    if object_plan:
        positions[raw_ids[0]] = object_plan['target_snapshot']['position']
    if plant_plan:
        positions[raw_ids[0]] = plant_plan['position']
    validate_spell_range(
        target_ids=[] if area_plan or core_spell_kind(spell_name, spell) == 'sleep' else raw_ids,
        positions=positions,
        caster_id=caster_id,
        spell_range_ft=spell.get("range", 0),
    )

    from services.cantrip_source_service import bind_spell, spell_derived, CAST_KEY
    original_cast = saved_area or saved_single or saved_blight
    spell = deepcopy(original_cast['spell']) if original_cast else bind_spell(caster, spell, spell_name=spell_name,
        paid=paid_cast, source_id=INITIATE_FREE if spell_resource else None)
    ability_context = build_spell_ability_context(original_cast['derived'] if original_cast else spell_derived(caster, spell))
    spell_attack_required = (
        bool(raw_ids)
        and not is_aoe
        and spell_requires_attack_roll(spell_name, spell)
    )
    attack_roll_result = None
    if spell_attack_required and release_readied_spell:
        attack_roll_result = await roll_spell_attack(db, combat_obj=combat_obj, session=session,
            caster=caster, caster_id=caster_id, spell=spell, target_id=raw_ids[0], enemies=enemies,
            ability_context=ability_context, d20_value=d20_value, second_d20_value=second_d20_value,
            get_turn_state=get_turn_state)
    elif spell_attack_required:
        # An unpaid proposal must not roll or consume an attack-only benefit.
        # Ready releases have already passed their declaration counter window.
        if not object_plan and await _resolve_spell_attack_target(db, raw_ids[0], enemies, session=session) is None:
            raise CombatSpellRollError(400, "Target does not exist")

    from services.cantrip_scaling_service import spell_damage_level
    cantrip_damage = spell.get('fire_bolt_damage_snapshot') or spell.get('ray_of_frost_damage_snapshot') or {}
    character_level = cantrip_damage.get('character_level') or spell_damage_level(caster)
    preview = build_spell_roll_preview(
        spell_name=spell_name,
        spell_level=spell_level,
        spell=spell,
        calc_upcast_dice=calc_upcast_dice,
        character_level=character_level,
    )
    if missile_plan:
        preview['damage_dice'] = '1d4+1'
    pending_spell = build_pending_spell(
        caster_id=caster_id,
        spell_name=spell_name,
        spell_level=spell_level,
        target_ids=raw_ids,
        is_cantrip=is_cantrip,
        is_aoe=is_aoe,
        aoe_center=aoe_center,
        spell_type=spell["type"],
        action_cost=action_cost,
        attack_roll=attack_roll_result,
        resource_source=(
            INITIATE_FREE if free_initiate else magic_initiate_resource.get("resource_source")
            if use_magic_initiate_resource and magic_initiate_resource
            else None
        ),
        resource_key=(
            INITIATE_KEY if free_initiate else magic_initiate_resource.get("resource_key")
            if use_magic_initiate_resource and magic_initiate_resource
            else None
        ),
    )

    if spell_attack_required and not release_readied_spell:
        pending_spell['attack_roll_deferred'] = True
    if missile_plan:
        pending_spell['magic_missile_plan'] = missile_plan
    if object_plan:
        pending_spell['fire_bolt_object_plan'] = object_plan
    if area_plan:
        pending_spell['area_spell_policy'] = 1
        pending_spell['area_plan'] = area_plan
        pending_spell['area_cast_snapshot'] = saved_area or capture_area_cast(caster, spell, spell_level)
    if new_blight:
        pending_spell['blight_spell_policy'] = 1
        pending_spell['blight_cast_snapshot'] = saved_blight or capture_blight_cast(caster, spell, spell_level)
        if plant_plan:
            pending_spell['blight_plant_snapshot'] = plant_plan
        else:
            from services.combat_single_spell_service import new_single_attack
            pending_spell['single_attack'] = new_single_attack(raw_ids[0])
    if new_toll:
        from services.combat_single_spell_service import new_single_attack
        pending_spell.update(toll_spell_policy=1,
            toll_cast_snapshot=saved_toll or capture_toll_cast(caster, spell, spell_level),
            single_attack=new_single_attack(raw_ids[0]))
    if direct_frost or ready_frost or (is_single_spell(spell) and not object_plan
            and (not paid_cast or single_spell_policy == 1)):
        from services.combat_single_spell_service import new_single_attack
        pending_spell['single_attack'] = new_single_attack(raw_ids[0])
    if orb_plan:
        pending_spell['chromatic_orb_plan'] = orb_plan
    if saved_single:
        pending_spell['single_cast_snapshot'] = deepcopy(saved_single)
    elif (spell.get('name_en') == 'Fire Bolt' and not release_readied_spell) or direct_frost:
        from services.combat_spell_resolution_service import build_spell_resolution_context
        original_derived = spell_derived(caster, spell)
        pending_spell['single_cast_snapshot'] = {'spell': deepcopy(spell),
            'derived': deepcopy(original_derived), 'spell_context': build_spell_resolution_context(original_derived)}
    if planned_rays is not None:
        pending_spell['ray_sequence'] = {'targets': planned_rays, 'index': 0, 'results': [], 'reactions': []}
        if ray_targeting:
            pending_spell['ray_sequence'].update(targeting=ray_targeting, selected_index=0)
        pending_spell['target_ids'] = [planned_rays[0]]
    pending_spell['character_level'] = character_level
    if CAST_KEY in spell:
        pending_spell[CAST_KEY] = spell[CAST_KEY]
    if destination is not None:
        pending_spell['destination'] = destination
    if illusion_placement is not None:
        pending_spell['illusion_placement'] = illusion_placement.model_dump(mode='json')
    if disguise_cast is not None:
        pending_spell['disguise_cast'] = disguise_cast.model_dump(mode='json')
    if spell_resource:
        pending_spell['artificer_action_source'] = spell_resource
    if metamagic:
        pending_spell['metamagic'] = metamagic
    if combat_obj and store_pending_spell_result:
        store_pending_spell(combat_obj, caster_id, spell_turn_state, pending_spell)

    return PreparedSpellRoll(
        turn_state=spell_turn_state,
        pending_spell=pending_spell,
        damage_dice=preview["damage_dice"],
        heal_dice=preview["heal_dice"],
        save_type=preview["save_type"],
        spell_save_dc=ability_context["spell_save_dc"],
        is_cantrip=is_cantrip,
        is_aoe=is_aoe,
        targets=[{"id": target_id, "name": name} for target_id, name in zip(raw_ids, target_names)],
        is_concentration=preview["is_concentration"],
        attack_roll_result=attack_roll_result,
        spell_attack_required=spell_attack_required,
    )


async def roll_spell_attack(db, *, combat_obj, session, caster, caster_id, spell,
                            target_id, enemies, ability_context=None,
                            d20_value=None, second_d20_value=None, get_turn_state=None):
    """Roll one spell attack against current state; each ray calls this anew."""
    if get_turn_state is None:
        from services.combat_turn_state_service import get_turn_state
    ability_context = ability_context or build_spell_ability_context(get_effective_derived(caster))
    from services.combat_fire_bolt_object_spell_service import is_object_target
    object_attack = spell.get('name_en') == 'Fire Bolt' and is_object_target(session, target_id, combat_obj)
    if object_attack:
        from services.combat_object_service import object_target
        target = object_target(session, combat_obj, caster, target_id)
    else:
        target = await _resolve_spell_attack_target(db, target_id, enemies, session=session)
    if target is None:
        raise CombatSpellRollError(400, "Target does not exist")

    target_conditions = list(target.get("conditions") or [])
    from services.combat_grid_service import chebyshev_distance, distance_with_elevation
    from services.dnd_rules import normalize_conditions, should_auto_crit_adjacent_target
    target_conditions = normalize_conditions(target_conditions)
    positions = dict(combat_obj.entity_positions or {}) if combat_obj else {}
    if object_attack:
        positions[str(target_id)] = target['position']
    origin, point = positions.get(str(caster_id)), positions.get(str(target_id))
    distance = distance_with_elevation(chebyshev_distance(origin, point), origin, point) if origin and point else None
    target_turn_state = get_turn_state(combat_obj, target_id) if combat_obj else {}
    if target_turn_state.get("dodging") and "dodging" not in target_conditions:
        target_conditions.append("dodging")

    from services.combat_fear_service import fear_in_sight
    attacker_advantage_sources, attacker_disadvantage_sources = _spell_attack_modifier_sources(
        caster.conditions or [],
        caster,
        target_id=target_id,
        fear_visible=await fear_in_sight(db, caster, combat=combat_obj, session=session),
    )
    defense_advantage_sources, defense_disadvantage_sources = _spell_defense_modifier_sources(
        [condition for condition in target_conditions if condition != 'prone']
        if distance is not None and distance > 1 else target_conditions,
    )
    if 'prone' in target_conditions and distance is not None and distance > 1:
        defense_disadvantage_sources.append('target prone at range')
    if spell.get('name_en') == 'Shocking Grasp':
        from services.combat_shocking_grasp_service import wearing_metal_armor
        if wearing_metal_armor(target):
            attacker_advantage_sources.append('shocking grasp: metal armor')
    if spell.get('name_en') in {'Ray of Frost', 'Scorching Ray', 'Chill Touch', 'Shocking Grasp', 'Chromatic Orb', 'Ray of Sickness', 'Fire Bolt'}:
        from services.combat_spell_visibility_service import spell_visibility_modifiers
        unseen_attacker, unseen_target = spell_visibility_modifiers(caster, target, origin, point,
            getattr(combat_obj, 'grid_data', None))
        if unseen_attacker and not object_attack:
            attacker_advantage_sources.append('unseen attacker')
        if unseen_target:
            attacker_disadvantage_sources.append('unseen target')
    from services.combat_distracting_service import consume_distracting, REASON
    if not object_attack and await consume_distracting(db, session=session, combat=combat_obj, target_id=target_id, attacker_id=caster_id, enemies=enemies, snapshot=target):
        attacker_advantage_sources.append(REASON)
    from services.combat_feinting_service import consume_feint, attach_feint, REASON as FEINT_REASON
    feint = None if object_attack else consume_feint(caster, target_id, combat_obj)
    if feint:
        attacker_advantage_sources.append(FEINT_REASON)
    attacker_advantage = bool(attacker_advantage_sources)
    attacker_disadvantage = bool(attacker_disadvantage_sources)
    defense_advantage = bool(defense_advantage_sources)
    defense_disadvantage = bool(defense_disadvantage_sources)
    is_ranged_spell_attack = spell_attack_is_ranged(spell)
    positions = dict(combat_obj.entity_positions or {}) if combat_obj else {}
    if object_attack:
        positions[str(target_id)] = target['position']
    from services.combat_attack_modifier_service import ranged_close_penalty
    if is_ranged_spell_attack and ranged_close_penalty(caster, enemies, positions,
            getattr(combat_obj, 'grid_data', None), get_effective_derived(caster), session):
        attacker_disadvantage = True
        attacker_disadvantage_sources.append('close range')
    cover_bonus = 0
    if is_ranged_spell_attack and combat_obj:
        cover_bonus = _calculate_spell_cover_bonus(
            grid_data=dict(combat_obj.grid_data or {}),
            positions=positions,
            caster_id=caster_id,
            target_id=target_id,
        )
    target_derived = dict(target.get("derived") or {})
    if "ac" not in target_derived and target.get("ac") is not None:
        target_derived["ac"] = target.get("ac")
    if cover_bonus:
        target_derived["ac"] = target_derived.get("ac", target.get("ac", 10)) + cover_bonus

    spell_attack_bonus = ability_context.get("spell_attack_bonus", 0)
    attack_roll_result = roll_attack(
        attacker={
            "derived": {
                "attack_bonus": spell_attack_bonus,
                "ranged_attack_bonus": spell_attack_bonus,
                "crit_threshold": 20,  # Champion's expanded range only applies to weapon attacks.
            },
            "conditions": list(caster.conditions or []),
        },
        target={"derived": target_derived, "conditions": target_conditions},
        is_ranged=is_ranged_spell_attack,
        advantage=attacker_advantage or defense_advantage,
        disadvantage=attacker_disadvantage or defense_disadvantage,
        crit_threshold=20,
    )
    if d20_value is not None:
        attack_roll_result = _apply_frontend_spell_attack_d20(
            attack_roll_result,
            d20_value=d20_value,
            second_d20_value=second_d20_value,
            advantage=attacker_advantage or defense_advantage,
            disadvantage=attacker_disadvantage or defense_disadvantage,
            crit_threshold=20,
        )
    if should_auto_crit_adjacent_target(target_conditions, distance=distance):
        attack_roll_result['critical_on_hit'] = 'incapacitated_target'
        if attack_roll_result.get('hit') and not attack_roll_result.get('is_crit'):
            attack_roll_result.update(is_crit=True, forced_crit='incapacitated_target')
    attach_feint(attack_roll_result, feint)
    attack_roll_result.update({
        "spell_attack": True,
        "roll_state": attack_roll_result.get("d20_selection", "normal"),
        "cover_bonus": cover_bonus,
        "advantage": attacker_advantage or defense_advantage,
        "disadvantage": attacker_disadvantage or defense_disadvantage,
        "advantage_sources": [
            *attacker_advantage_sources,
            *defense_advantage_sources,
        ],
        "disadvantage_sources": [
            *attacker_disadvantage_sources,
            *defense_disadvantage_sources,
        ],
    })

    from services.combat_turn_state_service import record_other_turn_attack
    record_other_turn_attack(combat_obj, caster_id)
    return attack_roll_result


def _apply_frontend_spell_attack_d20(
    attack_roll_result: dict[str, Any],
    *,
    d20_value: int,
    second_d20_value: int | None,
    advantage: bool,
    disadvantage: bool,
    crit_threshold: int,
) -> dict[str, Any]:
    d20 = int(d20_value)
    other_roll = None
    selection = "single"
    if second_d20_value is not None and bool(advantage) != bool(disadvantage):
        second = int(second_d20_value)
        if advantage:
            selected = max(d20, second)
            other_roll = min(d20, second)
            selection = "advantage"
        else:
            selected = min(d20, second)
            other_roll = max(d20, second)
            selection = "disadvantage"
        d20 = selected

    attack_total = (
        d20
        + int(attack_roll_result["attack_bonus"])
        + int(attack_roll_result.get("condition_modifier", 0) or 0)
    )
    is_crit = d20 >= int(crit_threshold or 20)
    is_fumble = d20 == 1
    updated = {
        **attack_roll_result,
        "d20": d20,
        "attack_total": attack_total,
        "hit": (not is_fumble) and (is_crit or attack_total >= attack_roll_result["target_ac"]),
        "is_crit": is_crit,
        "is_fumble": is_fumble,
    }
    if second_d20_value is not None and bool(advantage) != bool(disadvantage):
        updated.update({
            "d20_rolls": [int(d20_value), int(second_d20_value)],
            "selected_d20": d20,
            "other_roll": other_roll,
            "d20_selection": selection,
            "roll_state": selection,
        })
    return updated


async def _resolve_spell_attack_target(db, target_id: str, enemies: list[dict[str, Any]], *, session=None):
    from models import Character
    from services.session_access_service import assert_character_in_session

    enemy = next((item for item in enemies if item.get("id") == target_id), None)
    if enemy:
        return enemy

    target_character = await db.get(Character, target_id)
    if target_character:
        if session is not None:
            await assert_character_in_session(target_character, session, db)
        return {
            "id": target_character.id,
            "name": target_character.name,
            "derived": get_effective_derived(target_character),
            "equipment": target_character.equipment or {},
            "class_resources": target_character.class_resources or {},
            "conditions": target_character.conditions or [],
        }
    return None


def _spell_attack_modifier_sources(conditions: list[str], caster, *, target_id=None, fear_visible=None) -> tuple[list[str], list[str]]:
    from services.combat_condition_service import get_attack_modifier_sources

    return get_attack_modifier_sources(conditions, caster, target_id=target_id, fear_visible=fear_visible)


def _spell_defense_modifier_sources(conditions: list[str]) -> tuple[list[str], list[str]]:
    from services.combat_condition_service import get_defense_modifier_sources

    return get_defense_modifier_sources(conditions)


def _calculate_spell_cover_bonus(*, grid_data: dict, positions: dict, caster_id: str, target_id: str) -> int:
    from services.combat_service import CombatService

    caster_position = positions.get(str(caster_id))
    target_position = positions.get(str(target_id))
    if not caster_position or not target_position:
        return 0
    return CombatService.get_cover_bonus(grid_data, caster_position, target_position)
