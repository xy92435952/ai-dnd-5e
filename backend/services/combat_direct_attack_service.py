from services.dnd_rules import get_effective_derived
from dataclasses import dataclass, field
from copy import deepcopy
from typing import Any, Callable

from models import Character
from services.combat_attack_modifier_service import (
    apply_ranged_close_penalty,
    build_attack_deriveds,
    calculate_cover_bonus,
    choose_feat_power_attack,
)
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_ammunition_service import consume_attack_weapon_resource, character_melee_reach
from services.combat_grid_service import check_attack_range, distance_with_elevation
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_attack_targeting_service import get_target_conditions, resolve_attack_target
from services.combat_charmed_service import CHARMED_ATTACK_ERROR, is_charmed_by_target
from services.combat_damage_bonus_service import (
    apply_absorb_elements_damage_rider,
    apply_sustained_damage_effects,
)
from services.combat_defender_reaction_service import apply_defender_interception
from services.combat_guiding_bolt_service import consume_guiding_bolt_condition
from services.combat_service import CombatService
from services.combat_temporary_hp_service import apply_generic_temporary_hp_to_character
from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import _normalize_class, normalize_conditions, roll_dice

svc = CombatService()


@dataclass
class PreparedDirectAttack:
    player_name: str
    player_class: str
    player_level: int
    player_derived: dict[str, Any]
    subclass_effects: dict[str, Any]
    target_id: str
    target_name: str
    target_is_enemy: bool
    attack_result: dict[str, Any]
    damage: int
    damage_roll: dict[str, Any] | None
    damage_type: str
    extra_damage_notes: list[str]
    sneak_attack_applied: bool
    sneak_attack_damage: int
    ranged_penalty: bool
    cover_bonus: int
    feat_power_attack: bool
    weapon_resource: dict[str, Any] | None
    turn_state: dict[str, Any]
    attacks_max: int
    defender_interception: dict[str, Any] | None
    raw_damage: int
    damage_components: tuple[dict[str, Any], ...]
    deferred_hit_effects: dict[str, Any]
    maneuver_damage: dict[str, Any] | None = None
    damage_evidence: dict[str, Any] = field(default_factory=dict)


