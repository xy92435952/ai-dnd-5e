"""Bridge continuous exploration casting and turn-based casting.

Only a previously coordinated exploration cast has a continuous action intent.
One world interval advances every such caster once, regardless of who initiated
the interval. A peer reaching ready blocks further time until their own trusted
executor is resolved; another actor's callback must never execute that spell.
"""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from schemas.long_casting import CombatWorldClock, LongCastingSchedule
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_service import ACTIVE, reconcile_long_casting, cancel_long_casting, credit_long_casting_action


def world_tick(session):
    clock = read_gameplay_state(session).world.clock
    return clock.elapsed_minutes * 10 + clock.subminute_rounds


def save_schedule(session, casting_id, schedule):
    state = read_gameplay_state(session)
    state.adjudication.long_castings[casting_id].schedule = schedule
    write_gameplay_state(session, state)


async def _actors(db, session):
    from services.character_roster import CharacterRoster
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    actors = {str(enemy.get('id')): enemy for enemy in enemies}
    # A stale ledger must never mutate a character now belonging to another save.
    for actor in await CharacterRoster(db, session).party():
        if actor.session_id is None or str(actor.session_id) == str(session.id):
            actors[str(actor.id)] = actor
    return actors, enemies


def _save_enemies(session, enemies):
    if enemies:
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')


async def prepare_exploration_casts(db, session, *, resolving_id=None):
    from services.exploration_counterspell_service import assert_no_exploration_counterspell
    assert_no_exploration_counterspell(session)
    from services.combat_action_rules_service import action_blocking_reasons
    from services.banishment_world_service import present_in_scene
    actors, enemies = await _actors(db, session)
    eligible = []
    for row in read_gameplay_state(session).adjudication.long_castings.values():
        if row.phase not in ACTIVE or row.schedule is None:
            continue
        actor = actors.get(row.caster_id)
        if actor is None:
            from services.long_casting_service import interrupt_long_casting
            interrupt_long_casting(session, row.caster_id, concentration_name=row.concentration_name, reason='missing_caster')
            continue
        row = reconcile_long_casting(session, actor, row.id)
        if row.phase not in ACTIVE:
            continue
        if action_blocking_reasons(actor) or (not isinstance(actor, dict) and not present_in_scene(actor, session)):
            cancel_long_casting(session, actor, row.id, reason='cannot_continue')
            continue
        if row.execution is not None:
            from services.long_spell_execution_service import execution_error
            if await execution_error(db, session, actor, row):
                cancel_long_casting(session, actor, row.id, reason='spell_state_changed')
                continue
        if row.phase == 'ready' and row.id != resolving_id:
            raise HTTPException(409, '队伍有已完成计时的法术待结算，请先确认该施法结果；游戏时间尚未推进。')
        if row.schedule.mode != 'exploration' or row.schedule.last_world_tick != world_tick(session):
            raise HTTPException(409, '持续施法的游戏时段尚未同步；游戏时间尚未推进。')
        eligible.append((row.id, actor))
    _save_enemies(session, enemies)
    return eligible


async def interrupt_casts_for_events(db, session, event_ids):
    from services.world_state_service import current_location_id
    state = read_gameplay_state(session)
    if not any((event := state.world.events.get(event_id)) and event.interrupts_casting
               and (not event.casting_location_ids or current_location_id(session) in event.casting_location_ids)
               for event_id in event_ids):
        return
    actors, enemies = await _actors(db, session)
    for row in state.adjudication.long_castings.values():
        if row.phase in ACTIVE and row.caster_id in actors:
            cancel_long_casting(session, actors[row.caster_id], row.id, reason='world_event')
    _save_enemies(session, enemies)


