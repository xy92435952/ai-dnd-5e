"""One authoritative six-second exploration interval, without wall-clock timers.

The caller owns the campaign lock, action receipt and outer transaction. Party
conditions and retained encounter sources tick once for actual elapsed time.
"""
from services.long_casting_clock_service import (world_tick, advance_clock_interval,
    prepare_exploration_casts, credit_exploration_casts)


async def advance_exploration_interval(db, session, source_id, *, casting=False, casting_id=None, activity_id=None,
        defer_disguise_observation=False, replaced_illusion_caster=None, **time_options):
    from services.exploration_activity_service import assert_activity_available
    assert_activity_available(session, activity_id=activity_id)
    eligible = await prepare_exploration_casts(db, session)
    tick = world_tick(session)
    timing = await advance_clock_interval(db, session, source_id, casting=casting, activity_id=activity_id, **time_options)
    if not timing['elapsed_rounds']:
        return timing
    from services.condition_time_service import advance_world_condition_time
    await advance_world_condition_time(db, session, elapsed_rounds=timing['elapsed_rounds'], period=f'world:{world_tick(session)}')
    credit_exploration_casts(session, eligible, start_tick=tick, skip_id=casting_id)
    from services.exploration_counterspell_service import open_exploration_counterspells
    await open_exploration_counterspells(db, session)
    from services.exploration_npc_ruling_service import observe_active_illusions
    await observe_active_illusions(db, session, excluded_caster=replaced_illusion_caster)
    if not defer_disguise_observation:
        from services.exploration_appearance_observer_service import observe_active_disguises
        await observe_active_disguises(db, session, activity_id=activity_id)
    return timing
