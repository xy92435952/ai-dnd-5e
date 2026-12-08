import uuid
from copy import deepcopy

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import CombatState, GameLog, Module, Session
from services.armor_proficiency_service import armor_roll_context
from services.dnd_character_rules import _normalize_class
from services.dnd_data import SPELLCASTING_ABILITY
from services.dnd_rules import roll_initiative, get_effective_derived
from services.combat_legendary_action_service import initialize_legendary_actions
from services.combat_legendary_resistance_service import initialize_legendary_resistances
from services.combat_recharge_service import normalize_recharge_abilities
from services.encounter_template_service import (
    infer_enemy_tactical_role,
    mark_encounter_template_triggered,
    normalize_tactical_role,
    select_current_encounter_template,
)
from services.encounter_balance_service import estimate_encounter_difficulty
from services.module_content import get_module_content
from services.character_control_service import is_ai_controlled


def _ability_modifier(score) -> int:
    try:
        return (int(score) - 10) // 2
    except (TypeError, ValueError):
        return 0


def _ability_modifiers(scores: dict | None) -> dict:
    scores = scores or {}
    return {
        "str": _ability_modifier(scores.get("str", 10)),
        "dex": _ability_modifier(scores.get("dex", 10)),
        "con": _ability_modifier(scores.get("con", 10)),
        "int": _ability_modifier(scores.get("int", 10)),
        "wis": _ability_modifier(scores.get("wis", 10)),
        "cha": _ability_modifier(scores.get("cha", 10)),
    }


def _list_field(value) -> list:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    return [value]


def authored_monster_spell_ability(monster: dict):
    """Read an authored ability or derive it from a recognized 2014 class."""
    explicit = monster.get('spell_ability')
    if explicit is not None:
        return explicit
    char_class = monster.get('char_class')
    if not isinstance(char_class, str):
        return None
    return SPELLCASTING_ABILITY.get(_normalize_class(char_class.strip()))


