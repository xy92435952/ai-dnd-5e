from dataclasses import dataclass, field
from typing import Any, Callable

from fastapi import HTTPException

from models import Character
from services.combat_spell_effect_service import (
    apply_armor_of_agathys_to_target,
    apply_control_spell_to_target,
    apply_resurrection_spell_to_target,
    apply_spell_damage_to_target,
    apply_spell_heal_to_target,
    get_resurrection_spell_config,
    resolve_spell_condition,
    resolve_spell_condition_duration,
    roll_spell_save,
    spell_applies_condition,
)
from services.combat_temporary_hp_service import is_armor_of_agathys
from services.combat_evasion_service import resolve_save_damage, spell_half_on_save
from services.combat_spell_damage_component_service import (
    apply_save_to_damage_components,
    resolve_spell_damage_components,
)
from services.combat_spell_resolution_service import resolve_spell_roll_amount
from services.bardic_inspiration_service import (
    BardicInspirationError,
    get_bardic_inspiration_die,
)


async def apply_twinned_healing(db, target_ids, heal, enemies):
    from services.combat_ai_spell_effect_service import apply_enemy_healing, enemy_heal_target_state
    from services.dnd_rules import can_receive_ordinary_healing

    creatures = {str(enemy.get('id')): enemy for enemy in enemies}
    results = []
    for recipient in target_ids:
        enemy = creatures.get(recipient)
        if enemy is not None and can_receive_ordinary_healing(enemy):
            hp_before = enemy['hp_current']
            apply_enemy_healing(enemy, heal)
            applied = {**enemy_heal_target_state(enemy), 'heal': enemy['hp_current'] - hp_before}
        elif enemy is not None:
            applied = None
        else:
            applied = await apply_spell_heal_to_target(db, recipient, heal, report_restored=True)
        if not applied or applied.get('healing_blocked'):
            raise HTTPException(409, '孪生治愈创伤的原目标无法接受治疗。')
        results.append(applied)
    return results


async def validate_bardic_spell_save_request(
    db,
    *,
    target_ids: list[str],
    spell: dict[str, Any],
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    bardic_target_id: str | None = None,
) -> str | None:
    if not use_bardic_inspiration:
        return None

    if not spell.get("save"):
        raise BardicInspirationError(
            400,
            "Bardic Inspiration can only be used on spell saving throws.",
        )

    resolved_target_id = _resolve_bardic_spell_save_target_id(
        target_ids,
        bardic_target_id=bardic_target_id,
    )
    if resolved_target_id is None:
        raise BardicInspirationError(
            400,
            "Bardic Inspiration spell saves require bardic_target_id when multiple targets are affected.",
        )

    target_character = await db.get(Character, resolved_target_id)
    if not target_character:
        raise BardicInspirationError(
            400,
            "Bardic Inspiration spell saves can only be spent by a character target.",
        )
    die = get_bardic_inspiration_die(target_character)
    if not die:
        raise BardicInspirationError(400, "No Bardic Inspiration die available.")
    if bardic_inspiration_roll is None:
        raise BardicInspirationError(
            400,
            "Bardic Inspiration requires bardic_inspiration_roll.",
        )
    try:
        roll = int(bardic_inspiration_roll)
        faces = int(str(die).lstrip("dD"))
    except (TypeError, ValueError) as exc:
        raise BardicInspirationError(
            400,
            "bardic_inspiration_roll must be an integer.",
        ) from exc
    if roll < 1 or roll > faces:
        raise BardicInspirationError(
            400,
            f"bardic_inspiration_roll must be between 1 and {faces}.",
        )
    return resolved_target_id


async def roll_server_bardic_spell_save(db, *, target_ids, spell, use_bardic_inspiration=False, bardic_target_id=None):
    """Validate the optional target choice before generating its server die."""
    if not use_bardic_inspiration:
        return None
    target_id = await validate_bardic_spell_save_request(
        db, target_ids=target_ids, spell=spell, use_bardic_inspiration=True,
        bardic_inspiration_roll=1, bardic_target_id=bardic_target_id,
    )
    target = await db.get(Character, target_id)
    from services.dnd_dice import roll_dice
    return roll_dice(f"1{get_bardic_inspiration_die(target)}")["total"]


