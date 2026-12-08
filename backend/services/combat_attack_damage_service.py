from services.dnd_rules import get_effective_derived
"""
services.combat_attack_damage_service — helpers for the two-step damage-roll endpoint.
"""
from dataclasses import dataclass
from typing import Any, Callable

from models import Character
from services.combat_concentration_service import do_concentration_check
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_damage_bonus_service import (
    DamageExtraResult,
    PendingDamageRoll,
    apply_basic_damage_bonuses,
    apply_divine_fury,
    apply_sneak_attack,
    apply_target_resistance,
    resolve_damage_extras,
    roll_pending_damage,
)
from services.combat_service import CombatService
from services.combat_temporary_hp_service import (
    apply_armor_of_agathys_retaliation_to_character,
    apply_armor_of_agathys_retaliation_to_enemy,
    build_character_target_state,
    get_armor_of_agathys_retaliation_damage,
)
from services.combat_turn_state_service import get_turn_state
from services.dnd_rules import _normalize_class, apply_character_damage
from services.session_access_service import assert_character_in_session

svc = CombatService()


class MissingAttackTarget(Exception):
    """The saved attack's original target disappeared before any damage dice."""


@dataclass(frozen=True)
class AttackDamageResolution:
    player_derived: dict[str, Any]
    player_class: str
    player_level: int
    target_id: str
    target_name: str
    target_is_enemy: bool
    is_crit: bool
    dmg_mod: int
    attack_roll_result: dict[str, Any]
    damage_dice_expr: str
    damage_roll_result: dict[str, Any]
    damage_rolls: list[int]
    crit_extra: int
    damage_type: str
    total_damage: int
    extra_damage_notes: list[str]
    sneak_attack_applied: bool
    sneak_attack_damage: int
    sneak_attack_dice: str
    dueling_bonus: int
    rage_bonus: int
    feat_power_bonus_dmg: int
    damage_before_resistance: int
    damage_after_resistance: int
    resistance_applied: bool
    resistance_sources: tuple[str, ...]
    maneuver_damage: dict | None = None
    raw_damage: int = 0
    damage_components: tuple[dict[str, Any], ...] = ()
    damage_resolution_components: tuple[dict[str, Any], ...] = ()


def find_pending_attack(turn_states: dict[str, Any], pending_attack_id: str):
    """Find a pending attack by id across all entity turn states."""
    for entity_id, entity_ts in (turn_states or {}).items():
        pending = entity_ts.get("pending_attack")
        if pending and pending.get("pending_attack_id") == pending_attack_id:
            return entity_id, pending
    return None, None


