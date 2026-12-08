"""
api.combat._shared — 战斗模块的共享常量 / 单例 / 辅助函数。

这里定义的每样东西被多个端点模块调用。改动前请用 grep 确认影响范围。
"""
import asyncio

from services.combat_public_projection_service import public_combat_payload as _public_spell_save_prompt

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from models import Character, Session, CombatState
from services.character_visibility import CharacterView, viewer_matches_character as _viewer_matches_character
from services.combat_smite_service import project_pending_smites
from services.combat_reaction_command_service import project_pending_reactions, has_pending_reaction
from api.deps import entity_snapshot, serialize_combat, broadcast_to_session
from services.combat_service import CombatService
from services.combat_concentration_service import do_concentration_check as _do_concentration_check
from services.combat_condition_duration_service import (
    tick_character_conditions as _tick_conditions_char,
    tick_enemy_conditions as _tick_conditions_enemy,
)
from services.combat_grid_service import (
    ai_move_toward as _ai_move_toward,
    check_attack_range as _check_attack_range,
    chebyshev_distance as _chebyshev,
    chebyshev_distance as _chebyshev_dist,
    has_adjacent_enemy as _has_adjacent_enemy,
    has_ally_adjacent_to as _has_ally_adjacent_to,
)
from services.combat_opportunity_attack_service import (
    resolve_opportunity_attacks as _resolve_opportunity_attacks,
)
from services.combat_turn_state_service import (
    DEFAULT_TURN_STATE as _DEFAULT_TS,
    get_turn_state as _get_ts,
    reset_turn_state as _reset_ts,
    save_turn_state as _save_ts,
)
from services.combat_turn_limits_service import (
    calculate_entity_turn_limits as _calc_entity_turn_limits,
)
from services.enemy_inspect_service import build_enemy_inspect_snapshot
from services.character_roster import CharacterRoster
from services.combat_ai_control_service import (
    ai_combat_driver_user_id,
    user_can_drive_ai_combat,
)

svc = CombatService()
_TURN_ADVANCE_LOCKS: dict[str, asyncio.Lock] = {}
_ACTIVE_LAIR_PROMPT_KEY = "active_lair_action_prompt"
_ACTIVE_LEGENDARY_PROMPT_KEY = "active_legendary_action_prompt"


def _combat_turn_token(combat: CombatState, current: dict | None = None) -> str:
    turn_index = combat.current_turn_index or 0
    if current is None:
        turn_order = combat.turn_order or []
        current = turn_order[turn_index] if 0 <= turn_index < len(turn_order) else {}
    actor_id = current.get("character_id") or current.get("id") or ""
    return f"{combat.round_number or 1}:{turn_index}:{actor_id}"


def _assert_expected_turn_token(
    combat: CombatState,
    expected_token: str | None,
    *,
    detail_prefix: str = "Combat action",
) -> None:
    if not expected_token:
        return
    current_token = _combat_turn_token(combat)
    if expected_token != current_token:
        raise HTTPException(409, f"{detail_prefix} token is stale; refresh combat state")


def _get_turn_advance_lock(session_id: str) -> asyncio.Lock:
    lock = _TURN_ADVANCE_LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _TURN_ADVANCE_LOCKS[session_id] = lock
    return lock


def _release_turn_advance_lock(session_id: str) -> bool:
    lock = _TURN_ADVANCE_LOCKS.get(session_id)
    if lock is None or lock.locked():
        return False
    _TURN_ADVANCE_LOCKS.pop(session_id, None)
    return True


def _active_ai_control_prompt_payload(session: Session) -> dict:
    """Return persisted lair/legendary prompt fields for direct combat refresh."""
    from services.combat_boss_command_service import identify_boss_prompt
    state = session.game_state or {}
    lair_prompt = state.get(_ACTIVE_LAIR_PROMPT_KEY)
    legendary_prompt = None if lair_prompt else state.get(_ACTIVE_LEGENDARY_PROMPT_KEY)
    return {
        "lair_action_prompt": identify_boss_prompt(lair_prompt, session_id=session.id),
        "legendary_action_prompt": (
            identify_boss_prompt(legendary_prompt, session_id=session.id)
        ),
    }


def _set_active_ai_control_prompt(
    session: Session,
    *,
    lair_action_prompt: dict | None = None,
    legendary_action_prompt: dict | None = None,
    combat=None,
) -> None:
    """Persist the one active monster-control window that may survive refresh."""
    state = dict(session.game_state or {})
    from services.combat_boss_command_service import identify_boss_prompt
    for prompt in (lair_action_prompt, legendary_action_prompt):
        if prompt:
            prompt.update(identify_boss_prompt(prompt, session_id=session.id, combat=combat))
    if lair_action_prompt:
        state[_ACTIVE_LAIR_PROMPT_KEY] = lair_action_prompt
        state.pop(_ACTIVE_LEGENDARY_PROMPT_KEY, None)
    elif legendary_action_prompt:
        state[_ACTIVE_LEGENDARY_PROMPT_KEY] = legendary_action_prompt
        state.pop(_ACTIVE_LAIR_PROMPT_KEY, None)
    else:
        state.pop(_ACTIVE_LAIR_PROMPT_KEY, None)
        state.pop(_ACTIVE_LEGENDARY_PROMPT_KEY, None)
    session.game_state = state
    flag_modified(session, "game_state")


