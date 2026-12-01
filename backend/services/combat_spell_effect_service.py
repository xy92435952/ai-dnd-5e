from services.armor_proficiency_service import armor_roll_context
from services.dnd_rules import get_effective_derived
from services.spell_effect_identity_service import effect_identity_fields, effect_spell_name
from services.dnd_character_rules import normalize_condition
"""
services.combat_spell_effect_service — shared spell damage/healing effect helpers.
"""
import re
from copy import deepcopy
from typing import Any

from models import Character
from services.combat_concentration_service import do_concentration_check
from services.combat_concentration_service import break_concentration_if_incapacitated
from services.combat_concentration_effect_service import (
    clear_concentration_effects_for_caster,
    track_concentration_condition,
)
from services.combat_condition_immunity_service import is_condition_immune
from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
from services.combat_resistance_service import apply_character_damage_resistance, enemy_damage_resistances
from services.combat_service import CombatService
from services.combat_spell_damage_component_service import (
    normalize_damage_components,
    group_spell_damage_components,
    resolve_spell_damage_components,
)
from services.combat_spell_damage_type_service import resolve_spell_damage_type
from services.combat_spell_resolution_service import apply_frontend_dice_override
from services.combat_temporary_hp_service import (
    apply_armor_of_agathys_to_character,
    is_armor_of_agathys,
)
from services.bardic_inspiration_service import (
    apply_bardic_inspiration_to_saving_throw,
    spend_bardic_inspiration,
)
from services.dnd_rules import (
    apply_character_damage,
    apply_character_healing,
    apply_character_resurrection,
    get_effective_hp_max,
    get_life_state,
    is_dead,
    roll_saving_throw,
)

svc = CombatService()


RESURRECTION_SPELLS: dict[str, dict[str, int | None]] = {
    "Raise Dead": {"hp": 1},
    "复活死者": {"hp": 1},
    "Revivify": {"hp": 1},
    "回生术": {"hp": 1},
    "Resurrection": {"hp": None},
    "复生": {"hp": None},
}


SPELL_CONDITIONS: dict[str, tuple[str, str | None]] = {
    "Guidance": ("guided", None),
    "引导": ("guided", None),
    "Resistance": ("resistance", None),
    "抵抗": ("resistance", None),
    "Bless": ("blessed", None),
    "祝福": ("blessed", None),
    "Hold Person": ("paralyzed", "wis"),
    "定身术": ("paralyzed", "wis"),
    "Entangle": ("restrained", "str"),
    "纠缠术": ("restrained", "str"),
    "Web": ("restrained", "dex"),
    "蛛网": ("restrained", "dex"),
    "Sleep": ("unconscious", None),
    "睡眠术": ("unconscious", None),
    "Command": ("commanded", "wis"),
    "命令术": ("commanded", "wis"),
    "Faerie Fire": ("faerie_fire", "dex"),
    "妖火": ("faerie_fire", "dex"),
    "Blindness/Deafness": ("blinded", "con"),
    "目盲/耳聋": ("blinded", "con"),
    "Fear": ("frightened", "wis"),
    "恐惧术": ("frightened", "wis"),
    "Silence": ("silenced", None),
    "沉默术": ("silenced", None),
    "Hex": ("hexed", None),
    "妖术": ("hexed", None),
    "诡异诅咒": ("hexed", None),
    "Hunter's Mark": ("hunters_marked", None),
    "猎手印记": ("hunters_marked", None),
    "Divine Favor": ("divine_favor", None),
    "天界印记": ("divine_favor", None),
    "Bane": ("baned", "cha"),
    "灾祸术": ("baned", "cha"),
}


SPELL_CONDITION_DURATION_OVERRIDES: dict[str, int | None] = {
    "Guidance": 10,
    "引导": 10,
    "Resistance": 10,
    "抵抗": 10,
    "Bless": 10,
    "祝福": 10,
    "Command": 1,
    "命令术": 1,
    "Sleep": 10,
    "睡眠术": 10,
    "Hold Person": 10,
    "定身术": 10,
    "Entangle": 10,
    "纠缠术": 10,
    "Faerie Fire": 10,
    "妖火": 10,
    "Bane": 10,
    "灾祸术": 10,
    "Blindness/Deafness": 10,
    "目盲/耳聋": 10,
    "Fear": 10,
    "恐惧术": 10,
    "Web": 600,
    "蛛网": 600,
    "Silence": 100,
    "沉默术": 100,
    "Hex": 600,
    "妖术": 600,
    "诡异诅咒": 600,
    "Hunter's Mark": 600,
    "猎手印记": 600,
    "Divine Favor": 10,
    "天界印记": 10,
}


