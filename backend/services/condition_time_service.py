"""Advance ordinary sources at real shared-time boundaries in the caller transaction."""
from copy import deepcopy

from services.condition_source_clock_service import tick_source_clocks
from services.combat_concentration_effect_service import (
    _conditions, _durations, _set_conditions, _set_durations)


async def advance_encounter_condition_time(db, session, *, elapsed_rounds, period=None):
    from services.stoneskin_service import advance_encounter_stoneskin_time
    changes = await advance_encounter_stoneskin_time(db, session, elapsed_rounds=elapsed_rounds)
    changes.extend(await advance_ordinary_sources(db, session, elapsed_rounds=elapsed_rounds, period=period))
    return changes


async def advance_world_condition_time(db, session, *, elapsed_rounds, period=None, actor_user_id=None):
    """Age the full party and non-party effects for actual elapsed world time.

    Presence restricts scene actions and rest benefits, not passage of time. The
    caller owns the time receipt and transaction; combat keeps its turn clocks.
    """
    from services.character_roster import CharacterRoster
    from services.combat_condition_duration_service import tick_character_conditions
    from services.stoneskin_service import advance_stoneskin_clock
    changes = await advance_encounter_condition_time(db, session,
        elapsed_rounds=elapsed_rounds, period=period)
    for member in await CharacterRoster(db, session).party():
        removed = tick_character_conditions(member, elapsed_rounds=elapsed_rounds,
            turn_end=False, period=period, shared_time=True)
        if removed:
            changes.append({'target_id': str(member.id), 'removed_conditions': removed})
        changes.extend(await advance_stoneskin_clock(db, session, member,
            elapsed_rounds=elapsed_rounds))
    from services.ray_of_frost_service import advance_world_ray_of_frost
    changes.extend(await advance_world_ray_of_frost(db, session))
    from services.combat_chill_touch_service import advance_world_chill_touch
    from services.combat_caster_end_condition_service import advance_world_caster_end_conditions
    changes.extend(await advance_world_chill_touch(db, session))
    changes.extend(await advance_world_caster_end_conditions(db, session))
    from services.combat_ice_storm_terrain_service import advance_world_ice_storm_terrain
    advance_world_ice_storm_terrain(session)
    from services.combat_shocking_grasp_service import advance_world_shocking_grasp
    changes.extend(await advance_world_shocking_grasp(db, session))
    from services.banishment_continuation_service import advance_world_banishment_clock
    await advance_world_banishment_clock(db, session)
    from services.combat_absorb_elements_service import advance_world_absorb_elements
    await advance_world_absorb_elements(db, session)
    from services.feather_fall_motion_service import advance_feather_fall_motion
    advance_feather_fall_motion(session)
    if (session.game_state or {}).get('_feather_fall_motion'):
        from services.feather_fall_expiration_service import advance_feather_fall_expirations
        await advance_feather_fall_expirations(db, session, actor_user_id=actor_user_id)
    return changes


def advance_ordinary_condition_time(target, *, elapsed_rounds, period=None, combat_boundary=False, legacy=False):
    if elapsed_rounds <= 0:
        return []
    from services.combat_condition_duration_service import (
        _cleanup_duration_metadata, advance_magical_sleep_time, tick_enemy_world_shield)
    before = _conditions(target)
    if combat_boundary or isinstance(target, dict):
        from services.poison_save_advantage_service import advance_antitoxin_boundary
        advance_antitoxin_boundary(target, elapsed_rounds=elapsed_rounds, period=period, legacy=legacy)
    hp = target.get('hp_current', 1) if isinstance(target, dict) else target.hp_current
    asleep_at_zero = bool(_durations(target).get('magical_sleep')) and int(hp) <= 0
    handled = tick_source_clocks(target, elapsed_rounds=elapsed_rounds,
        turn_end=combat_boundary, period=period, adopt_legacy_period=legacy, shared_time=True)
    if 'unconscious' not in handled and advance_magical_sleep_time(target,
            elapsed_rounds=elapsed_rounds, period=period, shared_time=True):
        handled.add('unconscious')
    if isinstance(target, dict) and not combat_boundary and 'shield_spell' not in handled:
        tick_enemy_world_shield(target, elapsed_rounds=elapsed_rounds)
    conditions = _conditions(target)
    if asleep_at_zero and 'unconscious' in before and 'unconscious' not in conditions:
        conditions.append('unconscious')
        _set_conditions(target, conditions)
    durations = _durations(target)
    for condition in handled:
        if condition not in durations: _cleanup_duration_metadata(durations, condition)
    _set_durations(target, durations)
    return [condition for condition in before if condition not in conditions]


async def advance_ordinary_sources(db, session, *, elapsed_rounds, period=None, party=False, combat_boundary=False, legacy=False):
    if elapsed_rounds <= 0:
        return []
    from services.character_roster import CharacterRoster
    from services.combat_condition_duration_service import handoff_combat_shield, shield_handoff_deadline
    from services.long_casting_clock_service import world_tick
    from services.stoneskin_presence_service import retained_entities, save_retained, reconcile_retained_stoneskin, prune_retained
    await reconcile_retained_stoneskin(db, session)
    # Read after any world events/other source clocks, then persist our own copy.
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    retained = retained_entities(session, enemies)
    members = await CharacterRoster(db, session).party()
    actors = [*(members if party else []), *enemies, *retained]
    now = world_tick(session)
    from services.concentration_identity_service import concentration_expiration_tick
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    changes = []
    for caster in [*members, *enemies, *retained]:
        deadline = concentration_expiration_tick(caster)
        if deadline is not None and deadline <= now:
            changes.extend(await set_concentration_with_cleanup(db, session, caster, None, enemies=enemies))
    for target in actors:
        removed = advance_ordinary_condition_time(target, elapsed_rounds=elapsed_rounds,
            period=period, combat_boundary=combat_boundary, legacy=legacy)
        deadline = shield_handoff_deadline(target) if combat_boundary else None
        if deadline is not None and deadline <= now:
            handoff_combat_shield(target, expire=True, current_tick=now)
            if 'shield_spell' not in _conditions(target):
                removed.append('shield_spell')
        if removed:
            target_id = target.get('id') if isinstance(target, dict) else target.id
            changes.append({'target_id': str(target_id), 'removed_conditions': removed})
    if enemies:
        session.game_state = {**session.game_state, 'enemies': enemies}
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(session, 'game_state')
    if retained: save_retained(session)
    await prune_retained(db, session)
    return changes
