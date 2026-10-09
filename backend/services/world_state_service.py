"""World facts and a monotonic campaign clock. Callers commit the whole action."""
from schemas.gameplay import WorldFact, WorldPatch, WorldState
from services.gameplay_domain import read_gameplay_state, write_gameplay_state


def initialize_module_world(session, module_content: dict):
    """Import an explicitly structured module; old prose modules keep empty defaults."""
    raw = module_content.get("gameplay_world")
    if raw is None:
        return
    state = read_gameplay_state(session)
    state.world = WorldState.model_validate(raw)
    write_gameplay_state(session, state)


def _apply_patch(state, patch: WorldPatch, *, source_action_id: str, minute: int):
    if patch.rest_conditions is not None:
        state.world.rest_conditions = patch.rest_conditions.model_copy(deep=True)
    for entity in patch.entities:
        state.world.entities[entity.id] = entity.model_copy(deep=True)
    for fact in patch.facts:
        saved = fact.model_copy(deep=True)
        saved.source_action_id = source_action_id
        saved.updated_at_minute = minute
        state.world.facts[fact.id] = saved


def apply_world_patch(session, patch: WorldPatch, *, source_action_id: str):
    state = read_gameplay_state(session)
    _apply_patch(state, patch, source_action_id=source_action_id, minute=state.world.clock.elapsed_minutes)
    write_gameplay_state(session, state)


def advance_world_time(session, minutes: int, *, source_action_id: str, resting: bool = False, requires_sleep: bool = False, preparing_spells: bool = False) -> dict:
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= 1440:
        raise ValueError("World time must advance by 0–1440 whole minutes")
    state = read_gameplay_state(session)
    start = state.world.clock.elapsed_minutes
    end = start + minutes
    due = sorted((event for event in state.world.events.values() if not event.fired and event.due_minute <= end), key=lambda event: (event.due_minute, event.id))
    interrupted = False
    if resting:
        interruptions = [event for event in due if event.interrupts_rest or (
            event.effects.rest_conditions is not None and (
                not event.effects.rest_conditions.rest_allowed
                or (requires_sleep and not event.effects.rest_conditions.can_sleep)
            )
        )]
        if interruptions:
            end = max(start, interruptions[0].due_minute)
            interrupted = True
    fired = []
    for event in due:
        if event.due_minute > end:
            break
        event.fired = True
        at = max(start, event.due_minute)
        _apply_patch(state, event.effects, source_action_id=event.id, minute=at)
        state.world.facts[f"event:{event.id}"] = WorldFact(
            id=f"event:{event.id}"[:100], subject_id=event.id, text=event.description,
            visibility=event.visibility, source_action_id=event.id, updated_at_minute=at,
        )
        fired.append(event.id)
    state.world.clock.elapsed_minutes = end
    if end > start:
        state.rests.hit_dice_window = None
        if not preparing_spells:
            state.rests.preparation_windows.clear()
    write_gameplay_state(session, state)
    return {"started_at_minute": start, "elapsed_minutes": end - start, "world_time_minutes": end, "event_ids": fired, "interrupted": interrupted}