def _spell_lookup_names(spell_name: str, spell: dict[str, Any] | None = None) -> list[str]:
    names = [spell_name]
    if spell:
        for key in ("name", "name_en"):
            value = spell.get(key)
            if value and value not in names:
                names.append(value)
    return names


def spell_applies_condition(spell_type: str | None, spell_name: str, spell: dict[str, Any] | None) -> bool:
    """Return whether this spell should write a combat condition to targets."""
    if spell_type == "control":
        return True
    if spell and spell.get("condition"):
        return True
    return any(name in SPELL_CONDITIONS for name in _spell_lookup_names(spell_name, spell))


def resolve_spell_condition_duration(
    spell_name: str,
    spell: dict[str, Any] | None,
    *,
    default_rounds: int | None = None,
) -> int | None:
    """Return combat-round duration for a spell-applied condition."""
    if spell and spell.get('_metamagic_duration'):
        return int(spell['_metamagic_duration'])
    for name in _spell_lookup_names(spell_name, spell):
        if name in SPELL_CONDITION_DURATION_OVERRIDES:
            return SPELL_CONDITION_DURATION_OVERRIDES[name]

    if not spell:
        return default_rounds

    explicit = spell.get("duration_rounds")
    if explicit is not None:
        try:
            return max(1, int(explicit))
        except (TypeError, ValueError):
            return default_rounds

    desc = str(spell.get("desc") or "")
    if "1分钟" in desc or "1 分钟" in desc:
        return 10
    if "10分钟" in desc or "10 分钟" in desc:
        return 100
    if "1小时" in desc or "1 小时" in desc:
        return 600
    match = re.search(r"(\d+)\s*分钟", desc)
    if match:
        return max(1, int(match.group(1)) * 10)
    match = re.search(r"(\d+)\s*小时", desc)
    if match:
        return max(1, int(match.group(1)) * 600)

    if spell.get("concentration"):
        return default_rounds if default_rounds is not None else 10
    return default_rounds


def _apply_condition_to_enemy(
    enemy: dict[str, Any],
    condition_name: str,
    duration_rounds: int | None,
    *,
    caster_id: str | None = None,
    spell_name: str | None = None,
    is_concentration: bool = False,
    spell_level: int | None = None,
    spell_identity=None,
    condition_metadata: dict[str, Any] | None = None,
    source_control_save: dict[str, Any] | None = None,
    shared_time: bool = False,
) -> None:
    conditions = list(enemy.get("conditions", []))
    condition_preexisting = any(normalize_condition(value) == normalize_condition(condition_name) for value in conditions)
    durations = dict(enemy.get("condition_durations", {}))
    had_previous_duration = condition_name in durations
    previous_duration = durations.get(condition_name)
    if condition_name not in conditions:
        conditions.append(condition_name)
    enemy["conditions"] = conditions
    if duration_rounds is not None or condition_metadata:
        durations[condition_name] = ({'duration_rounds': duration_rounds, 'source_id': str(caster_id),
            'spell_name': spell_name, 'spell_level': spell_level, **effect_identity_fields(spell_name, pin=spell_identity)}
            if caster_id and spell_name and spell_level is not None else duration_rounds)
        if condition_metadata:
            durations[condition_name] = {**(durations[condition_name] if isinstance(durations[condition_name], dict) else {}),
                **deepcopy(condition_metadata), **({'duration_rounds': duration_rounds} if duration_rounds is not None else {})}
        enemy["condition_durations"] = durations
    if caster_id and spell_name:
        track_concentration_condition(
            enemy,
            condition_name,
            caster_id=caster_id,
            spell_name=spell_name,
            condition_preexisting=condition_preexisting,
            previous_duration=previous_duration,
            had_previous_duration=had_previous_duration,
            spell_level=spell_level,
            source_type='concentration' if is_concentration else 'spell',
            spell_identity=spell_identity,
            duration_value=durations.get(condition_name) if duration_rounds is not None or condition_metadata else None,
            source_control_save=source_control_save,
            shared_time=shared_time,
        )


