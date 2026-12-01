"""World facts and a monotonic campaign clock. Callers commit the whole action."""
from schemas.gameplay import RestConditions, WorldEntity, WorldFact, WorldPatch, WorldState
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def initialize_module_world(session, module_content: dict, *, authored_physical=False):
    """Import an explicitly structured module; old prose modules keep empty defaults."""
    raw = module_content.get("gameplay_world")
    if raw is None:
        return
    from copy import deepcopy
    raw = deepcopy(raw)
    # Runtime positions contain save-specific character IDs. Prose/model input
    # cannot manufacture trusted dimensions or geometry for a new campaign.
    raw.pop('physical_scene', None)
    if not authored_physical:
        for entity in (raw.get('entities') or {}).values():
            entity.pop('physical_damage', None)
            entity.pop('physical_part', None)
            entity.pop('physical_creature', None)
            entity.pop('object_combat', None)
            entity.pop('plant', None)
            entity.pop('exploration_observer', None)
            entity.pop('cleanable_volume_cu_inches', None)
        for event in (raw.get('events') or {}).values():
            event.pop('npc_long_rest', None)
    state = read_gameplay_state(session)
    state.world = WorldState.model_validate(raw)
    write_gameplay_state(session, state)


def current_location_id(session) -> str | None:
    return ((session.game_state or {}).get("location_graph") or {}).get("current_location_id")


def effective_rest_conditions(session, state=None) -> RestConditions:
    state = state or read_gameplay_state(session)
    base = state.world.rest_conditions
    local = state.world.location_rest_conditions.get(current_location_id(session))
    if local is None:
        return base.model_copy(deep=True)
    # A safe room cannot bypass an independent global restriction (e.g. pursuit).
    return RestConditions(**{key: getattr(base, key) and getattr(local, key)
                             for key in RestConditions.model_fields})


def _apply_patch(state, patch: WorldPatch, *, source_action_id: str, minute: int, rest_location_ids=()):
    if patch.rest_conditions is not None:
        if rest_location_ids:
            for location_id in rest_location_ids:
                state.world.location_rest_conditions[location_id] = patch.rest_conditions.model_copy(deep=True)
        else:
            state.world.rest_conditions = patch.rest_conditions.model_copy(deep=True)
    for location_id, conditions in patch.location_rest_conditions.items():
        state.world.location_rest_conditions[location_id] = conditions.model_copy(deep=True)
    for entity in patch.entities:
        current = state.world.entities.get(entity.id)
        if current:
            values = entity.model_dump(exclude_unset=True)
            # A serialized narrative/event default cannot erase real repairs.
            values.pop('physical_damage', None)
            values.pop('physical_part', None)
            values.pop('physical_creature', None)
            values.pop('object_combat', None)
            values.pop('plant', None)
            values.pop('exploration_observer', None)
            values.pop('cleanable_volume_cu_inches', None)
            if (current.object_combat is not None or current.plant is not None
                    or current.cleanable_volume_cu_inches is not None or current.exploration_observer is not None):
                # A narrative rename/mood cannot convert an authoritative object
                # into a creature or erase its HP/ignition/application ledger.
                values['kind'] = current.kind
            if 'location_id' in values and values['location_id'] != current.location_id:
                state.world.physical_scene = None
                combat_clock = state.adjudication.combat_clock
                if combat_clock and not combat_clock.closed:
                    combat_clock.contact_anchor = None
            values["state"] = {**current.state, **entity.state}
            if current.cleanable_volume_cu_inches is not None:
                if "soiled" in current.state:
                    values["state"]["soiled"] = current.state["soiled"]
                else:
                    values["state"].pop("soiled", None)
            if current.state.get('banishment_status') in {'active', 'return_pending', 'departed'}:
                # Narrative patches cannot undo an authoritative planar absence.
                from services.banishment_world_service import PRESENCE_FIELDS, HEALTH_FIELDS
                values['location_id'] = current.location_id
                values['kind'] = current.kind
                for key in (*PRESENCE_FIELDS, *HEALTH_FIELDS):
                    if key in current.state:
                        values['state'][key] = current.state[key]
                    else:
                        values['state'].pop(key, None)
            if current.object_combat is not None or current.plant is not None:
                defaults = {'current_plane': None, 'present': True, 'departed': False, 'banishment_status': None}
                previous = (current.location_id, *(current.state.get(key, default) for key, default in defaults.items()))
                following = (values.get('location_id', current.location_id),
                    *(values['state'].get(key, default) for key, default in defaults.items()))
                if previous != following:
                    if current.object_combat is not None:
                        current.object_combat.geometry_revision += 1
                    if current.plant is not None:
                        current.plant.geometry_revision += 1
            # Optional profile fields are serialized with defaults in saved
            # events. A location/mood/HP patch must not erase other mechanics.
            incoming_stats = values.pop('statistics', None)
            if incoming_stats is not None:
                statistics = current.statistics.model_dump() if current.statistics else {}
                scores = {**statistics.get('ability_scores', {}), **incoming_stats.get('ability_scores', {})}
                statistics.update({key: value for key, value in incoming_stats.items() if value is not None})
                statistics['ability_scores'] = scores
                values['statistics'] = statistics
            state.world.entities[entity.id] = WorldEntity.model_validate({**current.model_dump(), **values})
        else:
            state.world.entities[entity.id] = entity.model_copy(deep=True)
    for fact in patch.facts:
        saved = fact.model_copy(deep=True)
        saved.source_action_id = source_action_id
        saved.updated_at_minute = minute
        state.world.facts[fact.id] = saved


