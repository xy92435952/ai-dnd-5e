from copy import deepcopy
from services.armor_proficiency_service import armor_roll_context
from services.dnd_rules import get_effective_derived
from typing import Any, Callable

from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_ai_spell_models import AiSpellResolution
from services.combat_evasion_service import resolve_save_damage, spell_half_on_save
from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
from services.combat_resistance_service import apply_character_damage_resistance, enemy_damage_resistances
from services.combat_service import CombatService
from services.combat_spell_damage_component_service import (
    apply_save_to_damage_components,
    group_spell_damage_components,
    resolve_spell_damage_components,
)
from services.combat_spell_damage_type_service import resolve_spell_damage_type
from services.combat_spell_resolution_service import apply_spell_critical_damage
from services.dnd_rules import apply_character_damage, roll_dice, roll_saving_throw


async def apply_ai_damage_spell(
    db,
    *,
    resolution: AiSpellResolution,
    session,
    enemies: list[dict[str, Any]],
    enemies_alive: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
    is_enemy: bool,
    spell_mod: int,
    spell_save_dc: int,
    state: dict[str, Any],
    spell_service_obj,
    combat_service: CombatService,
    caster=None,
    combat=None,
    resolved_saves=None,
    character_level: int = 1,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    roll_dice_func: Callable[[str], dict[str, Any]] = roll_dice,
) -> None:
    from services.combat_magic_missile_service import is_magic_missile, shield_blocks_magic_missile, blocked_missile_result
    if not resolution.spell_data.get('aoe') and is_magic_missile(resolution.spell_name, resolution.spell_data):
        target = next((enemy for enemy in enemies if str(enemy.get('id')) == str(resolution.spell_target)), None)
        if target is None and resolution.spell_target:
            target = await db.get(Character, resolution.spell_target)
        if shield_blocks_magic_missile(resolution.spell_name, resolution.spell_data, target):
            resolution.target_state, resolution.dice_detail = blocked_missile_result(target)
            resolution.damage = 0
            resolution.target_new_hp = resolution.target_state['new_hp']
            resolution.target_name = resolution.target_state['target_name']
            resolution.narration_parts.append(resolution.dice_detail['mechanical_summary'])
            return
    from services.combat_spell_reference_service import saved_spell_name
    total_damage, dice_detail = spell_service_obj.resolve_damage(
        saved_spell_name({'spell_name': resolution.spell_name}, snapshot=resolution.spell_data),
        resolution.spell_level,
        spell_mod,
        character_level=character_level,
    )
    if resolution.attack_roll is not None:
        is_crit = bool(resolution.attack_roll.get("is_crit"))
        total_damage, dice_detail = apply_spell_critical_damage(
            total_damage,
            dice_detail,
            is_crit=is_crit,
            roll_dice=roll_dice_func,
        )
        dice_detail["attack_roll"] = resolution.attack_roll
        dice_detail["is_crit"] = is_crit
    from services.combat_feinting_service import feint_damage
    maneuver_damage = feint_damage(resolution.attack_roll)
    if maneuver_damage:
        total_damage += maneuver_damage['total']
        dice_detail['maneuver_damage'] = maneuver_damage
        dice_detail['total'] = total_damage
    resolution.dice_detail = dice_detail
    damage_type = resolve_spell_damage_type(resolution.spell_name, resolution.spell_data)
    damage_components = resolve_spell_damage_components(
        resolution.spell_name,
        resolution.spell_data,
        dice_detail=dice_detail,
        total_damage=total_damage,
    )
    if resolution.spell_data.get("aoe", False):
        resolution.aoe_results = []
        targets = all_characters if is_enemy else enemies_alive
        # Resolve this spell's saves before any injury can end a shared buff.
        # Keep authoritative enemy objects for resource use, even when the AI
        # observation list contains copies.
        planned = []
        for target in [item for item in targets if item.get("hp_current", 0) > 0][:4]:
            target_id = str(target.get("id", ""))
            if not is_enemy:
                target = next((item for item in enemies if str(item.get('id')) == target_id), None)
                if target is None:
                    continue
            target_for_evasion = target
            if is_enemy and target_id:
                target_character = await db.get(Character, target_id)
                if target_character:
                    target_for_evasion = target_character
            save_damage = resolve_ai_save_damage(
                target,
                base_damage=total_damage,
                spell_data=resolution.spell_data,
                spell_save_dc=spell_save_dc,
                roll_dice_func=roll_dice_func,
                target_for_evasion=target_for_evasion,
                half_on_save_default=True,
                caster=caster, combat=combat, session=session, resolved_saves=resolved_saves,
                target_is_enemy=not is_enemy,
            )
            target_components = apply_save_to_damage_components(
                damage_components,
                save_result=save_damage["save_result"],
                save_ability=save_damage["save_ability"],
                half_on_save=save_damage["half_on_save"],
                target=target_for_evasion,
            )
            planned.append((target_id, save_damage, target_components))
        for target_id, save_damage, target_components in planned:
            if not is_enemy:
                victim = next((item for item in enemies if str(item.get('id')) == target_id), None)
                if victim is None:
                    continue
                damage_this = apply_enemy_spell_damage(victim, save_damage['damage'], combat_service,
                    damage_type=damage_type, damage_components=target_components)
                from services.combat_enemy_damage_service import apply_enemy_injury
                injured = await apply_enemy_injury(db, session=session, enemy=victim, enemies=enemies,
                    damage=damage_this, combat=combat)
                resolution.aoe_results.append({**_enemy_damage_target_state(victim,
                    damage=damage_this, save_result=save_damage['save_result']), **injured['target_state']})
            else:
                target_character = await db.get(Character, target_id)
                damage_this = save_damage["damage"]
                if target_character:
                    damage_this = apply_character_spell_damage(
                        target_character,
                        save_damage["damage"],
                        damage_type=damage_type,
                        damage_components=target_components,
                    )
                    apply_character_damage(target_character, damage_this)
                    from services.combat_control_damage_save_service import settle_control_damage_save
                    damage_save = await settle_control_damage_save(db, session, target_character, damage_this,
                        combat=combat, enemies=enemies)
                    target_state = _character_damage_target_state(target_character,
                        damage=damage_this, save_result=save_damage['save_result'])
                    if damage_save:
                        target_state['condition_damage_save'] = damage_save
                    resolution.aoe_results.append(target_state)
            resolution.damage += damage_this

        state["enemies"] = enemies
        session.game_state = {**(session.game_state or state), 'enemies': enemies}
        flag_modified_func(session, "game_state")
        return

    if not resolution.spell_target:
        return

    target_enemy = next(
        (enemy for enemy in enemies if str(enemy.get("id")) == str(resolution.spell_target)),
        None,
    )
    target_character = None if target_enemy else await db.get(Character, resolution.spell_target)
    if target_enemy is not None or target_character is not None:
        from services.combat_spell_hit_rider_service import add_spell_hit_riders
        total_damage, dice_detail, damage_components = add_spell_hit_riders(
            caster=caster, combat=combat, spell_name=resolution.spell_name, spell=resolution.spell_data,
            attack_roll=resolution.attack_roll, damage=total_damage, dice_detail=dice_detail,
            components=damage_components, roll_dice_func=roll_dice_func, session=session)
        resolution.dice_detail = dice_detail
    if target_enemy:
        save_damage = resolve_ai_save_damage(
            target_enemy,
            base_damage=total_damage,
            spell_data=resolution.spell_data,
            spell_save_dc=spell_save_dc,
            roll_dice_func=roll_dice_func,
            target_for_evasion=target_enemy,
            half_on_save_default=False,
            caster=caster, combat=combat, session=session, resolved_saves=resolved_saves, target_is_enemy=True,
        )
        target_components = apply_save_to_damage_components(
            damage_components,
            save_result=save_damage["save_result"],
            save_ability=save_damage["save_ability"],
            half_on_save=save_damage["half_on_save"],
            target=target_enemy,
        )
        total_damage = apply_enemy_spell_damage(
            target_enemy,
            save_damage["damage"],
            combat_service,
            damage_type=damage_type,
            damage_components=target_components,
        )
        from services.combat_enemy_damage_service import apply_enemy_injury
        injured = await apply_enemy_injury(db, session=session, enemy=target_enemy, enemies=enemies,
            damage=total_damage, combat=combat)
        resolution.target_new_hp = target_enemy['hp_current']
        resolution.save_result = save_damage['save_result']
        resolution.target_state = {**_enemy_damage_target_state(target_enemy,
            damage=total_damage, save_result=save_damage['save_result']), **injured['target_state']}
        resolution.target_name = target_enemy.get("name", "敌人")
        state["enemies"] = enemies
        session.game_state = {**(session.game_state or state), 'enemies': enemies}
        flag_modified_func(session, "game_state")
    else:
        if target_character:
            save_damage = resolve_ai_character_save_damage(
                target_character,
                base_damage=total_damage,
                spell_data=resolution.spell_data,
                spell_save_dc=spell_save_dc,
                roll_dice_func=roll_dice_func,
                caster=caster, combat=combat, session=session, resolved_saves=resolved_saves,
            )
            target_components = apply_save_to_damage_components(
                damage_components,
                save_result=save_damage["save_result"],
                save_ability=save_damage["save_ability"],
                half_on_save=save_damage["half_on_save"],
                target=target_character,
            )
            total_damage = apply_character_spell_damage(
                target_character,
                save_damage["damage"],
                damage_type=damage_type,
                damage_components=target_components,
            )
            apply_character_damage(target_character, total_damage,
                is_critical=bool((resolution.attack_roll or {}).get("is_crit")))
            from services.combat_control_damage_save_service import settle_control_damage_save
            damage_save = await settle_control_damage_save(db, session, target_character, total_damage,
                combat=combat, enemies=enemies)
            resolution.target_new_hp = target_character.hp_current
            resolution.save_result = save_damage["save_result"]
            resolution.target_state = _character_damage_target_state(
                target_character,
                damage=total_damage,
                save_result=save_damage["save_result"],
            )
            if damage_save:
                resolution.target_state['condition_damage_save'] = damage_save
            resolution.target_name = target_character.name

    if resolution.target_state and (resolution.attack_roll or {}).get('hit') is True and combat is not None:
        from services.ray_of_frost_service import apply_ray_of_frost_hit
        from services.combat_core_spell_service import field
        frost = await apply_ray_of_frost_hit(db, session=session, combat=combat,
            target_id=resolution.spell_target, enemies=enemies, caster_id=field(caster, 'id'),
            spell_name=resolution.spell_name, spell=resolution.spell_data)
        if frost:
            resolution.target_state.update(frost)
        from services.combat_chill_touch_service import apply_chill_touch_hit
        chill = await apply_chill_touch_hit(db, session=session, combat=combat,
            target_id=resolution.spell_target, enemies=enemies, caster_id=field(caster, 'id'),
            spell_name=resolution.spell_name, spell=resolution.spell_data)
        if chill:
            resolution.target_state.update(chill)
        from services.combat_shocking_grasp_service import apply_shocking_grasp_hit
        grasp = await apply_shocking_grasp_hit(db, session=session, combat=combat,
            target_id=resolution.spell_target, enemies=enemies, caster_id=field(caster, 'id'),
            spell_name=resolution.spell_name, spell=resolution.spell_data)
        if grasp:
            resolution.target_state.update(grasp)
        if frost or chill or grasp:
            if target_enemy is not None:
                session.game_state = {**session.game_state, 'enemies': enemies}
                flag_modified_func(session, 'game_state')
    resolution.damage = total_damage