def _apply_condition_to_character(
    character,
    condition_name: str,
    duration_rounds: int | None,
    *,
    caster_id: str | None = None,
    spell_name: str | None = None,
    is_concentration: bool = False,
    spell_level: int | None = None,
    spell_identity=None,
    condition_metadata: dict[str, Any] | None = None,
    source_control_save: dict[str, Any] | None = None,
    shared_time: bool = False,
) -> None:
    conditions = list(character.conditions or [])
    condition_preexisting = any(normalize_condition(value) == normalize_condition(condition_name) for value in conditions)
    durations = dict(character.condition_durations or {})
    had_previous_duration = condition_name in durations
    previous_duration = durations.get(condition_name)
    if condition_name not in conditions:
        conditions.append(condition_name)
    character.conditions = conditions
    if duration_rounds is not None or condition_metadata:
        durations[condition_name] = ({'duration_rounds': duration_rounds, 'source_id': str(caster_id),
            'spell_name': spell_name, 'spell_level': spell_level, **effect_identity_fields(spell_name, pin=spell_identity)}
            if caster_id and spell_name and spell_level is not None else duration_rounds)
        if condition_metadata:
            durations[condition_name] = {**(durations[condition_name] if isinstance(durations[condition_name], dict) else {}),
                **deepcopy(condition_metadata), **({'duration_rounds': duration_rounds} if duration_rounds is not None else {})}
        character.condition_durations = durations
    if caster_id and spell_name:
        track_concentration_condition(
            character,
            condition_name,
            caster_id=caster_id,
            spell_name=spell_name,
            condition_preexisting=condition_preexisting,
            previous_duration=previous_duration,
            had_previous_duration=had_previous_duration,
            spell_level=spell_level,
            source_type='concentration' if is_concentration else 'spell',
            spell_identity=spell_identity,
            duration_value=durations.get(condition_name) if duration_rounds is not None or condition_metadata else None,
            source_control_save=source_control_save,
            shared_time=shared_time,
        )


def _is_guiding_bolt(spell_name: str | None) -> bool:
    return str(spell_name or "").strip().lower() in {"guiding bolt", "神力打击"}