def build_enemy_from_module(monster: dict, *, authored_physical=False) -> dict:
    """Convert a parsed module monster stat block into combat enemy state."""
    scores = monster.get("ability_scores", {})

    primary_action = next(
        (
            action for action in monster.get("actions", [])
            if action.get("type") in ("melee_attack", "ranged_attack")
        ),
        None,
    )
    attack_bonus = primary_action.get("attack_bonus", 3) if primary_action else 3
    damage_dice = primary_action.get("damage_dice", "1d6+2") if primary_action else "1d6+2"
    damage_type = primary_action.get("damage_type", "钝击") if primary_action else "钝击"
    hp = monster.get("hp", 10)
    multiattack = max(1, int(monster.get("multiattack") or monster.get("attacks_max") or 1))
    recharge_abilities = normalize_recharge_abilities(monster)
    saving_throws = dict(monster.get("saving_throws") or {})
    skill_modifiers = dict(monster.get("skills") or {})
    ability_modifiers = _ability_modifiers(scores)
    spell_ability = authored_monster_spell_ability(monster) if authored_physical else monster.get("spell_ability")

    enemy = {
        "id": f"enemy_{uuid.uuid4().hex[:8]}",
        "name": monster.get("name", "未知怪物"),
        "type": monster.get("type") or monster.get("creature_type") or monster.get("creatureType"),
        "hp_dice": monster.get("hp_dice"),
        "hp_current": hp,
        "hp_max": hp,
        "cr": monster.get("cr", monster.get("challenge_rating", monster.get("challenge"))),
        "xp": monster.get("xp"),
        "ac": monster.get("ac", 13),
        "ac_source": monster.get("ac_source"),
        "conditions": [],
        "dead": False,
        "ability_scores": scores,
        "saving_throws": saving_throws,
        "skills": skill_modifiers,
        "attack_bonus": attack_bonus,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        "speed": monster.get("speed", 30),
        "senses": monster.get("senses"),
        "languages": _list_field(monster.get("languages")),
        "resistances": monster.get("resistances", []),
        "immunities": monster.get("immunities", []),
        "vulnerabilities": monster.get("vulnerabilities", []),
        "condition_immunities": monster.get("condition_immunities", []),
        "special_abilities": monster.get("special_abilities", []),
        **({'weapon_attacks_magical': monster['weapon_attacks_magical']}
            if type(monster.get('weapon_attacks_magical')) is bool else {}),
        "actions": monster.get("actions", []),
        **({'equipment': deepcopy(monster['equipment'])} if isinstance(monster.get('equipment'), dict) else {}),
        **{key: deepcopy(monster[key]) for key in ('multiattack_actions', 'multiattack_sequence') if key in monster},
        "legendary_actions": monster.get("legendary_actions", []),
        "lair_actions": deepcopy(monster.get("lair_actions") or monster.get("lairActions") or []),
        "recharge_abilities": recharge_abilities,
        "multiattack": multiattack,
        "attacks_max": multiattack,
        "pack_tactics": bool(monster.get("pack_tactics", False)),
        "tactical_role": infer_enemy_tactical_role(monster),
        "ai_behavior": dict(monster.get('ai_behavior') or {}) if isinstance(monster.get('ai_behavior'), dict) else {},
        **({'char_class': monster['char_class'].strip()} if authored_physical
            and isinstance(monster.get('char_class'), str) and monster['char_class'].strip() else {}),
        "known_spells": list(monster.get("known_spells") or []),
        "prepared_spells": list(monster.get("prepared_spells") or []),
        "cantrips": list(monster.get("cantrips") or []),
        "spell_slots": dict(monster.get("spell_slots") or {}),
        "spell_ability": spell_ability,
        "spell_save_dc": monster.get("spell_save_dc"),
        "concentration": monster.get("concentration"),
        "tactics": monster.get("tactics", "直接攻击最近的目标"),
        "initiative": ability_modifiers["dex"],
        "is_player": False,
        "derived": {
            "hp_max": hp,
            "ac": monster.get("ac", 13),
            "initiative": ability_modifiers["dex"],
            "attack_bonus": attack_bonus,
            "spell_ability": spell_ability,
            "spell_save_dc": monster.get("spell_save_dc"),
            "ability_modifiers": ability_modifiers,
            "saving_throws": saving_throws,
            "skill_modifiers": skill_modifiers,
        },
    }
    if authored_physical and monster.get('spellcasting_grants'):
        from services.monster_spellcasting_service import authored_spell_grants
        enemy['spellcasting_grants'] = [grant.model_dump(mode='json') for grant in authored_spell_grants(monster['spellcasting_grants'])]
    appearance = monster.get('appearance_description')
    if authored_physical and isinstance(appearance, str) and 0 < len(appearance.strip()) <= 1000:
        enemy['appearance_description'] = appearance.strip()
    enemy["legendary_resistances"] = monster.get(
        "legendary_resistances",
        monster.get("legendary_resistance_uses", monster.get("legendary_resistance", 0)),
    )
    # Only the resolved author stat block supplies art. Model-provided URLs or
    # names are never interpreted as image paths.
    if monster.get("id"):
        enemy["source_monster_id"] = monster["id"]
    if monster.get("id") and monster.get("visual"):
        enemy["source_monster_id"] = monster["id"]
        enemy["visual"] = deepcopy(monster["visual"])
    enemy["legendary_resistances_remaining"] = monster.get("legendary_resistances_remaining")
    if authored_physical and type(monster.get('inorganic_body')) is bool:
        enemy['inorganic_body'] = monster['inorganic_body']
    if authored_physical and monster.get('physical_damage') is not None:
        from schemas.physical_damage import authored_construct_damage
        enemy['physical_damage'] = authored_construct_damage(monster).model_dump(mode='json')
    initialize_legendary_resistances(enemy)
    initialize_legendary_actions(enemy)
    from services.combat_enemy_weapon_service import initialize_enemy_weapons
    initialize_enemy_weapons(enemy, fresh_instance=True)
    from services.armor_proficiency_service import initialize_stat_block_armor
    initialize_stat_block_armor(enemy)
    return enemy


