"""Action/time coordination plus real turn endpoints; completion probes are not spells."""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from schemas.long_casting_command import LongCastingStep
from schemas.gameplay import WorldEvent
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.gameplay_lock import gameplay_session_lock
from services.exploration_interval_service import world_tick
from services.long_casting_action_service import resolve_long_casting_step
from services.long_casting_service import begin_long_casting
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def start(db, s, c):
    c.spell_slots = {'1st': 2}
    row = await begin_long_casting(db, s, c, {'name_en': 'Identify'}, request_id=str(uuid4()),
        spell_level=1, target_ids=['private-probe-object'])
    await db.commit()
    return row


def saved(s, row):
    return read_gameplay_state(s).adjudication.long_castings[row.id]


def request(s, c, row, combat=None, **changes):
    return LongCastingStep.model_validate({'request_id': str(uuid4()), 'character_id': str(c.id), 'casting_id': row.id,
        'mode': 'combat' if combat else 'exploration',
        **({'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)} if combat
           else {'expected_world_tick': world_tick(s)}), **changes})


async def command(db, s, req, *, user_id=None, resolve=None):
    async with gameplay_session_lock(s.id):
        result = await resolve_long_casting_step(db, s, req, user_id=user_id or s.user_id, resolve=resolve)
        await db.commit()
        return result


async def probe(db, s, c, row):
    c.spell_slots = {'1st': c.spell_slots['1st'] - 1}
    return {'synthetic_effect': row.id, 'paid_once': True}


async def test_exploration_real_clock_party_duration_and_final_transaction(db_session, sample_session, sample_character):
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    c.conditions, c.condition_durations = ['blessed'], {'blessed': 15}
    await db_session.commit()
    first_request = request(s, c, row)
    first = await command(db_session, s, first_request, resolve=probe)
    for _ in range(9):
        result = await command(db_session, s, request(s, c, row), resolve=probe)
    assert result['phase'] == 'completed' and result['credited_rounds'] == 10
    assert world_tick(s) == 10 and c.condition_durations['blessed'] == 5 and c.spell_slots['1st'] == 1
    assert c.concentration is None
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert await command(db_session, s, first_request, resolve=probe) == first
    assert world_tick(s) == 10 and c.spell_slots['1st'] == 1


@pytest.mark.parametrize('due,location', [(0, None), (1, None), (1, 'elsewhere')])
async def test_authored_event_timing_and_location_interrupt_casting(db_session, sample_session, sample_character, due, location):
    s, c = sample_session, sample_character
    s.game_state = {**s.game_state, 'location_graph': {'current_location_id': 'here'}}
    state = read_gameplay_state(s)
    state.world.clock.subminute_rounds = 8
    state.world.events['interruption'] = WorldEvent(id='interruption', due_minute=due,
        description='A trusted authored interruption', interrupts_casting=True,
        casting_location_ids=[location] if location else [])
    write_gameplay_state(s, state)
    row = await start(db_session, s, c)
    c.conditions, c.condition_durations = ['blessed'], {'blessed': 15}
    await db_session.commit()
    result = await command(db_session, s, request(s, c, row), resolve=probe)
    if due == 1: result = await command(db_session, s, request(s, c, row), resolve=probe)
    interrupted = location != 'elsewhere'
    assert (result['phase'] == 'interrupted') is interrupted
    assert result['credited_rounds'] == (0 if due == 0 else 1 if interrupted else 2)
    assert world_tick(s) == (8 if due == 0 else 10)
    assert c.condition_durations['blessed'] == (15 if due == 0 else 13)
    assert c.spell_slots['1st'] == 2
    assert bool(c.concentration) is not interrupted
    assert read_gameplay_state(s).world.events['interruption'].fired


@pytest.mark.parametrize('cause', ['clock', 'pending_check', 'mode_change', 'missing_executor', 'pending_reaction'])
async def test_unvalidated_context_never_grants_time_or_cost(db_session, sample_session, sample_character, cause):
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    req = request(s, c, row)
    if cause == 'clock': req = req.model_copy(update={'expected_world_tick': 99})
    elif cause == 'pending_check':
        state = read_gameplay_state(s)
        state.adjudication.active_check_id = 'pending'
        write_gameplay_state(s, state)
    elif cause == 'mode_change': s.combat_active = True
    elif cause == 'pending_reaction': s.game_state = {**s.game_state, 'pending_exploration_reaction': {'id': 'fall'}}
    else:
        for _ in range(9): await command(db_session, s, request(s, c, row))
        req = request(s, c, row)
    before = deepcopy((s.game_state, c.spell_slots, c.concentration))
    with pytest.raises(HTTPException): await command(db_session, s, req)
    assert (s.game_state, c.spell_slots, c.concentration) == before


@pytest.mark.parametrize('combat_mode', [False, True])
async def test_failed_final_executor_rolls_back_last_action_and_clock(db_session, fighter_battle, combat_mode):
    s, c, combat, _ = fighter_battle
    s.combat_active = combat_mode
    row = await start(db_session, s, c)
    for index in range(9):
        if combat_mode:
            combat.round_number = index + 1
            save_turn_state(combat, c.id, {'action_used': False})
        await command(db_session, s, request(s, c, row, combat if combat_mode else None))
    if combat_mode:
        combat.round_number = 10
        save_turn_state(combat, c.id, {'action_used': False})
    await db_session.commit()
    req = request(s, c, row, combat if combat_mode else None)
    before = deepcopy((s.game_state, c.spell_slots, c.concentration, combat.turn_states))
    async def broken(db, session, caster, record):
        await probe(db, session, caster, record)
        raise RuntimeError('probe after cost fault')
    with pytest.raises(RuntimeError): await command(db_session, s, req, resolve=broken)
    await db_session.refresh(s)
    await db_session.refresh(c)
    await db_session.refresh(combat)
    assert (s.game_state, c.spell_slots, c.concentration, combat.turn_states) == before
    result = await command(db_session, s, req, resolve=probe)
    assert result['phase'] == 'completed' and c.spell_slots['1st'] == 1
    assert await command(db_session, s, req, resolve=broken) == result


async def test_action_surge_cannot_buy_more_casting_time_in_same_round(client, db_session, fighter_battle):
    s, c, combat, headers = fighter_battle
    row = await start(db_session, s, c)
    body = {'combat_id': str(combat.id), 'entity_id': c.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()), 'feature_name': 'action_surge'}
    response = await client.post(f'/game/combat/{s.id}/class-feature', headers=headers, json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(combat)
    await db_session.refresh(s)
    await db_session.refresh(c)
    first_req = request(s, c, row, combat)
    result = await command(db_session, s, first_req)
    assert not get_turn_state(combat, c.id)['action_used']  # the second action is still available
    assert get_turn_state(combat, c.id)['additional_actions_remaining'] == 0
    with pytest.raises(HTTPException, match='409'):
        await command(db_session, s, request(s, c, row, combat))
    assert await command(db_session, s, first_req) == result
    assert len(saved(s, row).action_credits) == 1 and c.spell_slots['1st'] == 2


@pytest.mark.parametrize('continued', [False, True])
async def test_real_player_end_turn_interrupts_only_missing_action(client, db_session, fighter_battle, continued):
    s, c, combat, headers = fighter_battle
    row = await start(db_session, s, c)
    if continued: await command(db_session, s, request(s, c, row, combat))
    body = {'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)}
    url = f'/game/combat/{s.id}/end-turn'
    first = await client.post(url, headers=headers, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == ('casting' if continued else 'interrupted')
    assert bool(c.concentration) is continued and c.spell_slots['1st'] == 2
    assert (await client.post(url, headers=headers, json=body)).json() == first.json()
    snapshot = await client.get(f'/game/combat/{s.id}', headers=headers)
    assert 'long_castings' not in snapshot.text and 'private-probe-object' not in snapshot.text


@pytest.mark.parametrize('continued', [False, True])
async def test_real_ai_advance_uses_same_casting_requirement(db_session, fighter_battle, continued):
    from api.combat.ai_turn_utils import advance_ai_turn
    from services.character_control_service import set_character_control
    s, c, combat, _ = fighter_battle
    set_character_control(s, c, user_id=None)
    row = await start(db_session, s, c)
    if continued: await command(db_session, s, request(s, c, row, combat))
    await advance_ai_turn(combat, s, db_session, combat.turn_order, 1, include_lair_prompt=False)
    await db_session.commit()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == ('casting' if continued else 'interrupted')
    assert bool(c.concentration) is continued


async def test_full_ten_rounds_use_real_end_turns_and_same_final_receipt(client, db_session, fighter_battle):
    s, c, combat, headers = fighter_battle
    combat.turn_order = [combat.turn_order[0]]
    row = await start(db_session, s, c)
    for index in range(10):
        req = request(s, c, row, combat)
        result = await command(db_session, s, req, resolve=probe)
        if index < 9:
            response = await client.post(f'/game/combat/{s.id}/end-turn', headers=headers,
                json={'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': turn_token(combat)})
            assert response.status_code == 200, response.text
            await db_session.refresh(s)
            await db_session.refresh(c)
            await db_session.refresh(combat)
    assert result['phase'] == 'completed' and result['credited_rounds'] == 10 and combat.round_number == 10
    assert c.spell_slots['1st'] == 1 and get_turn_state(combat, c.id)['action_used']
    assert await command(db_session, s, req, resolve=probe) == result


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('combat_mode', [False, True])
async def test_response_loss_or_rollback_retries_one_interval(db_session, fighter_battle, after_commit, combat_mode):
    s, c, combat, _ = fighter_battle
    s.combat_active = combat_mode
    row = await start(db_session, s, c)
    req = request(s, c, row, combat if combat_mode else None)
    async with gameplay_session_lock(s.id):
        first = await resolve_long_casting_step(db_session, s, req, user_id=s.user_id)
        if after_commit: await db_session.commit()
        else: await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(c)
    await db_session.refresh(combat)
    assert saved(s, row).credited_rounds == (1 if after_commit else 0)
    again = await command(db_session, s, req)
    assert again == first and saved(s, row).credited_rounds == 1 and c.spell_slots['1st'] == 2
    assert get_turn_state(combat, c.id)['action_used'] if combat_mode else world_tick(s) == 1


@pytest.mark.parametrize('combat_mode', [False, True])
async def test_step_replay_and_next_interval_follow_current_multiplayer_operator(db_session, fighter_battle, sample_user, combat_mode):
    from datetime import datetime
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, combat, _ = fighter_battle
    s.combat_active = combat_mode
    guest = User(id=str(uuid4()), username='casting-step-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    db_session.add_all([SessionMember(session_id=s.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(s, c, user_id=guest.id)
    row = await start(db_session, s, c)
    req = request(s, c, row, combat if combat_mode else None)
    with pytest.raises(HTTPException, match='403'): await command(db_session, s, req, user_id=sample_user.id)
    first = await command(db_session, s, req, user_id=guest.id)
    set_character_control(s, c, user_id=sample_user.id)
    await db_session.commit()
    with pytest.raises(HTTPException, match='403'): await command(db_session, s, req, user_id=guest.id)
    assert await command(db_session, s, req, user_id=sample_user.id) == first
    set_character_control(s, c, user_id=None)  # host now drives this AI companion
    if combat_mode:
        combat.round_number = 2
        save_turn_state(combat, c.id, {'action_used': False})
    await db_session.commit()
    result = await command(db_session, s, request(s, c, row, combat if combat_mode else None), user_id=sample_user.id)
    assert result['credited_rounds'] == 2


async def test_concurrent_commands_use_new_sessions_and_one_durable_interval(db_session, sample_session, sample_character):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from models import Session
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    req = request(s, c, row)
    sid, uid = s.id, s.user_id
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    async def execute():
        async with gameplay_session_lock(sid):
            async with factory() as db:
                session = await db.get(Session, sid)
                result = await resolve_long_casting_step(db, session, req, user_id=uid)
                await db.commit()
                return result
    first, duplicate = await asyncio.gather(execute(), execute())
    assert first == duplicate
    await db_session.refresh(s)
    assert world_tick(s) == 1 and saved(s, row).credited_rounds == 1


async def test_interrupted_and_completed_history_keeps_tombstones_without_full_details(db_session, sample_session, sample_character):
    from services.long_casting_service import (cancel_long_casting, credit_long_casting_action,
        finish_long_casting, TERMINAL_DETAIL_LIMIT)
    s, c = sample_session, sample_character
    oldest = await start(db_session, s, c)
    for i in range(10): credit_long_casting_action(s, c, oldest.id, interval_id=str(i))
    await finish_long_casting(db_session, s, c, oldest.id, resolve=probe)
    for _ in range(TERMINAL_DETAIL_LIMIT + 2):
        record = await start(db_session, s, c)
        credit_long_casting_action(s, c, record.id, interval_id='one')
        cancel_long_casting(s, c, record.id)
    await db_session.commit()
    await db_session.refresh(s)
    old = saved(s, oldest)
    assert old.phase == 'completed' and old.receipt_evicted and old.credited_rounds == 10
    assert old.action_credits == {} and old.target_ids == [] and old.receipt is None
    records = read_gameplay_state(s).adjudication.long_castings.values()
    assert sum(record.archived_rounds is None for record in records) == TERMINAL_DETAIL_LIMIT
    async def forbidden(*args): raise AssertionError('evicted receipt executed again')
    with pytest.raises(HTTPException, match='409'):
        await finish_long_casting(db_session, s, c, oldest.id, resolve=forbidden)
    replay = await begin_long_casting(db_session, s, c, {'name_en': 'Identify'}, request_id=oldest.id,
        spell_level=1, target_ids=['private-probe-object'])
    assert replay.phase == 'completed' and c.concentration is None


async def test_long_running_cast_receipt_is_not_evicted_by_newer_started_attempts(db_session, sample_session, sample_character):
    from models import Character
    from services.long_casting_service import (cancel_long_casting, credit_long_casting_action,
        finish_long_casting, TERMINAL_DETAIL_LIMIT)
    s, c = sample_session, sample_character
    partner = Character(id=str(uuid4()), user_id=s.user_id, session_id=s.id, name='Other caster', race='Human',
        char_class='Wizard', level=1, ability_scores=dict(c.ability_scores), derived=dict(c.derived), hp_current=12, is_player=False)
    db_session.add(partner)
    await db_session.flush()
    s.game_state = {**s.game_state, 'companion_ids': [partner.id]}
    oldest = await start(db_session, s, c)
    for _ in range(TERMINAL_DETAIL_LIMIT + 1):
        other = await start(db_session, s, partner)
        cancel_long_casting(s, partner, other.id)
    for i in range(10): credit_long_casting_action(s, c, oldest.id, interval_id=str(i))
    result = await finish_long_casting(db_session, s, c, oldest.id, resolve=probe)
    await db_session.commit()
    await db_session.refresh(s)
    assert saved(s, oldest).receipt == result and not saved(s, oldest).receipt_evicted
    assert await finish_long_casting(db_session, s, c, oldest.id, resolve=probe) == result
    assert c.spell_slots['1st'] == 1


async def test_standalone_finish_savepoint_is_rolled_back_by_parent_transaction(db_session, sample_session, sample_character):
    from services.long_casting_service import credit_long_casting_action, finish_long_casting
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    for i in range(10): credit_long_casting_action(s, c, row.id, interval_id=str(i))
    await db_session.commit()
    await db_session.refresh(s)
    await db_session.refresh(c)
    # There is only a SELECT transaction before entering the savepoint. This is
    # precisely the SQLite legacy-driver case where RELEASE used to commit it.
    await finish_long_casting(db_session, s, c, row.id, resolve=probe)
    await db_session.rollback()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == 'ready' and c.spell_slots['1st'] == 2
    assert c.concentration == row.concentration_name
    result = await finish_long_casting(db_session, s, c, row.id, resolve=probe)
    await db_session.commit()
    assert await finish_long_casting(db_session, s, c, row.id, resolve=probe) == result
    assert c.spell_slots['1st'] == 1


@pytest.mark.parametrize('rest_type', ['short', 'long'])
async def test_real_rest_cancels_unfinished_cast_without_resuming_it_on_replay(client, db_session,
        sample_session, sample_character, sample_user, rest_type):
    from tests.integration.test_world_rests import auth
    s, c = sample_session, sample_character
    row = await start(db_session, s, c)
    await command(db_session, s, request(s, c, row))
    url = f'/game/sessions/{s.id}/rest?rest_type={rest_type}'
    body = {'request_id': str(uuid4())}
    result = await client.post(url, headers=auth(sample_user), json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == 'interrupted' and saved(s, row).interruption_reason == 'rest'
    assert saved(s, row).credited_rounds == 1 and c.concentration is None
    new = await start(db_session, s, c)
    assert (await client.post(url, headers=auth(sample_user), json=body)).json() == result.json()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, new).phase == 'casting' and c.concentration == new.concentration_name


async def test_real_preparation_cancels_cast_and_preserves_the_saved_interruption(client, db_session,
        sample_session, sample_character, sample_user):
    from tests.integration.test_spell_preparation_timing import wizard, prepare
    from tests.integration.test_campaign_character_commands import headers
    from services.gameplay_domain import initialize_gameplay
    s, c = sample_session, sample_character
    first, second = await wizard(db_session, c)
    initialize_gameplay(s, [c])
    row = await start(db_session, s, c)
    auth = await headers(client, sample_user)
    result, body = await prepare(client, c, auth, [first, second])
    assert result.status_code == 200, result.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == 'interrupted' and saved(s, row).interruption_reason == 'prepare_spells'
    assert c.concentration is None and c.spell_slots['1st'] == 2
    assert (await client.patch(f'/characters/{c.id}/prepared-spells', headers=auth, json=body)).json() == result.json()


async def test_real_exploration_armor_action_interrupts_only_the_previous_cast(client, db_session, fighter_battle):
    from tests.integration.test_mage_armor_commands import setup
    s, c, _, headers = fighter_battle
    url, body = await setup(client, db_session, fighter_battle)
    row = await start(db_session, s, c)
    result = await client.post(url, headers=headers, json=body)
    assert result.status_code == 200, result.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, row).phase == 'interrupted' and saved(s, row).interruption_reason == 'other_action'
    assert c.spell_slots['1st'] == 1  # only the newly cast Mage Armor was paid
    assert 'mage_armor' in c.conditions and c.concentration is None
    new = await start(db_session, s, c)
    assert (await client.post(url, headers=headers, json=body)).json() == result.json()
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert saved(s, new).phase == 'casting' and c.concentration == new.concentration_name


async def test_existing_enemy_hold_is_cleared_with_its_private_ledger_on_ai_advance(db_session, fighter_battle):
    from api.combat.ai_turn_utils import advance_ai_turn
    from sqlalchemy.orm.attributes import flag_modified
    s, c, combat, _ = fighter_battle
    enemies = deepcopy(s.game_state['enemies'])
    enemy = enemies[0]
    enemy['spell_slots'] = {'1st': 2}
    row = await begin_long_casting(db_session, s, enemy, {'name_en': 'Identify'}, request_id=str(uuid4()), spell_level=1)
    s.game_state = {**s.game_state, 'enemies': enemies}
    flag_modified(s, 'game_state')
    combat.turn_order = [combat.turn_order[1], combat.turn_order[0]]
    await db_session.commit()
    await advance_ai_turn(combat, s, db_session, combat.turn_order, 1, include_lair_prompt=False)
    await db_session.commit()
    await db_session.refresh(s)
    assert saved(s, row).phase == 'interrupted'
    assert s.game_state['enemies'][0]['concentration'] is None
    assert s.game_state['enemies'][0]['spell_slots'] == {'1st': 2}
