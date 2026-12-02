from copy import deepcopy
from typing import Any, Callable

from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.combat_concentration_end_service import end_concentration_for_entity
from services.combat_ai_spell_damage_service import (
    apply_ai_damage_spell as _apply_ai_damage_spell,
    damage_after_ai_enemy_save as _damage_after_ai_enemy_save,
    damage_after_ai_save as _damage_after_ai_save,
)
from services.combat_ai_spell_effect_service import (
    apply_ai_control_spell as _apply_ai_control_spell,
    apply_ai_heal_spell as _apply_ai_heal_spell,
)
from services.combat_ai_spell_models import (
    CONTROL_CONDITION_MAP,
    SLOT_KEYS,
    AiSpellResolution,
    ai_spell_slot_key,
    build_ai_spell_narration,
    consume_ai_spell_slot,
    spell_modifier as _spell_modifier,
)
from services.combat_condition_service import get_attack_modifiers, get_defense_modifiers
from services.combat_grid_service import chebyshev_distance, distance_with_elevation
from services.combat_service import CombatService
from services.combat_spell_roll_service import (
    build_spell_ability_context,
    spell_attack_is_ranged,
    spell_requires_attack_roll,
)
from services.combat_spell_target_service import parse_spell_range_tiles
from services.dnd_rules import (
    can_receive_ordinary_healing, get_life_state, normalize_conditions, roll_attack, roll_dice,
    should_auto_crit_adjacent_target,
)
from services.enemy_reaction_slot_service import record_enemy_spell_slot
from services.spell_service import spell_service

svc = CombatService()


def _caster_id(caster) -> str | None:
    if isinstance(caster, dict):
        value = caster.get("id")
    else:
        value = getattr(caster, "id", None)
    return str(value) if value is not None else None


def _entity_field(entity, key: str, default=None):
    if isinstance(entity, dict):
        return entity.get(key, default)
    return getattr(entity, key, default)


def _entity_conditions(entity) -> list[str]:
    return list(_entity_field(entity, "conditions", []) or [])


def _entity_derived(entity) -> dict[str, Any]:
    from services.dnd_rules import get_effective_derived
    return get_effective_derived(entity)


def _entity_name(entity) -> str:
    return str(_entity_field(entity, "name", "") or "")


def resolve_ai_spell_level(decision: dict[str, Any], spell_data: dict[str, Any]) -> int:
    base_level = int(spell_data.get("level") or 0)
    requested_level = decision.get("spell_level")
    if requested_level is None:
        return base_level
    try:
        requested_level = int(requested_level)
    except (TypeError, ValueError):
        requested_level = base_level
    return max(base_level, requested_level)


def consume_named_spell_slot(caster, slot_key: str) -> bool:
    if isinstance(caster, dict):
        slots = dict(caster.get("spell_slots") or {})
    else:
        slots = dict(getattr(caster, "spell_slots", None) or {})
    if int(slots.get(slot_key) or 0) <= 0:
        return False
    slots[slot_key] -= 1
    if isinstance(caster, dict):
        caster["spell_slots"] = slots
    else:
        caster.spell_slots = slots
    return True


def _has_valid_ai_damage_target(
    target_id: str | None,
    *,
    is_enemy: bool,
    enemies_alive: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
    ready_target_id: str | None = None,
) -> bool:
    if not target_id:
        return False
    target = str(target_id)
    legal_targets = all_characters if is_enemy else enemies_alive
    return any(
        str(item.get("id")) == target and (
            int(item.get("hp_current", 0) or 0) > 0
            or (target == ready_target_id and get_life_state(item) in {'dying', 'stable'}))
        for item in legal_targets
    )


def _find_entity_by_id(items: list[dict[str, Any]], target_id: str | None):
    if not target_id:
        return None
    target = str(target_id)
    return next((item for item in items if str(item.get("id")) == target), None)


async def _has_valid_ai_heal_target(
    db,
    target_id: str | None,
    *,
    is_enemy: bool,
    enemies: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
) -> bool:
    if not target_id:
        return False
    if is_enemy:
        target_enemy = _find_entity_by_id(enemies, target_id)
        return bool(target_enemy and can_receive_ordinary_healing(target_enemy))

    if _find_entity_by_id(enemies, target_id):
        return False
    target_character = await db.get(Character, target_id)
    if target_character:
        return can_receive_ordinary_healing(target_character)
    target_snapshot = _find_entity_by_id(all_characters, target_id)
    return bool(target_snapshot and can_receive_ordinary_healing(target_snapshot))


def _has_valid_ai_control_target(
    target_id: str | None,
    *,
    is_enemy: bool,
    enemies_alive: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
) -> bool:
    if not target_id:
        return False
    legal_targets = all_characters if is_enemy else enemies_alive
    return any(
        str(item.get("id")) == str(target_id) and int(item.get("hp_current", 0) or 0) > 0
        for item in legal_targets
    )


def _ai_spell_target_in_range(
    caster,
    target_id: str | None,
    spell_data: dict[str, Any],
    positions: dict[str, Any] | None,
) -> bool:
    if not target_id or not positions:
        return True
    caster_id = _caster_id(caster)
    if not caster_id:
        return True
    caster_pos = positions.get(str(caster_id))
    target_pos = positions.get(str(target_id))
    if not caster_pos or not target_pos:
        return True
    spell_range_tiles = parse_spell_range_tiles(spell_data.get("range"))
    if spell_range_tiles <= 0:
        return chebyshev_distance(caster_pos, target_pos) <= 0
    return chebyshev_distance(caster_pos, target_pos) <= spell_range_tiles


def _find_ai_spell_attack_target_snapshot(
    target_id: str | None,
    enemies: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
):
    if not target_id:
        return None
    target = str(target_id)
    for enemy in enemies:
        if str(enemy.get("id")) == target:
            return enemy
    for character in all_characters:
        if str(character.get("id")) == target:
            return character
    return None


async def _resolve_ai_spell_attack_target(
    db,
    target_id: str | None,
    enemies: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
):
    target = _find_ai_spell_attack_target_snapshot(target_id, enemies, all_characters)
    if target is not None:
        return target
    if not target_id:
        return None
    return await db.get(Character, target_id)


