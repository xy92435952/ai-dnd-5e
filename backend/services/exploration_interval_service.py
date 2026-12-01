"""One authoritative six-second exploration interval, without wall-clock timers.

The caller owns the campaign lock, action receipt and outer transaction. Party
conditions and retained encounter sources tick once for actual elapsed time.
"""
from services.long_casting_clock_service import (world_tick, advance_clock_interval,
    prepare_exploration_casts, credit_exploration_casts, interrupt_casts_for_events)


async def advance_exploration_interval(db, session, source_id, *, casting=False, casting_id=None, activity_id=None,
        defer_disguise_observation=False, replaced_illusion_caster=None, resolved_check_id=None, **time_options):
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
    await observe_active_illusions(db, session, excluded_caster=replaced_illusion_caster,
        activity_id=activity_id, resolved_check_id=resolved_check_id)
    if not defer_disguise_observation:
        from services.exploration_appearance_observer_service import observe_active_disguises
        await observe_active_disguises(db, session, activity_id=activity_id)
    return timing


async def advance_exploration_minutes(db, session, minutes, source_action_id, *, actor_user_id=None,
        rest_id=None, resolved_check_id=None, **time_options):
    """Settle the live sound cues before the remainder of a whole-minute jump."""
    from services.condition_time_service import advance_world_condition_time
    from services.exploration_appearance_observer_service import trusted_scene
    from services.exploration_illusion_service import live_illusions
    from services.exploration_npc_ruling_service import observe_active_illusions
    from services.exploration_reaction_service import feather_fall_expiration_pending
    from services.gameplay_domain import read_gameplay_state
    from services.world_state_service import advance_world_time, assert_no_skipped_casts, validate_world_minutes

    validate_world_minutes(minutes)
    state = read_gameplay_state(session)
    start_tick = world_tick(session)
    next_minute_tick = start_tick + 10
    should_step = (minutes and trusted_scene(session, state) is not None
        and any(effect.sound_schedule is not None and any(start_tick <= effect.sound_schedule.start_tick
            + cue.offset_rounds <= next_minute_tick for cue in effect.sound_schedule.cues)
            for effect in live_illusions(session, state)))
    if not should_step:
        timing = advance_world_time(session, minutes, source_action_id=source_action_id, **time_options)
        expired = await advance_world_condition_time(db, session, elapsed_rounds=timing['elapsed_minutes'] * 10,
            actor_user_id=actor_user_id)
        return timing, expired

    assert_no_skipped_casts(state)
    initial = advance_world_time(session, 0, source_action_id=source_action_id, **time_options)
    await interrupt_casts_for_events(db, session, initial['event_ids'])
    event_ids = list(initial['event_ids'])
    expired = []
    interrupted = initial['interrupted']
    if not interrupted:
        await observe_active_illusions(db, session, rest_id=rest_id, resolved_check_id=resolved_check_id)
        for _ in range(10):
            step = await advance_clock_interval(db, session, source_action_id, **time_options)
            event_ids.extend(step['event_ids'])
            if step['elapsed_rounds']:
                expired.extend(await advance_world_condition_time(db, session, elapsed_rounds=step['elapsed_rounds'],
                    period=f'world:{world_tick(session)}', actor_user_id=actor_user_id))
            choice_pending = feather_fall_expiration_pending(session)
            if step['elapsed_rounds'] and not choice_pending:
                await observe_active_illusions(db, session, rest_id=rest_id, resolved_check_id=resolved_check_id)
            interrupted = step['interrupted'] or choice_pending
            if interrupted:
                break
    if not interrupted and minutes > 1:
        tail = advance_world_time(session, minutes - 1, source_action_id=source_action_id, **time_options)
        await interrupt_casts_for_events(db, session, tail['event_ids'])
        event_ids.extend(tail['event_ids'])
        expired.extend(await advance_world_condition_time(db, session, elapsed_rounds=tail['elapsed_minutes'] * 10,
            actor_user_id=actor_user_id))
        interrupted = tail['interrupted']
    now = world_tick(session)
    return ({'started_at_minute': start_tick // 10, 'world_time_minutes': now // 10, 'event_ids': event_ids,
        'elapsed_minutes': (now - start_tick) // 10, 'elapsed_seconds': (now - start_tick) * 6,
        'interrupted': interrupted}, expired)