def _clear_active_ai_control_prompt(session: Session) -> None:
    _set_active_ai_control_prompt(session)


async def _build_combat_snapshot(
    db: AsyncSession,
    session: Session,
    combat: CombatState,
    *,
    viewer_character_id: CharacterView = None,
) -> dict:
    """Return the full combat payload consumed by HTTP and realtime clients."""
    state = session.game_state or {}
    enemies = state.get("enemies", []) or []
    entities: dict = {}
    material_actors = []
    viewer_ids = {viewer_character_id} if isinstance(viewer_character_id, str) else set(viewer_character_id or [])
    seen_character_ids: set[str] = set()
    from services.character_control_service import is_ai_controlled
    from services.gameplay_domain import controller_for
    from services.gameplay_domain import public_gameplay_state
    from services.entity_visual_service import public_entity_portrait
    known_facts = public_gameplay_state(session, viewer_character_id=viewer_character_id)["world"]["facts"]

    async def add_character(character_id: str | None = None, character: Character | None = None) -> None:
        if character is None and character_id:
            character = await db.get(Character, character_id)
        if not character:
            return
        cid = str(character.id)
        material_actors.append(character)
        entities[cid] = entity_snapshot(character, is_enemy=False)
        entities[cid]["is_player"] = not is_ai_controlled(session, character)
        entities[cid]["controller"] = controller_for(session, character).model_dump(mode="json")
        seen_character_ids.add(cid)

    roster = CharacterRoster(db, session)
    for character in await roster.party():
        await add_character(character=character)

    for turn in combat.turn_order or []:
        if not isinstance(turn, dict) or turn.get("is_enemy"):
            continue
        character_id = turn.get("character_id") or turn.get("id")
        if character_id and str(character_id) not in seen_character_ids:
            await add_character(character_id=str(character_id))

    from services.dnd_subclass_progression import has_improved_minor_illusion
    from services.spell_material_service import material_error, material_status, subtle_material_status
    from services.artificer_initiate_service import SOURCE_ID as INITIATE_SOURCE, action_options
    from services.combat_prop_service import prop_attack_ranges, public_combat_props
    from services.spell_service import spell_service
    component_others = [*material_actors, *enemies]
    for character in material_actors:
        entity = entities[str(character.id)]
        entity['spell_material_status'] = material_status(character, others=component_others)
        if not session.is_multiplayer or str(character.id) in viewer_ids:
            entity['derived']['prop_attack_ranges'] = prop_attack_ranges(character)
            try:
                initiate = action_options(character)
            except (HTTPException, ValueError, TypeError):
                initiate = None
            if initiate is not None:
                spell = spell_service.get(initiate['spell'])
                entity['derived']['artificer_initiate_casting'] = {**initiate,
                    'component_status': material_error(character, spell, others=component_others, spell_resource=INITIATE_SOURCE),
                    'subtle_component_status': material_error(character, spell, others=component_others,
                        spell_resource=INITIATE_SOURCE, omit_verbal_somatic=True)}
            if has_improved_minor_illusion(character):
                entity['improved_minor_illusion'] = True
            subtle_status = subtle_material_status(character, others=component_others)
            if subtle_status is not None:
                entity['spell_subtle_material_status'] = subtle_status

    from services.world_entity_reconciliation import enemy_life_state
    for enemy in enemies:
        enemy_id = enemy.get("id")
        if not enemy_id:
            continue
        derived = enemy.get("derived") or {}
        hp_max = derived.get("hp_max", enemy.get("hp_max", 10))
        ac = derived.get("ac", enemy.get("ac", 10))
        from services.dnd_rules import get_temporary_hp
        enemy_snapshot = {
            "temporary_hp": get_temporary_hp(enemy),
            "concentration": enemy.get('concentration'),
            "id": str(enemy_id),
            "name": enemy.get("name", "Enemy"),
            "is_player": False,
            "is_enemy": True,
            "life_state": enemy_life_state(enemy),
            "surrendered": enemy_life_state(enemy) == "surrendered",
            "hp_current": enemy.get("hp_current", 0),
            "hp_max": hp_max,
            "ac": ac,
            "conditions": enemy.get("conditions", []),
            "condition_durations": enemy.get("condition_durations", {}),
            "derived": {**derived, "hp_max": hp_max, "ac": ac},
        }
        for resource_key in ("legendary_action_uses", "legendary_action_uses_remaining"):
            if resource_key in enemy:
                enemy_snapshot[resource_key] = enemy.get(resource_key)
        enemy_snapshot.update(build_enemy_inspect_snapshot(
            enemy,
            viewer_character_id=viewer_character_id,
        ))
        portrait = public_entity_portrait(enemy.get("visual"),
            viewer_character_id=viewer_character_id, known_fact_ids=known_facts)
        if portrait:
            enemy_snapshot["portrait"] = portrait
        entities[str(enemy_id)] = enemy_snapshot

    from services.combat_disguise_service import public_disguise_concentration
    for identity, entity in entities.items():
        if identity not in viewer_ids and 'concentration' in entity:
            entity['concentration'] = public_disguise_concentration(entity['concentration'])

    projected_states = await project_pending_reactions(db, combat, project_pending_smites(combat))
    from services.combat_held_item_service import public_ground_items
    ground = {}
    for character in await roster.party():
        if str(character.id) in viewer_ids:
            ground.update({entry['id']: entry for entry in public_ground_items(session, combat, viewer=character)})
    from services.encounter_objectives import objective_progress
    from services.spell_consent_service import public_consents
    from services.combat_banishment_hooks import public_banishments
    from services.combat_object_service import public_combat_objects
    from services.combat_blight_plant_service import public_combat_plants
    from services.combat_ice_storm_terrain_service import TERRAIN_OVERLAY_KEY, project_ice_storm_terrain
    for entity_id, status in public_banishments(combat).items():
        if entity_id in entities:
            entities[entity_id]["banishment"] = status
    combat_view = serialize_combat(combat)
    grid_view = combat_view['grid_data']
    props = public_combat_props(grid_view)
    grid_view.pop('interactive_props', None)
    overlays = grid_view.pop(TERRAIN_OVERLAY_KEY, [])
    other_overlays = [row for row in overlays if isinstance(row, dict) and row.get('effect') != 'ice_storm'] if isinstance(overlays, list) else []
    active_overlays = [*other_overlays, *project_ice_storm_terrain(session, combat)]
    if active_overlays:
        grid_view[TERRAIN_OVERLAY_KEY] = active_overlays
    if state.get('_feather_fall_motion') and viewer_ids:
        from services.feather_fall_motion_service import public_feather_fall_descents
        combat_view['feather_fall_descents'] = public_feather_fall_descents(session, viewer_ids, combat=combat)
    from services.combat_slow_spell_delay_service import completed_manual_ai_spell_ids
    turn_states = _project_turn_states_for_viewer(
        projected_states,
        viewer_character_id=viewer_character_id,
        public_ready_action_actor_ids={str(enemy.get("id")) for enemy in enemies if enemy.get("id")},
    )
    for actor_id, spell_ids in completed_manual_ai_spell_ids(session, combat.id, viewer_ids).items():
        if actor_id in turn_states:
            turn_states[actor_id]['completed_slow_spell_ids'] = spell_ids
    return {
        **combat_view,
        'objective_progress': objective_progress(combat, entities),
        "reaction_pending": has_pending_reaction(projected_states),
        "turn_order": [
            {**entry, "is_player": entities[entry["character_id"]]["is_player"]}
            if entry.get("character_id") in seen_character_ids else dict(entry)
            for entry in combat.turn_order or []
        ],
        "combat_revision": int(session.combat_revision or 0),
        "entities": entities,
        "objects": public_combat_objects(session, combat, viewer_character_id=viewer_character_id),
        "plants": public_combat_plants(session, combat, viewer_character_id=viewer_character_id),
        "ground_items": list(ground.values()),
        "interactive_props": props,
        "spell_consents": await public_consents(db, session, combat, await roster.party(), viewer_ids),
        "turn_states": turn_states,
    }