def _enemy_damage_target_state(
    enemy: dict[str, Any],
    *,
    damage: int,
    save_result: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "target_id": str(enemy.get("id")),
        "target_name": enemy.get("name", "Enemy"),
        "is_enemy": True,
        "hp_current": enemy.get("hp_current", 0),
        "hp_after": enemy.get("hp_current", 0),
        "damage": max(0, int(damage or 0)),
        "conditions": list(enemy.get("conditions", []) or []),
        "condition_durations": dict(enemy.get("condition_durations", {}) or {}),
        "save": save_result,
        **({'class_resources': dict(enemy.get('class_resources') or {})} if (save_result or {}).get('indomitable') else {}),
    }


def _character_damage_target_state(
    character: Character,
    *,
    damage: int,
    save_result: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "target_id": str(character.id),
        "target_name": character.name,
        "is_enemy": False,
        "hp_current": character.hp_current,
        "hp_after": character.hp_current,
        "damage": max(0, int(damage or 0)),
        "conditions": list(character.conditions or []),
        "condition_durations": dict(character.condition_durations or {}),
        "concentration": character.concentration,
        "save": save_result,
        **({'class_resources': dict(character.class_resources or {})} if (save_result or {}).get('indomitable') else {}),
    }


def damage_after_ai_save(
    target: dict[str, Any],
    *,
    base_damage: int,
    spell_data: dict[str, Any],
    spell_save_dc: int,
    roll_dice_func: Callable[[str], dict[str, Any]],
    target_for_evasion: dict[str, Any] | object | None = None,
) -> int:
    return resolve_ai_save_damage(
        target,
        base_damage=base_damage,
        spell_data=spell_data,
        spell_save_dc=spell_save_dc,
        roll_dice_func=roll_dice_func,
        target_for_evasion=target_for_evasion,
        half_on_save_default=True,
    )["damage"]