async def init_combat(
    *,
    session: Session,
    initial_enemies: list,
    characters: list,
    module: Module,
    db: AsyncSession,
) -> None:
    """Initialize combat state using DM-specified enemies, module monsters, or a fallback enemy."""
    from services.world_banishment_return_service import assert_no_world_return_choices
    assert_no_world_return_choices(session)
    from services.banishment_world_service import present_in_scene
    all_characters = list(characters)
    characters = [character for character in characters if present_in_scene(character, session)]
    from services.rest_service import close_hit_dice_window
    close_hit_dice_window(session)
    enemies, encounter_template = _resolve_initial_enemies(
        initial_enemies=initial_enemies,
        module=module,
        game_state=session.game_state,
        characters=characters,
    )
    # Settle the outgoing roster before taking retained NPC snapshots or rolling
    # a new initiative. Otherwise the final partial round is lost on replacement.
    old_combats = await db.execute(select(CombatState).where(CombatState.session_id == session.id))
    for old_combat in old_combats.scalars().all():
        from services.combat_banishment_return_hazard_service import has_unfinished_returns
        if has_unfinished_returns(old_combat):
            from fastapi import HTTPException
            raise HTTPException(409, '请先完成原战斗的返场后果，再进入新遭遇。')
        from services.long_casting_clock_service import leave_combat_clock
        final_elapsed = await leave_combat_clock(db, session, old_combat)
        from services.banishment_continuation_service import handoff_banishments
        await handoff_banishments(db, session, old_combat, final_round_elapsed=final_elapsed)
        await db.delete(old_combat)
    # Settle an inherited world deadline before retaining/reusing an old actor.
    from services.ray_of_frost_service import advance_world_ray_of_frost
    await advance_world_ray_of_frost(db, session)
    from services.combat_chill_touch_service import advance_world_chill_touch
    from services.combat_caster_end_condition_service import advance_world_caster_end_conditions
    await advance_world_chill_touch(db, session)
    await advance_world_caster_end_conditions(db, session)
    from services.combat_ice_storm_terrain_service import advance_world_ice_storm_terrain
    advance_world_ice_storm_terrain(session)
    from services.combat_shocking_grasp_service import advance_world_shocking_grasp
    await advance_world_shocking_grasp(db, session)
    from services.banishment_reentry_occupancy_service import retain_legacy_site_identities
    retain_legacy_site_identities(session)
    from services.world_entity_reconciliation import npc_for_enemy
    from services.gameplay_domain import read_gameplay_state
    from services.banishment_world_service import AWAY
    from services.banishment_reentry_service import pending_here, reentry_participants, resume_world_banishments
    from services.banishment_continuation_service import advance_world_banishment_clock
    await advance_world_banishment_clock(db, session)
    characters = [character for character in all_characters if present_in_scene(character, session)]
    world = read_gameplay_state(session)
    present_enemies = [enemy for enemy in enemies
        if not ((npc := npc_for_enemy(world, enemy, enemies)) and npc.state.get('banishment_status') in AWAY)]
    if enemies and not present_enemies and not pending_here(session):
        from fastapi import HTTPException
        raise HTTPException(409, '这些敌人已被放逐离场，不能重新加入当前战斗。')
    enemies = present_enemies
    from services.world_state_service import current_location_id
    spawn_location = current_location_id(session)
    if spawn_location is not None:
        for enemy in enemies:
            # A newly instantiated actor belongs to this actual encounter,
            # rather than following the party implicitly after later travel.
            enemy['class_resources'] = {'current_location_id': spawn_location, **(enemy.get('class_resources') or {})}
    from services.stoneskin_presence_service import (
        explicit_world_npc_id, sync_explicit_npc_health,
        reconcile_retained_stoneskin, retain_encounter_stoneskin,
    )
    from services.physical_space_service import is_authored_module
    use_authored_health = is_authored_module(module)
    for enemy in enemies:
        if npc_id := explicit_world_npc_id(world, enemy, enemies):
            sync_explicit_npc_health(enemy, world.world.entities[npc_id], authored_statistics=use_authored_health)
    living_enemies = [enemy for enemy in enemies if not enemy.get('dead')]
    if enemies and not living_enemies:
        from fastapi import HTTPException
        raise HTTPException(409, '这些敌人已经死亡，不能重新加入当前战斗。')
    from services.world_entity_reconciliation import enemy_life_state
    if living_enemies and all(enemy_life_state(enemy) in {'surrendered', 'unconscious', 'stable'} for enemy in living_enemies) and not pending_here(session):
        from fastapi import HTTPException
        raise HTTPException(409, '这些敌人已脱离战斗，不能重新加入当前战斗。')
    enemies = living_enemies
    await reconcile_retained_stoneskin(db, session)
    await retain_encounter_stoneskin(db, session, enemies)
    from services.enemy_reaction_slot_service import restore_enemy_reaction_slots
    characters, enemies = await reentry_participants(db, session, characters, enemies)
    restore_enemy_reaction_slots(session, enemies)
    from services.construct_body_service import bind_construct_bodies
    bind_construct_bodies(session, enemies)
    for enemy in enemies:
        enemy["is_enemy"] = True
        enemy.setdefault("is_player", False)

    combatants = [
        {
            "id": str(character.id),
            "name": character.name,
            **armor_roll_context(character),
            "initiative": get_effective_derived(character).get("initiative", 0),
            "derived": get_effective_derived(character),
            "is_player": not is_ai_controlled(session, character),
            "is_enemy": False,
        }
        for character in characters
    ] + enemies
    initiative_order = roll_initiative(combatants)
    from services.battle_master_service import recover_relentless_at_initiative
    for actor in [*characters, *enemies]:
        recovery = recover_relentless_at_initiative(actor) if present_in_scene(actor, session) else None
        if recovery:
            actor_id = str(actor['id'] if isinstance(actor, dict) else actor.id)
            name = actor.get('name', '战斗大师') if isinstance(actor, dict) else actor.name
            for entry in initiative_order:
                if str(entry['character_id']) == actor_id:
                    entry['initiative_recovery'] = recovery
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=f'{name}在掷先攻时因百折不挠恢复1枚优势骰。',
                dice_result={'type': 'class_feature', 'actor_id': actor_id, **recovery}))

    present_characters = [c for c in characters if present_in_scene(c, session)]
    present_enemies = [e for e in enemies if present_in_scene(e, session)]
    from services.banishment_reentry_occupancy_service import prepare_reentry_sites
    return_sites = await prepare_reentry_sites(db, session, characters, enemies)
    reserved_cells = {(point['x'], point['y']) for site in return_sites.values() for point in site['positions'].values()}
    grid_data = _grid_data_from_encounter_template(encounter_template)
    grid_data.update(_authored_battlefield(module, session.game_state or {}))
    from services.banishment_reentry_geometry_service import reentry_grid
    grid_data = reentry_grid(session, grid_data, sites=return_sites)
    authored_positions = _authored_start_positions(session.game_state, module, present_characters, present_enemies)
    positions = (authored_positions
        or _initial_combat_positions(present_characters, present_enemies, encounter_template,
            grid_data=grid_data, reserved_cells=reserved_cells))
    from services.feather_fall_service import FeatherFallError
    from services.feather_fall_motion_service import bind_feather_fall_combat, prepare_feather_fall_combat
    try:
        feather_fall = prepare_feather_fall_combat(
            session, participant_ids={str(character.id) for character in present_characters},
            grid_data=grid_data, positions=positions)
    except FeatherFallError as exc:
        from fastapi import HTTPException
        raise HTTPException(409, str(exc)) from exc
    if feather_fall:
        positions = feather_fall['positions']
        grid_data = feather_fall['grid_data']
    if pending_here(session):
        from services.banishment_return_geometry_service import blocked_cell
        if any(blocked_cell(grid_data.get(f"{point['x']}_{point['y']}")) or (point['x'], point['y']) in reserved_cells
                for point in positions.values()):
            from fastapi import HTTPException
            raise HTTPException(409, '作者布阵与原返场场地障碍冲突，请先处理原现场；原记录已保留。')
    for enemy in enemies:
        enemy['guard_position'] = dict(positions.get(str(enemy['id'])) or {})
    from services.encounter_objectives import authored_objective
    objective = authored_objective(module, session.game_state or {}, [str(c.id) for c in present_characters])
    if objective:
        grid_data['_authored_objective'] = objective
        for cell in objective['definition'].get('cells', []):
            key = f"{cell['x']}_{cell['y']}"
            # Do not erase authored walls, hazards or difficult terrain.
            if key not in grid_data:
                grid_data[key] = {'terrain': 'objective', 'label': objective['definition']['title']}

    from services.combat_prop_service import initialize_combat_props
    grid_data = initialize_combat_props(grid_data, positions, reserved_cells=reserved_cells)
    from services.combat_absorb_elements_service import prepare_absorb_elements_combat, bind_world_absorb_elements
    for character in characters:
        prepare_absorb_elements_combat(character, session)
    combat = CombatState(
        session_id=session.id,
        grid_data=grid_data,
        entity_positions=positions,
        turn_order=initiative_order,
        current_turn_index=0,
        round_number=1,
    )
    db.add(combat)
    session.combat_active = True
    state = dict(session.game_state or {})
    state.pop('last_encounter_result', None)
    if encounter_template:
        state = mark_encounter_template_triggered(state, encounter_template.get("id"))
        state["last_encounter_template_id"] = encounter_template.get("id")
        if encounter_template.get("party_balance"):
            state["last_encounter_template_balance"] = encounter_template.get("party_balance")
        if encounter_template.get("staged_initial_enemies"):
            state["last_encounter_template_staged_enemies"] = encounter_template.get("staged_initial_enemies")
        else:
            state.pop("last_encounter_template_staged_enemies", None)
    state["enemies"] = enemies
    state["encounter_balance"] = estimate_encounter_difficulty(
        [
            {"id": str(character.id), "level": character.level or 1}
            for character in characters
        ],
        enemies,
    )
    session.game_state = state
    flag_modified(session, "game_state")
    from services.combat_object_service import bind_authored_combat_objects
    bind_authored_combat_objects(session, combat, module, authored_positions=authored_positions is not None)
    from services.combat_blight_plant_service import bind_authored_combat_plants
    bind_authored_combat_plants(session, combat, module, authored_positions=authored_positions is not None)
    # Reconcile after replacement too: the outgoing roster may only now have
    # become offboard, and a world event can already have ended its source.
    # Zero elapsed time checks validity without charging a new round.
    from services.stoneskin_service import advance_encounter_stoneskin_time
    await advance_encounter_stoneskin_time(db, session, elapsed_rounds=0)
    await db.flush()

    # The original world cast must bind to the real battle before its first
    # own turn starts. Expired/unknown records are never reconstructed.
    for character in characters:
        bind_world_absorb_elements(character, session, combat)
    from services.combat_death_save_service import record_turn_start
    if initiative_order:
        first_id = initiative_order[0]["character_id"]
        record_turn_start(combat, next((c for c in characters if str(c.id) == str(first_id)), None), db=db, session_id=session.id)
        from services.enemy_shield_service import expire_enemy_shield_at_turn_start
        expire_enemy_shield_at_turn_start(session, combat, first_id)

    await resume_world_banishments(db, session, combat, sites=return_sites)
    from services.npc_long_rest_service import interrupt_npc_rests_on_combat_entry
    interrupt_npc_rests_on_combat_entry(session)

    try:
        bind_feather_fall_combat(session, combat, feather_fall)
    except FeatherFallError as exc:
        from fastapi import HTTPException
        raise HTTPException(409, str(exc)) from exc
    from services.long_casting_clock_service import enter_combat_clock
    enter_combat_clock(session, combat)
    await advance_world_ray_of_frost(db, session, combat=combat)
    await advance_world_chill_touch(db, session, combat=combat)
    await advance_world_caster_end_conditions(db, session, combat=combat)
    advance_world_ice_storm_terrain(session, combat=combat)
    await advance_world_shocking_grasp(db, session, combat=combat)