# ── 多人联机：战斗状态广播辅助 ──────────────────────────
# 在 commit 后调用，向房间所有 WS 连接广播一次最新战斗状态。
# 单人模式静默跳过。

from pydantic import BaseModel as _PydBase   # 局部 import 避免顶部污染


async def _broadcast_combat(
    session: Session,
    combat: CombatState | None,
    event: _PydBase,
    db: AsyncSession | None = None,
) -> None:
    """
    广播一个战斗相关 WS 事件。调用方构造 Pydantic 实例
    （`schemas.ws_events.CombatUpdate / TurnChanged / EntityMoved` 等），
    `combat` 和 `current_entity_id` 字段如果未填，由本函数自动注入。

    单人模式静默跳过。
    """
    from services.state_revision_service import COMBAT_BATCH_KEY
    if db is not None and db.sync_session.info.get(COMBAT_BATCH_KEY):
        return
    if not session.is_multiplayer:
        return

    payload = event.model_dump(mode="json")
    payload["session_revision"] = int(session.session_revision or 0)
    payload["combat_revision"] = int(session.combat_revision or 0)

    # Outcome cleanup deletes CombatState before callers broadcast. Never let a
    # stale ORM reference resurrect that deleted row as a per-viewer snapshot.
    if combat is not None and db is not None and payload.get("combat_over") is True:
        persisted_combat_id = await db.scalar(
            select(CombatState.id).where(CombatState.id == combat.id)
        )
        if persisted_combat_id is None:
            combat = None
            payload["combat"] = None
            payload["current_entity_id"] = None

    # 自动注入通用字段
    if combat is not None:
        if payload.get("combat") is None and db is None:
            payload["combat"] = (
                await _build_combat_snapshot(db, session, combat)
                if db is not None
                else serialize_combat(combat)
            )
        if payload.get("current_entity_id") is None and combat.turn_order:
            try:
                cur = combat.turn_order[combat.current_turn_index or 0]
                payload["current_entity_id"] = cur.get("character_id") if isinstance(cur, dict) else None
            except (IndexError, AttributeError):
                pass

    await _send_combat_payload(session, combat, payload, db)


