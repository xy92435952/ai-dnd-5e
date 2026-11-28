from services.dnd_rules import get_effective_derived
from dataclasses import dataclass
from copy import deepcopy
from typing import Any, Callable
from uuid import uuid4

from services.combat_attack_modifier_service import (
    apply_ranged_close_penalty,
    build_attack_deriveds,
    build_weapon_damage_dice,
    calculate_cover_bonus,
    choose_feat_power_attack,
    WeaponDamageDice,
)
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_ammunition_service import consume_attack_weapon_resource, choose_attack_weapon, WeaponResourceUse
from services.combat_attack_roll_service import (
    CombatAttackRollError,
    apply_d20_override,
    build_pending_attack,
    consume_attack_turn_state,
    validate_attack_turn_state,
)
from services.combat_charmed_service import CHARMED_ATTACK_ERROR, is_charmed_by_target
from services.combat_condition_service import (
    get_attack_modifier_sources,
    get_defense_modifier_sources,
)
from services.combat_attack_targeting_service import get_target_conditions, resolve_attack_target
from services.combat_defender_reaction_service import apply_defender_interception
from services.combat_grid_service import check_attack_range, distance_with_elevation
from services.combat_guiding_bolt_service import consume_guiding_bolt_condition
from services.combat_monk_martial_arts_service import (
    build_martial_arts_attack_derived,
    build_martial_arts_damage_dice,
    is_martial_arts_attack,
)
from services.combat_service import CombatService
from services.combat_turn_state_service import (
    get_turn_state,
    record_mobile_opportunity_safe_target,
    save_turn_state,
)
from services.combat_two_weapon_service import other_light_weapons, select_offhand_weapon
from services.bardic_inspiration_service import (
    BardicInspirationError,
    apply_bardic_inspiration_to_attack_roll,
    spend_bardic_inspiration,
)
from services.dnd_rules import _normalize_class, normalize_conditions, roll_attack, should_auto_crit_adjacent_target
from services.lucky_feat_service import (
    LuckyFeatError,
    apply_lucky_to_attack_roll,
    spend_lucky_point,
)

svc = CombatService()


@dataclass
class PreparedAttackRoll:
    attacker_name: str
    attacker_class: str
    target_name: str
    attack_roll_result: dict[str, Any]
    cover_bonus: int
    advantage: bool
    disadvantage: bool
    advantage_sources: list[str]
    disadvantage_sources: list[str]
    roll_state: str
    damage_dice: str
    pending_attack_id: str
    pending_attack: dict[str, Any]
    weapon_resource: dict[str, Any] | None
    turn_state: dict[str, Any]
    attacks_max: int
    defender_interception: dict[str, Any] | None