async def advance_clock_interval(db, session, source_id, *, casting=False, activity_id=None,
        interval_valid=None, on_interval_start=None, **time_options):
    """Clock/events only. Combat must not tick every actor's conditions twice."""
    from services.world_state_service import advance_world_time
    timing = advance_world_time(session, 0, source_action_id=source_id, casting=casting, coordinated=True,
                                activity_id=activity_id, **time_options)
    await interrupt_casts_for_events(db, session, timing['event_ids'])
    interrupted = timing['interrupted'] or (interval_valid is not None and not interval_valid())
    if not interrupted and on_interval_start is not None:
        # The action happens after due events but before its interval ages conditions.
        interrupted = not await on_interval_start()
    if interrupted:
        return {**timing, 'interrupted': True, 'elapsed_rounds': 0, 'world_tick': world_tick(session)}
    state = read_gameplay_state(session)
    rounds = state.world.clock.subminute_rounds + 1
    state.world.clock.subminute_rounds = rounds % 10
    if not time_options.get('preparing_spells'):
        state.rests.preparation_windows.clear()
    state.rests.hit_dice_window = None
    write_gameplay_state(session, state)
    if rounds >= 10:
        boundary = advance_world_time(session, 1, source_action_id=source_id, casting=casting, coordinated=True,
                                     activity_id=activity_id, **time_options)
        await interrupt_casts_for_events(db, session, boundary['event_ids'])
        timing = {**boundary, 'event_ids': [*timing['event_ids'], *boundary['event_ids']]}
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)
    return {**timing, 'elapsed_rounds': 1, 'world_tick': world_tick(session)}


def credit_exploration_casts(session, eligible, *, start_tick, skip_id=None):
    for casting_id, actor in eligible:
        if casting_id == skip_id:
            continue
        row = reconcile_long_casting(session, actor, casting_id)
        if row.phase != 'casting':
            continue
        credit_long_casting_action(session, actor, row.id, interval_id=f'exploration:{start_tick}:{row.caster_id}')
        save_schedule(session, row.id, LongCastingSchedule(mode='exploration', last_world_tick=world_tick(session)))


def enter_combat_clock(session, combat):
    """Called after a new combat has its durable ID, before any turn is played."""
    from services.exploration_counterspell_service import assert_no_exploration_counterspell
    assert_no_exploration_counterspell(session)
    from services.exploration_counter_context import budget
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    first_id = str(combat.turn_order[0]['character_id']) if combat.turn_order else None
    participants = {str(row['character_id']) for row in combat.turn_order or []}
    for actor_id in budget(session).used:
        if actor_id != first_id and actor_id in participants:
            turn = get_turn_state(combat, actor_id)
            turn['reaction_used'] = True
            save_turn_state(combat, actor_id, turn)
    from services.exploration_activity_service import interrupt_activity
    interrupt_activity(session, reason='combat_started')
    state = read_gameplay_state(session)
    old = state.adjudication.combat_clock
    if old and old.combat_id == str(combat.id):
        if old.closed:
            raise HTTPException(409, '该战斗计时已经结束，不能重新使用。')
        return
    if old and not old.closed:
        raise HTTPException(409, '上一次战斗尚未完成时间结算。')
    for row in state.adjudication.long_castings.values():
        if row.phase not in ACTIVE:
            continue
        if row.phase == 'ready':
            raise HTTPException(409, '请先结算已经完成计时的法术，再进入战斗。')
        if row.schedule is None:
            continue  # A raw hold is not a coordinated continuing-action intent.
        if row.schedule and (row.schedule.mode != 'exploration' or row.schedule.last_world_tick != world_tick(session)):
            raise HTTPException(409, '请先同步持续施法的探索时段，再进入战斗。')
        row.schedule = LongCastingSchedule(mode='combat', combat_id=str(combat.id),
                                          last_combat_round=int(combat.round_number or 1) - 1)
    from services.combat_touch_scene_service import combat_contact_anchor
    contact_anchor = combat_contact_anchor(session, combat, state.world)
    illusion_bound = bool(contact_anchor and state.world.physical_scene)
    state.adjudication.combat_clock = CombatWorldClock(combat_id=str(combat.id),
        round_number=int(combat.round_number or 1), condition_clock_version=1,
        contact_anchor=contact_anchor, illusion_geometry_bound=illusion_bound)
    state.world.physical_scene = None
    write_gameplay_state(session, state)


