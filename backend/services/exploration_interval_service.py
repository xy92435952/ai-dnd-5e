"""One authoritative six-second exploration interval, without wall-clock timers.

The caller owns the campaign lock, action receipt and outer transaction. Party
conditions and retained encounter sources tick once for actual elapsed time.
"""
from services.character_roster import CharacterRoster
from services.combat_condition_duration_service import tick_character_conditions
from services.long_casting_clock_service import (world_tick, advance_clock_interval,
    prepare_exploration_casts, credit_exploration_casts)


async def advance_exploration_interval(db, session, source_id, *, casting=False, casting_id=None, activity_id=None, **time_options):
    from services.exploration_activity_service import assert_activity_available
    assert_activity_available(session, activity_id=activity_id)
    eligible = await prepare_exploration_casts(db, session)
    tick = world_tick(session)
    timing = await advance_clock_interval(db, session, source_id, casting=casting, activity_id=activity_id, **time_options)
    if not timing['elapsed_rounds']:
        return timing
    from services.stoneskin_service import advance_stoneskin_clock
    from services.condition_time_service import advance_encounter_condition_time
    await advance_encounter_condition_time(db, session, elapsed_rounds=1, period=f'world:{world_tick(session)}')
    for member in await CharacterRoster(db, session).party():
        tick_character_conditions(member, turn_end=False, period=f'world:{world_tick(session)}')
        await advance_stoneskin_clock(db, session, member)
    credit_exploration_casts(session, eligible, start_tick=tick, skip_id=casting_id)
    from services.exploration_counterspell_service import open_exploration_counterspells
    await open_exploration_counterspells(db, session)
    return timing