async def _send_combat_payload(
    session: Session,
    combat: CombatState | None,
    payload: dict,
    db: AsyncSession | None,
) -> None:
    from services.combat_hazard_decision_service import public_hazard_choices
    payload = public_hazard_choices(_inject_current_entity_id(payload, combat))
    if combat is not None and db is not None:
        from services.ws_manager import ws_manager

        viewer_character_ids = await _viewer_character_ids_by_user(db, session)
        driver_user_id = (
            await _ai_combat_driver_user_id(db, session)
            if _payload_has_ai_control_prompt(payload)
            else None
        )
        viewer_user_ids = await ws_manager.online_users(session.id)
        if not viewer_user_ids:
            if payload.get("combat") is None:
                payload = {
                    **payload,
                    "combat": await _build_combat_snapshot(db, session, combat),
                }
            await broadcast_to_session(session, _project_receipt_turn_states(
                _public_spell_save_prompt(payload), viewer_character_id=None))
            return
        for viewer_user_id in viewer_user_ids:
            viewer_character_id = viewer_character_ids.get(str(viewer_user_id))
            viewer_payload = {
                **payload,
                "combat": await _build_combat_snapshot(
                    db,
                    session,
                    combat,
                    viewer_character_id=viewer_character_id,
                ),
            }
            viewer_payload = _project_combat_event_for_viewer(
                viewer_payload,
                viewer_character_id=viewer_character_id,
                viewer_can_drive_ai_combat=(
                    driver_user_id is not None
                    and str(driver_user_id) == str(viewer_user_id)
                ),
            )
            await ws_manager.send_to_user(session.id, viewer_user_id,
                _project_receipt_turn_states(viewer_payload, viewer_character_id=viewer_character_id))
        return
    await broadcast_to_session(session, _project_receipt_turn_states(
        _public_spell_save_prompt(payload), viewer_character_id=None))


def _project_turn_states_for_viewer(
    turn_states: dict,
    *,
    viewer_character_id: CharacterView,
    public_ready_action_actor_ids: set[str] | None = None,
) -> dict:
    from services.combat_hazard_decision_service import public_hazard_choices
    from services.combat_slow_spell_delay_service import DELAYED_SPELL, delayed_spell_choices, manual_ai_spell_pending

    raw_turn_states = turn_states
    turn_states = _public_spell_save_prompt(public_hazard_choices(turn_states), viewer_character_id=viewer_character_id)
    private_keys = {
        "slow_spell_completions",
        "completed_slow_spell_ids",
        "pending_attack",
        "pending_attack_intent",
        "pending_spell",
        "pending_smite",
        "pending_attack_reaction",
        "pending_spell_reaction",
        "pending_bardic_spell_save_reaction",
        "resume_spell_reaction",
        "ai_attack_continuation", "ai_action_in_progress", "ai_continue_turn", "ai_start_token",
        "ai_spell_continuation",
        "pending_indomitable",
        "pending_maneuver_save",
        "pending_reaction_save",
        "pending_riposte",
        "pending_protection",
        "pending_ready_trigger",
        "pending_opportunity_trigger",
        "pending_movement_maneuver",
        "pending_commanders_attack",
        "pending_maneuver_move",
        "pending_rally_choice",
        "pending_temporary_hp_choice",
        "pending_weapon_dice",
    }
    projected: dict = {}
    public_ready_action_actor_ids = public_ready_action_actor_ids or set()
    for entity_id, state in dict(turn_states or {}).items():
        if entity_id == '_source_maneuvers':
            continue
        if not isinstance(state, dict):
            projected[entity_id] = state
            continue
        declaration = state.get('pending_attack_declaration')
        from services.combat_move_continuation_service import public_move_state
        state = public_move_state(state)
        state = {key: value for key, value in state.items() if key not in {'pending_rally_resolution', 'pending_temporary_hp_resolution'}}
        state = {key: value for key, value in state.items() if key not in {
            'pending_ai_weapon_control_save',
            'ai_attack_continuation', 'ai_action_in_progress', 'ai_continue_turn', 'ai_start_token', 'pending_movement_continuation', 'pending_movement_attack', 'pending_commanders_resolution', 'pending_legendary_resolution', 'pending_attack_declaration', 'pending_riposte_resolution', 'pending_active_hit', 'pending_spell_hit', 'pending_ready_spell_hit', 'pending_active_damage', 'pending_active_aftermath'}}
        # A prepared move can contain a different character's child move.
        # Owning the outer turn state does not grant that child's decisions.
        if isinstance(state.get('ready_action_resolved'), dict):
            state['ready_action_resolved'] = _project_combat_event_for_viewer(
                state['ready_action_resolved'], viewer_character_id=viewer_character_id,
                viewer_can_drive_ai_combat=False)
        if _viewer_matches_character(viewer_character_id, entity_id):
            if declaration:
                state['pending_attack_intent'] = declaration['payload']
            raw_actor_state = raw_turn_states[entity_id]
            if choices := delayed_spell_choices(raw_actor_state.get(DELAYED_SPELL), caster_id=str(entity_id)):
                state['slow_spell_completions'] = choices
            if pending := manual_ai_spell_pending(raw_actor_state):
                state.pop('ai_spell_continuation', None)
                state.setdefault('pending_spell', pending)
            projected[entity_id] = state
            continue
        public_state = {
            key: value
            for key, value in state.items()
            if key not in private_keys
        }
        for key in ("ready_action", "ready_action_expired", "ready_action_failed"):
            if key in public_state:
                public_state[key] = _redacted_ready_action_payload(
                    public_state.get(key),
                    key,
                    include_trigger_match=str(entity_id) in public_ready_action_actor_ids,
                )
        if "ready_action_resolved" in public_state:
            public_state["ready_action_resolved"] = _redact_ready_action_result_payload(
                public_state.get("ready_action_resolved")
            )
        projected[entity_id] = public_state
    return projected


