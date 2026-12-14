"""Read/upgrade versioned gameplay state without mutating legacy saves on reads.

Only explicit service writes persist a projection. Existing game_state keys remain
untouched. Public snapshots must use public_gameplay_state, never the raw payload.
"""
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from services.character_visibility import CharacterView, viewer_character_ids

from schemas.gameplay import CharacterController, GameplayState, RulesProfile


def read_gameplay_state(session) -> GameplayState:
    raw = (session.game_state or {}).get("gameplay")
    if raw is None:
        return GameplayState()
    try:
        return GameplayState.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(409, "存档的游戏规则或状态版本不受支持，请先升级或修复存档") from exc


def write_gameplay_state(session, state: GameplayState, *, contact_grant_actor: str | None = None,
                         contact_relocations=None) -> None:
    validated = GameplayState.model_validate(state.model_dump())
    if validated.adjudication.mending_contacts or any(row.execution and row.execution.contacts
            for row in validated.adjudication.long_castings.values() if row.phase in {'casting', 'ready'}):
        from services.mending_contact_service import invalidate_geometry_contacts
        invalidate_geometry_contacts(read_gameplay_state(session), validated, contact_grant_actor=contact_grant_actor,
                                     contact_relocations=contact_relocations)
    if validated.adjudication.narrative_cantrips:
        _expire_narrative_cantrips(session, validated)
    if validated.adjudication.disguises:
        clock = validated.world.clock
        tick = clock.elapsed_minutes * 10 + clock.subminute_rounds
        validated.adjudication.disguises = {key: row for key, row in validated.adjudication.disguises.items()
                                           if row.expires_at_tick > tick}
    session.game_state = {**(session.game_state or {}), "gameplay": validated.model_dump(mode="json")}
    flag_modified(session, "game_state")


def _expire_narrative_cantrips(session, state):
    from services.banishment_continuation_service import scope

    clock = state.world.clock
    tick = clock.elapsed_minutes * 10 + clock.subminute_rounds
    anchor = scope(session)
    scene = state.world.physical_scene
    for key, row in list(state.adjudication.narrative_cantrips.items()):
        if row.expires_at_tick <= tick or row.anchor.model_dump() != anchor:
            del state.adjudication.narrative_cantrips[key]
        elif row.spell == 'mage-hand' and scene is not None:
            origin = scene.positions.get(row.caster_id) if scene.model_dump(include=set(anchor)) == anchor else None
            if origin is None or max(5 * abs(origin.x - row.point.x), 5 * abs(origin.y - row.point.y),
                                     abs(origin.z - row.point.z)) > 30:
                del state.adjudication.narrative_cantrips[key]


def invalidate_physical_scene(session):
    """Movement without a new trusted map cannot retain old touch coordinates."""
    from services.banishment_continuation_service import invalidate_banishment_geometry
    invalidate_banishment_geometry(session)
    state = read_gameplay_state(session)
    clock = state.adjudication.combat_clock
    active_anchor = clock and not clock.closed and clock.contact_anchor is not None
    if state.world.physical_scene is None and not active_anchor:
        return
    state.world.physical_scene = None
    if active_anchor:
        clock.contact_anchor = None
    write_gameplay_state(session, state)


def controller_for(session, character, *, state: GameplayState | None = None) -> CharacterController:
    state = state or read_gameplay_state(session)
    configured = state.controllers.get(str(character.id))
    if configured is not None:
        return configured
    owner = getattr(character, "user_id", None)
    if getattr(character, "is_player", False):
        if not owner and not getattr(session, "is_multiplayer", False):
            owner = getattr(session, "user_id", None)
        if owner:
            return CharacterController(kind="human", user_id=str(owner), owner_user_id=str(owner))
    return CharacterController(kind="ai", policy="assist", owner_user_id=str(owner) if owner else None)


def initialize_gameplay(session, characters=(), *, rules: RulesProfile | None = None) -> GameplayState:
    state = read_gameplay_state(session)
    if rules is not None:
        if "gameplay" in (session.game_state or {}) and state.rules != rules:
            raise HTTPException(409, "进行中的战役不能隐式切换规则")
        state.rules = rules
    for character in characters:
        if str(character.id) not in state.controllers:
            from services.character_preparation_service import grant_preparation
            grant_preparation(state, character, "initial")
        state.controllers.setdefault(str(character.id), controller_for(session, character, state=state))
    write_gameplay_state(session, state)
    return state