def _resolve_initial_enemies(
    *,
    initial_enemies: list,
    module: Module,
    game_state: dict | None = None,
    characters: list | None = None,
) -> tuple[list[dict], dict | None]:
    return _resolve_initial_enemies_from_sources(
        initial_enemies=initial_enemies,
        module=module,
        game_state=game_state,
        characters=characters,
    )


def _encounter_template_initial_enemy_items(encounter_template: dict) -> list:
    if "balanced_initial_enemies" in encounter_template:
        return list(encounter_template.get("balanced_initial_enemies") or [])
    return list(encounter_template.get("initial_enemies") or [])


def _resolve_initial_enemies_from_sources(
    *,
    initial_enemies: list,
    module: Module,
    game_state: dict | None = None,
    characters: list | None = None,
) -> tuple[list[dict], dict | None]:
    encounter_template = select_current_encounter_template(
        game_state or {},
        get_module_content(module),
        party=[
            {"id": str(character.id), "level": character.level or 1}
            for character in characters or []
        ],
    )
    if not (encounter_template or {}).get("authored_formation"):
        enemies = _build_enemies_from_initial_items(initial_enemies or [], module)
        if enemies:
            return enemies, None
    if encounter_template:
        enemies = _build_enemies_from_initial_items(
            _encounter_template_initial_enemy_items(encounter_template),
            module,
        )
        if enemies:
            _apply_template_roles_to_enemies(enemies, encounter_template)
            return enemies, encounter_template

    module_monsters = get_module_content(module).get("monsters", [])
    from services.physical_space_service import is_authored_module
    for monster in module_monsters[:3]:
        enemies.append(build_enemy_from_module(monster, authored_physical=is_authored_module(module)))

    if not enemies:
        enemies.append(_generic_fallback_enemy())
    return enemies, None