async def _roll_ai_spell_attack(
    db,
    *,
    session=None,
    combat=None,
    is_enemy=False,
    caster,
    actor_derived: dict[str, Any],
    spell_name: str,
    spell_data: dict[str, Any],
    spell_target: str | None,
    enemies: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
    positions: dict[str, Any] | None,
    grid_data: dict[str, Any] | None,
    turn_states: dict[str, Any] | None,
    roll_dice_func: Callable[[str], dict[str, Any]],
    refresh_target=False,
) -> tuple[dict[str, Any] | None, str]:
    if not spell_target or spell_data.get("aoe", False):
        return None, ""
    if not spell_requires_attack_roll(spell_name, spell_data):
        return None, ""

    target = await _resolve_ai_spell_attack_target(db, spell_target, enemies, all_characters)
    if refresh_target and not any(str(e.get('id')) == str(spell_target) for e in enemies):
        target = await db.get(Character, spell_target)
    if target is None:
        return None, ""

    target_conditions = normalize_conditions(_entity_conditions(target))
    target_turn_state = (turn_states or {}).get(str(spell_target)) or {}
    if target_turn_state.get("dodging") and "dodging" not in target_conditions:
        target_conditions.append("dodging")

    caster_conditions = _entity_conditions(caster)
    from services.combat_fear_service import fear_in_sight
    attacker_advantage, attacker_disadvantage = get_attack_modifiers(caster_conditions, caster,
        target_id=spell_target, fear_visible=await fear_in_sight(db, caster, positions=positions, grid=grid_data, enemies=enemies))
    origin, point = (positions or {}).get(_caster_id(caster)), (positions or {}).get(str(spell_target))
    distance = distance_with_elevation(chebyshev_distance(origin, point), origin, point) if origin and point else None
    defense_advantage, defense_disadvantage = get_defense_modifiers(
        [c for c in target_conditions if c != 'prone'] if distance is not None and distance > 1 else target_conditions)
    defense_disadvantage = defense_disadvantage or ('prone' in target_conditions and distance is not None and distance > 1)
    if spell_data.get('name_en') == 'Shocking Grasp':
        from services.combat_shocking_grasp_service import wearing_metal_armor
        armor_target = target
        if isinstance(target, dict) and 'equipment' not in target:
            armor_target = await db.get(Character, spell_target) or target
        attacker_advantage = attacker_advantage or wearing_metal_armor(armor_target)
    if spell_data.get('name_en') in {'Ray of Frost', 'Scorching Ray', 'Chill Touch', 'Shocking Grasp', 'Chromatic Orb', 'Ray of Sickness', 'Fire Bolt'}:
        from services.combat_spell_visibility_service import spell_visibility_modifiers
        unseen_attacker, unseen_target = spell_visibility_modifiers(caster, target, origin, point, grid_data)
        attacker_advantage = attacker_advantage or unseen_attacker
        attacker_disadvantage = attacker_disadvantage or unseen_target
    is_ranged_spell_attack = spell_attack_is_ranged(spell_data)

    target_derived = _entity_derived(target)
    target_ac = _entity_field(target, "ac")
    if "ac" not in target_derived and target_ac is not None:
        target_derived["ac"] = target_ac

    cover_bonus = 0
    caster_id = _caster_id(caster)
    from services.combat_attack_modifier_service import ranged_close_penalty
    close_penalty = is_ranged_spell_attack and ranged_close_penalty(caster,
        all_characters if is_enemy else enemies, positions, grid_data, actor_derived, session)
    attacker_disadvantage = attacker_disadvantage or close_penalty
    if is_ranged_spell_attack and caster_id and positions and grid_data:
        caster_pos = positions.get(str(caster_id))
        target_pos = positions.get(str(spell_target))
        if caster_pos and target_pos:
            cover_bonus = CombatService.get_cover_bonus(grid_data, caster_pos, target_pos)
    if cover_bonus:
        target_derived["ac"] = target_derived.get("ac", target_ac or 10) + cover_bonus

    from services.cantrip_source_service import spell_derived
    ability_context = build_spell_ability_context(spell_derived(caster, spell_data, actor_derived or {}))
    spell_attack_bonus = ability_context.get("spell_attack_bonus", 0)
    from services.combat_distracting_service import consume_distracting
    if await consume_distracting(db, session=session, combat=combat, target_id=spell_target, attacker_id=caster_id, enemies=enemies, snapshot=target if isinstance(target, dict) else None):
        attacker_advantage = True
    from services.combat_feinting_service import consume_feint, attach_feint
    feint = consume_feint(caster, spell_target, combat)
    attacker_advantage = attacker_advantage or bool(feint)
    crit_threshold = 20  # Champion's expanded critical range is weapon-only.
    attack_roll = roll_attack(
        attacker={
            "derived": {
                "attack_bonus": spell_attack_bonus,
                "ranged_attack_bonus": spell_attack_bonus,
                "crit_threshold": crit_threshold,
            },
            "conditions": caster_conditions,
        },
        target={"derived": target_derived, "conditions": target_conditions},
        is_ranged=is_ranged_spell_attack,
        advantage=attacker_advantage or defense_advantage,
        disadvantage=attacker_disadvantage or defense_disadvantage,
        crit_threshold=crit_threshold,
        d20_roller=roll_dice_func,
    )
    if should_auto_crit_adjacent_target(target_conditions, distance=distance):
        attack_roll['critical_on_hit'] = 'incapacitated_target'
        if attack_roll.get('hit') and not attack_roll.get('is_crit'):
            attack_roll.update(is_crit=True, forced_crit='incapacitated_target')
    attach_feint(attack_roll, feint)
    if close_penalty:
        attack_roll['disadvantage_sources'] = [*(attack_roll.get('disadvantage_sources') or []), 'close range']
    attack_roll.update({
        "spell_attack": True,
        "cover_bonus": cover_bonus,
        "advantage": attacker_advantage or defense_advantage,
        "disadvantage": attacker_disadvantage or defense_disadvantage,
    })
    from services.combat_turn_state_service import record_other_turn_attack
    record_other_turn_attack(combat, caster_id)
    return attack_roll, _entity_name(target)


def _persist_enemy_caster_state(
    *,
    session,
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    caster,
    flag_modified_func: Callable[[Any, str], None],
) -> None:
    if not isinstance(caster, dict):
        return
    state["enemies"] = enemies
    session.game_state = {**(session.game_state or state), 'enemies': enemies}
    flag_modified_func(session, "game_state")


