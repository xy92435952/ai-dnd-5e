"""Real mode transitions/shared time; effect callbacks are explicitly test probes."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from api.auth import create_token
from models import Character, CombatState
from schemas.gameplay import WorldEvent
from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.long_casting_clock_service import (enter_combat_clock, advance_combat_clock,
    leave_combat_clock, world_tick)
from services.exploration_interval_service import advance_exploration_interval
from services.long_casting_action_service import resolve_long_casting_step
from services.gameplay_lock import gameplay_session_lock
from services.combat_turn_state_service import save_turn_state
from tests.integration.test_long_casting_actions import start, saved, request, command, probe
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def companion(db, session, source):
    actor = Character(id=str(uuid4()), session_id=session.id, name='Parallel caster', race='Human',
        char_class='Wizard', level=3, is_player=False, ability_scores=deepcopy(source.ability_scores),
        hp_current=20, derived={'hp_max': 20, 'ac': 12}, equipment={}, conditions=[], class_resources={})
    db.add(actor)
    session.game_state = {**session.game_state, 'companion_ids': [actor.id]}
    await db.commit()
    return actor


async def two_casts(db, session, actor):
    other = await companion(db, session, actor)
    first = await start(db, session, actor)
    await command(db, session, request(session, actor, first))
    second = await start(db, session, other)
    await command(db, session, request(session, other, second))
    assert world_tick(session) == 2
    assert saved(session, first).credited_rounds == 2
    assert saved(session, second).credited_rounds == 1
    return other, first, second


async def test_two_casters_share_elapsed_time_and_do_not_execute_each_others_spell(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    for _ in range(8):
        result = await command(db_session, s, request(s, other, second), resolve=probe)
    assert result['phase'] == 'casting' and result['credited_rounds'] == 9
    assert saved(s, first).phase == 'ready' and world_tick(s) == 10
    assert c.spell_slots['1st'] == other.spell_slots['1st'] == 2
    before = deepcopy(s.game_state)
    with pytest.raises(HTTPException, match='409'):
        await command(db_session, s, request(s, other, second), resolve=probe)
    assert s.game_state == before
    finish = request(s, c, first)
    result = await command(db_session, s, finish, resolve=probe)
    assert result['elapsed_seconds'] == 0 and result['result']['synthetic_effect'] == first.id
    assert world_tick(s) == 10 and c.spell_slots['1st'] == 1 and other.spell_slots['1st'] == 2
    assert await command(db_session, s, finish, resolve=probe) == result
    result = await command(db_session, s, request(s, other, second), resolve=probe)
    assert result['phase'] == 'completed' and world_tick(s) == 11 and other.spell_slots['1st'] == 1
    public = str(public_gameplay_state(s))
    assert 'long_castings' not in public and first.id not in public and 'private-probe-object' not in public


@pytest.mark.parametrize('after_commit', [False, True])
async def test_shared_interval_outer_rollback_or_lost_response_restores_both_casters(db_session, sample_session, sample_character, after_commit):
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    req = request(s, c, first)
    await resolve_long_casting_step(db_session, s, req, user_id=s.user_id)
    if after_commit:
        await db_session.commit()
    else:
        await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(c)
    await db_session.refresh(other)
    result = await command(db_session, s, req)
    assert result['credited_rounds'] == 3 and world_tick(s) == 3
    assert saved(s, second).credited_rounds == 2 and c.spell_slots['1st'] == other.spell_slots['1st'] == 2


@pytest.mark.parametrize('after_commit', [False, True])
async def test_peer_completion_has_its_own_atomic_receipt(db_session, sample_session, sample_character, after_commit):
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    for _ in range(8): await command(db_session, s, request(s, other, second), resolve=probe)
    req = request(s, c, first)
    await resolve_long_casting_step(db_session, s, req, user_id=s.user_id, resolve=probe)
    if after_commit: await db_session.commit()
    else: await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(c)
    result = await command(db_session, s, req, resolve=probe)
    assert result['elapsed_seconds'] == 0 and c.spell_slots['1st'] == 1 and world_tick(s) == 10
    assert saved(s, second).credited_rounds == 9


@pytest.mark.parametrize('cause', ['event', 'lost_concentration', 'incapacitated'])
async def test_peer_interruption_is_reconciled_before_credit(db_session, sample_session, sample_character, cause):
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    if cause == 'event':
        state = read_gameplay_state(s)
        state.world.events['noise'] = WorldEvent(id='noise', due_minute=0, description='authored interruption', interrupts_casting=True)
        write_gameplay_state(s, state)
    elif cause == 'lost_concentration': c.concentration = None
    else: c.conditions = ['incapacitated']
    await db_session.commit()
    await command(db_session, s, request(s, other, second))
    assert saved(s, first).phase == 'interrupted' and saved(s, first).credited_rounds == 2
    assert world_tick(s) == (2 if cause == 'event' else 3)
    assert saved(s, second).phase == ('interrupted' if cause == 'event' else 'casting')
    assert c.spell_slots['1st'] == 2


async def test_unregistered_hold_does_not_grant_continuous_action_intent(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    await advance_exploration_interval(db_session, s, 'another-activity')
    await db_session.commit()
    assert saved(s, row).credited_rounds == 0 and world_tick(s) == 1


async def test_real_mage_armor_action_advances_registered_peer_cast_only_once(client, db_session, fighter_battle):
    from tests.integration.test_mage_armor_commands import setup
    s, c, _, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    other = await companion(db_session, s, c)
    row = await start(db_session, s, other)
    await command(db_session, s, request(s, other, row))
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(s)
    await db_session.refresh(other)
    assert saved(s, row).credited_rounds == 2 and world_tick(s) == 2
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    await db_session.refresh(s)
    assert saved(s, row).credited_rounds == 2 and other.spell_slots['1st'] == 2


async def test_minute_activity_cannot_silently_skip_peer_completion(db_session, sample_session, sample_character):
    from services.world_state_service import advance_world_time
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row))
    before = deepcopy(s.game_state)
    with pytest.raises(HTTPException, match='409'):
        advance_world_time(s, 1, source_action_id='long-activity')
    assert s.game_state == before


async def test_real_combat_start_and_manual_end_preserve_cast_and_replay(client, db_session, sample_session, sample_character, sample_module, sample_user):
    from services.game_combat_setup_service import init_combat
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row))
    before_hold = c.concentration
    await init_combat(session=s, initial_enemies=[{'name': 'Clock target', 'hp': 100}], characters=[c], module=sample_module, db=db_session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == s.id))
    combat.turn_order = [next(entry for entry in combat.turn_order if entry['character_id'] == c.id),
                         *[entry for entry in combat.turn_order if entry['character_id'] != c.id]]
    combat.current_turn_index = 0
    await db_session.commit()
    assert saved(s, row).schedule.mode == 'combat' and saved(s, row).schedule.last_combat_round == 0
    assert world_tick(s) == 1 and c.concentration == before_hold
    step = await command(db_session, s, request(s, c, row, combat))
    assert step['credited_rounds'] == 2
    headers = {'Authorization': f'Bearer {create_token(s.user_id, sample_user.username)}'}
    body = {'combat_id': combat.id, 'request_id': str(uuid4())}
    end = await client.post(f'/game/combat/{s.id}/end', headers=headers, json=body)
    assert end.status_code == 200, end.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert not s.combat_active and world_tick(s) == 2
    assert saved(s, row).phase == 'casting' and saved(s, row).schedule.mode == 'exploration'
    assert c.concentration == before_hold
    assert (await client.post(f'/game/combat/{s.id}/end', headers=headers, json=body)).json() == end.json()
    await db_session.refresh(s)
    assert world_tick(s) == 2
    resumed = await command(db_session, s, request(s, c, row))
    assert resumed['credited_rounds'] == 3 and world_tick(s) == 3 and c.spell_slots['1st'] == 2


@pytest.mark.parametrize('driver', ['human', 'ai'])
async def test_real_round_boundary_ticks_world_once_without_double_ticking_durations(client, db_session, fighter_battle, driver):
    from api.combat.ai_turn_utils import advance_ai_turn
    from services.character_control_service import set_character_control
    s, c, combat, headers = fighter_battle
    combat.turn_order = [combat.turn_order[0]]
    c.conditions, c.condition_durations = ['blessed'], {'blessed': 20}
    state = read_gameplay_state(s)
    state.world.clock.subminute_rounds = 9
    write_gameplay_state(s, state)
    enter_combat_clock(s, combat)
    row = await start(db_session, s, c)
    if driver == 'ai':
        set_character_control(s, c, user_id=None)
        await db_session.commit()
    await command(db_session, s, request(s, c, row, combat))
    if driver == 'human':
        from services.combat_death_save_service import turn_token
        body = {'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
        response = await client.post(f'/game/combat/{s.id}/end-turn', headers=headers, json=body)
        assert response.status_code == 200, response.text
        assert (await client.post(f'/game/combat/{s.id}/end-turn', headers=headers, json=body)).json() == response.json()
        await db_session.refresh(c)
        assert c.condition_durations['blessed'] == 19
    else:
        await advance_ai_turn(combat, s, db_session, combat.turn_order, 0, include_lair_prompt=False)
        await db_session.commit()
        assert c.condition_durations['blessed'] == 20  # condition tick belongs to AI action end, not clock
    await db_session.refresh(s)
    await db_session.refresh(combat)
    assert world_tick(s) == 10 and combat.round_number == 2 and saved(s, row).credited_rounds == 1
    await advance_combat_clock(db_session, s, combat, previous_round=1)
    assert world_tick(s) == 10
    # Ending an untouched new round must not charge another six seconds.
    await leave_combat_clock(db_session, s, combat)
    await leave_combat_clock(db_session, s, combat)
    assert world_tick(s) == 10 and saved(s, row).schedule.last_world_tick == 10


async def test_combat_clock_event_interrupts_cast_at_minute_boundary(client, db_session, fighter_battle):
    from services.combat_death_save_service import turn_token
    s, c, combat, headers = fighter_battle
    combat.turn_order = [combat.turn_order[0]]
    state = read_gameplay_state(s)
    state.world.clock.subminute_rounds = 9
    state.world.events['ambush'] = WorldEvent(id='ambush', due_minute=1, description='authored interruption', interrupts_casting=True)
    write_gameplay_state(s, state)
    enter_combat_clock(s, combat)
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row, combat))
    response = await client.post(f'/game/combat/{s.id}/end-turn', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)})
    assert response.status_code == 200, response.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == 'interrupted' and c.concentration is None
    assert c.spell_slots['1st'] == 2 and world_tick(s) == 10


@pytest.mark.parametrize('active', [False, True])
async def test_final_partial_round_policy_and_rollback(db_session, fighter_battle, active):
    s, c, combat, _ = fighter_battle
    enter_combat_clock(s, combat)
    if active: save_turn_state(combat, c.id, {'action_used': True})
    await db_session.commit()
    before = deepcopy(s.game_state)
    await leave_combat_clock(db_session, s, combat)
    await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(combat)
    assert s.game_state == before
    await leave_combat_clock(db_session, s, combat)
    await db_session.commit()
    await db_session.refresh(s)
    assert world_tick(s) == int(active) and read_gameplay_state(s).adjudication.combat_clock.closed
    await leave_combat_clock(db_session, s, combat)
    assert world_tick(s) == int(active)


async def test_round_gaps_and_reopening_closed_identity_are_rejected(db_session, fighter_battle):
    s, c, combat, _ = fighter_battle
    enter_combat_clock(s, combat)
    combat.round_number = 3
    with pytest.raises(HTTPException, match='409'):
        await advance_combat_clock(db_session, s, combat, previous_round=2)
    assert world_tick(s) == 0
    combat.round_number = 1
    await leave_combat_clock(db_session, s, combat)
    with pytest.raises(HTTPException, match='409'): enter_combat_clock(s, combat)


async def test_shared_time_and_ready_result_respect_current_multiplayer_controller(db_session, sample_session, sample_character, sample_user):
    from datetime import datetime
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    guest = User(id=str(uuid4()), username='parallel-controller', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='player', character_id=c.id, last_seen_at=datetime.utcnow())])
    set_character_control(s, c, user_id=guest.id)
    await db_session.commit()
    for _ in range(8): await command(db_session, s, request(s, other, second), resolve=probe)
    req = request(s, c, first)
    with pytest.raises(HTTPException, match='403'): await command(db_session, s, req, resolve=probe)
    result = await command(db_session, s, req, user_id=guest.id, resolve=probe)
    set_character_control(s, c, user_id=sample_user.id)
    await db_session.commit()
    with pytest.raises(HTTPException, match='403'): await command(db_session, s, req, user_id=guest.id, resolve=probe)
    assert await command(db_session, s, req, resolve=probe) == result
    assert world_tick(s) == 10 and c.spell_slots['1st'] == 1


async def test_distinct_concurrent_requests_cannot_double_spend_same_world_interval(db_session, sample_session, sample_character):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from models import Session
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    requests = [request(s, c, first), request(s, other, second)]
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    sid, uid = s.id, s.user_id
    async def execute(req):
        async with gameplay_session_lock(sid):
            async with factory() as db:
                session = await db.get(Session, sid)
                try:
                    result = await resolve_long_casting_step(db, session, req, user_id=uid)
                    await db.commit()
                    return result
                except HTTPException as error:
                    await db.rollback()
                    return error.status_code
    results = await asyncio.gather(*(execute(req) for req in requests))
    assert sum(isinstance(result, dict) for result in results) == 1 and 409 in results
    await db_session.refresh(s)
    assert world_tick(s) == 3 and saved(s, first).credited_rounds == 3 and saved(s, second).credited_rounds == 2


async def test_automatic_victory_closes_clock_and_keeps_unfinished_cast(db_session, fighter_battle):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    s, c, combat, _ = fighter_battle
    enter_combat_clock(s, combat)
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row, combat))
    result = await check_and_cleanup_combat_outcome(db_session, session=s, session_id=s.id,
        enemies=s.game_state['enemies'], check_combat_over=lambda *_: (True, 'victory'))
    await db_session.commit()
    await db_session.refresh(s)
    assert result == (True, 'victory') and not s.combat_active and world_tick(s) == 1
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == s.id)) is None
    result = await command(db_session, s, request(s, c, row))
    assert result['credited_rounds'] == 2 and world_tick(s) == 2 and c.spell_slots['1st'] == 2


async def test_combat_handoff_does_not_enroll_uncoordinated_hold(db_session, fighter_battle):
    s, c, combat, _ = fighter_battle
    row = await start(db_session, s, c)
    enter_combat_clock(s, combat)
    assert saved(s, row).schedule is None
    await leave_combat_clock(db_session, s, combat)
    s.combat_active = False
    await advance_exploration_interval(db_session, s, 'another-activity')
    assert saved(s, row).schedule is None and saved(s, row).credited_rounds == 0


async def test_character_moved_to_another_save_is_not_mutated_by_old_casting_ledger(db_session, sample_session, sample_character):
    from models import Session
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row))
    # The real character can be reattached elsewhere; the old save is stale.
    foreign = Session(id=str(uuid4()), user_id=s.user_id, module_id=s.module_id, game_state={})
    db_session.add(foreign)
    await db_session.flush()
    c.session_id = foreign.id
    await db_session.commit()
    hold = c.concentration
    await advance_exploration_interval(db_session, s, 'another-activity')
    assert saved(s, row).phase == 'interrupted'
    assert c.concentration == hold and c.spell_slots['1st'] == 2


async def test_legacy_roster_binding_without_character_session_id_can_continue(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    c.session_id = None
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row))
    await advance_exploration_interval(db_session, s, 'legacy-companion-activity')
    assert saved(s, row).phase == 'casting' and saved(s, row).credited_rounds == 2


async def test_ready_peer_blocks_real_new_combat_without_persisting_half_started_encounter(db_session, sample_session, sample_character, sample_module):
    from services.game_combat_setup_service import init_combat
    s, c = sample_session, sample_character
    other, first, second = await two_casts(db_session, s, c)
    for _ in range(8): await command(db_session, s, request(s, other, second), resolve=probe)
    before = deepcopy(s.game_state)
    with pytest.raises(HTTPException, match='409'):
        await init_combat(session=s, initial_enemies=[{'name': 'Clock target', 'hp': 100}], characters=[c, other], module=sample_module, db=db_session)
    await db_session.rollback()
    await db_session.refresh(s)
    assert s.game_state == before and not s.combat_active and world_tick(s) == 10
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == s.id)) is None


async def test_second_encounter_uses_new_identity_without_restarting_progress(db_session, sample_session, sample_character, sample_module):
    from services.game_combat_setup_service import init_combat
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row))
    identities = []
    for _ in range(2):
        await init_combat(session=s, initial_enemies=[{'name': 'Clock target', 'hp': 100}], characters=[c], module=sample_module, db=db_session)
        combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == s.id))
        identities.append(str(combat.id))
        combat.turn_order = [next(entry for entry in combat.turn_order if entry['character_id'] == c.id)]
        combat.current_turn_index = 0
        await db_session.commit()
        await command(db_session, s, request(s, c, row, combat))
        await leave_combat_clock(db_session, s, combat)
        s.combat_active = False
        await db_session.delete(combat)
        await db_session.commit()
    assert identities[0] != identities[1] and saved(s, row).credited_rounds == 3 and world_tick(s) == 3
    result = await command(db_session, s, request(s, c, row))
    assert result['credited_rounds'] == 4 and c.spell_slots['1st'] == 2


async def test_existing_direct_encounter_replacement_settles_old_casting_clock(db_session, fighter_battle, sample_module):
    from services.game_combat_setup_service import init_combat
    s, c, old, _ = fighter_battle
    enter_combat_clock(s, old)
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row, old))
    old_id = str(old.id)
    await init_combat(session=s, initial_enemies=[{'name': 'Next encounter', 'hp': 100}], characters=[c], module=sample_module, db=db_session)
    await db_session.commit()
    await db_session.refresh(s)
    new = await db_session.scalar(select(CombatState).where(CombatState.session_id == s.id))
    assert str(new.id) != old_id and world_tick(s) == 1
    record = saved(s, row)
    assert record.phase == 'casting' and record.credited_rounds == 1
    assert record.schedule.combat_id == str(new.id) and record.schedule.last_combat_round == 0
    assert c.spell_slots['1st'] == 2