_RECEIPT_TURN_STATE_OWNERS = {'caster_turn_state': '_caster_turn_state_owner_id', 'turn_state': '_turn_state_owner_id'}


def _project_receipt_turn_states(value, *, viewer_character_id: CharacterView, single_player: bool = False):
    """Project a saved receipt's additional turn states using their own owners."""
    if isinstance(value, list):
        return [_project_receipt_turn_states(item, viewer_character_id=viewer_character_id, single_player=single_player)
                for item in value]
    if not isinstance(value, dict):
        return value
    projected = {
        key: _project_receipt_turn_states(item, viewer_character_id=viewer_character_id, single_player=single_player)
        for key, item in value.items()
        if key not in _RECEIPT_TURN_STATE_OWNERS.values()
        and key not in {'_manual_completion_spell_id', '_manual_completion_spell_owner_id'}
    }
    if completion_id := value.get('_manual_completion_spell_id'):
        # A reaction receipt replaces the turn-state owner with the defender.
        caster = value.get('caster_state') or {}
        owner = (value.get('_manual_completion_spell_owner_id') or caster.get('entity_id')
            or caster.get('target_id') or value.get('_caster_turn_state_owner_id'))
        if owner is None and not value.get('reaction_resolved'):
            owner = value.get('_turn_state_owner_id')
        if single_player or _viewer_matches_character(viewer_character_id, owner):
            projected['pending_spell_id'] = completion_id
        elif projected.get('pending_spell_id') == completion_id:
            projected.pop('pending_spell_id')
    if single_player:
        return projected
    for field, marker in _RECEIPT_TURN_STATE_OWNERS.items():
        state = projected.get(field)
        if not isinstance(state, dict) or (field == 'turn_state' and marker not in value):
            continue  # Ordinary command turn states use the existing actor projection.
        owner_id = value.get(marker)
        key = str(owner_id) if owner_id else ''
        projected[field] = _project_turn_states_for_viewer({key: state},
            viewer_character_id=viewer_character_id if owner_id else None)[key]
    return projected


def _redacted_ready_action_payload(
    value,
    kind: str,
    *,
    include_trigger_match: bool = False,
) -> dict:
    if not isinstance(value, dict):
        return {
            "type": kind,
            "redacted": True,
            "visibility": "other_character",
        }
    payload = {
        "type": value.get("type") or kind,
        "redacted": True,
        "visibility": "other_character",
        "actor_id": value.get("actor_id"),
        "actor_name": value.get("actor_name"),
    }
    if include_trigger_match and "trigger_match" in value:
        payload["trigger_match"] = value.get("trigger_match")
    return payload


def _redact_ready_action_result_payload(value):
    private_keys = {
        "condition_text",
        "trigger",
        "trigger_match",
        "trigger_square",
        "slot_already_consumed",
        "slot_key",
        "slots_remaining",
        "concentration_spell_name",
    }
    if isinstance(value, dict):
        clean = {}
        for key, child in value.items():
            if key in private_keys:
                continue
            if key in {"ready_action", "ready_action_expired", "ready_action_failed"} and isinstance(child, dict):
                clean[key] = _redacted_ready_action_payload(child, key)
                continue
            clean[key] = _redact_ready_action_result_payload(child)
        return clean
    if isinstance(value, list):
        return [_redact_ready_action_result_payload(item) for item in value]
    return value


def _inject_current_entity_id(payload: dict, combat: CombatState | None) -> dict:
    if combat is None or payload.get("current_entity_id") is not None or not combat.turn_order:
        return payload
    try:
        cur = combat.turn_order[combat.current_turn_index or 0]
        if isinstance(cur, dict):
            payload["current_entity_id"] = cur.get("character_id")
    except (IndexError, AttributeError):
        pass
    return payload