def _grid_data_from_encounter_template(template: dict | None) -> dict:
    if not template:
        return {}

    grid: dict = {
        "_encounter_template": {
            "id": template.get("id"),
            "name": template.get("name"),
            "objectives": list(template.get("objectives") or [])[:4],
            "terrain": list(template.get("terrain") or [])[:6],
            "cover": list(template.get("cover") or [])[:6],
            "hazards": list(template.get("hazards") or [])[:6],
            "enemy_roles": list(template.get("enemy_roles") or [])[:8],
        }
    }

    cover = list(template.get("cover") or [])
    terrain = list(template.get("terrain") or [])
    objectives = list(template.get("objectives") or [])
    hazards = list(template.get("hazards") or [])
    cover_text = _feature_text(cover)
    terrain_text = _feature_text(terrain)
    hazard_text = _feature_text(hazards)

    authored_cover_cells = _apply_authored_cell_features(grid, cover, default_terrain="wall")
    authored_terrain_cells = _apply_authored_cell_features(grid, terrain, default_terrain="terrain")
    _apply_authored_cell_features(grid, objectives, default_terrain="objective")
    authored_hazard_cells = _apply_authored_cell_features(grid, hazards, default_terrain="hazard")

    if cover_text and not authored_cover_cells:
        for cell in ("10_4", "10_5", "10_7", "10_8"):
            grid.setdefault(cell, "wall")
    if ("difficult" in terrain_text or "sparking" in terrain_text) and not authored_terrain_cells:
        for cell in ("11_6", "12_6", "11_7", "12_7"):
            grid.setdefault(cell, "difficult")
    if hazard_text and not authored_hazard_cells:
        for cell in ("13_5", "13_6"):
            grid.setdefault(cell, "hazard")
    return grid


def _feature_text(items: list) -> str:
    parts = []
    for item in items:
        if isinstance(item, dict):
            parts.extend(str(value) for value in item.values() if value not in (None, ""))
        else:
            parts.append(str(item))
    return " ".join(parts).lower()


