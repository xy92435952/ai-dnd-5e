"""Temporary HP and Armor of Agathys helpers for combat rules."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.concentration_identity_service import public_class_resources
from services.combat_resistance_service import resolve_typed_damage_resistance
from services.dnd_rules import (
    apply_character_damage,
    get_life_state,
    get_temporary_hp,
    get_wild_shape_hp,
    grant_temporary_hp,
)

ARMOR_OF_AGATHYS_NAMES = {"armor of agathys", "寒甲"}


def is_armor_of_agathys(spell_name: str | None, spell: dict[str, Any] | None = None) -> bool:
    """Return whether spell data names Armor of Agathys."""
    names = [spell_name]
    if spell:
        names.extend([spell.get("name"), spell.get("name_en")])
    return any(str(name or "").strip().lower() in ARMOR_OF_AGATHYS_NAMES for name in names)


def apply_generic_temporary_hp_to_character(
    character: Character,
    *,
    amount: int,
    source: str,
) -> dict[str, Any]:
    """Grant generic non-stacking temporary HP and return a compact target state."""
    summary = grant_temporary_hp(
        character,
        amount,
        source=source,
        replace_if_higher=True,
    )
    state = build_character_target_state(character)
    state.update({
        "temporary_hp_before": summary["temporary_hp_before"],
        "temporary_hp_after": summary["temporary_hp_after"],
        "temporary_hp_granted": summary["temporary_hp_granted"],
        "temporary_hp_source": source,
        "reason": summary.get("reason"),
    })
    return state


def apply_armor_of_agathys_to_character(
    character: Character,
    *,
    spell_level: int,
    duration_rounds: int = 600,
    replace_if_higher: bool = True,
) -> dict[str, Any]:
    """Grant Armor of Agathys temp HP and track its retaliation damage."""
    level = max(1, int(spell_level or 1))
    amount = 5 * level
    before = get_temporary_hp(character)
    summary = grant_temporary_hp(
        character,
        amount,
        source="armor_of_agathys",
        replace_if_higher=replace_if_higher,
    )

    resources = dict(character.class_resources or {})
    if summary["applied"]:
        resources["armor_of_agathys_active"] = True
        resources["armor_of_agathys_damage"] = amount
        resources["armor_of_agathys_spell_level"] = level
        resources["temporary_hp_source"] = "armor_of_agathys"
        character.class_resources = resources

        conditions = list(character.conditions or [])
        if "armor_of_agathys" not in conditions:
            conditions.append("armor_of_agathys")
        character.conditions = conditions

        durations = dict(character.condition_durations or {})
        durations["armor_of_agathys"] = duration_rounds
        character.condition_durations = durations
    elif resources.get("temporary_hp_source") == "armor_of_agathys":
        conditions = list(character.conditions or [])
        if "armor_of_agathys" not in conditions:
            conditions.append("armor_of_agathys")
        character.conditions = conditions

    return {
        "target_id": character.id,
        "target_name": character.name,
        "temporary_hp_before": before,
        "temporary_hp_after": get_temporary_hp(character),
        "temporary_hp_granted": amount if summary["applied"] else 0,
        "armor_of_agathys_damage": resources.get("armor_of_agathys_damage", 0),
        "new_hp": character.hp_current,
        "hp_current": character.hp_current,
        "death_saves": character.death_saves,
        "conditions": character.conditions or [],
        "condition_durations": character.condition_durations or {},
        "class_resources": public_class_resources(character),
        "life_state": get_life_state(character),
        "reason": summary.get("reason"),
    }


def _active_armor_of_agathys_damage(character: Character) -> int:
    resources = dict(character.class_resources or {})
    if resources.get("temporary_hp_source") != "armor_of_agathys":
        return 0
    if get_temporary_hp(character) <= 0:
        return 0
    try:
        return max(0, int(resources.get("armor_of_agathys_damage") or 0))
    except (TypeError, ValueError):
        return 0


def get_armor_of_agathys_retaliation_damage(character: Character) -> int:
    """Return cold retaliation damage that should be locked in before applying a hit."""
    return _active_armor_of_agathys_damage(character)


def build_character_target_state(character: Character) -> dict[str, Any]:
    """Build the common character target_state shape used by combat endpoints."""
    state = {
        "target_id": character.id,
        "hp_current": character.hp_current,
        "new_hp": character.hp_current,
        "death_saves": getattr(character, "death_saves", None),
        "conditions": getattr(character, "conditions", None) or [],
        "life_state": get_life_state(character),
        "concentration": getattr(character, "concentration", None),
    }
    temporary_hp = get_temporary_hp(character)
    if temporary_hp:
        state["temporary_hp"] = temporary_hp
    wild_shape_hp = get_wild_shape_hp(character)
    if wild_shape_hp:
        state["wild_shape_hp"] = wild_shape_hp
    condition_durations = getattr(character, "condition_durations", None) or {}
    if condition_durations:
        state["condition_durations"] = condition_durations
    class_resources = public_class_resources(character)
    if class_resources:
        state["class_resources"] = class_resources
    return state


def apply_armor_of_agathys_retaliation_to_enemy(
    *,
    defender: Character,
    attacker_enemy: dict[str, Any] | None,
    enemies: list[dict[str, Any]],
    melee_hit: bool = True,
    retaliation_damage: int | None = None,
) -> dict[str, Any] | None:
    """Apply Armor of Agathys cold retaliation to an enemy that made a melee hit."""
    if not melee_hit or not attacker_enemy:
        return None

    locked_damage = retaliation_damage
    if locked_damage is None:
        locked_damage = _active_armor_of_agathys_damage(defender)
    if locked_damage <= 0:
        return None

    target_id = attacker_enemy.get("id")
    enemy = next((item for item in enemies if item.get("id") == target_id), attacker_enemy)
    final_damage = resolve_typed_damage_resistance(enemy, [
        {'damage_type': 'cold', 'damage': locked_damage, 'magical': True},
    ])['damage']
    from services.combat_enemy_damage_service import apply_enemy_hit_points
    injury = apply_enemy_hit_points(enemy, final_damage)

    return {
        "source": "armor_of_agathys",
        "defender_id": defender.id,
        "defender_name": defender.name,
        "target_id": enemy.get("id"),
        "target_name": enemy.get("name", "敌人"),
        "damage_type": "cold",
        "damage": final_damage,
        "damage_result": injury,
        "base_damage": locked_damage,
        "target_new_hp": enemy.get("hp_current", 0),
    }


async def apply_armor_of_agathys_retaliation_to_character(
    db,
    *,
    defender: Character,
    attacker_character_id: str | None,
    melee_hit: bool = True,
    retaliation_damage: int | None = None,
    session=None, combat=None, concentration_continuation=None,
    defer_defense=True,
) -> dict[str, Any] | None:
    """Apply Armor of Agathys retaliation to a Character attacker."""
    if not melee_hit or not attacker_character_id:
        return None

    locked_damage = retaliation_damage
    if locked_damage is None:
        locked_damage = _active_armor_of_agathys_damage(defender)
    if locked_damage <= 0:
        return None

    attacker = await db.get(Character, attacker_character_id)
    if not attacker:
        return None

    if session is not None:
        from api.deps import assert_character_in_session
        await assert_character_in_session(attacker, session, db)
    if defer_defense and (concentration_continuation or {}).get('source') == 'active_attack':
        from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
        incoming = capture_incoming_hit(attacker, attacker_id=defender.id, attacker_name=defender.name,
            attack_roll={'hit': True}, damage=locked_damage, damage_type='cold', is_ranged=False)
        incoming.update(is_attack=False, damage_source='armor_of_agathys',
            active_aftermath_owner_id=str(attacker.id),
            pending_attack_id=concentration_continuation['pending_attack_id'])
        if await offer_incoming_reaction(db, session, combat, attacker, incoming):
            return {'source': 'armor_of_agathys', 'defender_id': defender.id, 'defender_name': defender.name,
                'target_id': attacker.id, 'target_name': attacker.name, 'damage_type': 'cold',
                'base_damage': locked_damage, 'damage': None, 'awaiting_damage': True,
                'target_new_hp': attacker.hp_current, 'target_state': build_character_target_state(attacker),
                'concentration_check': None}
    from services.combat_resistance_service import apply_character_damage_resistance
    damage, _ = apply_character_damage_resistance(attacker, locked_damage, 'cold')
    damage_result = apply_character_damage(attacker, damage)
    check = None
    updates, ready_clear = [], None
    if concentration_continuation:
        from services.combat_concentration_service import do_concentration_check
        check = await do_concentration_check(attacker, damage, session.id, session=session, combat=combat,
            continuation={**concentration_continuation, 'damage_source_id': str(defender.id)})
        if check:
            db.add(check)
            if check.dice_result.get('broke'):
                from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
                from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
                updates = await clear_concentration_effects_for_caster(db, session, attacker.id,
                    spell_name=check.dice_result['spell_name'])
                ready_clear = await clear_ready_spell_for_lost_concentration(db, session, attacker,
                    concentration_spell_name=check.dice_result['spell_name'], reason='concentration_lost',
                    triggered_by=defender.id)
    from services.combat_control_damage_save_service import settle_control_damage_save
    damage_save = await settle_control_damage_save(db, session, attacker, damage, combat=combat)
    target_state = build_character_target_state(attacker)
    if damage_save:
        target_state['condition_damage_save'] = damage_save
    if updates:
        target_state['concentration_effect_updates'] = updates
    if ready_clear and ready_clear.ready_action_failed:
        target_state['ready_action_failed'] = ready_clear.ready_action_failed
    return {
        "source": "armor_of_agathys",
        "defender_id": defender.id,
        "defender_name": defender.name,
        "target_id": attacker.id,
        "target_name": attacker.name,
        "damage_type": "cold",
        "damage": (
            damage_result["damage_to_hp"]
            + damage_result["damage_to_temporary_hp"]
            + damage_result["damage_to_wild_shape_hp"]
        ),
        "base_damage": locked_damage,
        "target_new_hp": attacker.hp_current,
        "target_state": target_state,
        "concentration_check": check.dice_result if check else None,
        "awaiting_damage": False,
    }


def maybe_flag_character_resources(character: Character) -> None:
    """Mark JSON fields that Armor of Agathys and temp HP helpers may mutate."""
    for field in ("class_resources", "conditions", "condition_durations"):
        try:
            flag_modified(character, field)
        except Exception:
            pass
