from typing import Any, Callable

from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_concentration_effect_service import track_concentration_condition
from services.combat_ai_spell_models import AiSpellResolution, CONTROL_CONDITION_MAP
from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
from services.combat_spell_effect_service import (
    resolve_spell_condition,
    resolve_spell_condition_duration,
)
from services.dnd_rules import get_effective_hp_max, get_life_state
from services.dnd_rules import apply_character_healing, can_receive_ordinary_healing, roll_dice, roll_saving_throw


async def apply_ai_heal_spell(
    db,
    *,
    resolution: AiSpellResolution,
    spell_mod: int,
    bonus_healing: bool,
    spell_service_obj,
    session=None,
    state: dict[str, Any] | None = None,
    enemies: list[dict[str, Any]] | None = None,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
) -> None:
    target_character = None
    target_enemy = None
    if resolution.spell_target:
        target_character = await db.get(Character, resolution.spell_target)
        if target_character:
            if not can_receive_ordinary_healing(target_character):
                return
        else:
            target_enemy = next(
                (
                    enemy
                    for enemy in enemies or []
                    if str(enemy.get("id")) == str(resolution.spell_target)
                ),
                None,
            )
            if target_enemy and not can_receive_ordinary_healing(target_enemy):
                return

    from services.combat_spell_reference_service import saved_spell_name
    total_heal, dice_detail = spell_service_obj.resolve_heal(
        saved_spell_name({'spell_name': resolution.spell_name}, snapshot=resolution.spell_data),
        resolution.spell_level,
        spell_mod,
        bonus_healing,
    )
    resolution.dice_detail = dice_detail
    if resolution.spell_target:
        if target_character:
            from services.combat_temporary_hp_service import build_character_target_state
            heal_result = apply_character_healing(target_character, total_heal)
            resolution.target_state = build_character_target_state(target_character)
            resolution.target_new_hp = target_character.hp_current
            resolution.target_name = target_character.name
            resolution.heal = 0 if heal_result.get('healing_blocked') else total_heal
            return

        if target_enemy:
            apply_enemy_healing(target_enemy, total_heal)
            resolution.target_new_hp = target_enemy.get("hp_current", 0)
            resolution.target_name = target_enemy.get("name", "Enemy")
            resolution.target_state = enemy_heal_target_state(target_enemy)
            if session is not None and state is not None and enemies is not None:
                state["enemies"] = enemies
                session.game_state = {**(session.game_state or state), 'enemies': enemies}
                flag_modified_func(session, "game_state")
    resolution.heal = total_heal


def apply_enemy_healing(enemy: dict[str, Any], healing: int) -> None:
    if not can_receive_ordinary_healing(enemy):
        return
    hp_before = int(enemy.get("hp_current", 0) or 0)
    hp_max = int(enemy.get("hp_max") or get_effective_hp_max(enemy) or 1)
    enemy["hp_current"] = min(hp_max, hp_before + max(0, int(healing or 0)))
    if hp_before <= 0 < enemy["hp_current"]:
        enemy["death_saves"] = None
        enemy["dead"] = False
        enemy["conditions"] = [
            condition
            for condition in list(enemy.get("conditions") or [])
            if condition != "unconscious"
        ]


def enemy_heal_target_state(enemy: dict[str, Any]) -> dict[str, Any]:
    hp_current = int(enemy.get("hp_current", 0) or 0)
    return {
        "target_id": enemy.get("id"),
        "target_name": enemy.get("name", "Enemy"),
        "hp_current": hp_current,
        "new_hp": hp_current,
        "conditions": enemy.get("conditions", []),
        "condition_durations": enemy.get("condition_durations", {}),
        "life_state": "dead" if hp_current <= 0 else "alive",
    }


async def apply_ai_control_spell(
    db,
    *,
    resolution: AiSpellResolution,
    session,
    enemies: list[dict[str, Any]],
    spell_save_dc: int,
    state: dict[str, Any],
    caster_id: str | None = None,
    combat=None,
    resolved_saves=None,
    area_targets=None,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    roll_dice_func: Callable[[str], dict[str, Any]] = roll_dice,
) -> None:
    from services.combat_confusion_cast_service import is_confusion
    from services.combat_spell_effect_service import apply_control_spell_to_target
    from services.spell_effect_identity_service import effect_identity_fields
    condition, save = resolve_spell_condition(resolution.spell_name, resolution.spell_data)
    from services.combat_slow_cast_service import is_slow
    from services.combat_control_rules_service import spell_control_rule
    control_rule = spell_control_rule(resolution.spell_data)
    shared_time = bool(control_rule) or is_confusion(resolution.spell_data) or is_slow(resolution.spell_data)
    target_ids = area_targets if area_targets is not None else (
        [resolution.spell_target] if resolution.spell_target else [])
    if area_targets is not None:
        resolution.spell_target = target_ids[0] if target_ids else None
        resolution.aoe_results = []
        resolution.target_results = resolution.aoe_results
    if not target_ids:
        return
    for target_id in target_ids:
        applied = await apply_control_spell_to_target(db, enemies, target_id,
            **effect_identity_fields(resolution.spell_name, spell=resolution.spell_data),
            session_id=str(getattr(session, 'id', '')), condition_name=condition,
            save_ability=save, spell_save_dc=spell_save_dc,
            duration_rounds=resolve_spell_condition_duration(resolution.spell_name, resolution.spell_data),
            caster_id=caster_id, spell_name=resolution.spell_name,
            is_concentration=bool(resolution.spell_data.get('concentration')),
            spell_level=resolution.spell_level,
            d20_roller=roll_dice_func, session=session, combat=combat, resolved_saves=resolved_saves,
            shared_time=shared_time, defer_empty_concentration=bool(control_rule and len(target_ids) > 1))
        target_state = applied['target_state']
        target_name = (target_state or {}).get('target_name', '')
        if area_targets is None:
            resolution.target_state = target_state
            resolution.save_result = applied['save_detail']
            resolution.target_name = target_name
        elif target_state:
            resolution.aoe_results.append({**target_state, 'save': applied['save_detail']})
        description = f'陷入{condition}状态' if applied['applied'] else '免疫该状态' if applied['immune'] else '通过豁免'
        resolution.narration_parts.append(f'{target_name}：{description}。')
    if control_rule and len(target_ids) > 1 and resolution.spell_data.get('concentration'):
        from services.combat_control_rules_service import end_empty_control_concentrations
        await end_empty_control_concentrations(db, session, {resolution.spell_data['name_en']},
            enemies=enemies, caster_id=caster_id)
    state['enemies'] = enemies
    session.game_state = {**(session.game_state or state), 'enemies': enemies}
    flag_modified_func(session, 'game_state')