async def prepare_direct_attack(
    db,
    *,
    combat,
    player,
    player_id: str,
    target_id: str | None,
    enemies: list[dict[str, Any]],
    is_ranged: bool,
    session=None,
    combat_service: CombatService = svc,
    get_turn_state_func: Callable[[Any, str], dict[str, Any]] = get_turn_state,
    save_turn_state_func: Callable[[Any, str, dict[str, Any]], None] = save_turn_state,
    has_ally_adjacent_to: Callable[[str, str, list[dict[str, Any]], dict[str, Any]], bool] | None = None,
    positions_override: dict[str, Any] | None = None,
    reaction_attack: bool = False,
    defer_hit_effects: bool = False,
    attack_maneuver: dict[str, Any] | None = None,
    before_roll: Callable | None = None,
    confirm_hit: Callable | None = None,
    after_roll: Callable | None = None,
    allow_auto_enemy: bool = True,
    declared_precision: bool = False,
    declared_maneuver: str | None = None,
    allow_launch_choice: bool = False,
) -> PreparedDirectAttack:
    """Prepare and roll the legacy immediate-damage /action attack path."""
    turn_state = get_turn_state_func(combat, player_id)
    player_derived = get_effective_derived(player) if player else {}
    player_class = _normalize_class(player.char_class) if player else ""
    player_level = player.level if player else 1
    player_name = player.name if player else "你"
    try:
        validate_can_take_action(player)
    except CombatActionRuleError as exc:
        raise CombatAttackRollError(exc.status_code, exc.detail) from exc

    max_attacks = combat_service.get_attack_count(player_derived, player_level, player_class)
    if not reaction_attack:
        turn_state.setdefault("attacks_made", 0)
        turn_state["attacks_max"] = max_attacks
    if not reaction_attack and turn_state["attacks_made"] >= max_attacks:
        if turn_state.get("action_used"):
            raise CombatAttackRollError(400, "本回合行动已用尽，请使用「结束回合」")
        raise CombatAttackRollError(400, "本回合攻击次数已达上限")

    target = await resolve_attack_target(db, target_id, enemies, allow_auto_enemy=allow_auto_enemy, session=session)
    if not target:
        raise CombatAttackRollError(400, "没有可攻击的目标")
    defer_hit_effects = defer_hit_effects and not target.is_enemy
    target_derived = target.derived
    target_name = target.name
    resolved_target_id = target.id
    if is_charmed_by_target(
        getattr(player, "conditions", None) or [],
        getattr(player, "condition_durations", None) or {},
        resolved_target_id,
    ):
        raise CombatAttackRollError(400, CHARMED_ATTACK_ERROR)

    declaration = declared_maneuver or ('precision' if declared_precision else None)
    if declaration:
        from services.combat_attack_maneuver_service import validate_declared_maneuver
        from services.combat_feinting_service import eligible_feint
        validate_declared_maneuver(player, declaration, is_ranged=is_ranged, combat=combat)
        if attack_maneuver or eligible_feint(player, resolved_target_id, combat):
            raise CombatAttackRollError(400, '一次攻击只能使用一项战技。')
    positions = dict(positions_override or combat.entity_positions or {})
    from services.combat_ammunition_service import choose_attack_weapon
    from services.combat_weapon_range_service import check_weapon_range, weapon_range_details, weapon_ranges
    range_weapon = choose_attack_weapon(getattr(player, 'equipment', None), is_ranged=is_ranged)
    in_range, _, range_error = check_weapon_range(
        positions.get(str(player_id)), positions.get(str(resolved_target_id)), is_ranged,
        weapon=range_weapon, melee_reach=character_melee_reach(player) + (5 if declaration == 'lunging' else 0),
    )
    launch_in_range = False
    if not in_range and allow_launch_choice and before_roll is not None and declaration != 'lunging':
        from services.combat_reaction_attack_maneuver_service import lunging_unavailable
        launch_in_range = not lunging_unavailable(player, combat, resolved_target_id, is_ranged=is_ranged) and check_attack_range(
            positions.get(str(player_id)), positions.get(str(resolved_target_id)), is_ranged,
            melee_reach=character_melee_reach(player) + 5)[0]
    if not in_range and not launch_in_range:
        raise CombatAttackRollError(400, range_error)

    player_conditions = list(player.conditions or []) if player else []
    target_conditions = await get_target_conditions(db, target, enemies)
    target_turn_state = get_turn_state_func(combat, resolved_target_id)
    if target_turn_state.get("dodging") and "dodging" not in target_conditions:
        target_conditions.append("dodging")
    from services.combat_fear_service import fear_in_sight
    fear_visible = await fear_in_sight(db, player, combat=combat, session=session, positions=positions_override)
    attack_advantage, attack_disadvantage = combat_service.get_attack_modifiers(player_conditions, player,
        target_id=resolved_target_id, fear_visible=fear_visible)
    defense_advantage, defense_disadvantage = combat_service.get_defense_modifiers(target_conditions)

    from services.weapon_grip_service import attack_hand_extras, attack_grip, weapon_data
    from services.combat_ammunition_service import choose_attack_weapon
    from services.wild_shape_service import natural_weapon
    player_derived = {**player_derived, '_attack_extra_hands': await attack_hand_extras(db, session, combat, player)}
    weapon_equipment = deepcopy(getattr(player, 'equipment', None) or {})
    attack_grip(weapon_data(natural_weapon(player) or choose_attack_weapon(weapon_equipment, is_ranged=is_ranged)),
        is_ranged=is_ranged, equipment=weapon_equipment, extra_hands=player_derived['_attack_extra_hands'])
    protection = None
    if before_roll is not None:
        # Validate ammunition on a detached resource view before offering a reaction.
        from types import SimpleNamespace
        preview = SimpleNamespace(equipment=deepcopy(weapon_equipment), class_resources=deepcopy(player.class_resources or {}))
        consume_attack_weapon_resource(preview, is_ranged=is_ranged)
        protection = await before_roll(target)
        if not in_range:
            # A human launch choice unwinds before this point. AI or stale
            # declarations cannot borrow reach without spending the maneuver.
            raise CombatAttackRollError(400, range_error)
        turn_state = get_turn_state_func(combat, player_id)
        attack_disadvantage = attack_disadvantage or bool(protection)
    if turn_state.get("being_helped"):
        attack_advantage = True
        turn_state["being_helped"] = False
    weapon_resource_use = consume_attack_weapon_resource(player, is_ranged=is_ranged, session=session)
    weapon_resource = weapon_resource_use.to_dict() or None

    positions = dict(positions_override or combat.entity_positions or {})
    attacker_pos = positions.get(str(player_id), {})
    target_pos = positions.get(str(resolved_target_id), {})
    target_distance = max(
        abs((attacker_pos.get("x", 0) or 0) - (target_pos.get("x", 0) or 0)),
        abs((attacker_pos.get("y", 0) or 0) - (target_pos.get("y", 0) or 0)),
    )
    proximity = distance_with_elevation(target_distance, attacker_pos, target_pos)
    normalized_target = normalize_conditions(target_conditions)
    if "prone" in normalized_target and proximity > 1:
        non_prone_conditions = [condition for condition in normalized_target if condition != "prone"]
        defense_advantage, defense_disadvantage = combat_service.get_defense_modifiers(non_prone_conditions)
        defense_disadvantage = True

    attack_disadvantage, ranged_penalty = apply_ranged_close_penalty(
        atk_dis=attack_disadvantage,
        is_ranged=is_ranged,
        attacker_id=player_id,
        enemies=enemies,
        positions=positions,
        attacker_derived=player_derived,
        caster=player,
        grid=getattr(combat, "grid_data", None),
        session=session,
    )

    range_details = weapon_range_details(player, *weapon_ranges(range_weapon), target_distance, derived=player_derived) if is_ranged else None
    attack_disadvantage = attack_disadvantage or bool(range_details and range_details['disadvantage'])

    cover_bonus = calculate_cover_bonus(
        grid_data=dict(combat.grid_data or {}),
        positions=positions,
        attacker_id=player_id,
        target_id=resolved_target_id,
        attacker_derived=player_derived,
        is_ranged=is_ranged,
    )

    feat_power = choose_feat_power_attack(
        attacker_derived=player_derived,
        target_derived=target_derived,
        cover_bonus=cover_bonus,
        is_ranged=is_ranged,
    )
    defender_interception = None
    if target.is_enemy and not (attack_disadvantage or defense_disadvantage):
        defender_interception = apply_defender_interception(
            combat=combat,
            attacker_id=player_id,
            target_id=resolved_target_id,
            enemies=enemies,
            positions=positions,
            get_turn_state_func=get_turn_state_func,
            save_turn_state_func=save_turn_state_func,
        )
        if defender_interception:
            defense_disadvantage = True

    attack_attacker_derived, attack_target_derived = build_attack_deriveds(
        attacker_derived=player_derived,
        target_derived=target_derived,
        cover_bonus=cover_bonus,
        is_ranged=is_ranged,
        power=feat_power,
    )

    class_resources = player.class_resources or {} if player else {}
    is_raging = class_resources.get("raging", False)
    subclass_effects = player_derived.get("subclass_effects", {})
    assassinate_active = _is_assassinate_active(
        subclass_effects=subclass_effects,
        combat=combat,
        target_id=resolved_target_id,
    )
    if assassinate_active:
        attack_advantage = True

    from services.combat_weapon_profile_service import with_weapon_profile
    attack_attacker_derived = with_weapon_profile(attack_attacker_derived, weapon_resource_use.weapon,
        is_ranged=is_ranged, equipment=weapon_equipment, actor=player)
    if after_roll is not None and session is not None:
        from services.character_control_service import is_ai_controlled
        attack_attacker_derived['_manual_gwf'] = not is_ai_controlled(session, player)
    from services.combat_distracting_service import consume_distracting
    if await consume_distracting(db, session=session, combat=combat, target_id=resolved_target_id, attacker_id=player_id, enemies=enemies):
        attack_advantage = True
    precision = None
    if declaration:
        from services.combat_attack_maneuver_service import spend_declared_maneuver
        paid = spend_declared_maneuver(player, declaration)
        if declaration == 'precision':
            precision = paid
        else:
            attack_maneuver = paid
    attack_result_obj = combat_service.resolve_melee_attack(
        combat=combat,
        attacker_derived=attack_attacker_derived,
        attacker_entity=player, target_id=resolved_target_id,
        fear_visible=fear_visible,
        target_derived=attack_target_derived,
        advantage=attack_advantage or defense_advantage,
        disadvantage=attack_disadvantage or defense_disadvantage,
        is_ranged=is_ranged,
        attacker_conditions=player_conditions,
        target_conditions=target_conditions,
        distance=target_distance,
        attack_positions=positions,
        **({'defer_damage': True} if confirm_hit is not None else {}),
        **({'precision_attack': precision} if precision else {}),
    )
    if "guiding_bolt" in target_conditions:
        await consume_guiding_bolt_condition(
            db,
            target_id=resolved_target_id,
            target_is_enemy=target.is_enemy,
            enemies=enemies,
            session=session,
        )
    attack_result = attack_result_obj.attack_roll
    if protection:
        from services.combat_movement_protection_service import attach_protection
        attach_protection(attack_result, protection)
    from services.combat_sustained_source_service import capture_sustained_damage_context
    sustained_context = await capture_sustained_damage_context(
        db, attacker=player, attacker_id=player_id, target_id=resolved_target_id,
        target_is_enemy=target.is_enemy, enemies=enemies)
    context = deepcopy(dict(player_name=player_name, player_class=player_class, player_level=player_level,
        _sustained_damage_context=sustained_context,
        player_derived=player_derived, subclass_effects=subclass_effects, target_id=resolved_target_id,
        target_name=target_name, target_is_enemy=target.is_enemy, target_conditions=target_conditions,
        attack_attacker_derived=attack_attacker_derived, attack_target_derived=attack_target_derived,
        is_ranged=is_ranged, is_raging=is_raging, assassinate_active=assassinate_active,
        feat_power=dict(active=feat_power.active, bonus_damage=feat_power.bonus_damage),
        ranged_penalty=ranged_penalty, cover_bonus=cover_bonus, weapon_resource=weapon_resource,
        defender_interception=defender_interception, attacks_max=max_attacks, positions=positions,
        defer_hit_effects=defer_hit_effects, attack_maneuver=attack_maneuver))
    save_turn_state_func(combat, player_id, turn_state)
    if confirm_hit is not None:
        await confirm_hit(context, attack_result)
        return await finish_confirmed_direct_attack(db, combat=combat, player=player, player_id=player_id,
            enemies=enemies, session=session, context=context, attack_result=attack_result, after_roll=after_roll,
            combat_service=combat_service, get_turn_state_func=get_turn_state_func,
            save_turn_state_func=save_turn_state_func)
    if after_roll is not None:
        await after_roll(context, attack_result_obj)
    return await finish_direct_attack(db, combat=combat, player=player, player_id=player_id,
        enemies=enemies, session=session, context=context, attack_result_obj=attack_result_obj,
        combat_service=combat_service, get_turn_state_func=get_turn_state_func,
        save_turn_state_func=save_turn_state_func)