async def resolve_pending_attack_damage(
    db,
    *,
    session,
    combat,
    player,
    attacker_entity_id: str,
    pending: dict[str, Any],
    enemies: list[dict[str, Any]],
    damage_values: list[int] | None,
    has_ally_adjacent_to: Callable[[str, str, list[dict[str, Any]], dict[str, Any]], bool],
) -> AttackDamageResolution:
    player_derived = get_effective_derived(player)
    player_class = _normalize_class(player.char_class)
    player_level = player.level

    target_id = pending["target_id"]
    target_name = pending["target_name"]
    target_is_enemy = pending["target_is_enemy"]
    defender = (next((enemy for enemy in enemies if str(enemy.get('id')) == str(target_id)), None)
        if target_is_enemy else await db.get(Character, target_id))
    from services.combat_banishment_service import is_banished
    if defender is None or is_banished(defender) or is_banished(player):
        raise MissingAttackTarget()
    if not target_is_enemy:
        await assert_character_in_session(defender, session, db)
    target_conditions = list(pending.get("target_conditions", []))
    is_crit = pending["is_crit"]
    is_ranged = pending["is_ranged"]
    hit_die = pending["hit_die"]
    dmg_mod = pending["dmg_mod"]
    attack_roll_result = pending["attack_roll"]

    from services.character_control_service import is_ai_controlled
    from services.combat_weapon_dice_choice_service import require_active_choice
    cached_weapon_roll = pending.get('gwf_weapon_roll')
    pending_damage = PendingDamageRoll(**cached_weapon_roll) if cached_weapon_roll else roll_pending_damage(
        hit_die=hit_die,
        dmg_mod=dmg_mod,
        is_crit=is_crit,
        damage_values=damage_values,
        damage_dice=pending.get("damage_dice"),
        great_weapon_fighting=bool((pending.get('weapon_profile') or {}).get('great_weapon_fighting')) and is_ai_controlled(session, player),
    )
    require_active_choice(session, combat, player, pending, pending_damage)

    damage, extra_damage_notes, dueling_bonus, rage_bonus, feat_power_bonus_dmg = apply_basic_damage_bonuses(
        base_damage=(sum(pending_damage.damage_rolls) + dmg_mod + pending_damage.crit_extra
            if (pending.get('weapon_profile') or {}).get('dueling_bonus') else pending_damage.damage),
        pending=pending,
        attacker_derived=player_derived,
        level=player_level,
        is_ranged=is_ranged,
        get_rage_bonus=svc.get_rage_bonus,
    )
    defender_interception = pending.get("defender_interception")
    if defender_interception:
        extra_damage_notes.append(f"{defender_interception['defender_name']}护卫干扰")

    subclass_effects = player_derived.get("subclass_effects", {})
    turn_state = get_turn_state(combat, attacker_entity_id)
    ally_list = []
    positions = {}
    if player_class == "Rogue":
        from services.combat_sneak_attack_service import available, capture_sneak_context, record_sneak_attack
        context = pending.get('sneak_attack_context')
        if context is None:
            context = await capture_sneak_context(db, session=session, combat=combat,
                actor=player, target_id=target_id, target_is_enemy=target_is_enemy,
                enemies=enemies, profile=pending.get('weapon_profile'), attack_roll=attack_roll_result)
        pending = {**pending, 'sneak_attack_available': available(player, context)}

    damage_type = pending.get("damage_type") or player_derived.get("damage_type", "钝击")
    from services.combat_attack_maneuver_service import roll_attack_maneuver_damage
    maneuver_damage = roll_attack_maneuver_damage(pending)
    if maneuver_damage:
        damage += maneuver_damage['total']
        extra_damage_notes.append(f"{maneuver_damage['label']} +{maneuver_damage['total']}")
    damage_extras = resolve_damage_extras(
        combat=combat,
        damage=damage,
        extra_damage_notes=extra_damage_notes,
        pending=pending,
        attacker_class=player_class,
        level=player_level,
        subclass_effects=subclass_effects,
        turn_state=turn_state,
        target_id=target_id,
        attacker_id=attacker_entity_id,
        target_is_enemy=target_is_enemy,
        ally_list=ally_list,
        enemies=enemies,
        positions=positions,
        damage_type=damage_type,
        is_ranged=is_ranged,
        attacker=player,
        attacker_concentration=getattr(player, "concentration", None),
        target_conditions=target_conditions,
        has_ally_adjacent_to=has_ally_adjacent_to,
        check_sneak_attack=svc.check_sneak_attack,
        calc_sneak_attack_dice=svc.calc_sneak_attack_dice,
        # Roll all riders on the same raw basis. Dividing the weapon and its
        # same-type riders separately loses damage through repeated rounding.
        apply_damage_with_resistance=lambda amount, *_args: amount,
    )
    from services.combat_resistance_service import resolve_typed_damage_resistance
    defended = resolve_typed_damage_resistance(defender, damage_extras.damage_components)

    if damage_extras.sneak_attack_applied:
        record_sneak_attack(player, context)

    return AttackDamageResolution(
        player_derived=player_derived,
        player_class=player_class,
        player_level=player_level,
        target_id=target_id,
        target_name=target_name,
        target_is_enemy=target_is_enemy,
        is_crit=is_crit,
        dmg_mod=dmg_mod,
        attack_roll_result=attack_roll_result,
        damage_dice_expr=pending_damage.damage_dice_expr,
        damage_roll_result=pending_damage.damage_roll_result,
        damage_rolls=pending_damage.damage_rolls,
        crit_extra=pending_damage.crit_extra,
        damage_type=damage_type,
        total_damage=defended['damage'],
        extra_damage_notes=damage_extras.extra_damage_notes,
        sneak_attack_applied=damage_extras.sneak_attack_applied,
        sneak_attack_damage=damage_extras.sneak_attack_damage,
        sneak_attack_dice=damage_extras.sneak_attack_dice,
        dueling_bonus=dueling_bonus,
        rage_bonus=rage_bonus,
        feat_power_bonus_dmg=feat_power_bonus_dmg,
        damage_before_resistance=defended['raw_damage'],
        damage_after_resistance=defended['damage'],
        resistance_applied=defended['resistance_applied'],
        resistance_sources=tuple(defended['resistance_sources']),
        maneuver_damage=maneuver_damage,
        raw_damage=defended['raw_damage'],
        damage_components=damage_extras.damage_components,
        damage_resolution_components=tuple(defended['components']),
    )