def _resolve_bardic_spell_save_target_id(
    target_ids: list[str],
    *,
    bardic_target_id: str | None,
) -> str | None:
    normalized_targets = [str(target_id) for target_id in target_ids or []]
    if bardic_target_id is not None:
        resolved = str(bardic_target_id)
        if resolved not in normalized_targets:
            raise BardicInspirationError(
                400,
                "bardic_target_id must match one of this spell's targets.",
            )
        return resolved
    if len(normalized_targets) == 1:
        return normalized_targets[0]
    return None


def _assert_bardic_spell_save_spent(
    *,
    use_bardic_inspiration: bool,
    bardic_spend_state: dict[str, Any] | None,
) -> None:
    if use_bardic_inspiration and not (bardic_spend_state or {}).get("spent"):
        raise BardicInspirationError(
            400,
            "Bardic Inspiration was requested but no eligible spell saving throw occurred.",
        )


@dataclass
class SpellApplicationResult:
    result_damage: int = 0
    result_heal: int = 0
    dice_detail: dict[str, Any] = field(default_factory=dict)
    target_new_hp: int | None = None
    target_state: dict[str, Any] | None = None
    target_results: list[dict[str, Any]] = field(default_factory=list)
    aoe_results: list[dict[str, Any]] = field(default_factory=list)
    resurrection_results: list[dict[str, Any]] = field(default_factory=list)
    concentration_logs: list[Any] = field(default_factory=list)
    condition_name: str | None = None
    save_detail: dict[str, Any] | None = None
    enemies_changed: bool = False