def _apply_authored_cell_features(grid: dict, features: list, *, default_terrain: str) -> bool:
    placed = False
    for feature in features:
        if not isinstance(feature, dict):
            continue
        feature_cells = _feature_cells(feature)
        if not feature_cells:
            continue
        cell_metadata = {
            key: value
            for key, value in feature.items()
            if key not in {"cell", "cells", "position", "positions"}
        }
        cell_metadata.setdefault("terrain", _default_feature_terrain(feature, default_terrain))
        for cell in feature_cells:
            grid[cell] = dict(cell_metadata)
            placed = True
    return placed


def _feature_cells(feature: dict) -> list[str]:
    raw_values = []
    for key in ("cells", "cell", "positions", "position"):
        value = feature.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, (list, tuple)):
            raw_values.extend(value)
        else:
            raw_values.append(value)

    cells: list[str] = []
    for value in raw_values:
        cell = _coerce_grid_cell(value)
        if cell and cell not in cells:
            cells.append(cell)
    return cells


def _default_feature_terrain(feature: dict, fallback: str) -> str:
    existing = str(
        feature.get("terrain")
        or feature.get("type")
        or feature.get("kind")
        or feature.get("category")
        or ""
    ).strip().lower()
    if existing:
        return existing.replace("-", "_").replace(" ", "_")

    text = _feature_text([feature])
    if fallback == "terrain":
        if "difficult" in text or "sparking" in text:
            return "difficult"
        if "wall" in text or "cover" in text:
            return "wall"
    return fallback


def _coerce_grid_cell(value) -> str | None:
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if "_" in raw:
            x, y = raw.split("_", 1)
        elif "," in raw:
            x, y = raw.split(",", 1)
        else:
            return raw
    elif isinstance(value, dict):
        x, y = value.get("x"), value.get("y")
    else:
        return None
    try:
        return f"{int(x)}_{int(y)}"
    except (TypeError, ValueError):
        return None


def _authored_battlefield(module, state):
    from schemas.battlefield import AuthoredBattlefield
    from pydantic import ValidationError
    current = (state.get('location_graph') or {}).get('current_location_id')
    for index, scene in enumerate(get_module_content(module).get('scenes', [])):
        if not isinstance(scene, dict) or (scene.get('id') or f'scene_{index}') != current:
            continue
        if not scene.get('battlefield'):
            return {}
        try:
            field = AuthoredBattlefield.model_validate(scene['battlefield'])
        except (ValidationError, TypeError):
            return {}
        from services.physical_space_service import is_authored_module
        falls = [cell for cell in field.cells if cell.terrain == 'drop']
        if falls and not is_authored_module(module):
            return {}  # Legacy/model-parsed cells never acquire authored fall authority.
        grid = {'_battlefield_theme': field.theme, **{
            f'{c.x}_{c.y}': c.model_dump(
                exclude={'x', 'y', 'fall_from_z_ft', 'landing_z_ft'}, exclude_none=True)
            for c in field.cells
        }}
        if 'props' in field.model_fields_set:
            grid['interactive_props'] = [prop.model_dump() for prop in field.props]
        if falls:
            grid['_authored_fall_cells'] = {
                f'{cell.x}_{cell.y}': {'terrain': 'drop', 'label': cell.label,
                    'fall_from_z_ft': cell.fall_from_z_ft, 'landing_z_ft': cell.landing_z_ft}
                for cell in falls}
        return grid
    return {}


def _authored_start_positions(game_state, module, characters, enemies):
    """Use only a current-scene author formation that covers the entire roster."""
    from schemas.authored_module import AuthoredCombatStart
    from pydantic import ValidationError
    current = ((game_state or {}).get('location_graph') or {}).get('current_location_id')
    for index, scene in enumerate(get_module_content(module).get('scenes', [])):
        if not isinstance(scene, dict):
            continue
        if (scene.get('id') or f'scene_{index}') != current or not scene.get('combat_start'):
            continue
        try:
            layout = AuthoredCombatStart.model_validate(scene['combat_start'])
        except (ValidationError, TypeError):
            return None
        from services.physical_space_service import is_authored_module
        cells = [*layout.party, *(cell for group in layout.enemies.values() for cell in group),
                 *layout.objects.values()]
        if any(cell.z is not None for cell in cells) and not is_authored_module(module):
            return None
        if len(characters) > len(layout.party):
            return None
        positions = {str(c.id): cell.model_dump(exclude_none=True) for c, cell in zip(characters, layout.party)}
        used = {}
        for enemy in enemies:
            source = enemy.get('source_monster_id')
            cells = layout.enemies.get(source, [])
            slot = used.get(source, 0)
            if slot >= len(cells):
                return None
            positions[enemy['id']] = cells[slot].model_dump(exclude_none=True)
            used[source] = slot + 1
        return positions
    return None


