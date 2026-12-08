import json

from schemas.chronicle import legacy_entries
from schemas.game_schemas import GameState
from services.context_builder_multiplayer import build_multiplayer_context
from services.context_builder_memory import build_adventure_focus
from services.character_rest_resources import preview_short_rest_recovery
from services.dnd_rules import (
    SPELL_PREPARATION_TYPE, _normalize_class,
    get_effective_derived, get_effective_hp_base, get_life_state,
)
from services.dm_styles import get_dm_style
from services.exploration_rules_service import build_exploration_context
from services.location_graph_service import build_location_graph_context
from services.loot_service import public_loot_pool
from services.gameplay_domain import controller_for, read_gameplay_state
from services.world_entity_reconciliation import enemy_life_state

ENEMY_FIELDS = [
    "id", "name", "hp_current", "hp_max", "ac", "conditions",
    "actions", "ability_scores", "speed", "resistances", "immunities",
    "special_abilities", "tactics", "dead",
]

CHAR_FIELDS = [
    "id", "name", "race", "char_class", "level", "gender", "gender_label",
    "hp_current", "hp_max", "ac", "initiative",
    "proficiency_bonus", "attack_bonus", "spell_save_dc",
    "ability_modifiers", "spell_slots", "conditions",
    "death_saves", "concentration", "known_spells",
    "prepared_spells", "spell_preparation_type", "hit_dice_remaining",
    "cantrips", "equipped", "active_effects",
    "proficient_skills", "proficient_saves",
    "feats",
    "is_player", "personality", "backstory", "chronicle_legacy",
    "speech_style", "combat_preference", "catchphrase",
]


def build_character_snapshot(char) -> dict:
    base_derived = char.derived or {}
    derived = get_effective_derived(char)
    base_hp_max = get_effective_hp_base(char, base_derived)
    return {
        "id": char.id,
        "name": char.name,
        "gender": getattr(char, 'gender', None) or 'unspecified',
        "gender_label": getattr(char, 'gender_label', None) or '',
        "race": char.race,
        "char_class": char.char_class,
        "level": char.level,
        "hp_current": char.hp_current,
        "hp_max": derived.get("hp_max", char.hp_current),
        "base_hp_max": base_hp_max,
        "chronicle_legacy": legacy_entries(char),
        "ac": derived.get("ac", 10),
        "initiative": derived.get("initiative", 0),
        "proficiency_bonus": derived.get("proficiency_bonus", 2),
        "attack_bonus": derived.get("attack_bonus", 2),
        "spell_save_dc": derived.get("spell_save_dc", 10),
        "ability_modifiers": derived.get("ability_modifiers", {}),
        "spell_slots": char.spell_slots or {},
        "conditions": char.conditions or [],
        "death_saves": char.death_saves or {"successes": 0, "failures": 0, "stable": False},
        "life_state": get_life_state(char),
        "concentration": char.concentration,
        "known_spells": char.known_spells or [],
        "prepared_spells": getattr(char, "prepared_spells", None) or [],
        "spell_preparation_type": SPELL_PREPARATION_TYPE.get(_normalize_class(char.char_class)),
        "hit_dice_remaining": (
            char.level if getattr(char, "hit_dice_remaining", None) is None
            else char.hit_dice_remaining
        ),
        "cantrips": char.cantrips or [],
        "proficient_skills": char.proficient_skills or [],
        "proficient_saves": char.proficient_saves or [],
        "feats": getattr(char, "feats", None) or [],
        "is_player": char.is_player,
        "personality": char.personality or "",
        "backstory": char.backstory or "",
        "speech_style": char.speech_style or "",
        "combat_preference": char.combat_preference or "",
        "catchphrase": char.catchphrase or "",
        "gold": (getattr(char, "equipment", {}) or {}).get("gold", 0),
        "equipped": getattr(char, "equipment", {}) or {},
        "active_effects": getattr(char, "active_effects", {}) or {},
        "class_resources": getattr(char, "class_resources", {}) or {},
    }


def build_reward_context(game_state: dict) -> dict:
    loot_pool = game_state.get("loot_pool") if isinstance(game_state.get("loot_pool"), dict) else {}
    raw_items = [
        item for item in list(loot_pool.get("items") or [])
        if isinstance(item, dict)
    ] if isinstance(loot_pool, dict) else []
    items = public_loot_pool(loot_pool).get("items", [])
    available = [_reward_item_summary(item) for item in items if isinstance(item, dict) and item.get("status") == "available"]
    claimed = [_reward_item_summary(item) for item in items if isinstance(item, dict) and item.get("status") == "claimed"]
    hidden = [
        _reward_item_summary(item)
        for item in raw_items
        if str(item.get("status") or "hidden") == "hidden"
    ]
    return {
        "available_count": len(available),
        "claimed_count": len(claimed),
        "hidden_count": len(hidden),
        "available_loot": available[:8],
        "claimed_loot": claimed[:8],
        "discoverable_loot_hints": hidden[:8],
    }


def _reward_item_summary(item: dict) -> dict:
    return {
        key: item.get(key)
        for key in (
            "id",
            "name",
            "category",
            "amount",
            "rarity",
            "cost",
            "source",
            "claim_mode",
            "claimed_by_name",
        )
        if item.get(key) is not None
    }