def _project_combat_event_for_viewer(
    payload: dict,
    *,
    viewer_character_id: CharacterView,
    viewer_can_drive_ai_combat: bool = True,
) -> dict:
    payload = _public_spell_save_prompt(payload, viewer_character_id=viewer_character_id)
    projected = payload
    for field in ('turn_start_hazard', 'banishment_return', 'shove_result'):
        arrival = payload.get(field)
        if isinstance(arrival, dict):
            projected = {**projected, field: _project_combat_event_for_viewer(
                arrival, viewer_character_id=viewer_character_id,
                viewer_can_drive_ai_combat=viewer_can_drive_ai_combat)}
    # A child reaction may return another character's resumed move. Project
    # each layer by its own actor, including receipts and embedded snapshots.
    for field in ('movement_result', 'reaction_movement_result', 'reaction_effect', 'maneuver_effect',
                  'dice_result', 'special_action', 'movement'):
        nested_move = payload.get(field)
        if isinstance(nested_move, dict) and (field in {'movement_result', 'reaction_movement_result'}
                or (field == 'maneuver_effect' and 'ready_action_results' in nested_move
                    and (nested_move.get('name') == 'pushing'
                         or payload.get('type') == 'ready_action' and payload.get('action_type') == 'attack'))
                or (field in {'dice_result', 'special_action'}
                    and isinstance(nested_move.get('maneuver_effect'), dict)
                    and nested_move['maneuver_effect'].get('name') == 'pushing')
                or nested_move.get('type') == 'reaction_movement'
                or (isinstance(nested_move.get('movement'), dict) and nested_move['movement'].get('type') == 'reaction_movement')):
            projected = {**projected, field: _project_combat_event_for_viewer(
                nested_move, viewer_character_id=viewer_character_id,
                viewer_can_drive_ai_combat=viewer_can_drive_ai_combat)}
    # Older saved Ready HTTP responses keep their actor inside ready_action,
    # while WS events also carry actor_id at the top level.
    ready_actor_id = ((payload.get('ready_action') or {}).get('actor_id')
        if payload.get('action') == 'ready_action' and isinstance(payload.get('ready_action'), dict) else None)
    owner_id = payload.get('_turn_state_owner_id') or payload.get('actor_id') or payload.get('entity_id') or ready_actor_id
    if owner_id and isinstance(payload.get('turn_state'), dict):
        clean = _project_turn_states_for_viewer({str(owner_id): payload['turn_state']},
            viewer_character_id=viewer_character_id)[str(owner_id)]
        if payload.get('actor_is_enemy'):
            # Completed monster Ready events are public tactical feedback.
            # Keep that feedback, without exposing its private pending states.
            for key in ('ready_action_resolved', 'ready_action_failed', 'ready_action_expired'):
                if key in payload['turn_state']:
                    clean[key] = payload['turn_state'][key]
        projected = {**projected, 'turn_state': clean}
    snapshot = payload.get('combat')
    if isinstance(snapshot, dict) and isinstance(snapshot.get('turn_states'), dict):
        projected = {**projected, 'combat': {**snapshot, 'turn_states': _project_turn_states_for_viewer(
            snapshot['turn_states'], viewer_character_id=viewer_character_id,
            public_ready_action_actor_ids={str(entry.get('character_id')) for entry in snapshot.get('turn_order', [])
                if isinstance(entry, dict) and entry.get('is_enemy')})}}
    if isinstance(snapshot, dict) and isinstance(snapshot.get('entities'), dict):
        entities = {actor_id: {key: value for key, value in entity.items() if key != 'spell_subtle_material_status'}
            if (isinstance(entity, dict) and 'spell_subtle_material_status' in entity
                and not _viewer_matches_character(viewer_character_id, actor_id))
            else entity for actor_id, entity in snapshot['entities'].items()}
        projected = {**projected, 'combat': {**projected['combat'], 'entities': entities}}
    if isinstance(snapshot, dict) and 'feather_fall_descents' in snapshot:
        rows = [row for row in snapshot['feather_fall_descents']
                if _viewer_matches_character(viewer_character_id, row['character_id'])]
        projected = {**projected, 'combat': {**projected['combat'], 'feather_fall_descents': rows}}
    prompt = payload.get("reaction_prompt")
    if prompt:
        projected = {**projected, 'reaction_prompt': _public_spell_save_prompt(prompt)}
        reactor_character_id = _reaction_prompt_reactor_character_id(prompt)
        if reactor_character_id and not _viewer_matches_character(viewer_character_id, reactor_character_id):
            projected = dict(projected)
            projected["reaction_prompt"] = None
            projected["player_can_react"] = False
            wait_ids = {prompt.get('pending_reaction_id'), prompt.get('instant_spell_id')} - {None}
            for name in ('banishment_return', 'turn_start_hazard'):
                arrival = projected.get(name)
                if isinstance(arrival, dict) and arrival.get('pending_reaction_id') in wait_ids:
                    projected[name] = {**arrival, 'pending_reaction_id': None}

    actor_id = projected.get("actor_id") or ready_actor_id
    if (projected.get('actor_is_enemy') and projected.get('trigger') == 'target_dodges'
            and projected.get('action_type') == 'spell'):
        projected = _redact_ready_action_result_payload(projected)
    if projected.get("action") == "ready_action" and not _viewer_matches_character(viewer_character_id, actor_id):
        projected = dict(projected)
        actor_name = projected.get("actor_name") or "A combatant"
        projected["narration"] = f"{actor_name} readies an action."
        projected["ready_action"] = _redacted_ready_action_payload(
            projected.get("ready_action"),
            "ready_action",
        )
        ready_dice = projected.get("dice_result")
        if isinstance(ready_dice, dict) and ready_dice.get("type") == "ready_action_declared":
            projected["dice_result"] = {
                "type": "ready_action_declared",
                "ready_action": _redacted_ready_action_payload(
                    ready_dice.get("ready_action"),
                    "ready_action",
                ),
            }
            projected["special_action"] = projected["dice_result"]
        elif projected.get("special_action"):
            projected["special_action"] = None
        projected["remaining_slots"] = None
        projected["actor_state"] = None
        projected["caster_state"] = None
        projected["concentration_started"] = False
        projected["concentration_spell_name"] = None
        projected["concentration_effect_updates"] = []

    expired_ready_action = projected.get("expired_ready_action")
    if isinstance(expired_ready_action, dict):
        expired_actor_id = expired_ready_action.get("actor_id")
        if not _viewer_matches_character(viewer_character_id, expired_actor_id):
            projected = dict(projected)
            projected["expired_ready_action"] = _redacted_ready_action_payload(
                expired_ready_action,
                "ready_action_expired",
            )
            actor_name = expired_ready_action.get("actor_name") or "A combatant"
            if projected.get("ready_action_expired_log"):
                projected["ready_action_expired_log"] = f"{actor_name}'s readied action expires."

    ready_action_failed = projected.get("ready_action_failed")
    if isinstance(ready_action_failed, dict):
        failed_actor_id = ready_action_failed.get("actor_id") or projected.get("actor_id")
        if not _viewer_matches_character(viewer_character_id, failed_actor_id):
            projected = dict(projected)
            actor_name = ready_action_failed.get("actor_name") or projected.get("actor_name") or "A combatant"
            projected["narration"] = f"{actor_name} ends concentration."
            projected["ready_action_failed"] = _redacted_ready_action_payload(
                ready_action_failed,
                "ready_action_failed",
            )
            projected["concentration_spell_name"] = None
            projected["actor_state"] = _redact_ready_action_failed_from_state(projected.get("actor_state"))
            projected["caster_state"] = _redact_ready_action_failed_from_state(projected.get("caster_state"))
            ready_dice = projected.get("dice_result")
            if isinstance(ready_dice, dict):
                projected["dice_result"] = _redact_ready_action_failed_from_dice(ready_dice)
                projected["special_action"] = projected["dice_result"]
            elif projected.get("special_action"):
                projected["special_action"] = None

    target_state = projected.get("target_state")
    target_ready_action_failed = (
        target_state.get("ready_action_failed")
        if isinstance(target_state, dict)
        else None
    )
    if isinstance(target_ready_action_failed, dict):
        failed_actor_id = (
            target_ready_action_failed.get("actor_id")
            or projected.get("target_id")
            or projected.get("actor_id")
        )
        if not _viewer_matches_character(viewer_character_id, failed_actor_id):
            projected = dict(projected)
            projected["target_state"] = _redact_ready_action_failed_from_state(target_state)
            ready_dice = projected.get("dice_result")
            if isinstance(ready_dice, dict):
                projected["dice_result"] = _redact_ready_action_failed_from_dice(ready_dice)
                projected["special_action"] = projected["dice_result"]
            elif projected.get("special_action"):
                projected["special_action"] = None

    ready_action_results = projected.get("ready_action_results")
    if isinstance(ready_action_results, list):
        clean_results = []
        changed = False
        for result in ready_action_results:
            if not isinstance(result, dict):
                clean_results.append(result)
                continue
            result_actor_id = result.get("actor_id")
            result = _project_combat_event_for_viewer(result, viewer_character_id=viewer_character_id,
                viewer_can_drive_ai_combat=viewer_can_drive_ai_combat)
            changed = True
            if result_actor_id and not result.get('actor_is_enemy') and not _viewer_matches_character(viewer_character_id, result_actor_id):
                clean_results.append(_redact_ready_action_result_payload(result))
                changed = True
            else:
                clean_results.append(result)
        if changed:
            projected = dict(projected)
            projected["ready_action_results"] = clean_results

    inspect_payload = projected.get("inspect_result")
    if (
        projected.get("action") == "enemy_inspect"
        and isinstance(inspect_payload, dict)
        and not _viewer_matches_character(viewer_character_id, inspect_payload.get("actor_id"))
    ):
        projected = dict(projected)
        redacted_inspect = _redact_enemy_inspect_payload(inspect_payload)
        projected["inspect_result"] = redacted_inspect
        dice = projected.get("dice_result")
        if isinstance(dice, dict) and dice.get("type") == "enemy_inspect":
            projected["dice_result"] = _redact_enemy_inspect_payload(dice)
        if isinstance(projected.get("special_action"), dict):
            projected["special_action"] = redacted_inspect

    if not viewer_can_drive_ai_combat and _payload_has_ai_control_prompt(projected):
        projected = dict(projected)
        projected["legendary_action_prompt"] = None
        projected["lair_action_prompt"] = None
    return projected