async def resolve_ai_spell_action(
    db,
    *,
    session,
    actor_name: str,
    is_enemy: bool,
    caster,
    actor_derived: dict[str, Any],
    decided_target_id: str | None,
    decided_reason: str,
    decision: dict[str, Any],
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    enemies_alive: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
    spell_service_obj=spell_service,
    combat_service: CombatService = svc,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    roll_dice_func: Callable[[str], dict[str, Any]] = roll_dice,
    positions: dict[str, Any] | None = None,
    grid_data: dict[str, Any] | None = None,
    turn_states: dict[str, Any] | None = None,
    combat=None,
    resume_save=None,
    resume_hit=None,
    resume_counter=None,
    counter_origin=None,
    ready_cast=None,
    ready_monster_grant_paid: bool = False,
    declared_cast=None,
    allow_hit_reactions=True,
) -> AiSpellResolution | None:
    """Resolve the AI spell branch and mutate combat state like the legacy endpoint did."""
    from services.cantrip_scaling_service import spell_damage_level
    from services.combat_ray_spell_service import is_ray_spell
    from services.combat_acid_splash_service import is_acid_splash, validate_first_cantrip_targets
    from services.combat_ai_ready_control_service import GRANT, GRANT_ID, SPELL as LAUGHTER
    from services.artificer_initiate_service import AI_ACTION_SOURCE, SOURCE_ID as INITIATE_FREE, validate_action_selection
    from services.combat_ai_cure_wounds_service import AI_DISTANT_CURE, validate_twinned_ai_targets
    from services.metamagic_service import TWINNED_CURE_WOUNDS
    from services.combat_core_spell_service import core_spell_kind, is_cure_wounds, is_sleep, validate_core_spell
    from services.combat_disguise_service import is_disguise_self
    from services.combat_minor_illusion_service import is_minor_illusion
    from services.combat_spell_reference_service import execution_identity_fields, saved_spell_name
    from services.combat_slow_spell_delay_service import delay_paid_ai_spell, requires_slow_spell_roll, roll_slow_spell
    from services.combat_spell_roll_service import spell_action_cost
    resumed = resume_hit or resume_save or resume_counter
    slow_roll = (resumed or {}).get('_slow_spell_roll', 0)
    slow_completion = bool((resumed or {}).get('_slow_ai_completion'))
    illusion_facts = {}
    control_grant = None
    starting_completion = slow_completion and resumed is resume_counter
    missile_plan = deepcopy((resumed or {}).get('magic_missile_plan'))
    orb_plan = deepcopy((resumed or {}).get('chromatic_orb_plan'))
    single_attack = deepcopy((resumed or {}).get('single_attack'))
    from services.combat_blight_cast_service import (
        saved_blight_cast, validate_blight_creature, capture_blight_creature,
        blight_save_disadvantage, formed_blight_damage,
    )
    from services.combat_blight_service import is_blight, capture_blight_cast, require_blight_target
    blight_cast = saved_blight_cast(resumed if resumed else ready_cast)
    blight_facts = (resumed or {}).get('blight_target_facts')
    from services.combat_toll_cast_service import saved_toll_cast, capture_toll_creature
    from services.combat_toll_the_dead_service import is_toll, capture_toll_cast, require_toll_target
    from fastapi import HTTPException
    toll_cast = saved_toll_cast(resumed or ready_cast)
    toll_facts = (resumed or {}).get('toll_target_facts')
    from services.combat_area_cast_service import is_supported_area_spell, require_area_cast, capture_area_cast, supports_ready_area_spell
    from services.combat_area_spell_service import require_area_plan
    from services.combat_color_spray_service import apply_color_spray, is_color_spray
    area_plan = deepcopy(require_area_plan(resumed)) if resumed and any(key in resumed for key in ('area_spell_policy', 'area_plan', 'area_cast_snapshot')) else None
    area_snapshot = require_area_cast((resumed or {}).get('area_cast_snapshot')) if area_plan else None
    from services.combat_single_spell_service import (
        AI_HIT_CANTRIP_DAMAGE, AI_HIT_CANTRIP_DAMAGE_TYPES, bind_ai_hit_cantrip_damage,
        bind_fire_bolt_damage, require_fire_bolt_damage, bind_ai_frost_damage, require_ai_frost_damage,
        require_ai_hit_cantrip_damage,
    )
    from services.combat_banishment_service import is_banished
    if not resumed and is_banished(caster):
        return None
    all_characters = [c for c in all_characters if not is_banished(c)]
    enemies_alive = [e for e in enemies_alive if not is_banished(e)]
    character_level = (resumed or ready_cast or {}).get('character_level') or spell_damage_level(caster)
    if resumed:
        spell_name = resumed['spell_name']
        spell_target = resumed['spell_target']
        spell_data = deepcopy(resumed['spell_data'])
        if blight_cast:
            spell_data = deepcopy(blight_cast['spell'])
            if blight_facts is not None:
                blight_facts = require_blight_target(blight_facts, target_id=spell_target)
            elif resume_save or resume_hit:
                from fastapi import HTTPException
                raise HTTPException(409, '原枯萎术缺少目标事实，请刷新。')
        if toll_cast:
            spell_data = deepcopy(toll_cast['spell'])
            if not single_attack or single_attack.get('target_id') != str(spell_target):
                raise HTTPException(409, '原亡者丧钟的目标已改变，请刷新。')
            if toll_facts is not None:
                toll_facts = require_toll_target(toll_facts, target_id=spell_target)
            elif resume_save or resume_hit:
                raise HTTPException(409, '原亡者丧钟缺少目标生命事实，请刷新。')
        saved_spell_name(resumed, snapshot=spell_data)
        if single_attack and spell_data.get('name_en') == 'Fire Bolt':
            character_level = require_fire_bolt_damage(spell_data)['character_level']
        if ('ray_of_frost_damage_snapshot' in spell_data
                or single_attack and spell_data.get('name_en') == 'Ray of Frost'):
            if not single_attack or single_attack.get('target_id') != str(spell_target):
                raise HTTPException(409, '原霜能射线的目标或攻击记录已改变，请刷新。')
            character_level = require_ai_frost_damage(spell_data)['character_level']
        if (AI_HIT_CANTRIP_DAMAGE in spell_data
                or single_attack and spell_data.get('name_en') in AI_HIT_CANTRIP_DAMAGE_TYPES):
            if not single_attack or single_attack.get('target_id') != str(spell_target):
                raise HTTPException(409, '原戏法的目标或攻击记录已改变，请刷新。')
            character_level = require_ai_hit_cantrip_damage(spell_data)['character_level']
        spell_level = resumed['spell_level']
        spell_mod = resumed['spell_mod']
        spell_save_dc = resumed['spell_save_dc']
        bonus_healing = resumed['bonus_healing']
        is_cantrip = spell_data.get('level', 0) == 0
        spell_type = spell_data.get('type', 'damage')
        planned_area = resumed['planned_area']
        caster_id = _caster_id(caster)
        core_kind = core_spell_kind(spell_name, spell_data)
        core_targets = resumed.get('target_ids', [])
        if resume_counter and is_acid_splash(spell_data) and not core_targets:
            # Before explicit Acid pairs, paid counter windows retained their
            # one original target only in spell_target. Never add a new target.
            core_targets = [str(spell_target)] if spell_target else []
    else:
        if not (decision.get("action_type") == "spell" and decision.get("action_name")):
            return None

        from services.spell_reference_service import canonical_spell_name
        try:
            declaration = ready_cast or declared_cast
            spell_name = saved_spell_name(declaration) if declaration else canonical_spell_name(decision["action_name"], caster)
        except ValueError:
            return None
        spell_target = decided_target_id
        single_snapshot = None
        if (ready_cast or {}).get('area_spell_policy') == 1:
            area_snapshot = require_area_cast(ready_cast.get('area_cast_snapshot'))
            actor_derived = deepcopy(area_snapshot['derived'])
        if (ready_cast or {}).get('single_spell_policy') == 1:
            from services.combat_spell_prepare_service import require_single_cast_snapshot
            single_snapshot = require_single_cast_snapshot(ready_cast.get('single_cast_snapshot'))
            actor_derived = deepcopy(single_snapshot['derived'])
        original_cast = area_snapshot or single_snapshot or blight_cast or toll_cast
        spell_data = deepcopy(original_cast['spell']) if original_cast else spell_service_obj.get(spell_name)
        if not spell_data:
            return None
        from services.rule_support_service import spell_admission_error
        if not original_cast and spell_admission_error(spell_name, spell_data,
                has_illusion_placement=bool(decision.get('_illusion_placement')),
                has_disguise_cast=bool(decision.get('_disguise_cast'))):
            return None
        spell_level = resolve_ai_spell_level(decision, spell_data)
        if spell_data.get('name_en') == LAUGHTER and GRANT_ID in decision and not ready_cast:
            from services.banishment_world_service import present_in_scene
            from services.monster_spellcasting_service import available_monster_spell_grants
            if (not is_enemy or not isinstance(caster, dict) or not decision.get('_planned')
                    or combat is None or counter_origin is None or not present_in_scene(caster, session)
                    or type(decision.get('spell_level')) is not int):
                return None
            control_grant = next((grant for grant in available_monster_spell_grants(session, caster, spell_data)
                if grant.id == decision[GRANT_ID] and grant.level == decision['spell_level']), None)
            if control_grant is None:
                return None
        initiate_source = decision.get(AI_ACTION_SOURCE)
        distant_cure = decision.get(AI_DISTANT_CURE) is True
        twinned_cure = decision.get(TWINNED_CURE_WOUNDS) is True
        if distant_cure and twinned_cure:
            return None
        if initiate_source or distant_cure or twinned_cure:
            from services.character_control_service import is_ai_controlled
            if (is_enemy or not isinstance(caster, Character) or ready_cast or not decision.get('_planned')
                    or combat is None or counter_origin is None or not is_cure_wounds(spell_data)
                    or spell_service_obj.validate_slot_level(spell_name, spell_level) or not is_ai_controlled(session, caster)):
                return None
        if not original_cast:
            from services.combat_ai_illusion_service import ai_disguise_metamagic
            from services.metamagic_service import tune_spell
            try:
                metamagic = None if ready_cast else (
                    'twinned' if twinned_cure else 'distant' if distant_cure else ai_disguise_metamagic(spell_data, decision))
                if (distant_cure or twinned_cure) and not initiate_source:
                    from services.exploration_sleep_service import slot_access
                    if not slot_access(caster, spell_level, spell_name)[0]:
                        return None
                if metamagic or not isinstance(caster, dict):
                    spell_data = tune_spell(caster, spell_data, metamagic, spell_level=spell_level)
            except HTTPException:
                return None
        if not ready_cast and isinstance(caster, Character) and is_cure_wounds(spell_data):
            try:
                validate_action_selection(caster, spell_data, spell_level, initiate_source)
            except HTTPException:
                return None
        if not ready_cast and is_toll(spell_data):
            spell_level = 0
        if area_snapshot and spell_level != area_snapshot['spell_level']:
            from fastapi import HTTPException
            raise HTTPException(409, '原准备范围法术环位已改变。')
        if blight_cast and spell_level != blight_cast['spell_level']:
            from fastapi import HTTPException
            raise HTTPException(409, '原准备枯萎术环位已改变。')
        if toll_cast and spell_level != toll_cast['spell_level']:
            raise HTTPException(409, '原准备亡者丧钟环级已改变。')
        if ready_cast and supports_ready_area_spell(spell_data) and not area_snapshot:
            return None  # Legacy paid Ready records never gain new area facts.

        from services.combat_single_spell_service import is_single_spell, new_single_attack
        from services.combat_chromatic_orb_service import (
            is_chromatic_orb, prepare_chromatic_orb_plan, bind_chromatic_orb_plan)
        if is_single_spell(spell_data) and (not ready_cast or ready_cast.get('single_spell_policy') == 1):
            from fastapi import HTTPException
            try:
                if is_chromatic_orb(spell=spell_data):
                    orb_plan = (deepcopy(ready_cast.get('chromatic_orb_plan')) if ready_cast else
                        prepare_chromatic_orb_plan(spell_data, spell_level, decision.get('spell_damage_type')))
                    spell_data = bind_chromatic_orb_plan(spell_data, orb_plan)
                single_attack = new_single_attack(spell_target)
            except HTTPException:
                return None

        from services.third_caster_learning_service import third_caster_spell_access_error
        if (not ready_cast and not initiate_source and control_grant is None
                and third_caster_spell_access_error(caster, spell_name, spell_data, spell_level)):
            return None

        from services.cantrip_source_service import bind_spell, spell_derived, CAST_KEY
        from fastapi import HTTPException
        try:
            if not original_cast:
                spell_data = bind_spell(caster, spell_data, spell_name=spell_name,
                    saved=(declaration or {}).get(CAST_KEY), paid=bool(ready_cast),
                    source_id=INITIATE_FREE if initiate_source else None)
        except (HTTPException, ValueError):
            return None
        if single_attack and spell_data.get('name_en') == 'Fire Bolt':
            if single_snapshot:
                character_level = require_fire_bolt_damage(spell_data)['character_level']
            else:
                spell_data = bind_fire_bolt_damage(spell_data, character_level)
        casting_derived = spell_derived(caster, spell_data, actor_derived)
        spell_mod = _spell_modifier(casting_derived)
        spell_save_dc = control_grant.save_dc if control_grant else casting_derived.get("spell_save_dc", 13)
        if is_minor_illusion(spell_data) or is_disguise_self(spell_data):
            if ready_cast or counter_origin is None:
                return None
            from pydantic import ValidationError
            from services.combat_ai_illusion_service import capture_ai_illusion
            try:
                illusion_facts, spell_save_dc = capture_ai_illusion(
                    session,combat,caster,spell_data,spell_level,decision,spell_target,spell_save_dc)
            except (HTTPException,ValidationError,ValueError):
                return None
        bonus_healing = actor_derived.get("bonus_healing", False)
        if single_snapshot:
            spell_mod = single_snapshot['spell_context']['spell_mod']
            spell_save_dc = single_snapshot['spell_context']['spell_save_dc']
            bonus_healing = single_snapshot['spell_context']['bonus_healing']
        if is_supported_area_spell(spell_data):
            area_snapshot = area_snapshot or capture_area_cast(caster, spell_data, spell_level, casting_derived)
            spell_mod = area_snapshot['spell_context']['spell_mod']
            spell_save_dc = area_snapshot['spell_context']['spell_save_dc']
            bonus_healing = area_snapshot['spell_context']['bonus_healing']
        if blight_cast or (not ready_cast and is_blight(spell_data) and combat is not None):
            blight_cast = blight_cast or capture_blight_cast(caster, spell_data, spell_level, casting_derived)
            spell_save_dc = blight_cast['spell_context']['spell_save_dc']
            single_attack = new_single_attack(spell_target)
        if toll_cast or (not ready_cast and is_toll(spell_data) and combat is not None):
            toll_cast = toll_cast or capture_toll_cast(caster, spell_data, spell_level, casting_derived)
            spell_save_dc = toll_cast['spell_context']['spell_save_dc']
            single_attack = new_single_attack(spell_target)
        is_cantrip = spell_data.get("level", 0) == 0
        spell_type = spell_data.get("type", "damage")
        if combat is not None and not ready_cast:
            from services.combat_spell_roll_service import validate_spell_turn_state, CombatSpellRollError
            try:
                validate_spell_turn_state((turn_states or {}).get(_caster_id(caster), {}),
                    is_cantrip=is_cantrip, action_cost=spell_action_cost(spell_data), actor=caster,
                    makes_attack=spell_requires_attack_roll(spell_name, spell_data))
            except CombatSpellRollError:
                return None
        from services.spell_consent_service import SpellConsentRequired
        from fastapi import HTTPException
        core_kind = core_spell_kind(spell_name, spell_data)
        core_targets = []
        if twinned_cure:
            try:
                core_targets = await validate_twinned_ai_targets(db, session, combat, caster, spell_data,
                    decision.get('target_ids'), enemies)
            except HTTPException:
                return None
            if core_targets[0] != str(spell_target):
                return None
        elif core_kind or is_cure_wounds(spell_data):
            if core_kind == 'teleport' and combat is None:
                return None
            center = (ready_cast or decision).get('aoe_center') or (positions or {}).get(str(spell_target))
            try:
                core_targets = await validate_core_spell(db, session=session, name=spell_name, spell=spell_data,
                    caster=caster, caster_id=_caster_id(caster), positions=positions or {}, grid=grid_data or {},
                    enemies=enemies, target_ids=[str(spell_target)] if spell_target else [],
                    aoe_center=center, destination=decision.get('_spell_destination'), spell_level=spell_level,
                    check_casting=not bool(ready_cast))
            except SpellConsentRequired:
                raise  # The API must not turn a deferred protective spell into an attack.
            except HTTPException:
                return None
        planned_area = None
        if area_snapshot and core_kind != 'sleep':
            from services.combat_area_target_service import prepare_area_spell
            center = (ready_cast or decision).get('aoe_center')
            if center is None and not ready_cast:
                center = (positions or {}).get(str(spell_target))
                if spell_data.get('name_en') == 'Ice Storm' and isinstance(center, dict):
                    center = {'x': center.get('x'), 'y': center.get('y')}
            from services.combat_slow_cast_service import is_slow
            selected_ids = None
            include_origin = (ready_cast or decision).get('area_include_origin', False)
            if is_slow(spell_data):
                from services.combat_ai_area_targets import planned_slow_targets
                include_origin = bool(ready_cast['area_include_origin']) if ready_cast else True
                selected_ids = planned_slow_targets((positions or {}).get(_caster_id(caster)), center, spell_target,
                    all_characters if is_enemy else enemies_alive, positions or {}, grid_data or {},
                    include_origin=include_origin, require_primary=not ready_cast)
            try:
                area_plan = await prepare_area_spell(db, spell=spell_data, session=session, combat=combat, caster=caster,
                    caster_id=_caster_id(caster), center=center, enemies=enemies, spell_level=spell_level,
                    direction=(ready_cast or decision).get('aoe_direction'), include_origin=include_origin,
                    face_offset_ft=(ready_cast or decision).get('area_face_offset_ft'), selected_ids=selected_ids)
            except HTTPException:
                return None
            core_targets = list(area_plan['creature_ids'])
            planned_area = list(core_targets)
        if blight_cast:
            core_targets = [str(spell_target)] if spell_target else []
            try:
                await validate_blight_creature(db, session=session, combat=combat, caster=caster,
                    caster_id=_caster_id(caster), target_ids=core_targets, enemies=enemies)
            except HTTPException:
                return None
        elif single_attack and combat is not None:
            from services.combat_spell_target_service import validate_creature_spell_targets
            try:
                core_targets = await validate_creature_spell_targets(db,
                    session=session, caster=caster, caster_id=_caster_id(caster),
                    target_ids=[str(spell_target)] if spell_target else [], enemies=enemies,
                    positions=positions or {}, grid=grid_data or {},
                    spell_range=24 if spell_data.get('name_en') == 'Fire Bolt' else 18 if orb_plan else 12,
                    max_targets=1,
                    require_visible=bool(orb_plan or toll_cast))
            except HTTPException:
                return None
        from services.combat_control_rules_service import spell_control_rule, validate_control_targets
        if spell_control_rule(spell_data):
            try:
                core_targets = await validate_control_targets(db, spell=spell_data, spell_level=spell_level, session=session, combat=combat,
                    caster=caster, caster_id=_caster_id(caster), targets=[str(spell_target)] if spell_target else [],
                    enemies=enemies)
            except HTTPException:
                return None
            from services.combat_charmed_service import charmed_harmful_spell_target_id
            if charmed_harmful_spell_target_id(_entity_conditions(caster), _entity_field(caster, 'condition_durations'),
                    spell_name=spell_name, spell=spell_data, target_ids=core_targets):
                return None
            if control_grant:
                target = await db.get(Character, spell_target)
                if (target is None or not present_in_scene(target, session)
                        or not any(str(entry['character_id']) == str(spell_target) for entry in combat.turn_order)):
                    return None
        if spell_data.get('name_en') in {'Acid Splash', 'Poison Spray', 'Ray of Frost', 'Chill Touch', 'Shocking Grasp'} and combat is not None:
            chosen = (decision.get('_acid_targets') if is_acid_splash(spell_data) else None)
            if chosen is None:
                chosen = [str(spell_target)] if spell_target else []
            try:
                core_targets = await validate_first_cantrip_targets(db, spell=spell_data,
                    session=session, caster=caster, caster_id=_caster_id(caster),
                    target_ids=chosen, enemies=enemies, positions=positions or {}, grid=grid_data or {})
                if any(not _has_valid_ai_damage_target(target, is_enemy=is_enemy,
                        enemies_alive=enemies_alive, all_characters=all_characters,
                        ready_target_id=(ready_cast or {}).get('target_id')) for target in core_targets):
                    return None
                spell_target = core_targets[0]
            except HTTPException:
                return None
        if (combat is not None and ready_cast is None and spell_data.get('name_en') == 'Ray of Frost'
                and spell_data.get('rules_version', '5e_2014') == '5e_2014'):
            spell_data = bind_ai_frost_damage(spell_data, character_level)
            single_attack = new_single_attack(spell_target)
        if (combat is not None and ready_cast is None and not is_enemy
                and spell_data.get('name_en') in AI_HIT_CANTRIP_DAMAGE_TYPES
                and spell_data.get('rules_version', '5e_2014') == '5e_2014'):
            from services.character_control_service import is_ai_controlled

            if isinstance(caster, Character) and is_ai_controlled(session, caster):
                spell_data = bind_ai_hit_cantrip_damage(spell_data, character_level)
                single_attack = new_single_attack(spell_target)
        if not area_plan and decision.get('_planned') and spell_data.get('aoe') and spell_type == 'damage':
            from services.combat_ai_area_targets import planned_area_targets
            planned_area = planned_area_targets(spell_data, _caster_id(caster), spell_target,
                all_characters if is_enemy else enemies_alive,
                enemies if is_enemy else all_characters, positions or {}, grid_data or {})
            if not planned_area:
                return None

        if (
            spell_target
            and not spell_data.get("aoe", False)
            and not _ai_spell_target_in_range(caster, spell_target, spell_data, positions)
        ):
            return None

        if (
            spell_type == "damage"
            and not spell_data.get("aoe", False)
            and not _has_valid_ai_damage_target(
                spell_target,
                is_enemy=is_enemy,
                enemies_alive=enemies_alive,
                all_characters=all_characters,
                ready_target_id=(ready_cast or {}).get('target_id'),
            )
        ):
            return None

        if spell_type == "heal" and not await _has_valid_ai_heal_target(
            db,
            spell_target,
            is_enemy=is_enemy,
            enemies=enemies,
            all_characters=all_characters,
        ):
            return None

        if spell_type == "control" and not _has_valid_ai_control_target(
            spell_target,
            is_enemy=is_enemy,
            enemies_alive=enemies_alive,
            all_characters=all_characters,
        ):
            return None

        from services.combat_magic_missile_service import is_magic_missile, prepare_magic_missile_plan
        if is_magic_missile(spell_name, spell_data) and (not ready_cast or ready_cast.get('magic_missile_policy') == {
                'version': 2, 'damage': 'shared_1d4_plus_1', 'events': 'each_dart'}):
            chosen = ((ready_cast or {}).get('_release_target_ids')
                or decision.get('_missile_targets') or [str(spell_target)])
            try:
                missile_plan = await prepare_magic_missile_plan(db, session=session, caster=caster,
                    caster_id=_caster_id(caster), spell_level=spell_level, target_ids=chosen,
                    enemies=enemies, positions=positions or {}, grid=grid_data or {})
                if any(not _has_valid_ai_damage_target(target, is_enemy=is_enemy,
                        enemies_alive=enemies_alive, all_characters=all_characters,
                        ready_target_id=(ready_cast or {}).get('target_id')) for target in missile_plan['target_ids']):
                    return None
                core_targets = list(missile_plan['target_ids'])
            except HTTPException:
                return None
        if is_ray_spell(spell_data):
            from services.combat_ai_ray_service import validate_ai_ray_plan
            try:
                ray_sequence = await validate_ai_ray_plan(db, caster=caster, caster_id=_caster_id(caster),
                    session=session, combat=combat, enemies=enemies, spell=spell_data, level=spell_level,
                    decision=decision, target_id=spell_target,
                    legal_targets=all_characters if is_enemy else enemies_alive, ready_cast=ready_cast)
            except HTTPException:
                return None
        from services.spell_material_service import plan_spell_material, pay_spell_material
        from schemas.monster_spellcasting import MonsterSpellGrant
        from services.monster_spellcasting_service import pay_monster_spell_grant
        grant_data = illusion_facts.get('_monster_spell_grant')
        grant = control_grant or (MonsterSpellGrant.model_validate(grant_data) if grant_data else None)
        disguise_resource = (illusion_facts.get('disguise_cast') or {}).get('resource')
        try:
            material_plan = None
            if initiate_source:
                from services.spell_material_service import plan_session_spell_material
                material_plan = await plan_session_spell_material(db, session, caster, spell_data, enemies=enemies,
                    target_ids=core_targets, spell_resource=initiate_source)
            elif not ready_cast:
                material_plan = plan_spell_material(caster, spell_data, others=[*all_characters, *enemies],
                    target_ids=core_targets or ([str(spell_target)] if spell_target else []),
                    omit_verbal_somatic=illusion_facts.get('metamagic') == 'subtle',
                    waived_components=grant.waived_components if grant else (),
                    spell_resource='monster_grant' if grant else disguise_resource)
        except HTTPException:
            return None
        paid_slot = None
        from services.eldritch_invocation_service import MASK_OF_MANY_FACES
        from services.artificer_initiate_service import spend as spend_initiate
        if grant:
            pay_monster_spell_grant(session, caster, grant)
        elif initiate_source == INITIATE_FREE or disguise_resource == INITIATE_FREE:
            spend_initiate(caster, spell_name)
        elif disguise_resource == 'magic_initiate':
            from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
            consume_magic_initiate_spell_use(caster)
        elif (not is_cantrip and caster and disguise_resource != MASK_OF_MANY_FACES
                and not ((ready_cast or {}).get('slot_already_consumed') or ready_monster_grant_paid)):
            if not consume_ai_spell_slot(caster, spell_level):
                return None
            paid_slot = ai_spell_slot_key(spell_level)
        pay_spell_material(caster, material_plan, session=session)
        metamagic = 'twinned' if twinned_cure else 'distant' if distant_cure else illusion_facts.get('metamagic')
        if metamagic:
            from services.metamagic_service import spend_metamagic
            spend_metamagic(caster, metamagic, spell_level=spell_level)
        if material_plan or paid_slot or metamagic or (grant and grant.uses_per_day is not None):
            _persist_enemy_caster_state(
                session=session,
                state=state,
                enemies=enemies,
                caster=caster,
                flag_modified_func=flag_modified_func,
            )
            if paid_slot and isinstance(caster, dict):
                record_enemy_spell_slot(session, caster, paid_slot)

        if ready_cast:
            spell_name = ready_cast['spell_name']
        caster_id = _caster_id(caster)
        if combat is not None and counter_origin is not None and not ready_cast and requires_slow_spell_roll(
                caster, {'action_cost': spell_action_cost(spell_data)}, spell_data):
            slow_roll = roll_slow_spell(db, str(session.id), caster, spell_name)
            counter_origin['_slow_ai_roll'] = slow_roll

    if starting_completion and resumed.get('_slow_scene_application_id'):
        from services.combat_ai_single_spell_service import resolve_ai_scene_spell
        return await resolve_ai_scene_spell(db, session=session, combat=combat, caster=caster,
            caster_id=caster_id, actor_name=actor_name, context=resumed, enemies=enemies)
    if starting_completion and spell_target and not spell_data.get('aoe'):
        from services.banishment_world_service import present_in_scene
        from services.combat_core_spell_service import resolve_target
        targets = core_targets if missile_plan or is_acid_splash(spell_data) or spell_data.get(TWINNED_CURE_WOUNDS) else [spell_target]
        for target_id in targets:
            target = await resolve_target(db, enemies, str(target_id))
            if target is None or not present_in_scene(target, session):
                return AiSpellResolution(spell_name=spell_name, spell_level=spell_level, spell_target=None,
                    spell_data=spell_data, is_cantrip=is_cantrip,
                    mechanical_narration=f'{actor_name}延后施放的{spell_name}因原目标离场而作废，保留已付资源。',
                    dice_detail={'cancelled': True, 'slow_spell_wasted': True})
    if spell_data.get('concentration') and caster and (not resumed or starting_completion):
        if slow_roll >= 11 and not starting_completion:
            await end_concentration_for_entity(db, session, caster,
                reason='new_concentration_spell', enemies=enemies)
        else:
            await set_concentration_with_cleanup(db, session, caster, spell_name, caster_id=caster_id, spell=spell_data)
        _persist_enemy_caster_state(session=session, state=state, enemies=enemies, caster=caster,
            flag_modified_func=flag_modified_func)

    original_save_fields = ({'blight_spell_policy': 1, 'blight_cast_snapshot': deepcopy(blight_cast)} if blight_cast else {})
    if toll_cast:
        if toll_cast['caster_id'] != str(caster_id):
            raise HTTPException(409, '原亡者丧钟施法者已改变，请刷新。')
        spell_save_dc = toll_cast['spell_context']['spell_save_dc']
        original_save_fields.update(toll_spell_policy=1, toll_cast_snapshot=deepcopy(toll_cast))
    if not resumed and not ready_cast and counter_origin is not None:
        from services.ai_counterspell_service import stage
        context = {'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': deepcopy(spell_data),
            **execution_identity_fields(spell_name, spell_data), 'spell_level': spell_level,
            'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc, 'character_level': character_level,
            'bonus_healing': bonus_healing, 'planned_area': list(planned_area) if planned_area is not None else None,
            'target_ids': list(core_targets), 'actor_derived': deepcopy(actor_derived),
            'allow_hit_reactions': allow_hit_reactions,
            **({'_slow_spell_roll': slow_roll} if slow_roll else {}),
            **({'_sleep_center': deepcopy(center)} if is_sleep(spell_data) else {}),
            **({'_slow_area_aim': deepcopy(center)} if slow_roll >= 11 and (area_plan or core_kind == 'sleep') else {}),
            **illusion_facts,
            **({GRANT: control_grant.model_dump(mode='json')} if control_grant else {}),
            **({AI_DISTANT_CURE: True, 'metamagic': 'distant'} if distant_cure else {}),
            **({'metamagic': 'twinned'} if twinned_cure else {}),
            **original_save_fields,
            **({'chromatic_orb_plan': deepcopy(orb_plan)} if orb_plan else {}),
            **({'single_attack': deepcopy(single_attack)} if single_attack else {}),
            **({'area_spell_policy': 1, 'area_plan': deepcopy(area_plan), 'area_cast_snapshot': deepcopy(area_snapshot)} if area_plan else {}),
            **({'magic_missile_plan': deepcopy(missile_plan)} if missile_plan else {}),
            **({'ray_sequence': deepcopy(ray_sequence), 'ready_cast': None} if is_ray_spell(spell_data) else {})}
        cancelled = await stage(db, session=session, combat=combat, caster=caster,
            actor_name=actor_name, context=context, origin=counter_origin)
        if cancelled:
            return cancelled
        state = session.game_state or {}
        enemies = list(state.get('enemies', []))
        if is_enemy:
            caster = next((e for e in enemies if str(e.get('id')) == caster_id), caster)
    if slow_roll >= 11 and not slow_completion:
        return delay_paid_ai_spell(combat, caster_id, actor_name, resumed or context, counter_origin)
    if (is_minor_illusion(spell_data) or is_disguise_self(spell_data)) and combat and not ready_cast:
        from services.combat_ai_illusion_service import apply_ai_illusion
        return apply_ai_illusion(session,combat,caster,name=spell_name,level=spell_level,spell=spell_data,
            dc=spell_save_dc,facts=resumed or illusion_facts,target_id=spell_target)
    if missile_plan:
        from services.combat_ai_magic_missile_service import resolve_ai_magic_missile
        context = resumed if resumed else {
            'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': deepcopy(spell_data),
            **execution_identity_fields(spell_name, spell_data),
            'spell_level': spell_level, 'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc,
            'character_level': character_level, 'bonus_healing': bonus_healing, 'planned_area': None,
            'target_ids': list(core_targets), 'magic_missile_plan': deepcopy(missile_plan),
            'ready_cast': deepcopy(ready_cast), 'actor_derived': deepcopy(actor_derived),
            'allow_hit_reactions': allow_hit_reactions}
        return await resolve_ai_magic_missile(db, session=session, combat=combat, caster=caster,
            caster_id=caster_id, actor_name=actor_name, context=context, enemies=enemies,
            spell_service_obj=spell_service_obj)
    if is_ray_spell(spell_data):
        from services.combat_ai_ray_service import resolve_ai_rays
        context = resumed if resumed else {
            'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': deepcopy(spell_data),
            **execution_identity_fields(spell_name, spell_data),
            'spell_level': spell_level, 'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc,
            'character_level': character_level, 'bonus_healing': bonus_healing, 'planned_area': None,
            'ray_sequence': ray_sequence, 'ready_cast': deepcopy(ready_cast),
            'actor_derived': deepcopy(actor_derived), 'allow_hit_reactions': allow_hit_reactions}
        return await resolve_ai_rays(db, session=session, combat=combat, caster=caster,
            caster_id=caster_id, actor_name=actor_name, actor_derived=context.get('actor_derived', actor_derived), is_enemy=is_enemy,
            enemies=enemies, all_characters=all_characters, context=context,
            spell_service_obj=spell_service_obj, roll_dice_func=roll_dice_func, resume_hit=resume_hit)

    from services.ai_spell_enemy_shield_service import SPELL_KIND
    from services.enemy_spell_shield_counterspell_service import EFFECTS
    settled_single_shield = bool(resume_hit and single_attack and any(
        effect.get('source') == SPELL_KIND and effect.get('spell_family') == 'single'
        for effect in resume_hit.get(EFFECTS, [])))
    single_damage = (resume_hit or {}).get('single_damage') or {}
    settled_single_absorb = bool(single_attack and single_damage.get('enemy_absorb_effect'))
    if (resume_hit and not area_plan and not resume_hit.get('ray_sequence') and not is_acid_splash(spell_data)
            and not formed_blight_damage(resume_hit) and not toll_facts
            and not single_damage.get('application') and not settled_single_shield and not settled_single_absorb):
        from services.combat_spell_hit_absence_service import cancelled_ai_spell_hit
        cancelled_hit = await cancelled_ai_spell_hit(db, session=session, caster=caster,
            saved=resume_hit, enemies=enemies)
        if cancelled_hit:
            return cancelled_hit
    resolved_saves = deepcopy((resume_hit or {}).get('resolved_saves'))
    if blight_cast:
        if blight_facts is None:
            blight_facts = await capture_blight_creature(db, session=session, combat=combat, caster=caster,
                caster_id=caster_id, target_ids=[str(spell_target)], enemies=enemies)
        original_save_fields['blight_target_facts'] = deepcopy(blight_facts)
    if toll_cast:
        if toll_facts is None:
            toll_facts = await capture_toll_creature(db, session=session, combat=combat, caster=caster,
                caster_id=caster_id, target_ids=[str(spell_target)], enemies=enemies)
        original_save_fields['toll_target_facts'] = deepcopy(toll_facts)
    saved_single_save = bool(blight_cast or toll_cast)
    blight_has_save = not blight_facts or blight_facts['branch'] != 'unaffected'
    from services.combat_control_rules_service import uses_initial_bardic_choice
    control_save_choice = uses_initial_bardic_choice(spell_data)
    if (combat is not None and blight_has_save and spell_data.get('save')
            and core_kind in {None, 'banishment'} and spell_type in {'damage', 'control', 'utility'}
            and not ((area_plan or saved_single_save or is_acid_splash(spell_data)) and resolved_saves is not None)
            and not ((resume_hit or {}).get('ready_damage') or {}).get('rolled')
            and (not ready_cast or area_plan or core_kind == 'banishment' or spell_type == 'damage' or control_save_choice)):
        from services.combat_spell_save_phase_service import (
            advance_spell_save_phase, needs_human_spell_save_phase, SpellSavePending,
        )
        from services.combat_death_save_service import turn_token
        if area_plan or is_acid_splash(spell_data):
            target_ids = list(core_targets)
        elif spell_type == 'damage' and spell_data.get('aoe'):
            candidates = all_characters if is_enemy else enemies_alive
            target_ids = [str(item['id']) for item in candidates if item.get('hp_current', 0) > 0
                and (planned_area is None or str(item['id']) in planned_area)][:4]
        else:
            target_ids = [str(spell_target)] if spell_target else []
        if area_plan or saved_single_save or is_acid_splash(spell_data) or resume_save or await needs_human_spell_save_phase(
                db, session, target_ids, include_bardic=bool(ready_cast) or control_save_choice):
            grant_source = control_grant.model_dump(mode='json') if control_grant else (resumed or {}).get(GRANT)
            saved = deepcopy(resume_save) if resume_save else {
                'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': deepcopy(spell_data),
                **({GRANT: deepcopy(grant_source)} if grant_source else {}),
                **execution_identity_fields(spell_name, spell_data),
                'spell_level': spell_level, 'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc,
                'character_level': character_level,
                'bonus_healing': bonus_healing, 'planned_area': list(planned_area) if planned_area is not None else None,
                'target_ids': target_ids, 'phase': None,
                **original_save_fields,
                **({'single_attack': deepcopy(single_attack), 'ready_cast': deepcopy(ready_cast),
                    'actor_derived': deepcopy(actor_derived), 'allow_hit_reactions': allow_hit_reactions}
                    if saved_single_save else {}),
                **({'area_spell_policy': 1, 'area_plan': deepcopy(area_plan), 'area_cast_snapshot': deepcopy(area_snapshot)} if area_plan else {}),
                'origin': {'source': 'ready_spell' if ready_cast else 'ai_spell',
                    'caster_id': caster_id, 'turn_token': turn_token(combat),
                    **({'ready_action': deepcopy(ready_cast)} if ready_cast else {})},
            }
            phase, prompt = await advance_spell_save_phase(db, session=session, combat=combat,
                caster_id=caster_id, spell_name=spell_name, spell=spell_data, target_ids=saved['target_ids'],
                spell_save_dc=spell_save_dc, origin=saved['origin'], phase=saved['phase'],
                enemies=enemies, d20_roller=roll_dice_func,
                shatter_inorganic_ids=area_plan['inorganic_ids'] if area_plan else None,
                area_save_cover=area_plan.get('save_cover') if area_plan else None,
                additional_disadvantage=blight_save_disadvantage(blight_facts))
            saved['phase'] = phase
            if prompt:
                if ready_cast:
                    from services.combat_ready_spell_hit_service import stage_ready_spell_hit
                    await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                        caster_name=actor_name, ready_action=ready_cast, spell=spell_data, spell_name=spell_name,
                        target_id=spell_target, attack_roll=None, context=saved, engine='enemy', after_prompt=prompt)
                raise SpellSavePending(prompt, saved)
            resolved_saves = phase['results']

    if area_plan and spell_type == 'damage':
        from services.combat_ai_area_spell_service import resolve_ai_area_spell
        context = resume_hit if resume_hit is not None else {
            'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': deepcopy(spell_data),
            **execution_identity_fields(spell_name, spell_data),
            'spell_level': spell_level, 'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc,
            'character_level': character_level, 'bonus_healing': bonus_healing, 'planned_area': list(core_targets),
            'area_spell_policy': 1, 'area_plan': deepcopy(area_plan), 'area_cast_snapshot': deepcopy(area_snapshot),
            'target_ids': list(core_targets), 'resolved_saves': deepcopy(resolved_saves),
            'attack_roll': None, 'attack_target_name': '', 'ready_cast': deepcopy(ready_cast),
            'allow_hit_reactions': allow_hit_reactions,
            'ready_receipts': deepcopy((resumed or {}).get('ready_receipts', []))}
        return await resolve_ai_area_spell(db, session=session, combat=combat, caster=caster,
            caster_id=caster_id, actor_name=actor_name, context=context, enemies=enemies,
            spell_service_obj=spell_service_obj)

    if is_acid_splash(spell_data):
        from services.combat_ai_acid_splash_service import resolve_ai_acid_splash
        context = resume_hit if resume_hit is not None else {
            'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': deepcopy(spell_data),
            **execution_identity_fields(spell_name, spell_data),
            'spell_level': spell_level, 'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc,
            'character_level': character_level, 'bonus_healing': bonus_healing, 'planned_area': None,
            'target_ids': list(core_targets), 'resolved_saves': deepcopy(resolved_saves),
            'attack_roll': None, 'attack_target_name': '', 'ready_cast': deepcopy(ready_cast),
            'allow_hit_reactions': allow_hit_reactions,
            'ready_receipts': deepcopy((resumed or {}).get('ready_receipts', []))}
        return await resolve_ai_acid_splash(db, session=session, combat=combat, caster=caster,
            caster_id=caster_id, actor_name=actor_name, context=context, enemies=enemies,
            spell_service_obj=spell_service_obj)

    resolution = AiSpellResolution(
        spell_name=spell_name,
        spell_level=spell_level,
        spell_target=spell_target,
        spell_data=spell_data,
        is_cantrip=is_cantrip,
    )

    if resume_counter and not slow_completion and '_sleep_center' in resume_counter and is_sleep(spell_data):
        try:
            core_targets = await validate_core_spell(db, session=session, name=spell_name, spell=spell_data,
                caster=caster, caster_id=caster_id, positions=positions or {}, grid=grid_data or {}, enemies=enemies,
                target_ids=[], aoe_center=resume_counter['_sleep_center'], spell_level=spell_level, check_casting=False)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            resolution.dice_detail = {'cancelled': True}
            resolution.narration_parts.append(f'{actor_name}的{spell_name}未生效。{exc.detail}')
            return resolution
    if core_kind or is_color_spray(spell_data):
        if is_color_spray(spell_data):
            if not area_plan:
                raise HTTPException(409, '七彩喷射缺少原方向和范围计划。')
            applied = await apply_color_spray(db, session=session, combat=combat, caster=caster, caster_id=caster_id,
                spell_level=area_snapshot['spell_level'], plan=area_plan, enemies=enemies, roller=roll_dice_func)
        else:
            from services.combat_core_spell_service import apply_core_spell
            applied = await apply_core_spell(db, kind=core_kind, caster_id=caster_id, spell_level=spell_level,
                enemies=enemies, target_ids=core_targets, session=session, combat=combat,
                destination=decision.get('_spell_destination'), roller=roll_dice_func, caster=caster, spell_mod=spell_mod,
                spell_save_dc=spell_save_dc, resolved_saves=resolved_saves)
        resolution.dice_detail = applied.dice_detail
        resolution.aoe_results = applied.aoe_results
        resolution.target_state = applied.target_state
        resolution.target_new_hp = applied.target_new_hp
        resolution.narration_parts.append(applied.dice_detail['mechanical_summary'])
        state['enemies'] = enemies
        session.game_state = {**(session.game_state or state), 'enemies': enemies}
        flag_modified_func(session, 'game_state')
    elif spell_type == "damage":
        if resume_hit:
            attack_roll = deepcopy(resume_hit['attack_roll'])
            attack_target_name = resume_hit['attack_target_name']
            context = resume_hit
        else:
            attack_roll, attack_target_name = await _roll_ai_spell_attack(
                db, session=session, combat=combat,
                is_enemy=is_enemy, caster=caster, actor_derived=actor_derived,
                spell_name=spell_name, spell_data=spell_data, spell_target=spell_target,
                enemies=enemies, all_characters=all_characters, positions=positions,
                grid_data=grid_data, turn_states=turn_states, roll_dice_func=roll_dice_func,
            )
            context = {
                'spell_name': spell_name, 'spell_target': spell_target, 'spell_data': spell_data,
                **execution_identity_fields(spell_name, spell_data),
                'spell_level': spell_level, 'spell_mod': spell_mod, 'spell_save_dc': spell_save_dc,
                'character_level': character_level, 'bonus_healing': bonus_healing,
                'planned_area': list(planned_area) if planned_area is not None else None,
                'attack_roll': attack_roll, 'attack_target_name': attack_target_name,
                'ready_receipts': deepcopy((resumed or {}).get('ready_receipts', [])),
                'ready_cast': deepcopy(ready_cast), 'actor_derived': deepcopy(actor_derived),
                'allow_hit_reactions': allow_hit_reactions,
                **original_save_fields,
                **({'resolved_saves': deepcopy(resolved_saves)} if saved_single_save else {}),
                **({'single_attack': deepcopy(single_attack), 'target_ids': [str(spell_target)]} if single_attack else {}),
                **({'chromatic_orb_plan': deepcopy(orb_plan)} if orb_plan else {}),
            }
            if ready_cast and allow_hit_reactions:
                from services.combat_ready_spell_hit_service import stage_ready_spell_hit
                await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=caster_id,
                    caster_name=actor_name, ready_action=ready_cast, spell=spell_data, spell_name=spell_name,
                    target_id=spell_target, attack_roll=attack_roll, context=context, engine='enemy')
            elif not ready_cast and allow_hit_reactions:
                from services.combat_ai_spell_hit_service import stage_ai_spell_hit
                shield = await stage_ai_spell_hit(db, session=session, combat=combat,
                    caster_id=caster_id, caster_name=actor_name, context=context,
                    shield_caster=caster if not is_enemy and single_attack else None)
                if shield:
                    from services.combat_ai_single_spell_service import apply_ai_single_enemy_shield
                    apply_ai_single_enemy_shield(context, shield)
        if single_attack:
            from services.combat_ai_single_spell_service import resolve_ai_single_spell
            return await resolve_ai_single_spell(db, session=session, combat=combat, caster=caster,
                caster_id=caster_id, actor_name=actor_name, context=context, enemies=enemies,
                spell_service_obj=spell_service_obj)
        if attack_roll is not None:
            resolution.attack_roll = attack_roll
            resolution.spell_attack_required = True
            resolution.target_name = attack_target_name
            if not attack_roll.get("hit"):
                resolution.narration_parts.append("法术攻击检定未命中。")
            else:
                resolution.narration_parts.append("法术攻击检定命中。")
        if attack_roll is None or attack_roll.get("hit"):
            from services.combat_ready_spell_damage_service import supports_ready_damage
            if ready_cast and supports_ready_damage(combat, ready_cast, spell_data):
                from services.combat_ready_damage_defense_service import apply_ready_enemy_damage
                await apply_ready_enemy_damage(db, session=session, combat=combat, caster_id=caster_id,
                    caster_name=actor_name, ready=ready_cast, resolution=resolution,
                    context=resume_hit if resume_hit is not None else context, enemies=enemies,
                    resolved_saves=resolved_saves, spell_service=spell_service_obj,
                    allow_hit_reactions=allow_hit_reactions)
            else:
                await _apply_ai_damage_spell(
                    db,
                    resolution=resolution,
                    session=session,
                    enemies=enemies,
                    enemies_alive=[e for e in enemies_alive if str(e.get('id')) in planned_area] if planned_area is not None else enemies_alive,
                    all_characters=[c for c in all_characters if str(c.get('id')) in planned_area] if planned_area is not None else all_characters,
                    is_enemy=is_enemy,
                    spell_mod=spell_mod,
                    spell_save_dc=spell_save_dc,
                    state=state,
                    caster=caster, combat=combat, resolved_saves=resolved_saves,
                    character_level=character_level,
                    spell_service_obj=spell_service_obj,
                    combat_service=combat_service,
                    flag_modified_func=flag_modified_func,
                    roll_dice_func=roll_dice_func,
                )
    elif spell_data.get(TWINNED_CURE_WOUNDS):
        from services.combat_spell_application_service import apply_twinned_healing

        amount, dice = spell_service_obj.resolve_heal(saved_spell_name({'spell_name': spell_name}, snapshot=spell_data),
            spell_level, spell_mod, bonus_healing)
        resolution.dice_detail = dice
        resolution.target_results = await apply_twinned_healing(db, core_targets, amount, [])
        resolution.target_state = resolution.target_results[0]
        resolution.target_new_hp = resolution.target_state['new_hp']
        resolution.target_name = resolution.target_state['target_name']
        resolution.heal = resolution.target_state['heal']
        recovered = '，'.join(f"{target['target_name']}恢复 {target['heal']} HP" for target in resolution.target_results)
        resolution.narration_parts.append(f'孪生治疗：{recovered}。')
    elif spell_type == "heal":
        await _apply_ai_heal_spell(
            db,
            resolution=resolution,
            spell_mod=spell_mod,
            bonus_healing=bonus_healing,
            spell_service_obj=spell_service_obj,
            session=session,
            state=state,
            enemies=enemies,
            flag_modified_func=flag_modified_func,
        )
    elif spell_type in ("control", "utility"):
        await _apply_ai_control_spell(
            db,
            resolution=resolution,
            session=session,
            enemies=enemies,
            spell_save_dc=spell_save_dc,
            state=state,
            caster_id=caster_id,
            combat=combat, resolved_saves=resolved_saves,
            area_targets=list(core_targets) if area_plan else None,
            flag_modified_func=flag_modified_func,
            roll_dice_func=roll_dice_func,
        )

    resolution.mechanical_narration = build_ai_spell_narration(
        actor_name=actor_name,
        spell_name=spell_name,
        spell_level=spell_level,
        is_cantrip=is_cantrip,
        damage=resolution.damage,
        heal=0 if spell_data.get(TWINNED_CURE_WOUNDS) else resolution.heal,
        narration_parts=resolution.narration_parts,
        decided_reason=decided_reason,
    )
    return resolution


__all__ = [
    "AiSpellResolution",
    "CONTROL_CONDITION_MAP",
    "SLOT_KEYS",
    "_apply_ai_control_spell",
    "_apply_ai_damage_spell",
    "_apply_ai_heal_spell",
    "_damage_after_ai_enemy_save",
    "_damage_after_ai_save",
    "_spell_modifier",
    "build_ai_spell_narration",
    "consume_ai_spell_slot",
    "consume_named_spell_slot",
    "resolve_ai_spell_action",
    "resolve_ai_spell_level",
]