async def advance_combat_clock(db, session, combat, *, previous_round):
    """A real round boundary, not an action, advances one shared six-second tick."""
    state = read_gameplay_state(session)
    clock = state.adjudication.combat_clock
    if clock is None:
        # Legacy combats begin tracking now; never invent elapsed old rounds.
        clock = CombatWorldClock(combat_id=str(combat.id), round_number=previous_round)
        state.adjudication.combat_clock = clock
        write_gameplay_state(session, state)
    if clock.combat_id != str(combat.id) or clock.closed:
        raise HTTPException(409, '战斗时钟身份不匹配，请刷新。')
    if clock.round_number == combat.round_number:
        return
    if clock.round_number != previous_round or combat.round_number != previous_round + 1:
        raise HTTPException(409, '战斗轮次未连续推进，不能补造经过时间。')
    timing = await advance_clock_interval(db, session, f'combat-clock:{combat.id}:{previous_round}')
    from services.feather_fall_combat_motion_service import advance_combat_feather_fall_and_release
    await advance_combat_feather_fall_and_release(db, session, combat)
    from services.condition_time_service import advance_ordinary_sources
    from services.condition_period_service import combat_period
    await advance_ordinary_sources(db, session, elapsed_rounds=timing['elapsed_rounds'],
        period=combat_period(combat, previous_round), party=True, combat_boundary=True,
        legacy=clock.condition_clock_version is None)
    from services.ray_of_frost_service import advance_world_ray_of_frost
    await advance_world_ray_of_frost(db, session, combat=combat)
    from services.combat_chill_touch_service import advance_world_chill_touch
    from services.combat_caster_end_condition_service import advance_world_caster_end_conditions
    await advance_world_chill_touch(db, session, combat=combat)
    await advance_world_caster_end_conditions(db, session, combat=combat)
    from services.combat_ice_storm_terrain_service import advance_world_ice_storm_terrain
    advance_world_ice_storm_terrain(session, combat=combat)
    from services.combat_shocking_grasp_service import advance_world_shocking_grasp
    await advance_world_shocking_grasp(db, session, combat=combat)
    from services.banishment_continuation_service import advance_world_banishment_clock
    await advance_world_banishment_clock(db, session)
    state = read_gameplay_state(session)
    state.adjudication.combat_clock.round_number = combat.round_number
    state.adjudication.combat_clock.condition_clock_version = 1
    write_gameplay_state(session, state)


async def _handoff_shield_at_combat_exit(db, session, combat, *, elapsed_rounds):
    from services.combat_condition_duration_service import SHIELD_POST_COMBAT_POLICY, handoff_combat_shield

    policy = SHIELD_POST_COMBAT_POLICY
    if policy not in ('count_final_interval', 'immediate', 'next_boundary'):
        return
    expire = policy == 'immediate' or (policy == 'count_final_interval' and elapsed_rounds > 0)
    actors, enemies = await _actors(db, session)
    now = world_tick(session)
    changed_enemy = False
    for turn in combat.turn_order or []:
        actor = actors.get(str(turn['character_id']))
        if actor is not None and handoff_combat_shield(actor, expire=expire, current_tick=now):
            changed_enemy |= isinstance(actor, dict)
    if changed_enemy:
        _save_enemies(session, enemies)