def damage_after_ai_enemy_save(
    enemy: dict[str, Any],
    *,
    base_damage: int,
    spell_data: dict[str, Any],
    spell_save_dc: int,
    roll_dice_func: Callable[[str], dict[str, Any]],
) -> int:
    return resolve_ai_save_damage(
        enemy,
        base_damage=base_damage,
        spell_data=spell_data,
        spell_save_dc=spell_save_dc,
        roll_dice_func=roll_dice_func,
        target_for_evasion=enemy,
        half_on_save_default=False,
        target_is_enemy=True,
    )["damage"]


def damage_after_ai_character_save(
    character: Character,
    *,
    base_damage: int,
    spell_data: dict[str, Any],
    spell_save_dc: int,
    roll_dice_func: Callable[[str], dict[str, Any]],
) -> int:
    return resolve_ai_character_save_damage(
        character,
        base_damage=base_damage,
        spell_data=spell_data,
        spell_save_dc=spell_save_dc,
        roll_dice_func=roll_dice_func,
    )["damage"]


def resolve_ai_save_damage(
    target: dict[str, Any],
    *,
    base_damage: int,
    spell_data: dict[str, Any],
    spell_save_dc: int,
    roll_dice_func: Callable[[str], dict[str, Any]],
    target_for_evasion: dict[str, Any] | object | None = None,
    half_on_save_default: bool,
    caster=None,
    combat=None,
    resolved_saves=None,
    session=None,
    target_is_enemy=False,
) -> dict[str, Any]:
    save_ability = spell_data.get("save")
    if not save_ability:
        return {
            "damage": max(0, int(base_damage or 0)),
            "save_result": None,
            "save_ability": None,
            "half_on_save": False,
            "evasion_applied": False,
            "evasion_failed_half": False,
        }

    if resolved_saves is not None:
        from fastapi import HTTPException
        target_id = str(target.get('id'))
        if target_id not in resolved_saves:
            raise HTTPException(409, '已保存的AI法术缺少目标豁免结果，请刷新。')
        save_detail = deepcopy(resolved_saves[target_id])
    else:
        from services.eldritch_knight_service import consume_eldritch_strike
        strike = consume_eldritch_strike(caster, combat, target.get('id'))
        from services.poison_save_advantage_service import poison_save_advantage_sources
        poison_sources = (poison_save_advantage_sources(target_for_evasion if target_for_evasion is not None else target)
            if spell_data.get('name_en') == 'Poison Spray' else [])
        save_detail = roll_saving_throw(
            {**target, **armor_roll_context(target_for_evasion if target_for_evasion is not None else target)},
            save_ability,
            spell_save_dc,
            d20_roller=roll_dice_func,
            **({'disadvantage': True} if strike else {}),
            **({'advantage': True} if poison_sources else {}),
        )
        if poison_sources:
            save_detail['poison_save_advantage_sources'] = poison_sources
        if strike:
            save_detail['eldritch_strike'] = True
            save_detail['condition_disadvantage_reasons'] = [*save_detail.get('condition_disadvantage_reasons', []), 'eldritch_strike']
        from services.indomitable_service import maybe_auto_reroll_save
        save_detail = maybe_auto_reroll_save(target_for_evasion or target, save_detail,
            session=session, is_enemy=target_is_enemy, roller=roll_dice_func)
        save_detail = maybe_use_legendary_resistance(
            target,
            save_detail,
            reason="ai_spell_save",
        )
    half_on_save = spell_half_on_save(spell_data, default=half_on_save_default)
    resolved = resolve_save_damage(
        base_damage,
        save_result=save_detail,
        save_ability=save_ability,
        half_on_save=half_on_save,
        target=target_for_evasion or target,
    )
    return {
        **resolved,
        "save_result": save_detail,
        "save_ability": save_ability,
        "half_on_save": half_on_save,
    }