async def apply_confirmed_spell_effects(
    db,
    *,
    session_id: str,
    caster_id: str | None = None,
    enemies: list[dict[str, Any]],
    target_ids: list[str],
    is_aoe: bool,
    spell_type: str,
    spell_name: str,
    spell_level: int,
    spell_mod: int,
    bonus_healing: bool,
    spell: dict[str, Any],
    damage_values: list[int] | None,
    spell_save_dc: int,
    is_crit: bool = False,
    attack_hit: bool | None = None,
    attack_roll: dict[str, Any] | None = None,
    session=None,
    combat=None,
    destination=None,
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    bardic_target_id: str | None = None,
    resolve_damage: Callable[[str, int, int], tuple[int, dict]],
    resolve_heal: Callable[[str, int, int, bool], tuple[int, dict]],
    resolved_saves=None,
    damage_checkpoint=None,
    before_damage=None,
    after_damage=None,
    temporary_hp_decision=None,
    defer_concentration=False,
    defer_enemy_concentration=False,
    defer_control_damage_save=False,
    defer_automatic_control_damage_saves=False,
) -> SpellApplicationResult:
    result = SpellApplicationResult()
    if damage_checkpoint is not None and damage_checkpoint.get('application'):
        from copy import deepcopy
        result = SpellApplicationResult(**deepcopy(damage_checkpoint['application']))
        if after_damage:
            await after_damage(damage_checkpoint, result)
        return result
    from services.combat_core_spell_service import core_spell_kind, apply_core_spell
    core_kind = core_spell_kind(spell_name, spell)
    if core_kind:
        return await apply_core_spell(db, kind=core_kind, caster_id=caster_id, spell_level=spell_level,
            enemies=enemies, target_ids=target_ids, session=session, combat=combat, destination=destination,
            spell_mod=spell_mod, spell_save_dc=spell_save_dc, resolved_saves=resolved_saves,
            use_bardic_inspiration=use_bardic_inspiration, bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id)
    bardic_spend_state: dict[str, Any] | None = {"spent": False} if use_bardic_inspiration else None
    from services.combat_control_rules_service import spell_control_rule
    control_rule = spell_control_rule(spell)

    if is_aoe or (control_rule and len(target_ids) > 1):
        if spell_type == "damage":
            result.result_damage, result.dice_detail = resolve_spell_roll_amount(
                spell_type=spell_type,
                spell_name=spell_name,
                spell_level=spell_level,
                spell_mod=spell_mod,
                bonus_healing=bonus_healing,
                damage_values=damage_values,
                resolve_damage=resolve_damage,
                resolve_heal=resolve_heal,
            )
            save_ability = spell.get("save")
            half_on_save = spell_half_on_save(spell, default=True)
            damage_components = resolve_spell_damage_components(
                spell_name,
                spell,
                dice_detail=result.dice_detail,
                total_damage=result.result_damage,
            )

            for target_id in target_ids:
                save_result = await roll_spell_save(
                    db,
                    enemies,
                    target_id,
                    save_ability=save_ability,
                    spell_save_dc=spell_save_dc,
                    poison_save=spell.get('name_en') == 'Poison Spray',
                    caster_id=caster_id, combat=combat, session=session,
                    use_bardic_inspiration=use_bardic_inspiration,
                    bardic_inspiration_roll=bardic_inspiration_roll,
                    bardic_target_id=bardic_target_id,
                    bardic_spend_state=bardic_spend_state,
                    resolved_saves=resolved_saves,
                )
                target = next((enemy for enemy in enemies if enemy.get("id") == target_id), None)
                if target is None:
                    target = await db.get(Character, target_id)
                save_damage = resolve_save_damage(
                    result.result_damage,
                    save_result=save_result,
                    save_ability=save_ability,
                    half_on_save=half_on_save,
                    target=target,
                )
                save_components = apply_save_to_damage_components(
                    damage_components,
                    save_result=save_result,
                    save_ability=save_ability,
                    half_on_save=half_on_save,
                    target=target,
                )

                applied, concentration_log = await apply_spell_damage_to_target(
                    db,
                    session_id,
                    enemies,
                    target_id,
                    save_damage["damage"],
                    save_result=save_result,
                    spell_name=spell_name,
                    spell=spell,
                    damage_components=save_components,
                    session=session,
                    combat=combat,
                )
                if applied:
                    applied.update({
                        "base_damage": result.result_damage,
                        "evasion_applied": save_damage["evasion_applied"],
                        "evasion_failed_half": save_damage["evasion_failed_half"],
                    })
                    result.aoe_results.append(applied)
                if concentration_log:
                    result.concentration_logs.append(concentration_log)

            result.enemies_changed = True

        elif spell_applies_condition(spell_type, spell_name, spell):
            from services.combat_confusion_cast_service import is_confusion
            from services.combat_slow_cast_service import is_slow
            shared_time = bool(control_rule) or is_confusion(spell) or is_slow(spell)
            result.condition_name, save_ability = resolve_spell_condition(spell_name, spell)
            duration_rounds = resolve_spell_condition_duration(spell_name, spell)

            from services.spell_effect_identity_service import effect_identity_fields
            for target_id in target_ids:
                control_result = await apply_control_spell_to_target(
                    db,
                    enemies,
                    target_id,
                    session_id=session_id,
                    session=session,
                    combat=combat,
                    condition_name=result.condition_name,
                    **effect_identity_fields(spell_name, spell=spell),
                    save_ability=save_ability,
                    spell_save_dc=spell_save_dc,
                    duration_rounds=duration_rounds,
                    caster_id=caster_id,
                    spell_name=spell_name,
                    is_concentration=bool(spell.get("concentration")),
                    spell_level=spell_level,
                    use_bardic_inspiration=use_bardic_inspiration,
                    bardic_inspiration_roll=bardic_inspiration_roll,
                    bardic_target_id=bardic_target_id,
                    bardic_spend_state=bardic_spend_state,
                    resolved_saves=resolved_saves,
                    shared_time=shared_time,
                    defer_empty_concentration=bool(control_rule),
                )
                if result.save_detail is None and control_result.get("save_detail"):
                    result.save_detail = control_result["save_detail"]
                if control_result.get("target_state"):
                    target_state = control_result["target_state"]
                    if shared_time:
                        target_state = {**target_state, 'save': control_result['save_detail']}
                    result.aoe_results.append(target_state)
                if control_result.get("concentration_log"):
                    result.concentration_logs.append(control_result["concentration_log"])

            if control_rule and spell.get('concentration'):
                from services.combat_control_rules_service import end_empty_control_concentrations
                await end_empty_control_concentrations(db, session, {spell['name_en']},
                    enemies=enemies, caster_id=caster_id)
            result.enemies_changed = any(enemy["id"] in set(target_ids) for enemy in enemies)

        elif spell_type == "heal":
            result.result_heal, result.dice_detail = resolve_spell_roll_amount(
                spell_type=spell_type,
                spell_name=spell_name,
                spell_level=spell_level,
                spell_mod=spell_mod,
                bonus_healing=bonus_healing,
                damage_values=damage_values,
                resolve_damage=resolve_damage,
                resolve_heal=resolve_heal,
            )
            for target_id in target_ids:
                applied = await apply_spell_heal_to_target(db, target_id, result.result_heal)
                if applied:
                    result.aoe_results.append(applied)

        _assert_bardic_spell_save_spent(
            use_bardic_inspiration=use_bardic_inspiration,
            bardic_spend_state=bardic_spend_state,
        )
        return result

    target_id = target_ids[0] if target_ids else None
    if spell_type == "damage" and target_id:
        from services.combat_magic_missile_service import is_magic_missile, shield_blocks_magic_missile, blocked_missile_result
        if is_magic_missile(spell_name, spell):
            target = next((enemy for enemy in enemies if str(enemy.get('id')) == str(target_id)), None)
            if target is None:
                target = await db.get(Character, target_id)
            if shield_blocks_magic_missile(spell_name, spell, target):
                result.target_state, result.dice_detail = blocked_missile_result(target)
                result.target_new_hp = result.target_state['new_hp']
                return result
        if attack_hit is False:
            result.dice_detail = {
                "attack_roll": attack_roll or {},
                "hit": False,
                "is_crit": False,
                "total": 0,
            }
            _assert_bardic_spell_save_spent(
                use_bardic_inspiration=use_bardic_inspiration,
                bardic_spend_state=bardic_spend_state,
            )
            return result
        if damage_checkpoint and damage_checkpoint.get('rolled'):
            from copy import deepcopy
            result.result_damage = damage_checkpoint['raw_damage']
            result.dice_detail = deepcopy(damage_checkpoint['dice_detail'])
            save_damage = deepcopy(damage_checkpoint['save_damage'])
            save_result = deepcopy(damage_checkpoint['save_result'])
            save_components = deepcopy(damage_checkpoint['components'])
        else:
            result.result_damage, result.dice_detail = resolve_spell_roll_amount(
                spell_type=spell_type,
                spell_name=spell_name,
                spell_level=spell_level,
                spell_mod=spell_mod,
                bonus_healing=bonus_healing,
                damage_values=damage_values,
                is_crit=is_crit,
                resolve_damage=resolve_damage,
                resolve_heal=resolve_heal,
            )
            from services.combat_feinting_service import feint_damage
            maneuver_damage = feint_damage(attack_roll)
            if maneuver_damage:
                result.result_damage += maneuver_damage['total']
                result.dice_detail['maneuver_damage'] = maneuver_damage
                result.dice_detail['total'] = result.result_damage
            if attack_roll is not None:
                result.dice_detail["attack_roll"] = attack_roll
                result.dice_detail["is_crit"] = bool(is_crit)
            save_ability = spell.get("save")
            save_result = await roll_spell_save(
                db,
                enemies,
                target_id,
                save_ability=save_ability,
                spell_save_dc=spell_save_dc,
                poison_save=spell.get('name_en') == 'Poison Spray',
                caster_id=caster_id, combat=combat, session=session,
                use_bardic_inspiration=use_bardic_inspiration,
                bardic_inspiration_roll=bardic_inspiration_roll,
                bardic_target_id=bardic_target_id,
                bardic_spend_state=bardic_spend_state,
                resolved_saves=resolved_saves,
            )
            target = next((enemy for enemy in enemies if enemy.get("id") == target_id), None)
            if target is None:
                target = await db.get(Character, target_id)
            save_damage = resolve_save_damage(
                result.result_damage,
                save_result=save_result,
                save_ability=save_ability,
                half_on_save=spell_half_on_save(spell, default=False),
                target=target,
            )
            damage_components = resolve_spell_damage_components(
                spell_name,
                spell,
                dice_detail=result.dice_detail,
                total_damage=result.result_damage,
            )
            if target is not None and attack_hit is True:
                from services.combat_spell_hit_rider_service import add_spell_hit_riders
                caster = next((enemy for enemy in enemies if caster_id and str(enemy.get('id')) == str(caster_id)), None)
                if caster is None and caster_id:
                    caster = await db.get(Character, caster_id)
                result.result_damage, result.dice_detail, damage_components = add_spell_hit_riders(
                    caster=caster, combat=combat, spell_name=spell_name, spell=spell, attack_roll=attack_roll,
                    damage=result.result_damage, dice_detail=result.dice_detail, components=damage_components)
                # An attack spell has no damage save; retain the complete hit total.
                if result.dice_detail.get('absorb_elements'):
                    save_damage['damage'] = result.result_damage
            save_components = apply_save_to_damage_components(
                damage_components,
                save_result=save_result,
                save_ability=save_ability,
                half_on_save=spell_half_on_save(spell, default=False),
                target=target,
            )
            if damage_checkpoint is not None:
                from copy import deepcopy
                damage_checkpoint.update(rolled=True, raw_damage=result.result_damage,
                    dice_detail=deepcopy(result.dice_detail), save_damage=deepcopy(save_damage),
                    save_result=deepcopy(save_result), components=deepcopy(save_components),
                    raw_components=deepcopy(damage_components), save_ability=save_ability,
                    half_on_save=spell_half_on_save(spell, default=False))
        # Shocking Grasp prevents reactions on a confirmed hit, before a Ready
        # release opens its damage-defense window. Shield has already resolved.
        # The saved checkpoint owns idempotency even if the effect later ends.
        if (attack_hit is True and combat is not None and session is not None
                and not (damage_checkpoint or {}).get('shocking_grasp_hit_applied')):
            from uuid import uuid4
            from services.combat_shocking_grasp_service import apply_shocking_grasp_hit
            hit_id = str(uuid4()) if damage_checkpoint is not None else None
            grasp_state = await apply_shocking_grasp_hit(
                db, session=session, combat=combat, target_id=target_id,
                enemies=enemies, caster_id=caster_id, spell_name=spell_name, spell=spell,
                hit_instance_id=hit_id)
            if grasp_state and damage_checkpoint is not None:
                damage_checkpoint.update(shocking_grasp_hit_applied=True,
                    shocking_grasp_hit_instance_id=hit_id)
        damage_resolution = None
        if damage_checkpoint is not None:
            if before_damage and not damage_checkpoint.get('resolved') and save_damage['damage'] > 0:
                await before_damage(damage_checkpoint)
            if damage_checkpoint.get('enemy_absorb_effect'):
                # The enemy's paid defense updates the authoritative roster.
                enemies[:] = (session.game_state or {}).get('enemies', enemies)
            if damage_checkpoint.get('resolved'):
                from services.combat_spell_damage_choice_service import resolve_selected_spell_damage
                target = await db.get(Character, target_id)
                effect = damage_checkpoint['reaction_effect']
                damage_resolution = resolve_selected_spell_damage(target, damage_checkpoint)
                result.dice_detail['damage_reaction'] = {
                    'type': damage_checkpoint['reaction_type'], **effect}
        applied, concentration_log = await apply_spell_damage_to_target(
            db,
            session_id,
            enemies,
            target_id,
            save_damage["damage"],
            save_result=save_result,
            is_critical=bool(is_crit and attack_hit),
            spell_name=spell_name,
            spell=spell,
            damage_components=save_components,
            session=session,
            combat=combat,
            damage_resolution=damage_resolution,
            defer_concentration=defer_concentration or after_damage is not None,
            defer_enemy_concentration=defer_enemy_concentration,
            control_damage_checkpoint=(damage_checkpoint
                if defer_control_damage_save or defer_automatic_control_damage_saves else None),
            defer_automatic_control_damage_saves=defer_automatic_control_damage_saves,
        )
        if applied:
            if attack_hit is True and combat is not None and session is not None:
                from services.ray_of_frost_service import apply_ray_of_frost_hit
                frost_state = await apply_ray_of_frost_hit(
                    db, session=session, combat=combat, target_id=target_id,
                    enemies=enemies, caster_id=caster_id, spell_name=spell_name, spell=spell)
                if frost_state:
                    applied.update(frost_state)
                from services.combat_chill_touch_service import apply_chill_touch_hit
                chill_state = await apply_chill_touch_hit(
                    db, session=session, combat=combat, target_id=target_id,
                    enemies=enemies, caster_id=caster_id, spell_name=spell_name, spell=spell)
                if chill_state:
                    applied.update(chill_state)
            applied.update({
                "base_damage": result.result_damage,
                "evasion_applied": save_damage["evasion_applied"],
                "evasion_failed_half": save_damage["evasion_failed_half"],
            })
            if damage_checkpoint is not None:
                target_character = await db.get(Character, target_id)
                if target_character:
                    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
                    applied.update(spell_slots=dict(target_character.spell_slots or {}),
                        temporary_hp=get_temporary_hp(target_character),
                        wild_shape_hp=get_wild_shape_hp(target_character))
            result.target_new_hp = applied["new_hp"]
            result.target_state = applied
            result.enemies_changed = applied["target_id"] in {enemy.get("id") for enemy in enemies}
        if concentration_log:
            result.concentration_logs.append(concentration_log)
        if after_damage and applied and (not result.enemies_changed or defer_enemy_concentration):
            from copy import deepcopy
            damage_checkpoint['application'] = {key: deepcopy(getattr(result, key)) for key in (
                'result_damage', 'dice_detail', 'target_state', 'target_new_hp', 'enemies_changed')}
            await after_damage(damage_checkpoint, result)

    elif spell_type == "heal" and target_id:
        result.result_heal, result.dice_detail = resolve_spell_roll_amount(
            spell_type=spell_type,
            spell_name=spell_name,
            spell_level=spell_level,
            spell_mod=spell_mod,
            bonus_healing=bonus_healing,
            damage_values=damage_values,
            resolve_damage=resolve_damage,
            resolve_heal=resolve_heal,
        )
        from services.combat_core_spell_service import is_cure_wounds
        from services.metamagic_service import TWINNED_CURE_WOUNDS
        if spell.get(TWINNED_CURE_WOUNDS):
            result.target_results = await apply_twinned_healing(db, target_ids, result.result_heal, enemies)
            applied = next(target for target in result.target_results if target['target_id'] == target_id)
            result.enemies_changed = any(str(enemy.get('id')) in target_ids for enemy in enemies)
            result.dice_detail['mechanical_summary'] = '孪生治疗的两个目标已结算。'
        else:
            target_enemy = next((enemy for enemy in enemies if str(enemy.get('id')) == str(target_id)), None) if is_cure_wounds(spell) else None
            if target_enemy is not None:
                from services.combat_ai_spell_effect_service import apply_enemy_healing, enemy_heal_target_state
                apply_enemy_healing(target_enemy, result.result_heal)
                applied = enemy_heal_target_state(target_enemy)
                result.enemies_changed = True
            else:
                applied = await apply_spell_heal_to_target(db, target_id, result.result_heal)
        if applied:
            result.target_new_hp = applied['new_hp']
            result.target_state = applied

    elif spell_type == "utility" and target_id and is_armor_of_agathys(spell_name, spell):
        if temporary_hp_decision:
            from services.combat_temporary_hp_choice_service import apply_temporary_hp_choice
            applied = apply_temporary_hp_choice(await db.get(Character, target_id), temporary_hp_decision)
        else:
            applied = await apply_armor_of_agathys_to_target(
                db, target_id, spell_name=spell_name, spell=spell, spell_level=spell_level)
        if applied:
            result.target_new_hp = applied["new_hp"]
            result.target_state = applied

    elif spell_type == "utility" and target_id and get_resurrection_spell_config(spell_name, spell):
        applied = await apply_resurrection_spell_to_target(db, target_id, spell_name, spell)
        if applied:
            result.resurrection_results.append(applied)
            result.target_new_hp = applied["new_hp"]
            result.target_state = applied

    elif target_id and spell_applies_condition(spell_type, spell_name, spell):
        from services.spell_effect_identity_service import effect_identity_fields
        result.condition_name, save_ability = resolve_spell_condition(spell_name, spell)
        duration_rounds = resolve_spell_condition_duration(spell_name, spell)
        control_result = await apply_control_spell_to_target(
            db,
            enemies,
            target_id,
            session_id=session_id,
            session=session,
            combat=combat,
            condition_name=result.condition_name,
            **effect_identity_fields(spell_name, spell=spell),
            save_ability=save_ability,
            spell_save_dc=spell_save_dc,
            duration_rounds=duration_rounds,
            caster_id=caster_id,
            spell_name=spell_name,
            is_concentration=bool(spell.get("concentration")),
            spell_level=spell_level,
            use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id,
            bardic_spend_state=bardic_spend_state,
            resolved_saves=resolved_saves,
        )
        result.save_detail = control_result["save_detail"]
        result.target_state = control_result.get("target_state")
        if control_result.get("concentration_log"):
            result.concentration_logs.append(control_result["concentration_log"])
        result.enemies_changed = bool(control_result['applied']
            or (result.save_detail or {}).get('indomitable')
            or (result.save_detail or {}).get('legendary_resistance_used')) and any(
            enemy["id"] == target_id for enemy in enemies
        )

    _assert_bardic_spell_save_spent(
        use_bardic_inspiration=use_bardic_inspiration,
        bardic_spend_state=bardic_spend_state,
    )
    return result