async def finish_confirmed_direct_attack(db, *, combat, player, player_id, enemies, context, attack_result,
        after_roll, session=None, combat_service=svc, get_turn_state_func=get_turn_state, save_turn_state_func=save_turn_state):
    from services.combat_attack_service import resolve_rolled_attack_damage

    rolled = resolve_rolled_attack_damage(context['attack_attacker_derived'], context['attack_target_derived'],
        attack_result, is_ranged=context['is_ranged'])
    if after_roll is not None:
        await after_roll(context, rolled)
    return await finish_direct_attack(db, combat=combat, player=player, player_id=player_id, enemies=enemies,
        session=session, context=context, attack_result_obj=rolled, combat_service=combat_service,
        get_turn_state_func=get_turn_state_func, save_turn_state_func=save_turn_state_func)


async def finish_direct_attack(db, *, combat, player, player_id, enemies, context, attack_result_obj,
        session=None, combat_service=svc, get_turn_state_func=get_turn_state, save_turn_state_func=save_turn_state):
    """Finish one rolled attack from frozen offensive data, after any saved choice."""
    if context.get('gwf_ready'):
        from services.combat_weapon_dice_choice_service import offer_movement_choice
        from services.combat_movement_precision_service import MovementPrecisionPending
        prompt = offer_movement_choice(session, combat, player, context, attack_result_obj, ready=context['gwf_ready'])
        if prompt:
            raise MovementPrecisionPending({'type': 'ready_action', 'action_type': 'attack', 'applied': False,
                'actor_id': str(player.id), 'target_id': context['target_id'], 'awaiting_attack': True,
                'reaction_prompt': prompt, 'narration': f'{player.name}的准备攻击等待巨武器逐骰选择。'})
    from types import SimpleNamespace
    player_name, player_class, player_level = (context[key] for key in ('player_name', 'player_class', 'player_level'))
    player_derived, subclass_effects = context['player_derived'], context['subclass_effects']
    resolved_target_id, target_name = context['target_id'], context['target_name']
    target = SimpleNamespace(is_enemy=context['target_is_enemy'])
    target_conditions = context['target_conditions']
    sustained_context = context.get('_sustained_damage_context')
    attack_attacker_derived = context['attack_attacker_derived']
    is_ranged, is_raging = context['is_ranged'], context['is_raging']
    assassinate_active = context['assassinate_active']
    feat_power = SimpleNamespace(**context['feat_power'])
    ranged_penalty, cover_bonus = context['ranged_penalty'], context['cover_bonus']
    weapon_resource, defender_interception = context['weapon_resource'], context['defender_interception']
    max_attacks, positions = context['attacks_max'], context['positions']
    defer_hit_effects, attack_maneuver = context['defer_hit_effects'], context['attack_maneuver']
    deferred_hit_effects = {key: deepcopy(context[key])
        for key in ('hit_confirmed', 'movement_hit_maneuver', 'ready_enemy_shield_effect') if key in context}
    saved_maneuver_damage = deepcopy(context.get('maneuver_damage'))
    turn_state = get_turn_state_func(combat, player_id)
    attack_result = attack_result_obj.attack_roll
    if attack_result.get('hit'):
        from services.eldritch_knight_service import record_eldritch_strike
        if defer_hit_effects:
            deferred_hit_effects['eldritch_strike'] = True
        else:
            record_eldritch_strike(player, combat, resolved_target_id)
    damage = attack_result_obj.damage
    damage_roll = attack_result_obj.damage_roll
    extra_damage_notes: list[str] = []
    if defender_interception:
        attack_result = {**attack_result, "defender_interception": defender_interception}
        extra_damage_notes.append(f"{defender_interception['defender_name']}护卫干扰")
    sneak_attack_applied = False
    sneak_attack_damage = 0

    if assassinate_active and attack_result["hit"] and not attack_result["is_crit"]:
        attack_result["is_crit"] = True
        base_dice = attack_attacker_derived['_weapon_profile']['base_dice']
        extra_crit = roll_dice(base_dice) if base_dice else {'total': 0}
        damage += extra_crit["total"]
        extra_damage_notes.append(f"暗杀暴击+{extra_crit['total']}")

    if attack_result["hit"] and feat_power.active:
        damage += feat_power.bonus_damage
        feat_name = "巨武器大师" if not is_ranged else "神射手"
        extra_damage_notes.append(f"{feat_name}+{feat_power.bonus_damage}")

    dueling_bonus = attack_attacker_derived['_weapon_profile'].get('dueling_bonus', 0)
    if attack_result["hit"] and dueling_bonus:
        # The common weapon resolver already included this flat bonus once.
        extra_damage_notes.append(f"决斗+{dueling_bonus}")

    if attack_result["hit"] and is_raging and not is_ranged and attack_attacker_derived['_weapon_profile']['ability'] == 'str':
        rage_bonus = combat_service.get_rage_bonus(player_level)
        damage += rage_bonus
        extra_damage_notes.append(f"狂暴+{rage_bonus}")

    if (
        attack_result["hit"]
        and is_raging
        and subclass_effects.get("divine_fury")
        and turn_state.get("attacks_made", 0) <= 1
    ):
        fury_roll = roll_dice(f"1d6+{player_level // 2}")
        if attack_result.get("is_crit"):
            crit_roll = roll_dice("1d6")
            fury_roll = {"total": fury_roll["total"] + crit_roll["total"]}
        damage += fury_roll["total"]
        extra_damage_notes.append(f"神圣狂怒+{fury_roll['total']}")

    if attack_result["hit"] and player_class == "Rogue":
        from services.combat_sneak_attack_service import capture_sneak_context, roll_sneak_attack
        context = await capture_sneak_context(db, session=session, combat=combat, actor=player,
            target_id=resolved_target_id, target_is_enemy=target.is_enemy, enemies=enemies,
            profile=attack_attacker_derived['_weapon_profile'], attack_roll=attack_result, positions=positions)
        sneak_result = roll_sneak_attack(player, context, is_crit=bool(attack_result.get('is_crit')),
            consume=not (defer_hit_effects and not target.is_enemy))
        if sneak_result:
            sneak_attack_applied = True
            sneak_attack_damage = sneak_result['damage']
            damage += sneak_attack_damage
            extra_damage_notes.append(sneak_result['note'])
            if defer_hit_effects and not target.is_enemy:
                deferred_hit_effects['sneak_attack'] = context

    damage_type = attack_attacker_derived['damage_type']
    maneuver_damage = None
    if attack_result['hit'] and attack_maneuver:
        from services.combat_attack_maneuver_service import roll_attack_maneuver_damage
        maneuver_damage = saved_maneuver_damage or roll_attack_maneuver_damage({'maneuver': attack_maneuver,
            'is_crit': bool(attack_result.get('is_crit'))})
        if maneuver_damage:
            damage += maneuver_damage['total']
            extra_damage_notes.append(f"{maneuver_damage['label']}+{maneuver_damage['total']}")
    damage_components = ()
    raw_damage = 0
    if attack_result["hit"]:
        sustained = apply_sustained_damage_effects(
            damage=damage,
            extra_damage_notes=extra_damage_notes,
            attacker_concentration=getattr(player, "concentration", None) if player else None,
            attacker_id=player_id,
            sustained_context=sustained_context,
            target_conditions=target_conditions,
            target_id=resolved_target_id,
            target_is_enemy=target.is_enemy,
            enemies=enemies,
            weapon_damage_type=damage_type,
            weapon_magical=attack_attacker_derived['_weapon_profile'].get('magical'),
            # Build the whole raw hit before applying any defenses.
            apply_damage_with_resistance=lambda amount, *_args: amount,
            is_crit=bool(attack_result.get("is_crit")),
        )
        damage = sustained.damage
        extra_damage_notes = sustained.extra_damage_notes
        absorb = apply_absorb_elements_damage_rider(
            combat=combat,
            attacker=player,
            damage=damage,
            extra_damage_notes=extra_damage_notes,
            is_ranged=is_ranged,
            target_id=resolved_target_id,
            target_is_enemy=target.is_enemy,
            enemies=enemies,
            apply_damage_with_resistance=lambda amount, *_args: amount,
            is_crit=bool(attack_result.get("is_crit")),
            consume=not defer_hit_effects,
        )
        if defer_hit_effects and absorb.damage_components:
            from services.combat_absorb_elements_service import eligible_absorb_rider
            deferred_hit_effects['absorb_elements'] = deepcopy(eligible_absorb_rider(player, combat))
        damage = absorb.damage
        extra_damage_notes = absorb.extra_damage_notes
        damage_components = sustained.damage_components + absorb.damage_components
        raw_damage = damage
        defender = (next((enemy for enemy in enemies if enemy['id'] == resolved_target_id), None)
            if target.is_enemy else await db.get(Character, resolved_target_id))
        resolution = resolve_typed_damage_resistance(defender, damage_components)
        damage = resolution['damage']

    save_turn_state_func(combat, player_id, turn_state)

    return PreparedDirectAttack(
        player_name=player_name,
        player_class=player_class,
        player_level=player_level,
        player_derived=player_derived,
        subclass_effects=subclass_effects,
        target_id=resolved_target_id,
        target_name=target_name,
        target_is_enemy=target.is_enemy,
        attack_result=attack_result,
        damage=damage,
        damage_roll=damage_roll,
        damage_type=damage_type,
        extra_damage_notes=extra_damage_notes,
        sneak_attack_applied=sneak_attack_applied,
        sneak_attack_damage=sneak_attack_damage,
        ranged_penalty=ranged_penalty,
        cover_bonus=cover_bonus,
        feat_power_attack=feat_power.active,
        weapon_resource=weapon_resource,
        turn_state=turn_state,
        attacks_max=max_attacks,
        defender_interception=defender_interception,
        raw_damage=raw_damage,
        damage_components=damage_components,
        deferred_hit_effects=deferred_hit_effects,
        maneuver_damage=maneuver_damage,
        damage_evidence=unknown_origin_fields(resolution) if attack_result['hit'] else {},
    )