def _reaction_prompt_reactor_character_id(prompt: dict | None) -> str | None:
    if not isinstance(prompt, dict):
        return None
    for key in ("reactor_character_id", "reactor_id"):
        value = prompt.get(key)
        if value is not None:
            return str(value)
    for collection_key in ("options", "available_reactions"):
        for option in prompt.get(collection_key) or []:
            if not isinstance(option, dict):
                continue
            for key in ("reactor_character_id", "reactor_id", "character_id"):
                value = option.get(key)
                if value is not None:
                    return str(value)
    return None


def _redact_enemy_inspect_payload(value: dict) -> dict:
    clean = {
        "type": "enemy_inspect",
        "redacted": True,
        "visibility": "other_character",
    }
    for key in (
        "actor_id",
        "actor_name",
        "target_id",
        "target_name",
        "skill",
        "dc",
        "success",
    ):
        if key in value:
            clean[key] = value.get(key)
    check = value.get("check")
    if isinstance(check, dict):
        clean["check"] = dict(check)
    return clean


def _redact_ready_action_failed_from_state(value):
    if not isinstance(value, dict):
        return value
    state = dict(value)
    if isinstance(state.get("ready_action_failed"), dict):
        state["ready_action_failed"] = _redacted_ready_action_payload(
            state["ready_action_failed"],
            "ready_action_failed",
        )
    return state