def _initial_combat_positions(
    characters: list,
    enemies: list[dict],
    encounter_template: dict | None,
    *, grid_data: dict | None = None, reserved_cells=(),
) -> dict:
    positions = {}
    occupied: set[tuple[int, int]] = set(reserved_cells)
    for index, character in enumerate(characters):
        pos = _available_combat_start({"x": 2, "y": 3 + index}, occupied, grid_data)
        positions[str(character.id)] = pos
        occupied.add((pos["x"], pos["y"]))

    roles = _enemy_roles_by_name(encounter_template)
    for index, enemy in enumerate(enemies):
        role = roles.get(str(enemy.get("name") or "").lower(), "frontliner")
        pos = _enemy_position_for_role(role, index, occupied) if encounter_template else {"x": 17, "y": 8 + index}
        pos = _available_combat_start(pos, occupied, grid_data)
        positions[enemy["id"]] = pos
        occupied.add((pos["x"], pos["y"]))
    return positions


def _available_combat_start(preferred, occupied, grid_data):
    """Keep valid formations; overflow uses the nearest distinct standable cell."""
    from fastapi import HTTPException
    from services.combat_tactical_service import terrain_kind
    candidates = []
    for y in range(12):
        for x in range(20):
            cell = (grid_data or {}).get(f'{x}_{y}')
            if ((x, y) in occupied or terrain_kind(cell) in {'wall', 'blocking', 'blocker', 'total_cover'}
                    or isinstance(cell, dict) and cell.get('blocks_movement')):
                continue
            candidates.append((max(abs(x - preferred['x']), abs(y - preferred['y'])), y, x))
    if not candidates:
        raise HTTPException(409, '战场没有足够的可站空格，无法安排所有参战者；请调整遭遇人数或场地。')
    _, y, x = min(candidates)
    return {'x': x, 'y': y}


def _enemy_roles_by_name(encounter_template: dict | None) -> dict[str, str]:
    roles = {}
    for item in (encounter_template or {}).get("enemy_roles") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        roles[str(item.get("name")).lower()] = normalize_tactical_role(item.get("role"), "striker")
    return roles


def _enemy_position_for_role(role: str, index: int, occupied: set[tuple[int, int]]) -> dict:
    role = normalize_tactical_role(role, "striker")
    if role in {"controller", "healer"}:
        candidates = [(18, 4), (18, 7), (17, 5), (17, 8)]
    elif role == "skirmisher":
        candidates = [(16, 3), (16, 9), (15, 2), (15, 10)]
    elif role == "defender":
        candidates = [(15, 5), (15, 7), (14, 6), (16, 6)]
    else:
        candidates = [(15, 6), (15, 5), (15, 7), (16, 6)]

    for x, y in [*candidates, (17, 8 + index)]:
        if 0 <= x < 20 and 0 <= y < 12 and (x, y) not in occupied:
            return {"x": x, "y": y}
    return {"x": 17, "y": max(0, min(11, 8 + index))}


def _apply_template_roles_to_enemies(enemies: list[dict], encounter_template: dict | None) -> None:
    roles = _enemy_roles_by_name(encounter_template)
    for enemy in enemies:
        name = str(enemy.get("name") or "").lower()
        if name in roles:
            enemy["tactical_role"] = roles[name]


def _build_enemies_from_initial_items(items: list, module: Module) -> list[dict]:
    enemies: list[dict] = []
    parsed = get_module_content(module)
    parsed_monsters = {
        monster["name"]: monster
        for monster in parsed.get("monsters", [])
        if isinstance(monster, dict) and monster.get("name")
    }
    monsters_by_id = {m["id"]: m for m in parsed.get("monsters", [])
                      if isinstance(m, dict) and isinstance(m.get("id"), str)}
    for item in items:
        if isinstance(item, str):
            item = {"name": item}
        name = item.get("name", "Unknown Creature") if isinstance(item, dict) else str(item)
        reference_id = item.get("monster_id") if isinstance(item, dict) else None
        base = (monsters_by_id.get(reference_id) if isinstance(reference_id, str) else None) if reference_id is not None else parsed_monsters.get(name)
        if base:
            from services.physical_space_service import is_authored_module
            enemy = build_enemy_from_module(base, authored_physical=is_authored_module(module))
            if isinstance(item, dict) and item.get("hp_current"):
                enemy["hp_current"] = item["hp_current"]
        else:
            enemy = _fallback_enemy_from_dm(item, name)
        if isinstance(item, dict) and item.get("tactical_role"):
            enemy["tactical_role"] = normalize_tactical_role(
                item.get("tactical_role"),
                enemy.get("tactical_role", "striker"),
            )
        elif isinstance(item, dict) and item.get("role"):
            enemy["tactical_role"] = normalize_tactical_role(
                item.get("role"),
                enemy.get("tactical_role", "striker"),
            )
        enemies.append(enemy)
    return enemies