async def leave_combat_clock(db, session, combat):
    """Close once before deleting combat, preserving each caster's earned work.

    Project timing policy: a final round with an action, movement, or an ended
    turn counts as six seconds. Ending an untouched round adds no extra time.
    No missed action credit is invented for a caster whose turn never arrived.
    """
    if combat is None:
        return 0
    state = read_gameplay_state(session)
    clock = state.adjudication.combat_clock
    if clock and clock.combat_id == str(combat.id) and clock.closed:
        return 0
    if clock and (clock.combat_id != str(combat.id) or clock.round_number != int(combat.round_number or 1)):
        raise HTTPException(409, '结束战斗前需要同步实际轮次。')
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    if has_unfinished_returns(combat):
        raise HTTPException(409, '请先完成原战斗的返场后果，再结束战斗。')
    from services.long_casting_counterspell_service import close_counterspell_windows
    await close_counterspell_windows(db, session, combat)
    from services.instant_counterspell_service import close_windows
    await close_windows(db, session, combat)
    from services.feather_fall_combat_motion_service import advance_combat_feather_fall_and_release
    from services.feather_fall_motion_service import handoff_feather_fall_motion
    state = read_gameplay_state(session)
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    current = str(order[index]['character_id']) if 0 <= index < len(order) else None
    turn = (combat.turn_states or {}).get(current) or {}
    active_round = (index > 0 or any(turn.get(key) for key in
        ('action_used', 'actions_completed', 'bonus_action_used', 'movement_used', 'attacks_made', 'action_surge_used_this_turn'))
        or any(f'combat:{combat.id}:{combat.round_number}:{row.caster_id}' in row.action_credits
               for row in state.adjudication.long_castings.values()))
    final_elapsed = 0
    if active_round:
        timing = await advance_clock_interval(db, session, f'combat-clock:{combat.id}:final')
        final_elapsed = timing['elapsed_rounds']
        await advance_combat_feather_fall_and_release(db, session, combat)
        from services.condition_time_service import advance_ordinary_sources
        from services.condition_period_service import combat_period
        await advance_ordinary_sources(db, session, elapsed_rounds=timing['elapsed_rounds'],
            period=combat_period(combat), party=True, combat_boundary=True,
            legacy=clock is None or clock.condition_clock_version is None)
        from services.banishment_continuation_service import advance_world_banishment_clock
        await advance_world_banishment_clock(db, session)
    state = read_gameplay_state(session)
    for row in state.adjudication.long_castings.values():
        if row.phase in ACTIVE and row.schedule is not None:
            if row.schedule and row.schedule.mode == 'combat' and row.schedule.combat_id != str(combat.id):
                raise HTTPException(409, '持续施法不属于正在结束的战斗。')
            row.schedule = LongCastingSchedule(mode='exploration', last_world_tick=world_tick(session))
    active_clock = state.adjudication.combat_clock
    contact_anchor = active_clock.contact_anchor if active_clock else None
    from services.exploration_disguise_service import retain_legacy_enemy_disguises
    retain_legacy_enemy_disguises(session, state, combat)
    state.adjudication.combat_clock = CombatWorldClock(combat_id=str(combat.id),
        round_number=int(combat.round_number or 1), closed=True, condition_clock_version=1)
    state.world.physical_scene = None
    write_gameplay_state(session, state)
    from services.combat_touch_scene_service import retain_combat_touch_scene
    await retain_combat_touch_scene(db, session, combat, contact_anchor,
        retain_illusion_geometry=bool(active_clock and active_clock.illusion_geometry_bound))
    handoff_feather_fall_motion(session, combat)
    await _handoff_shield_at_combat_exit(db, session, combat, elapsed_rounds=final_elapsed)
    from services.ray_of_frost_service import handoff_ray_of_frost_sources
    await handoff_ray_of_frost_sources(db, session, combat,
        final_elapsed_rounds=final_elapsed)
    from services.combat_chill_touch_service import handoff_chill_touch_sources
    from services.combat_caster_end_condition_service import handoff_caster_end_conditions
    await handoff_chill_touch_sources(db, session, combat, final_elapsed_rounds=final_elapsed)
    await handoff_caster_end_conditions(db, session, combat, final_elapsed_rounds=final_elapsed)
    from services.combat_ice_storm_rules import ICE_STORM_POST_COMBAT_POLICY
    if ICE_STORM_POST_COMBAT_POLICY is not None:
        from services.combat_ice_storm_terrain_service import handoff_ice_storm_terrain
        handoff_ice_storm_terrain(session, combat, policy=ICE_STORM_POST_COMBAT_POLICY,
            final_elapsed_rounds=final_elapsed)
    from services.combat_shocking_grasp_service import handoff_shocking_grasp_sources
    await handoff_shocking_grasp_sources(db, session, combat, final_elapsed_rounds=final_elapsed)
    # Every real exit shares the same ownership transfer, including older exits
    # which retain a closed CombatState. No cast can remain timed by that state.
    from services.banishment_continuation_service import handoff_banishments, advance_world_banishment_clock
    await handoff_banishments(db, session, combat, final_round_elapsed=final_elapsed)
    await advance_world_banishment_clock(db, session)
    return final_elapsed


async def finish_combat_clock(db, session, combat, *, exit_origin=None, outcome=None):
    """Close a terminal encounter, then settle any fall that expired on its final tick."""
    await leave_combat_clock(db, session, combat)
    session.combat_active = False
    if combat is not None and outcome in ('victory', 'objective_success', 'defeat', 'objective_failed'):
        raw = session.game_state or {}
        encounters = dict(raw.get('chronicle_encounters') or {})
        encounters[str(combat.id)] = {
            'outcome': outcome,
            'location_id': (raw.get('location_graph') or {}).get('current_location_id'),
        }
        session.game_state = {**raw, 'chronicle_encounters': encounters}
        flag_modified(session, 'game_state')
    from services.feather_fall_expiration_service import finish_battle_exit_feather_fall_expirations
    return await finish_battle_exit_feather_fall_expirations(db, session, combat, origin=exit_origin)