def resolve_ai_character_save_damage(
    character: Character,
    *,
    base_damage: int,
    spell_data: dict[str, Any],
    spell_save_dc: int,
    roll_dice_func: Callable[[str], dict[str, Any]],
    caster=None,
    combat=None,
    resolved_saves=None,
    session=None,
) -> dict[str, Any]:
    return resolve_ai_save_damage(
        {
            'id': str(getattr(character, 'id', '')),
            "derived": get_effective_derived(character),
            "conditions": character.conditions or [],
            "condition_durations": character.condition_durations or {},
        },
        base_damage=base_damage,
        spell_data=spell_data,
        spell_save_dc=spell_save_dc,
        roll_dice_func=roll_dice_func,
        target_for_evasion=character,
        half_on_save_default=False,
        caster=caster, combat=combat, session=session, resolved_saves=resolved_saves,
    )


def apply_enemy_spell_damage(
    enemy: dict[str, Any],
    damage: int,
    combat_service: CombatService,
    *,
    damage_type: str | None = None,
    damage_components: list[dict[str, Any]] | None = None,
) -> int:
    component_results = []
    for component in group_spell_damage_components(damage_components):
        base_damage = component["damage"]
        component_type = component.get("damage_type")
        component_damage = base_damage
        if component_type:
            component_damage = combat_service.apply_damage_with_resistance(
                base_damage,
                component_type,
                enemy_damage_resistances(enemy),
                enemy.get("immunities", []),
                enemy.get("vulnerabilities", []),
            )
        component_results.append(component_damage)
    if component_results:
        return sum(component_results)

    if damage_type:
        return combat_service.apply_damage_with_resistance(
            damage,
            damage_type,
            enemy_damage_resistances(enemy),
            enemy.get("immunities", []),
            enemy.get("vulnerabilities", []),
        )
    return max(0, int(damage or 0))


def apply_character_spell_damage(
    character: Character,
    damage: int,
    *,
    damage_type: str | None = None,
    damage_components: list[dict[str, Any]] | None = None,
) -> int:
    component_results = []
    for component in group_spell_damage_components(damage_components):
        component_damage, _resistance_applied = apply_character_damage_resistance(
            character,
            component["damage"],
            component.get("damage_type"),
            magical=True,
        )
        component_results.append(component_damage)
    if component_results:
        return sum(component_results)

    applied_damage, _resistance_applied = apply_character_damage_resistance(
        character,
        damage,
        damage_type,
        magical=True,
    )
    return applied_damage