def _redact_ready_action_failed_from_dice(value):
    dice = dict(value)
    dice["concentration_spell_name"] = None
    if isinstance(dice.get("ready_action_failed"), dict):
        dice["ready_action_failed"] = _redacted_ready_action_payload(
            dice["ready_action_failed"],
            "ready_action_failed",
        )
    if isinstance(dice.get("actor_state"), dict):
        dice["actor_state"] = _redact_ready_action_failed_from_state(dice["actor_state"])
    if isinstance(dice.get("caster_state"), dict):
        dice["caster_state"] = _redact_ready_action_failed_from_state(dice["caster_state"])
    if isinstance(dice.get("target_state"), dict):
        dice["target_state"] = _redact_ready_action_failed_from_state(dice["target_state"])
    return dice


async def _project_ai_control_prompts_for_user(
    db: AsyncSession,
    session: Session,
    user_id: str | None,
    payload: dict,
) -> dict:
    """Project private combat prompts for an HTTP response viewer."""
    return await _project_combat_event_for_user(db, session, user_id, payload)


async def _project_combat_event_for_user(
    db: AsyncSession,
    session: Session,
    user_id: str | None,
    payload: dict,
) -> dict:
    """Apply the same prompt privacy rules to direct HTTP responses as WS events."""
    from services.combat_hazard_decision_service import public_hazard_choices
    from services.instant_counterspell_service import refresh_bardic_check_response

    viewer_character_id = None
    if user_id and (session.is_multiplayer or payload.get('ready_action_results')):
        viewer_character_id = (await _viewer_character_ids_by_user(db, session)).get(str(user_id))
    payload = await refresh_bardic_check_response(db, session, _public_spell_save_prompt(
        public_hazard_choices(payload), viewer_character_id=viewer_character_id))
    if 'exploration_reaction_prompt' in payload:
        from services.exploration_reaction_service import project_saved_exploration_response
        payload = project_saved_exploration_response(session, payload, viewer_user_id=user_id)
    if session.is_multiplayer:
        can_drive = (
            await _user_can_drive_ai_combat(db, session, user_id)
            if _payload_has_ai_control_prompt(payload)
            else True
        )
        projected = _project_combat_event_for_viewer(
            payload,
            viewer_character_id=viewer_character_id,
            viewer_can_drive_ai_combat=can_drive,
        )
        return _project_receipt_turn_states(projected, viewer_character_id=viewer_character_id)

    payload = _project_receipt_turn_states(payload, viewer_character_id=None, single_player=True)
    if not _payload_has_ai_control_prompt(payload):
        return payload
    can_drive = await _user_can_drive_ai_combat(db, session, user_id)
    if can_drive:
        return payload
    projected = dict(payload)
    projected["legendary_action_prompt"] = None
    projected["lair_action_prompt"] = None
    return projected


async def _assert_ai_combat_driver(
    db: AsyncSession,
    session: Session,
    user_id: str,
) -> None:
    """Require the caller to be the multiplayer AI combat driver."""
    if await _user_can_drive_ai_combat(db, session, user_id):
        return
    raise HTTPException(403, "Only the AI combat driver can control monster or lair actions")


async def _user_can_drive_ai_combat(
    db: AsyncSession,
    session: Session,
    user_id: str | None,
) -> bool:
    return await user_can_drive_ai_combat(db, session, user_id)


async def _ai_combat_driver_user_id(
    db: AsyncSession,
    session: Session,
) -> str | None:
    """Mirror frontend getAiCombatTurnDriverUserId: online host, then first online/member."""
    return await ai_combat_driver_user_id(db, session)


def _payload_has_ai_control_prompt(payload: dict) -> bool:
    return (
        payload.get("legendary_action_prompt") is not None
        or payload.get("lair_action_prompt") is not None
    )


async def _viewer_character_ids_by_user(
    db: AsyncSession,
    session: Session,
) -> dict[str, set[str]]:
    from services.character_control_service import character_operator

    result: dict[str, set[str]] = {}
    for character in await CharacterRoster(db, session).party():
        operator = await character_operator(db, session, character)
        if operator:
            result.setdefault(str(operator), set()).add(str(character.id))
    return result