def _crisis_watch(world, visible):
    clock = world.clock
    elapsed = clock.elapsed_minutes
    hour = elapsed // 60 % 24
    if 5 <= hour < 7:
        phase, label = 'dawn', '破晓'
    elif 7 <= hour < 17:
        phase, label = 'day', '白昼'
    elif 17 <= hour < 19:
        phase, label = 'dusk', '黄昏'
    else:
        phase, label = 'night', '深夜'
    deadlines = []
    for event in sorted(world.events.values(), key=lambda item: (item.due_minute, item.id)):
        if event.fired or event.npc_long_rest is not None or not visible(event):
            continue
        remaining = max(0, event.due_minute - elapsed)
        deadlines.append({
            'id': event.id, 'description': event.description, 'due_minute': event.due_minute,
            'remaining_minutes': remaining,
            'urgency': 'imminent' if remaining <= 15 else 'pressing' if remaining <= 60 else 'approaching',
        })
    return {
        'elapsed_minutes': elapsed, 'subminute_rounds': clock.subminute_rounds,
        'day_number': elapsed // 1440 + 1, 'phase_key': phase, 'phase_label': label,
        'rest_allowed': world.rest_conditions.rest_allowed, 'can_sleep': world.rest_conditions.can_sleep,
        'public_deadlines': deadlines,
    }


def public_gameplay_state(session, *, viewer_character_id: CharacterView = None) -> dict:
    state = read_gameplay_state(session)
    from services.world_state_service import effective_rest_conditions
    state.world.rest_conditions = effective_rest_conditions(session, state)
    # Do not reveal authored room IDs or conditions in unexplored/private places.
    state.world.location_rest_conditions = {}
    def visible(item):
        return item.visibility.scope == "party" or (
            item.visibility.scope == "characters"
            and viewer_character_id is not None
            and bool(viewer_character_ids(viewer_character_id).intersection(item.visibility.character_ids))
        )
    state.world.entities = {k: v for k, v in state.world.entities.items() if visible(v)
        and v.physical_creature is None
        and not (v.physical_part and (v.physical_part.item_id or v.physical_part.joined))}
    state.world.facts = {k: v for k, v in state.world.facts.items() if visible(v)}
    watch = _crisis_watch(state.world, visible)
    # Only the deadline allow-list above can leave the server.
    state.world.events = {}
    # Cached checks may contain private narrative. Restore through actor-scoped
    # last_turn, never through the public world snapshot.
    public = state.model_dump(mode="json", exclude={"adjudication", "rests", "progression"})
    from services.exploration_map_projection_service import mask_undiscovered_places
    mask_undiscovered_places((session.game_state or {}).get('location_graph'), public['world'], viewer_character_id)
    public['crisis_watch'] = watch
    public['world'].pop('physical_scene', None)
    for entity in public['world']['entities'].values():
        entity.pop('statistics', None)
        entity.pop('physical_damage', None)
        entity.pop('physical_part', None)
        entity.pop('physical_creature', None)
        entity.pop('object_combat', None)
        entity.pop('plant', None)
        entity.pop('exploration_observer', None)
        entity.pop('cleanable_volume_cu_inches', None)
        if entity.get('state', {}).get('banishment_status') in {'active', 'return_pending', 'departed'}:
            entity['state'].pop('current_plane', None)
            entity['state'].pop('native_plane', None)
    public["pending_rest"] = state.rests.pending.model_dump(mode="json") if state.rests.pending else None
    public["hit_dice_window"] = state.rests.hit_dice_window.model_dump(mode="json") if state.rests.hit_dice_window else None
    public["progression"] = {
        "mode": "milestone",
        "milestones": [{"id": item.id, "title": item.title, "target_level": item.target_level,
                        "achieved": item.id in state.progression.awards,
                        **({"achieved_at": state.progression.awards[item.id].awarded_at}
                           if item.id in state.progression.awards and state.progression.awards[item.id].awarded_at else {})}
                       for item in state.progression.milestones.values() if visible(item)],
        "level_caps": state.progression.level_caps,
    }
    return public


def apply_ability_check_profile(result: dict, rules: RulesProfile) -> dict:
    result = dict(result)
    result["ruleset_id"] = rules.ruleset_id
    result["house_rule"] = None
    if result.get("auto_fail"):
        result["success"] = False
    if rules.house_rules.ability_check_critical_outcomes and not result.get("auto_fail"):
        if result.get("d20") in {1, 20}:
            result["success"] = result["d20"] == 20
            result["house_rule"] = "ability_check_critical_outcomes"
    return result