def consume_direct_attack_turn(
    turn_state: dict[str, Any],
    *,
    attacks_max: int,
) -> dict[str, Any]:
    turn_state["attacks_made"] = turn_state.get("attacks_made", 0) + 1
    if turn_state["attacks_made"] >= attacks_max:
        turn_state["action_used"] = True
    return turn_state


def apply_dark_ones_blessing_note(
    *,
    player=None,
    target_new_hp: int | None,
    target_is_enemy: bool,
    subclass_effects: dict[str, Any],
    player_derived: dict[str, Any],
    player_level: int,
    extra_damage_notes: list[str],
) -> list[str]:
    if target_new_hp is not None and target_new_hp <= 0 and target_is_enemy:
        if subclass_effects.get("dark_ones_blessing"):
            charisma_mod = player_derived.get("ability_modifiers", {}).get("cha", 0)
            temp_hp = max(1, charisma_mod + player_level)
            if player is not None:
                apply_generic_temporary_hp_to_character(
                    player,
                    amount=temp_hp,
                    source="dark_ones_blessing",
                )
            extra_damage_notes.append(f"黑暗祝福+{temp_hp}临时HP")
    return extra_damage_notes


def _is_assassinate_active(
    *,
    subclass_effects: dict[str, Any],
    combat,
    target_id: str,
) -> bool:
    if not subclass_effects.get("assassinate") or combat.round_number != 1:
        return False
    turn_order = list(combat.turn_order or [])
    target_turn_index = next(
        (idx for idx, turn in enumerate(turn_order) if turn.get("character_id") == target_id),
        None,
    )
    return target_turn_index is not None and target_turn_index >= combat.current_turn_index