def build_game_state_payload(
    *,
    session,
    characters: list,
    combat_state=None,
    current_actor_id: str | None = None,
) -> dict:
    game_state_data = GameState.model_validate(session.game_state or {})

    actor_name = None
    if current_actor_id:
        for char in characters:
            if char.id == current_actor_id:
                actor_name = char.name
                break

    state = {
        "session_id": session.id,
        "combat_active": session.combat_active,
        "current_scene": session.current_scene or "",
        "round_number": 0,
        "characters": [],
        "enemies": [],
        "turn_order": [],
        "current_turn": None,
        "current_actor_id": current_actor_id,
        "current_actor_name": actor_name,
    }

    dm_style = get_dm_style((session.game_state or {}).get("dm_style"))
    state["dm_style"] = {
        "key": dm_style.key,
        "label": dm_style.label,
        "summary": dm_style.summary,
    }
    state["dm_style_prompt"] = dm_style.prompt

    if session.is_multiplayer:
        state["multiplayer_context"] = build_multiplayer_context(
            session=session,
            characters=characters,
            current_actor_id=current_actor_id,
        )

    from services.banishment_world_service import present_in_scene, public_presence
    present_characters = [char for char in characters if present_in_scene(char, session)]
    state["characters"] = [build_character_snapshot(char) for char in present_characters]
    state['absent_party'] = [{'id': char.id, 'name': char.name, 'presence': public_presence(char, session),
        'life_state': get_life_state(char)} for char in characters if not present_in_scene(char, session)]
    gameplay = read_gameplay_state(session)
    state["rules_profile"] = gameplay.rules.model_dump(mode="json")
    state["world_state"] = gameplay.world.model_dump(mode="json")
    if gameplay.adjudication.disguises and not session.combat_active:
        from services.exploration_appearance_observer_service import npc_appearance_context
        actor = next((char for char in present_characters if str(char.id) == str(current_actor_id)), None)
        if views := npc_appearance_context(session, gameplay, actor):
            state['npc_appearance_perceptions'] = views
    from services.world_state_service import effective_rest_conditions
    state["world_state"]["rest_conditions"] = effective_rest_conditions(session, gameplay).model_dump(mode="json")
    state["progression"] = {"milestones": [item.model_dump(mode="json") for item in gameplay.progression.milestones.values()], "achieved_ids": list(gameplay.progression.awards)}
    active_check = gameplay.adjudication.checks.get(gameplay.adjudication.active_check_id or "")
    if active_check and active_check.phase == "resolved" and active_check.actor_character_id == current_actor_id:
        state["resolved_check"] = {"check_id":active_check.id,"context":active_check.context,"result":active_check.result}
    state["recent_actor_checks"] = [
        {"action": check.context[:300], "check_type": check.check_type,
         "success": check.result.get("success")}
        for check in gameplay.adjudication.checks.values()
        if check.phase == "completed" and check.actor_character_id == current_actor_id
    ][-3:]
    state["adventure_focus"] = build_adventure_focus(session)
    state["last_encounter_result"] = (session.game_state or {}).get("last_encounter_result")
    # Read-only rest context: narrative must not stand in for a rest receipt.
    pending_rest = gameplay.rests.pending
    last_rest = max(gameplay.rests.results.values(), key=lambda r: r.get("world_time_minutes", -1), default={})
    state["rest_context"] = {
        "last_result": ({key: last_rest.get(key) for key in (
            "rest_type", "status", "started_at_minute", "elapsed_minutes", "world_time_minutes", "interrupted")}
            if last_rest else None),
        "pending": ({
            "rest_type": pending_rest.rest_type,
            "character_ids": list(pending_rest.character_ids),
            "awaiting_player_count": len(set(pending_rest.required_user_ids) - set(pending_rest.accepted_user_ids)),
        } if pending_rest else None),
        "preparation_available_character_ids": (
            list(gameplay.rests.preparation_windows) if not session.combat_active else []
        ),
    }
    for snapshot, character in zip(state["characters"], present_characters):
        snapshot["controller"] = controller_for(session, character, state=gameplay).model_dump(mode="json")
        snapshot["is_player"] = snapshot["controller"]["kind"] == "human"
        if not session.combat_active:
            snapshot["short_rest_preview"] = preview_short_rest_recovery(character)
    state["exploration_context"] = build_exploration_context(state["characters"])
    state["location_graph_context"] = build_location_graph_context(session.game_state or {})
    state["reward_context"] = build_reward_context(session.game_state or {})

    if session.combat_active and combat_state:
        state["round_number"] = combat_state.round_number
        state["turn_order"] = combat_state.turn_order or []
        state["current_turn"] = (
            combat_state.turn_order[combat_state.current_turn_index]["character_id"]
            if combat_state.turn_order else None
        )

        game_state_data = GameState.model_validate(session.game_state or {})
        for enemy in game_state_data.enemies:
            enemy_dict = enemy.model_dump()
            filtered = {k: enemy_dict[k] for k in ENEMY_FIELDS if k in enemy_dict}
            state["enemies"].append(filtered)

        state["entity_positions"] = combat_state.entity_positions or {}

    if not session.combat_active and game_state_data.enemies:
        # Combat ends before the next exploration prompt. Keep the submitted
        # outcomes available so static NPC text cannot silently revive a foe.
        fields = ('id', 'name', 'hp_current', 'hp_max', 'conditions', 'dead')
        state['previous_encounter'] = {
            **((session.game_state or {}).get('previous_encounter') or {}),
            'enemies': [{**{key: value for key, value in enemy.model_dump().items() if key in fields},
                         'dead': enemy_life_state(enemy.model_dump()) == 'dead',
                         'life_state': enemy_life_state(enemy.model_dump())}
                        for enemy in game_state_data.enemies],
        }

    return state


def build_game_state_json(
    *,
    session,
    characters: list,
    combat_state=None,
    current_actor_id: str | None = None,
) -> str:
    return json.dumps(
        build_game_state_payload(
            session=session,
            characters=characters,
            combat_state=combat_state,
            current_actor_id=current_actor_id,
        ),
        ensure_ascii=False,
    )
