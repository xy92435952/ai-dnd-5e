"""One authoritative six-second exploration interval, without wall-clock timers.

The caller owns the campaign lock, action receipt and outer transaction. Party
conditions and retained encounter sources tick once for actual elapsed time.
"""
from services.character_roster import CharacterRoster
from services.combat_condition_duration_service import tick_character_conditions
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_state_service import advance_world_time


def world_tick(session):
    clock = read_gameplay_state(session).world.clock
    return clock.elapsed_minutes * 10 + clock.subminute_rounds


async def advance_exploration_interval(db, session, source_id, *, casting=False):
    # Events already due must be adjudicated before spending the next interval.
    timing = advance_world_time(session, 0, source_action_id=source_id, casting=casting)
    if casting and timing['interrupted']:
        return {**timing, 'elapsed_rounds': 0, 'world_tick': world_tick(session)}
    state = read_gameplay_state(session)
    rounds = state.world.clock.subminute_rounds + 1
    state.world.clock.subminute_rounds = rounds % 10
    state.rests.preparation_windows.clear()
    write_gameplay_state(session, state)
    if rounds >= 10:
        boundary = advance_world_time(session, rounds // 10, source_action_id=source_id, casting=casting)
        timing = {**boundary, 'event_ids': [*timing['event_ids'], *boundary['event_ids']]}
    from services.stoneskin_service import advance_encounter_stoneskin_time, advance_stoneskin_clock
    await advance_encounter_stoneskin_time(db, session, elapsed_rounds=1)
    for member in await CharacterRoster(db, session).party():
        tick_character_conditions(member, turn_end=False)
        await advance_stoneskin_clock(db, session, member)
    return {**timing, 'elapsed_rounds': 1, 'world_tick': world_tick(session)}