def _apply_enemy_damage_components(
    enemy: dict[str, Any],
    components: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for component in group_spell_damage_components(components):
        base_damage = component["damage"]
        damage_type = component.get("damage_type")
        applied_damage = base_damage
        if damage_type:
            applied_damage = svc.apply_damage_with_resistance(
                base_damage,
                damage_type,
                enemy_damage_resistances(enemy),
                enemy.get("immunities", []),
                enemy.get("vulnerabilities", []),
            )
        results.append({
            **component,
            "damage_before_resistance": base_damage,
            "damage": applied_damage,
            "resistance_applied": applied_damage != base_damage,
        })
    return results


def _apply_character_damage_components(
    character,
    components: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for component in group_spell_damage_components(components):
        base_damage = component["damage"]
        damage_type = component.get("damage_type")
        if damage_type:
            applied_damage, resistance_applied = apply_character_damage_resistance(
                character,
                base_damage,
                damage_type,
                magical=True,
            )
        else:
            applied_damage = base_damage
            resistance_applied = False
        results.append({
            **component,
            "damage_before_resistance": base_damage,
            "damage": applied_damage,
            "resistance_applied": resistance_applied,
        })
    return results


def resolve_spell_condition(spell_name: str, spell: dict[str, Any]) -> tuple[str, str | None]:
    """Return the condition and saving throw ability for a control/utility spell."""
    if spell.get("condition"):
        return spell["condition"], spell.get("save")
    explicit_save = spell.get("save") if "save" in spell else None
    for name in _spell_lookup_names(spell_name, spell):
        if name in SPELL_CONDITIONS:
            condition, mapped_save = SPELL_CONDITIONS[name]
            return condition, explicit_save if "save" in spell else mapped_save
    return "affected", spell.get("save")


def get_resurrection_spell_config(spell_name: str, spell: dict[str, Any] | None = None) -> dict[str, int | None] | None:
    """Return resurrection settings for utility spells that revive dead characters."""
    config = RESURRECTION_SPELLS.get(spell_name)
    if config:
        return config
    name_en = spell.get("name_en") if spell else None
    return RESURRECTION_SPELLS.get(name_en)


async def roll_spell_save(
    db,
    enemies: list[dict[str, Any]],
    target_id: str,
    *,
    save_ability: str | None,
    spell_save_dc: int,
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    bardic_target_id: str | None = None,
    bardic_spend_state: dict[str, Any] | None = None,
    d20_roller=None,
    caster_id=None,
    combat=None,
    session=None,
    allow_auto_indomitable=True,
    allow_legendary_resistance=True,
    resolved_saves=None,
    save_cover_bonus=0,
    poison_save=False,
    shatter_inorganic=False,
    additional_disadvantage=None,
):
    """Roll a per-target spell save result, or return None for spells without saves."""
    if not save_ability:
        return None
    if resolved_saves is not None:
        from copy import deepcopy
        if str(target_id) not in resolved_saves:
            from fastapi import HTTPException
            raise HTTPException(409, '待处理法术缺少已保存的目标豁免，请刷新。')
        saved = deepcopy(resolved_saves[str(target_id)])
        if bardic_spend_state is not None and (saved.get('bardic_inspiration') or {}).get('spent'):
            bardic_spend_state['spent'] = True
        return saved

    target_enemy = next((enemy for enemy in enemies if enemy.get("id") == target_id), None)
    target_character = None if target_enemy else await db.get(Character, target_id)
    from services.eldritch_knight_service import consume_eldritch_strike
    caster = next((enemy for enemy in enemies if str(enemy.get('id')) == str(caster_id)), None) if caster_id else None
    if caster is None and caster_id:
        caster = await db.get(Character, caster_id)
    strike = consume_eldritch_strike(caster, combat, target_id) if target_enemy or target_character else False
    roll_options = {'d20_roller': d20_roller} if d20_roller else {}
    from services.poison_save_advantage_service import poison_save_advantage_sources
    poison_sources = poison_save_advantage_sources(target_enemy or target_character) if poison_save else []
    if poison_sources:
        roll_options['advantage'] = True
    if strike or shatter_inorganic or additional_disadvantage:
        roll_options['disadvantage'] = True
    def describe(detail):
        if poison_sources:
            detail['poison_save_advantage_sources'] = list(poison_sources)
        if save_ability == 'dex' and save_cover_bonus:
            detail['cover_bonus'] = save_cover_bonus
            detail['total'] += save_cover_bonus
            detail['success'] = not detail.get('auto_fail') and detail['total'] >= spell_save_dc
        if strike:
            detail['eldritch_strike'] = True
            detail['condition_disadvantage_reasons'] = [*detail.get('condition_disadvantage_reasons', []), 'eldritch_strike']
        if shatter_inorganic:
            detail['condition_disadvantage_reasons'] = [*detail.get('condition_disadvantage_reasons', []), 'shatter_inorganic']
        if additional_disadvantage:
            detail['condition_disadvantage_reasons'] = [*detail.get('condition_disadvantage_reasons', []), additional_disadvantage]
        return detail
    if target_enemy:
        save_detail = describe(roll_saving_throw(target_enemy, save_ability, spell_save_dc, **roll_options))
        if allow_auto_indomitable:
            from services.indomitable_service import maybe_auto_reroll_save
            save_detail = maybe_auto_reroll_save(target_enemy, save_detail, is_enemy=True, roller=d20_roller)
        return maybe_use_legendary_resistance(
            target_enemy,
            save_detail,
            reason="spell_save",
        ) if allow_legendary_resistance else save_detail
    if target_character:
        save_detail = roll_saving_throw(
            {
                **armor_roll_context(target_character),
                "derived": get_effective_derived(target_character),
                "conditions": target_character.conditions or [],
                "condition_durations": target_character.condition_durations or {},
            },
            save_ability,
            spell_save_dc,
            **roll_options,
        )
        save_detail = describe(save_detail)
        save_detail = _apply_bardic_to_spell_save_if_requested(
            target_character,
            target_id,
            save_detail,
            spell_save_dc=spell_save_dc,
            use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id,
            bardic_spend_state=bardic_spend_state,
        )
        if allow_auto_indomitable:
            from services.indomitable_service import maybe_auto_reroll_save
            save_detail = maybe_auto_reroll_save(target_character, save_detail, session=session, roller=d20_roller)
        return save_detail
    return roll_saving_throw({}, save_ability, spell_save_dc)


def _apply_bardic_to_spell_save_if_requested(
    target_character: Character,
    target_id: str,
    save_detail: dict[str, Any],
    *,
    spell_save_dc: int,
    use_bardic_inspiration: bool,
    bardic_inspiration_roll: int | None,
    bardic_target_id: str | None,
    bardic_spend_state: dict[str, Any] | None,
) -> dict[str, Any]:
    if not use_bardic_inspiration:
        return save_detail
    if bardic_spend_state is not None and bardic_spend_state.get("spent"):
        return save_detail
    if bardic_target_id is not None and str(bardic_target_id) != str(target_id):
        return save_detail

    bardic_inspiration = spend_bardic_inspiration(
        target_character,
        bardic_roll=bardic_inspiration_roll,
        context="spell_save",
    )
    updated = apply_bardic_inspiration_to_saving_throw(
        save_detail,
        bardic_inspiration=bardic_inspiration,
        dc=spell_save_dc,
    )
    if bardic_spend_state is not None:
        bardic_spend_state["spent"] = True
        bardic_spend_state["target_id"] = str(target_id)
        bardic_spend_state["bardic_inspiration"] = updated.get("bardic_inspiration")
    return updated


async def apply_spell_damage_to_target(
    db,
    session_id: str,
    enemies: list[dict[str, Any]],
    target_id: str,
    damage: int,
    *,
    save_result=None,
    is_critical: bool = False,
    spell_name: str | None = None,
    spell: dict[str, Any] | None = None,
    damage_components: list[dict[str, Any]] | None = None,
    session=None,
    combat=None,
    damage_resolution=None,
    defer_concentration=False,
    defer_enemy_concentration=False,
    control_damage_checkpoint=None,
):
    """Apply spell damage to an enemy dict or Character and return response result plus conc log."""
    damage_type = resolve_spell_damage_type(spell_name, spell)
    provided_components = normalize_damage_components(damage_components)
    damage_before_resistance = (
        sum(component["damage"] for component in provided_components)
        if provided_components
        else max(0, int(damage or 0))
    )
    resolved_components = provided_components or resolve_spell_damage_components(
        spell_name,
        spell,
        total_damage=damage_before_resistance,
    )
    target_enemy = next((enemy for enemy in enemies if enemy.get("id") == target_id), None)
    if target_enemy:
        applied_damage = damage_before_resistance
        resistance_applied = False
        component_results = _apply_enemy_damage_components(target_enemy, resolved_components)
        if component_results:
            applied_damage = sum(component["damage"] for component in component_results)
            resistance_applied = any(
                component.get("resistance_applied") for component in component_results
            )
        elif damage_type:
            applied_damage = svc.apply_damage_with_resistance(
                damage_before_resistance,
                damage_type,
                enemy_damage_resistances(target_enemy),
                target_enemy.get("immunities", []),
                target_enemy.get("vulnerabilities", []),
            )
            resistance_applied = applied_damage != damage_before_resistance
        from services.combat_enemy_damage_service import apply_enemy_injury
        injury = await apply_enemy_injury(db, session=session, session_id=session_id,
            enemy=target_enemy, enemies=enemies, damage=applied_damage, combat=combat,
            defer_concentration=defer_enemy_concentration)
        if _is_guiding_bolt(spell_name):
            _apply_condition_to_enemy(target_enemy, "guiding_bolt", 1)
        result = {
            **injury['target_state'],
            "target_id": target_id,
            "target_name": target_enemy.get("name", "敌人"),
            "damage": applied_damage,
            "new_hp": target_enemy["hp_current"],
            "conditions": target_enemy.get("conditions", []),
            "condition_durations": target_enemy.get("condition_durations", {}),
            "save": save_result,
        }
        if damage_type:
            result.update({
                "damage_before_resistance": damage_before_resistance,
                "damage_type": damage_type,
                "resistance_applied": resistance_applied,
            })
        if component_results:
            result["damage_components"] = component_results
        if defer_enemy_concentration:
            result['damage_result'] = deepcopy(injury['damage_result'])
        return result, injury['concentration_log']

    target_character = await db.get(Character, target_id)
    if not target_character:
        return None, None

    applied_damage = damage_before_resistance
    resistance_applied = False
    component_results = _apply_character_damage_components(target_character, resolved_components)
    if component_results:
        applied_damage = sum(component["damage"] for component in component_results)
        resistance_applied = any(component.get("resistance_applied") for component in component_results)
    elif damage_type:
        applied_damage, resistance_applied = apply_character_damage_resistance(
            target_character,
            damage_before_resistance,
            damage_type,
            magical=True,
        )
    if damage_resolution is not None:
        # This hit already passed the shared reaction/resistance ordering.
        applied_damage = damage_resolution['damage']
        damage_before_resistance = damage_resolution['raw_damage']
        resistance_applied = damage_resolution['resistance_applied']
        component_results = [dict(item, damage=item['damage_after_resistance'])
            for item in damage_resolution['components']]
    damage_result = apply_character_damage(target_character, applied_damage, is_critical=is_critical)
    concentration_log = None if defer_concentration else await do_concentration_check(target_character, applied_damage, session_id)
    if (
        session is not None
        and concentration_log
        and concentration_log.dice_result
        and concentration_log.dice_result.get("broke")
    ):
        await clear_concentration_effects_for_caster(
            db,
            session,
            target_character.id,
            spell_name=concentration_log.dice_result.get("spell_name"),
        )
    if _is_guiding_bolt(spell_name):
        _apply_condition_to_character(target_character, "guiding_bolt", 1)
    from services.combat_control_damage_save_service import settle_control_damage_save
    damage_save = None
    if control_damage_checkpoint is not None:
        from services.combat_control_damage_choice_service import capture_control_damage_choice
        if captured := capture_control_damage_choice(session, target_character, applied_damage):
            control_damage_checkpoint['control_save_pending'] = captured
    if not (control_damage_checkpoint or {}).get('control_save_pending'):
        damage_save = await settle_control_damage_save(db, session, target_character, applied_damage,
            combat=combat, enemies=enemies)
    result = {
        "target_id": target_id,
        "target_name": target_character.name,
        "damage": applied_damage,
        "new_hp": damage_result["hp_after"],
        "hp_current": damage_result["hp_after"],
        "death_saves": damage_result["death_saves"],
        "conditions": target_character.conditions or damage_result["conditions"],
        "condition_durations": target_character.condition_durations or {},
        "life_state": get_life_state(target_character),
        "concentration": target_character.concentration,
        "class_resources": target_character.class_resources or {},
        "save": save_result,
    }
    if damage_save:
        result['condition_damage_save'] = damage_save
    if damage_type:
        result.update({
            "damage_before_resistance": damage_before_resistance,
            "damage_type": damage_type,
            "resistance_applied": resistance_applied,
        })
    if component_results:
        result["damage_components"] = component_results
    return result, concentration_log


async def apply_spell_heal_to_target(db, target_id: str, heal: int, *, report_restored=False):
    """Apply spell healing to a Character and return response result."""
    target_character = await db.get(Character, target_id)
    if not target_character:
        return None

    heal_result = apply_character_healing(target_character, heal)
    if report_restored:
        before = heal_result.get('wild_shape_hp_before', heal_result['hp_before'])
        after = heal_result.get('wild_shape_hp_after', heal_result['hp_after'])
        heal = max(0, after - before)
    return {
        "target_id": target_id,
        "target_name": target_character.name,
        "heal": 0 if heal_result.get('healing_blocked') else heal,
        **({'healing_blocked': heal_result['healing_blocked']} if heal_result.get('healing_blocked') else {}),
        "new_hp": heal_result["hp_after"],
        "hp_current": heal_result["hp_after"],
        "revived": heal_result["revived"],
        "death_saves": heal_result["death_saves"],
        "conditions": heal_result["conditions"],
        "life_state": get_life_state(target_character),
    }


async def apply_resurrection_spell_to_target(db, target_id: str, spell_name: str, spell: dict[str, Any]):
    """Apply a resurrection utility spell to a dead Character."""
    target_character = await db.get(Character, target_id)
    if not target_character:
        return None

    config = get_resurrection_spell_config(spell_name, spell)
    if not config:
        return None
    hp_max = get_effective_hp_max(target_character)
    if not is_dead(target_character):
        return {
            "target_id": target_id,
            "target_name": target_character.name,
            "resurrected": False,
            "new_hp": target_character.hp_current,
            "hp_current": target_character.hp_current,
            "hp_max": hp_max,
            "death_saves": target_character.death_saves,
            "conditions": target_character.conditions or [],
            "life_state": get_life_state(target_character),
            "reason": "target_not_dead",
        }

    result = apply_character_resurrection(target_character, hp=config.get("hp"))
    return {
        "target_id": target_id,
        "target_name": target_character.name,
        "resurrected": True,
        "new_hp": result["hp_after"],
        "hp_current": result["hp_after"],
        "hp_max": hp_max,
        "death_saves": result["death_saves"],
        "conditions": result["conditions"],
        "life_state": get_life_state(target_character),
    }


async def apply_armor_of_agathys_to_target(
    db,
    target_id: str,
    *,
    spell_name: str,
    spell: dict[str, Any],
    spell_level: int,
):
    """Apply Armor of Agathys to a Character target."""
    if not is_armor_of_agathys(spell_name, spell):
        return None

    target_character = await db.get(Character, target_id)
    if not target_character:
        return None

    return apply_armor_of_agathys_to_character(
        target_character,
        spell_level=spell_level,
        duration_rounds=resolve_spell_condition_duration(
            spell_name,
            spell,
            default_rounds=600,
        ) or 600,
    )


async def apply_control_spell_to_target(
    db,
    enemies: list[dict[str, Any]],
    target_id: str,
    *,
    session_id: str,
    condition_name: str,
    save_ability: str | None,
    spell_save_dc: int,
    duration_rounds: int | None = None,
    caster_id: str | None = None,
    spell_name: str | None = None,
    is_concentration: bool = False,
    spell_level: int | None = None,
    use_bardic_inspiration: bool = False,
    bardic_inspiration_roll: int | None = None,
    bardic_target_id: str | None = None,
    bardic_spend_state: dict[str, Any] | None = None,
    d20_roller=None,
    session=None,
    combat=None,
    resolved_saves=None,
    spell_identity=None,
    shared_time: bool = False,
    defer_empty_concentration: bool = False,
    offboard_target: dict[str, Any] | None = None,
):
    """Resolve a control spell save and apply its condition if the target fails."""
    saved = False
    save_detail = None
    concentration_log = None

    target_enemy = offboard_target if offboard_target is not None else next(
        (enemy for enemy in enemies if enemy["id"] == target_id), None)
    target_character = None if target_enemy else await db.get(Character, target_id)

    from services.combat_control_rules_service import control_immunity, effect_control_rule
    from services.combat_core_spell_service import field, resolve_target
    from services.spell_effect_identity_service import same_effect_spell
    control_rule = effect_control_rule({'spell_name': spell_name, 'spell_identity': spell_identity},
        normalize_condition(condition_name))
    target = target_enemy if target_enemy is not None else target_character
    no_effect = False
    if control_rule:
        no_effect = bool(control_immunity(control_rule, target) if resolved_saves is None else
            (resolved_saves.get(str(target_id)) or {}).get('unaffected'))
        saved = no_effect
        shared_time = True

    # Save each cast's complete metadata before source selection. A later write
    # to the visible duration could overwrite a stronger, older source's DC.
    from services.combat_repeat_save_service import build_repeat_save_condition_metadata
    condition_metadata = build_repeat_save_condition_metadata(condition_name, save_ability=save_ability,
        spell_save_dc=spell_save_dc, caster_id=caster_id, spell_name=spell_name)
    if condition_metadata:
        condition_metadata.update(effect_identity_fields(spell_name, pin=spell_identity))
        if spell_level is not None:
            condition_metadata['spell_level'] = spell_level

    if save_ability and not saved:
        save_detail = await roll_spell_save(
            db,
            enemies if offboard_target is None else [*enemies, offboard_target],
            target_id,
            save_ability=save_ability,
            spell_save_dc=spell_save_dc,
            use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_inspiration_roll,
            bardic_target_id=bardic_target_id,
            bardic_spend_state=bardic_spend_state,
            d20_roller=d20_roller,
            caster_id=caster_id,
            combat=combat,
            session=session,
            allow_auto_indomitable=not is_condition_immune(target_enemy or target_character, condition_name),
            resolved_saves=resolved_saves,
        )
        saved = save_detail["success"]

    source_control_save = None
    if not saved and condition_metadata is None and save_detail:
        canonical = effect_spell_name({'spell_name': spell_name, **effect_identity_fields(spell_name, pin=spell_identity)})
        ability = str(save_detail.get('ability') or '').strip().lower()
        dc = save_detail.get('dc')
        if (canonical in {'Entangle', 'Web', 'Faerie Fire', 'Command'}
                and SPELL_CONDITIONS[canonical] == (normalize_condition(condition_name), ability)
                and type(dc) is int and dc > 0):
            # This is the actual initial save, not a new repeat-save rule. Keep
            # its comparison facts in the private source, outside public timers.
            source_control_save = {'version': 1, 'effect': 'ordinary_condition',
                'condition': normalize_condition(condition_name), 'save_ability': ability,
                'save_dc': dc, 'timing': 'on_application'}

    if not saved:
        if target_enemy:
            if is_condition_immune(target_enemy, condition_name):
                saved = True
            else:
                _apply_condition_to_enemy(
                    target_enemy,
                    condition_name,
                    duration_rounds,
                    caster_id=caster_id,
                    spell_name=spell_name,
                    is_concentration=is_concentration,
                    spell_level=spell_level,
                    spell_identity=spell_identity,
                    condition_metadata=condition_metadata,
                    source_control_save=source_control_save,
                    shared_time=shared_time,
                )
        elif target_character:
            if is_condition_immune(target_character, condition_name):
                saved = True
            else:
                _apply_condition_to_character(
                    target_character,
                    condition_name,
                    duration_rounds,
                    caster_id=caster_id,
                    spell_name=spell_name,
                    is_concentration=is_concentration,
                    spell_level=spell_level,
                    spell_identity=spell_identity,
                    condition_metadata=condition_metadata,
                    source_control_save=source_control_save,
                    shared_time=shared_time,
                )
                concentration_log = break_concentration_if_incapacitated(target_character, session_id)

    target_enemy_hp = target_enemy.get("hp_current") if target_enemy else None
    if control_rule and saved and caster_id and not defer_empty_concentration:
        source = await resolve_target(db, enemies, caster_id)
        if source is not None and same_effect_spell({'spell_name': field(source, 'concentration')},
                {'spell_name': spell_name, 'spell_identity': spell_identity}):
            from services.concentration_identity_service import end_concentration_identity
            end_concentration_identity(source)
    if not saved:
        from services.dnd_rules import is_incapacitated, normalize_conditions
        extra = control_rule.add_condition if control_rule else None
        if extra and target is not None and not is_condition_immune(target, extra):
            from services.combat_concentration_effect_service import _conditions, _set_conditions
            before = _conditions(target)
            if extra not in normalize_conditions(before):
                _set_conditions(target, [*before, extra])
        if target is not None and is_incapacitated(target):
            from services.concentration_identity_service import end_concentration_identity
            previous = field(target, 'concentration') or (concentration_log.dice_result if concentration_log else {}).get('spell_name')
            end_concentration_identity(target)
            if session is not None and previous:
                await clear_concentration_effects_for_caster(db, session, str(target_id),
                    spell_name=previous, enemies=enemies)
    return {
        "condition_name": condition_name,
        "save_detail": save_detail,
        "saved": saved,
        "applied": not saved,
        "immune": bool(
            no_effect or (target_enemy and is_condition_immune(target_enemy, condition_name))
            or (target_character and is_condition_immune(target_character, condition_name))
        ),
        "target_state": (
            {
                "target_id": target_id,
                "target_name": target_enemy.get("name", "敌人"),
                "conditions": target_enemy.get("conditions", []),
                "condition_durations": target_enemy.get("condition_durations", {}),
                "life_state": "dead" if target_enemy_hp is not None and target_enemy_hp <= 0 else "alive",
                **({'save': save_detail, 'class_resources': dict(target_enemy.get('class_resources') or {})}
                   if (save_detail or {}).get('indomitable') else {}),
            }
            if target_enemy else (
                {
                    "target_id": target_id,
                    "target_name": target_character.name,
                    "conditions": target_character.conditions or [],
                    "condition_durations": target_character.condition_durations or {},
                    "life_state": get_life_state(target_character),
                    "concentration": target_character.concentration,
                    "class_resources": target_character.class_resources or {},
                    **({'save': save_detail} if (save_detail or {}).get('indomitable') else {}),
                }
                if target_character else None
            )
        ),
        "concentration_log": concentration_log,
    }