async def prepare_attack_roll(
    db,
    *,
    combat,
    session,
    player,
    player_id: str,
    target_id: str,
    action_type: str,
    is_offhand: bool,
    d20_value: int | None,
    second_d20_value: int | None = None,
    use_lucky: bool = False,
    lucky_d20_value: int | None = None,
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    enemies: list[dict[str, Any]],
    weapon_name: str | None = None,
    use_war_magic: bool = False,
    maneuver: str | None = None,
    before_roll: Callable | None = None,
    combat_service: CombatService = svc,
    roll_attack_func: Callable[..., dict[str, Any]] = roll_attack,
    get_turn_state_func: Callable[[Any, str], dict[str, Any]] = get_turn_state,
    save_turn_state_func: Callable[[Any, str, dict[str, Any]], None] = save_turn_state,
    check_attack_range_func: Callable[..., tuple[bool, int, str | None]] = check_attack_range,
) -> PreparedAttackRoll:
    """Prepare the first step of the two-step attack flow and store pending_attack."""
    turn_state = get_turn_state_func(combat, player_id)

    player_derived = get_effective_derived(player)
    player_class = _normalize_class(player.char_class)
    player_level = player.level
    try:
        validate_can_take_action(player)
    except CombatActionRuleError as exc:
        raise CombatAttackRollError(exc.status_code, exc.detail) from exc

    from services.combat_action_rules_service import is_slowed
    max_attacks = 1 if is_slowed(player) else combat_service.get_attack_count(player_derived, player_level, player_class)
    is_martial_arts = is_martial_arts_attack(action_type)
    is_bonus_action_attack = bool(is_offhand or is_martial_arts or use_war_magic)
    if use_war_magic:
        from services.eldritch_knight_service import war_magic_error
        error = war_magic_error(player, turn_state)
        if error or is_offhand or is_martial_arts or action_type not in {'melee', 'ranged'}:
            raise CombatAttackRollError(400, error or '战争魔法需要一次普通武器攻击。')
    turn_state = validate_attack_turn_state(
        turn_state,
        max_attacks=max_attacks,
        is_offhand=is_offhand,
        is_bonus_action_attack=is_martial_arts or use_war_magic,
        requires_attack_history=not use_war_magic,
        actor=player,
    )
    from services.wild_shape_service import active_form, natural_weapon
    form = active_form(player)
    if form and (is_offhand or is_martial_arts or action_type == 'ranged'):
        raise CombatAttackRollError(400, '此野兽形态请使用普通近战天生武器攻击。')
    offhand_weapon = select_offhand_weapon(player, turn_state, weapon_name) if is_offhand else None

    target = await resolve_attack_target(db, target_id, enemies, allow_auto_enemy=False, session=session)
    if not target:
        raise CombatAttackRollError(400, "目标不存在")

    target_derived = target.derived
    target_name = target.name
    resolved_target_id = target.id
    if is_charmed_by_target(
        getattr(player, "conditions", None) or [],
        getattr(player, "condition_durations", None) or {},
        resolved_target_id,
    ):
        raise CombatAttackRollError(400, CHARMED_ATTACK_ERROR)

    positions = dict(combat.entity_positions or {})
    attacker_position = positions.get(str(player_id))
    target_position = positions.get(str(resolved_target_id))
    is_ranged = action_type == "ranged"
    if maneuver and action_type not in {'melee', 'ranged'}:
        raise CombatAttackRollError(400, '攻击战技需要武器攻击。')
    from services.combat_attack_maneuver_service import validate_declared_maneuver, spend_declared_maneuver, add_precision_bonus
    from services.combat_ammunition_service import melee_weapon_reach
    validate_declared_maneuver(player, maneuver, is_ranged=is_ranged, combat=combat)
    from services.combat_feinting_service import eligible_feint, consume_feint, attach_feint, REASON as FEINT_REASON
    if maneuver and eligible_feint(player, resolved_target_id, combat):
        raise CombatAttackRollError(400, '这次攻击已受佯攻战技影响，不能叠加另一项战技。')
    if form:
        range_weapon = natural_weapon(player, int(turn_state.get('attacks_made', 0)))
    elif is_offhand:
        range_weapon = offhand_weapon
    elif is_martial_arts:
        range_weapon = None
    else:
        range_weapon = choose_attack_weapon(player.equipment, is_ranged=is_ranged, weapon_name=weapon_name)
    reach = melee_weapon_reach(range_weapon) + (5 if maneuver == 'lunging' else 0)
    from services.combat_weapon_range_service import check_weapon_range, weapon_range_details, weapon_ranges
    in_range, distance, range_error = check_weapon_range(
        attacker_position,
        target_position,
        is_ranged,
        weapon=range_weapon, melee_reach=reach, check_range=check_attack_range_func,
    )
    if not in_range:
        raise CombatAttackRollError(400, range_error or "目标不在攻击范围内")
    range_details = weapon_range_details(player, *weapon_ranges(range_weapon), distance, derived=player_derived) if is_ranged else None

    from services.weapon_grip_service import attack_hand_extras, attack_grip, weapon_data
    player_derived = {**player_derived, '_attack_extra_hands': await attack_hand_extras(db, session, combat, player)}
    weapon_equipment = deepcopy(player.equipment or {})
    attack_grip(weapon_data(range_weapon), is_ranged=is_ranged, equipment=weapon_equipment,
        extra_hands=player_derived['_attack_extra_hands'])
    protection = None
    if before_roll is not None:
        from types import SimpleNamespace
        preview = SimpleNamespace(equipment=deepcopy(weapon_equipment), class_resources=deepcopy(player.class_resources or {}),
            feats=deepcopy(getattr(player, 'feats', None) or []), derived=deepcopy(player_derived))
        if not form and not is_martial_arts and not (is_offhand and not is_ranged):
            consume_attack_weapon_resource(preview, is_ranged=is_ranged,
                weapon_name=offhand_weapon.get('name') if offhand_weapon else weapon_name)
        # Invalid optional resources must fail before anyone spends a reaction.
        try:
            if use_lucky:
                spend_lucky_point(preview, d20_before=10, lucky_d20_value=10, context='attack_roll')
            if use_bardic_inspiration:
                spend_bardic_inspiration(preview, bardic_roll=1, context='attack_roll')
        except (LuckyFeatError, BardicInspirationError) as exc:
            raise CombatAttackRollError(exc.status_code, exc.detail) from exc
        protection = await before_roll(target)
        turn_state = get_turn_state_func(combat, player_id)
        turn_state = validate_attack_turn_state(turn_state, max_attacks=max_attacks,
            is_offhand=is_offhand, is_bonus_action_attack=is_martial_arts or use_war_magic,
            requires_attack_history=not use_war_magic, actor=player)
    if form:
        natural = natural_weapon(player, int(turn_state.get('attacks_made',0)))
        weapon_resource_use = WeaponResourceUse(weapon=natural, weapon_name=natural['name'])
        weapon_resource = None
    elif is_offhand and not is_ranged:
        weapon_resource_use = WeaponResourceUse(weapon=offhand_weapon, weapon_name=offhand_weapon.get("name"))
        weapon_resource = None
    elif is_martial_arts:
        weapon_resource_use = None
        weapon_resource = None
    else:
        if not is_bonus_action_attack:
            selected = choose_attack_weapon(player.equipment, is_ranged=is_ranged, weapon_name=weapon_name)
            eligible = other_light_weapons(player, selected)
            turn_state["offhand_weapons"] = [*(turn_state.get("offhand_weapons") or []), *eligible]
        weapon_resource_use = consume_attack_weapon_resource(
            player,
            session=session,
            is_ranged=is_ranged,
            weapon_name=offhand_weapon.get("name") if offhand_weapon else weapon_name,
        )
        weapon_resource = weapon_resource_use.to_dict() or None

    player_conditions = list(player.conditions or [])
    target_conditions = await get_target_conditions(db, target, enemies)
    target_turn_state = get_turn_state_func(combat, resolved_target_id)
    if target_turn_state.get("dodging") and "dodging" not in target_conditions:
        target_conditions.append("dodging")

    from services.combat_fear_service import fear_in_sight
    attacker_advantage_sources, attacker_disadvantage_sources = get_attack_modifier_sources(
        player_conditions,
        player,
        target_id=resolved_target_id,
        fear_visible=await fear_in_sight(db, player, combat=combat, session=session),
    )
    defense_advantage_sources, defense_disadvantage_sources = get_defense_modifier_sources(
        target_conditions,
    )
    attacker_advantage = bool(attacker_advantage_sources)
    attacker_disadvantage = bool(attacker_disadvantage_sources)
    if protection:
        attacker_disadvantage = True
        attacker_disadvantage_sources = _append_unique(attacker_disadvantage_sources, 'protection fighting style')
    defense_advantage = bool(defense_advantage_sources)
    defense_disadvantage = bool(defense_disadvantage_sources)
    assassinate = bool(player_derived.get("subclass_effects", {}).get("assassinate"))
    target_index = next((i for i, entry in enumerate(getattr(combat, "turn_order", None) or [])
                         if str(entry.get("character_id")) == str(resolved_target_id)), None)
    if assassinate and combat.round_number == 1 and target_index is not None and target_index >= combat.current_turn_index:
        attacker_advantage = True
        attacker_advantage_sources = _append_unique(attacker_advantage_sources, "assassinate before target's first turn")
    proximity = distance_with_elevation(distance, attacker_position, target_position)
    normalized_target = normalize_conditions(target_conditions)
    if "prone" in normalized_target and proximity > 1:
        non_prone_conditions = [condition for condition in normalized_target if condition != "prone"]
        defense_advantage_sources, defense_disadvantage_sources = get_defense_modifier_sources(
            non_prone_conditions,
        )
        defense_disadvantage = True
        defense_disadvantage_sources = _append_unique(
            defense_disadvantage_sources,
            "target prone at range",
        )
        defense_advantage = bool(defense_advantage_sources)

    from services.combat_distracting_service import consume_distracting, REASON
    if await consume_distracting(db, session=session, combat=combat, target_id=resolved_target_id, attacker_id=player_id, enemies=enemies):
        attacker_advantage = True
        attacker_advantage_sources = _append_unique(attacker_advantage_sources, REASON)

    feint = consume_feint(player, resolved_target_id, combat)
    if feint:
        attacker_advantage = True
        attacker_advantage_sources = _append_unique(attacker_advantage_sources, FEINT_REASON)

    if turn_state.get("being_helped"):
        attacker_advantage = True
        attacker_advantage_sources = _append_unique(attacker_advantage_sources, "help action")
        turn_state["being_helped"] = False

    attacker_disadvantage, ranged_penalty = apply_ranged_close_penalty(
        atk_dis=attacker_disadvantage,
        is_ranged=is_ranged,
        attacker_id=player_id,
        enemies=enemies,
        positions=positions,
        attacker_derived=player_derived,
        caster=player,
        grid=getattr(combat, "grid_data", None),
        session=session,
    )
    if ranged_penalty:
        attacker_disadvantage_sources = _append_unique(
            attacker_disadvantage_sources,
            "attacker ranged close",
        )

    if range_details and range_details['disadvantage']:
        attacker_disadvantage = True
        attacker_disadvantage_sources = _append_unique(attacker_disadvantage_sources, 'long range')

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
    if target.is_enemy and not (attacker_disadvantage or defense_disadvantage):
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
            defense_disadvantage_sources = _append_unique(
                defense_disadvantage_sources,
                "defender interception",
            )

    from services.combat_weapon_profile_service import with_weapon_profile
    attack_source_derived = (
        build_martial_arts_attack_derived(player, player_derived)
        if is_martial_arts
        else with_weapon_profile(player_derived, weapon_resource_use.weapon if weapon_resource_use else None,
            is_ranged=is_ranged, is_offhand=is_offhand, equipment=weapon_equipment, actor=player)
    )
    attack_attacker_derived, attack_target_derived = build_attack_deriveds(
        attacker_derived=attack_source_derived,
        target_derived=target_derived,
        cover_bonus=cover_bonus,
        is_ranged=is_ranged,
        power=feat_power,
    )

    class_resources = player.class_resources or {}
    is_raging = class_resources.get("raging", False)
    crit_threshold = attack_attacker_derived.get("crit_threshold", 20)
    from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
    if armor_roll_disadvantage(player, (attack_attacker_derived.get('_weapon_profile') or {}).get('ability')):
        attacker_disadvantage = True
        attacker_disadvantage_sources = _append_unique(attacker_disadvantage_sources, ARMOR_ROLL_REASON)
    advantage_sources = [*attacker_advantage_sources, *defense_advantage_sources]
    disadvantage_sources = [*attacker_disadvantage_sources, *defense_disadvantage_sources]
    roll_state = _resolve_roll_state(
        attacker_advantage or defense_advantage,
        attacker_disadvantage or defense_disadvantage,
    )
    final_advantage = roll_state == "advantage"
    final_disadvantage = roll_state == "disadvantage"
    attack_maneuver = feint or spend_declared_maneuver(player, maneuver)
    attack_roll_result = roll_attack_func(
        attacker={"derived": attack_attacker_derived, "conditions": player_conditions},
        target={"derived": attack_target_derived, "conditions": target_conditions},
        is_ranged=is_ranged,
        advantage=final_advantage,
        disadvantage=final_disadvantage,
        crit_threshold=crit_threshold,
    )
    attack_roll_result = apply_d20_override(
        attack_roll_result,
        d20_value=d20_value,
        second_d20_value=second_d20_value,
        crit_threshold=crit_threshold,
        roll_state=roll_state,
    )
    if use_lucky:
        from services.dnd_dice import roll_dice
        server_lucky_roll = roll_dice("1d20")["total"] if lucky_d20_value is None else None
        original_d20_rolls = list(attack_roll_result.get("d20_rolls") or [attack_roll_result["d20"]])
        if server_lucky_roll is not None:
            # The optional Lucky choice uses the best available die. Keep the
            # actual extra roll in the receipt even when the original is better.
            lucky_d20_value = max([server_lucky_roll, attack_roll_result["d20"], *(attack_roll_result.get("d20_rolls") or [])])
        try:
            lucky = spend_lucky_point(
                player,
                d20_before=attack_roll_result.get("d20"),
                lucky_d20_value=lucky_d20_value,
                context="attack_roll",
            )
        except LuckyFeatError as exc:
            raise CombatAttackRollError(exc.status_code, exc.detail) from exc
        if server_lucky_roll is not None:
            lucky["rolled_d20"] = server_lucky_roll
        attack_roll_result = apply_lucky_to_attack_roll(
            attack_roll_result,
            lucky=lucky,
            crit_threshold=crit_threshold,
        )
        if server_lucky_roll is not None:
            attack_roll_result["d20_rolls"] = [*original_d20_rolls, server_lucky_roll]
    if use_bardic_inspiration:
        if bardic_inspiration_roll is None:
            from services.dnd_dice import roll_dice
            die = str((player.class_resources or {}).get("bardic_inspiration", {}).get("die") or "d6").lower()
            if die not in {"d6", "d8", "d10", "d12"}:
                raise CombatAttackRollError(400, "无效的诗人激励骰")
            bardic_inspiration_roll = roll_dice(f"1{die}")["total"]
        try:
            bardic_inspiration = spend_bardic_inspiration(
                player,
                bardic_roll=bardic_inspiration_roll,
                context="attack_roll",
            )
        except BardicInspirationError as exc:
            raise CombatAttackRollError(exc.status_code, exc.detail) from exc
        attack_roll_result = apply_bardic_inspiration_to_attack_roll(
            attack_roll_result,
            bardic_inspiration=bardic_inspiration,
        )
    attack_roll_result = add_precision_bonus(attack_roll_result, attack_maneuver)
    attack_roll_result = {
        **attack_roll_result,
        "advantage": final_advantage,
        "disadvantage": final_disadvantage,
        "advantage_sources": advantage_sources,
        "disadvantage_sources": disadvantage_sources,
        "roll_state": roll_state,
    }
    if range_details:
        attack_roll_result['weapon_range'] = range_details
    attach_feint(attack_roll_result, feint)
    if protection:
        attack_roll_result['protection'] = deepcopy(protection)
    if defender_interception:
        attack_roll_result = {**attack_roll_result, "defender_interception": defender_interception}
    critical_on_hit = 'incapacitated_target' if should_auto_crit_adjacent_target(
        target_conditions, distance=proximity) else None
    if assassinate and "surprised" in target_conditions:
        critical_on_hit = 'assassinate'
    if critical_on_hit:
        attack_roll_result = {**attack_roll_result, 'critical_on_hit': critical_on_hit}
        if attack_roll_result.get('hit') and (not attack_roll_result.get('is_crit') or critical_on_hit == 'assassinate'):
            attack_roll_result.update(is_crit=True, forced_crit=critical_on_hit)
    if "guiding_bolt" in target_conditions:
        await consume_guiding_bolt_condition(
            db,
            target_id=resolved_target_id,
            target_is_enemy=target.is_enemy,
            enemies=enemies,
            session=session,
        )

    if is_martial_arts:
        martial_damage_dice, martial_hit_die, martial_dmg_mod = build_martial_arts_damage_dice(player)
        weapon_damage = WeaponDamageDice(
            damage_dice=martial_damage_dice,
            hit_die=martial_hit_die,
            dmg_mod=martial_dmg_mod,
        )
    else:
        weapon_damage = build_weapon_damage_dice(
            player,
            is_ranged=is_ranged,
            is_offhand=is_offhand,
            weapon=weapon_resource_use.weapon if weapon_resource_use else None,
        )

    pending_attack_id = str(uuid4())
    pending_attack = build_pending_attack(
        pending_attack_id=pending_attack_id,
        attacker_id=player_id,
        target_id=resolved_target_id,
        target_name=target_name,
        target_is_enemy=target.is_enemy,
        attacker_name=player.name,
        attack_roll=attack_roll_result,
        is_ranged=is_ranged,
        is_offhand=is_offhand,
        cover_bonus=cover_bonus,
        ranged_penalty=ranged_penalty,
        feat_power_active=feat_power.active,
        feat_power_bonus_damage=feat_power.bonus_damage,
        advantage=final_advantage,
        disadvantage=final_disadvantage,
        advantage_sources=advantage_sources,
        disadvantage_sources=disadvantage_sources,
        roll_state=roll_state,
        is_raging=is_raging,
        target_conditions=target_conditions,
        damage_dice=weapon_damage.damage_dice,
        hit_die=weapon_damage.hit_die,
        dmg_mod=weapon_damage.dmg_mod,
        weapon_resource=weapon_resource,
        is_martial_arts=is_martial_arts,
        damage_type="bludgeoning" if is_martial_arts else attack_source_derived['damage_type'],
    )
    pending_attack['weapon_profile'] = attack_source_derived['_weapon_profile']
    from services.combat_sustained_source_service import capture_sustained_damage_context
    pending_attack['_sustained_damage_context'] = await capture_sustained_damage_context(
        db, attacker=player, attacker_id=player_id, target_id=resolved_target_id,
        target_is_enemy=target.is_enemy, enemies=enemies)
    if player_class == 'Rogue':
        from services.combat_sneak_attack_service import capture_sneak_context
        pending_attack['sneak_attack_context'] = await capture_sneak_context(db,
            session=session, combat=combat, actor=player, target_id=resolved_target_id,
            target_is_enemy=target.is_enemy, enemies=enemies,
            profile=pending_attack.get('weapon_profile'), attack_roll=attack_roll_result)
    if defender_interception:
        pending_attack["defender_interception"] = defender_interception
    if attack_maneuver:
        pending_attack['maneuver'] = attack_maneuver
    if not is_ranged:
        pending_attack['weapon_reach_ft'] = reach
    if use_war_magic:
        pending_attack['war_magic'] = True
        turn_state['war_magic_ready'] = False
    turn_state = consume_attack_turn_state(
        turn_state,
        max_attacks=max_attacks,
        is_offhand=is_offhand,
        is_bonus_action_attack=is_bonus_action_attack,
        pending_attack=pending_attack,
    )
    turn_state = record_mobile_opportunity_safe_target(
        turn_state,
        resolved_target_id,
        attacker_derived=player_derived,
        is_ranged=is_ranged,
    )
    save_turn_state_func(combat, player_id, turn_state)

    return PreparedAttackRoll(
        attacker_name=player.name,
        attacker_class=player_class,
        target_name=target_name,
        attack_roll_result=attack_roll_result,
        cover_bonus=cover_bonus,
        advantage=final_advantage,
        disadvantage=final_disadvantage,
        advantage_sources=advantage_sources,
        disadvantage_sources=disadvantage_sources,
        roll_state=roll_state,
        damage_dice=weapon_damage.damage_dice,
        pending_attack_id=pending_attack_id,
        pending_attack=pending_attack,
        weapon_resource=weapon_resource,
        turn_state=turn_state,
        attacks_max=max_attacks,
        defender_interception=defender_interception,
    )


def _append_unique(values: list[str], value: str) -> list[str]:
    if value in values:
        return values
    return [*values, value]


def _resolve_roll_state(advantage: bool, disadvantage: bool) -> str:
    if advantage and disadvantage:
        return "cancelled"
    if advantage:
        return "advantage"
    if disadvantage:
        return "disadvantage"
    return "normal"