def _fallback_enemy_from_dm(item, name: str) -> dict:
    item = item if isinstance(item, dict) else {}
    scores = item.get("ability_scores") or {}
    ability_modifiers = _ability_modifiers(scores)
    saving_throws = dict(item.get("saving_throws") or {})
    skill_modifiers = dict(item.get("skills") or {})
    multiattack = max(1, int(item.get("multiattack") or item.get("attacks_max") or 1))
    recharge_abilities = normalize_recharge_abilities(item)
    enemy = {
        "id": f"enemy_{uuid.uuid4().hex[:8]}",
        "name": name,
        "type": item.get("type") or item.get("creature_type") or item.get("creatureType"),
        "hp_dice": item.get("hp_dice"),
        "hp_current": item.get("hp", 20),
        "hp_max": item.get("hp", 20),
        "cr": item.get("cr", item.get("challenge_rating", item.get("challenge"))),
        "xp": item.get("xp"),
        "ac": item.get("ac", 13),
        "ac_source": item.get("ac_source"),
        "conditions": [],
        "dead": False,
        "ability_scores": scores,
        "saving_throws": saving_throws,
        "skills": skill_modifiers,
        "attack_bonus": item.get("attack_bonus", 3),
        "damage_dice": item.get("damage_dice", "1d6+2"),
        "damage_type": item.get("damage_type", "钝击"),
        "speed": item.get("speed", 30),
        "senses": item.get("senses"),
        "languages": _list_field(item.get("languages")),
        "resistances": item.get("resistances", []),
        "immunities": item.get("immunities", []),
        "vulnerabilities": item.get("vulnerabilities", []),
        "condition_immunities": item.get("condition_immunities", []),
        "special_abilities": item.get("special_abilities", []),
        "actions": item.get("actions", []),
        **({'equipment': deepcopy(item['equipment'])} if isinstance(item.get('equipment'), dict) else {}),
        **{key: deepcopy(item[key]) for key in ('multiattack_actions', 'multiattack_sequence') if key in item},
        "legendary_actions": item.get("legendary_actions", []),
        "recharge_abilities": recharge_abilities,
        "multiattack": multiattack,
        "attacks_max": multiattack,
        "pack_tactics": bool(item.get("pack_tactics", False)),
        "tactical_role": infer_enemy_tactical_role(item),
        "ai_behavior": dict(item.get('ai_behavior') or {}) if isinstance(item.get('ai_behavior'), dict) else {},
        "tactics": item.get("tactics", "直接攻击最近的目标"),
        "is_player": False,
        "initiative": ability_modifiers["dex"],
        "derived": {
            "hp_max": item.get("hp", 20),
            "ac": item.get("ac", 13),
            "attack_bonus": item.get("attack_bonus", 3),
            "initiative": ability_modifiers["dex"],
            "ability_modifiers": ability_modifiers,
            "saving_throws": saving_throws,
            "skill_modifiers": skill_modifiers,
        },
    }
    enemy["legendary_resistances"] = item.get(
        "legendary_resistances",
        item.get("legendary_resistance_uses", item.get("legendary_resistance", 0)),
    )
    enemy["legendary_resistances_remaining"] = item.get("legendary_resistances_remaining")
    initialize_legendary_resistances(enemy)
    initialize_legendary_actions(enemy)
    from services.combat_enemy_weapon_service import initialize_enemy_weapons
    initialize_enemy_weapons(enemy, fresh_instance=True)
    from services.armor_proficiency_service import initialize_stat_block_armor
    initialize_stat_block_armor(enemy)
    return enemy


def _generic_fallback_enemy() -> dict:
    enemy = {
        "id": f"enemy_{uuid.uuid4().hex[:8]}",
        "name": "敌对生物",
        "hp_current": 30,
        "hp_max": 30,
        "ac": 13,
        "conditions": [],
        "dead": False,
        "attack_bonus": 4,
        "damage_dice": "1d8+2",
        "damage_type": "钝击",
        "resistances": [],
        "immunities": [],
        "vulnerabilities": [],
        "condition_immunities": [],
        "special_abilities": [],
        "actions": [],
        "legendary_actions": [],
        "recharge_abilities": [],
        "multiattack": 1,
        "attacks_max": 1,
        "tactical_role": "striker",
        "tactics": "直接攻击最近的目标",
        "is_player": False,
        "initiative": 1,
        "derived": {
            "hp_max": 30,
            "ac": 13,
            "attack_bonus": 4,
            "ability_modifiers": {
                "str": 2,
                "dex": 1,
                "con": 1,
                "int": -1,
                "wis": 0,
                "cha": -1,
            },
        },
    }
    initialize_legendary_resistances(enemy)
    initialize_legendary_actions(enemy)
    return enemy