async def apply_attack_damage_to_target(
    db,
    *,
    session_id: str,
    enemies: list[dict[str, Any]],
    target_id: str,
    target_is_enemy: bool,
    damage: int,
    session=None,
    is_critical: bool = False,
    attacker_id: str | None = None,
    attacker_is_enemy: bool = False,
    is_melee: bool = True,
    combat=None,
    concentration_continuation=None,
    control_damage_checkpoint=None,
    non_lethal=False,
):
    """Apply final weapon damage to an enemy dict or Character."""
    if target_is_enemy:
        enemy = next((item for item in enemies if str(item.get('id')) == str(target_id)), None)
        if enemy is None:
            return None, None, None
        from services.combat_enemy_damage_service import apply_enemy_injury
        settled = await apply_enemy_injury(db, session=session, session_id=session_id,
            enemy=enemy, enemies=enemies, damage=damage, combat=combat, non_lethal=non_lethal)
        return enemy['hp_current'], settled['concentration_log'], settled['target_state']

    target_character = await db.get(Character, target_id)
    if not target_character:
        return None, None, None
    if session is not None:
        await assert_character_in_session(target_character, session, db)

    armor_retaliation_damage = (
        get_armor_of_agathys_retaliation_damage(target_character)
        if is_melee
        else 0
    )
    damage_result = apply_character_damage(target_character, damage, is_critical=is_critical, non_lethal=non_lethal)
    concentration_log = await do_concentration_check(target_character, damage, session_id,
        session=session if concentration_continuation else None, combat=combat,
        continuation=concentration_continuation)
    concentration_updates, ready_clear = [], None
    if (
        session is not None
        and concentration_log
        and concentration_log.dice_result
        and concentration_log.dice_result.get("broke")
    ):
        concentration_updates = await clear_concentration_effects_for_caster(
            db,
            session,
            target_character.id,
            spell_name=concentration_log.dice_result.get("spell_name"),
        )
        from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
        ready_clear = await clear_ready_spell_for_lost_concentration(db, session, target_character,
            concentration_spell_name=concentration_log.dice_result.get('spell_name'),
            reason='concentration_lost', triggered_by=attacker_id)
    from services.combat_control_damage_save_service import settle_control_damage_save
    damage_save = await settle_control_damage_save(db, session, target_character, damage,
        combat=combat, enemies=enemies, choice_checkpoint=control_damage_checkpoint)
    target_state = build_character_target_state(target_character)
    if damage_save:
        target_state['condition_damage_save'] = damage_save
    if concentration_updates:
        target_state['concentration_effect_updates'] = concentration_updates
    if ready_clear and ready_clear.ready_action_failed:
        target_state['ready_action_failed'] = ready_clear.ready_action_failed
    temporary_hp_involved = (
        damage_result["temporary_hp_before"]
        or damage_result["temporary_hp_after"]
        or damage_result["damage_to_temporary_hp"]
    )
    wild_shape_hp_involved = (
        damage_result["wild_shape_hp_before"]
        or damage_result["wild_shape_hp_after"]
        or damage_result["damage_to_wild_shape_hp"]
    )
    if temporary_hp_involved or wild_shape_hp_involved:
        if temporary_hp_involved:
            target_state["temporary_hp"] = damage_result["temporary_hp_after"]
        if wild_shape_hp_involved:
            target_state["wild_shape_hp"] = damage_result["wild_shape_hp_after"]
        target_state["class_resources"] = target_character.class_resources or {}
        target_state["condition_durations"] = target_character.condition_durations or {}
        damage_summary = {
            "damage": damage_result["damage"],
            "damage_to_temporary_hp": damage_result["damage_to_temporary_hp"],
            "damage_to_hp": damage_result["damage_to_hp"],
            "temporary_hp_before": damage_result["temporary_hp_before"],
            "temporary_hp_after": damage_result["temporary_hp_after"],
        }
        if wild_shape_hp_involved:
            damage_summary.update({
                "damage_to_wild_shape_hp": damage_result["damage_to_wild_shape_hp"],
                "wild_shape_hp_before": damage_result["wild_shape_hp_before"],
                "wild_shape_hp_after": damage_result["wild_shape_hp_after"],
            })
        target_state["damage_result"] = damage_summary

    retaliation = None
    if is_melee:
        if attacker_is_enemy:
            attacker_enemy = next((enemy for enemy in enemies if enemy.get("id") == attacker_id), None)
            retaliation = apply_armor_of_agathys_retaliation_to_enemy(
                defender=target_character,
                attacker_enemy=attacker_enemy,
                enemies=enemies,
                melee_hit=True,
                retaliation_damage=armor_retaliation_damage,
            )
            from services.combat_enemy_damage_service import finish_enemy_injury_result
            await finish_enemy_injury_result(db, session, enemies, retaliation)
        else:
            retaliation = await apply_armor_of_agathys_retaliation_to_character(
                db,
                defender=target_character,
                attacker_character_id=attacker_id,
                melee_hit=True,
                retaliation_damage=armor_retaliation_damage,
                session=session if concentration_continuation else None, combat=combat,
                concentration_continuation=concentration_continuation,
            )
    if retaliation:
        target_state["retaliation"] = retaliation

    return damage_result["hp_after"], concentration_log, target_state