def _occupant_scopes(state):
    return {identity: (entity.location_id, entity.state.get('current_plane'),
        entity.state.get('present', True), entity.state.get('departed', False))
        for identity, entity in state.world.entities.items() if entity.kind in {'npc', 'object'}}


def _invalidate_moved_occupants(session, before, state):
    after = _occupant_scopes(state)
    changed = {identity for identity in before.keys() & after.keys() if before[identity] != after[identity]}
    if changed:
        from services.banishment_continuation_service import invalidate_banishment_geometry
        invalidate_banishment_geometry(session, changed_locations={location for identity in changed
            for location in (before[identity][0], after[identity][0])})


def apply_world_patch(session, patch: WorldPatch, *, source_action_id: str):
    state = read_gameplay_state(session)
    before = _occupant_scopes(state)
    _apply_patch(state, patch, source_action_id=source_action_id, minute=state.world.clock.elapsed_minutes)
    from services.banishment_world_service import reconcile_world_presence
    from services.npc_long_rest_service import interrupt_npc_long_rests
    reconcile_world_presence(session, state)
    interrupt_npc_long_rests(session, state)
    _invalidate_moved_occupants(session, before, state)
    write_gameplay_state(session, state)


def advance_world_time(session, minutes: int, *, source_action_id: str, resting: bool = False, requires_sleep: bool = False, preparing_spells: bool = False, observing: bool = False, observation_validator=None, casting: bool = False, coordinated: bool = False, activity_id=None) -> dict:
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 1440:
        raise ValueError("World time must advance by 0–1440 whole minutes")
    from services.exploration_activity_service import assert_activity_available
    from services.banishment_world_service import reconcile_world_presence
    from services.npc_long_rest_service import interrupt_npc_long_rests, settle_npc_long_rest_events
    assert_activity_available(session, activity_id=activity_id)
    state = read_gameplay_state(session)
    if minutes and not coordinated and any(row.phase in {'casting', 'ready'} and row.schedule is not None
            for row in state.adjudication.long_castings.values()):
        # Minute-sized activities still need boundary-aware continuation adapters.
        # Reject before spending time, never silently skip a peer's completion.
        from fastapi import HTTPException
        raise HTTPException(409, '队伍仍在持续施法，请先完成施法或停止施法，再推进这段较长活动。')
    start = state.world.clock.elapsed_minutes
    end = start + minutes
    due = sorted((event for event in state.world.events.values() if not event.fired and event.due_minute <= end), key=lambda event: (event.due_minute, event.id))
    interrupted = False
    fired = []
    minute_events = []
    event_minute = start
    interrupt_npc_long_rests(session, state)
    for event in due:
        if event.due_minute > end:
            break
        at = max(start, event.due_minute)
        if at != event_minute:
            settle_npc_long_rest_events(session, state, minute_events, event_minute)
            minute_events.clear()
            event_minute = at
        event.fired = True
        before = _occupant_scopes(state)
        _apply_patch(state, event.effects, source_action_id=event.id, minute=at,
                     rest_location_ids=event.rest_location_ids)
        reconcile_world_presence(session, state)
        interrupt_npc_long_rests(session, state, event=event)
        minute_events.append(event)
        _invalidate_moved_occupants(session, before, state)
        state.world.facts[f"event:{event.id}"] = WorldFact(
            id=f"event:{event.id}"[:100], subject_id=event.id, text=event.description,
            visibility=event.visibility, source_action_id=event.id, updated_at_minute=at,
        )
        fired.append(event.id)
        applies_here = not event.rest_location_ids or current_location_id(session) in event.rest_location_ids
        conditions = effective_rest_conditions(session, state)
        observation_interrupted = (observing and event.interrupts_observation
            and (not event.observation_location_ids or current_location_id(session) in event.observation_location_ids))
        if observing and observation_validator is not None and not observation_validator(state):
            observation_interrupted = True
        casting_interrupted = (casting and event.interrupts_casting
            and (not event.casting_location_ids or current_location_id(session) in event.casting_location_ids))
        if casting_interrupted or observation_interrupted or (resting and ((event.interrupts_rest and applies_here) or not conditions.rest_allowed
                        or (requires_sleep and not conditions.can_sleep))):
            end = at
            interrupted = True
            # Other events due at the same minute still happen. The boundary at
            # the top of the loop prevents later events from firing early.
    settle_npc_long_rest_events(session, state, minute_events, event_minute)
    state.world.clock.elapsed_minutes = end
    if end > start:
        state.rests.hit_dice_window = None
        if not preparing_spells:
            state.rests.preparation_windows.clear()
    write_gameplay_state(session, state)
    return {"started_at_minute": start, "elapsed_minutes": end - start, "world_time_minutes": end, "event_ids": fired, "interrupted": interrupted}
