"""Real public player commands, private candidates and uncertain HTTP recovery."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from models import GameLog
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_mending_executor import equip, broken, world_tick
from tests.integration.test_mending_targets import world_target, scene, companion
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_long_casting_counterspell import setup as battle_setup

pytestmark = pytest.mark.integration


@pytest.fixture
async def player_cast(db_session, sample_session, sample_character, sample_user):
    equip(sample_character)
    await db_session.commit()
    return sample_session, sample_character, {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}


async def view(client, s, c, headers, suffix=''):
    result = await client.get(f'/game/sessions/{s.id}/casting/{c.id}{suffix}', headers=headers)
    assert result.status_code == 200, result.text
    value = result.json()
    assert all(secret not in str(value) for secret in ['target_snapshot', 'counter_window', 'physical_damage', 'dimensions_inches', 'original_request'])
    return value


def body(c, state, **intent):
    return {'character_id': c.id, 'request_id': str(uuid4()), **state['clock'], **intent}


async def post(client, s, headers, kind, payload):
    result = await client.post(f'/game/sessions/{s.id}/casting/{kind}', headers=headers, json=payload)
    assert result.status_code == 200, result.text
    return result.json()


async def start(client, s, c, headers, state=None):
    state = state or await view(client, s, c, headers)
    payload = body(c, state, spell_name='5e_2014:spell:mending', target={'item_id': 'key-1', 'break_id': 'split'})
    return payload, await post(client, s, headers, 'start', payload)


async def test_public_minute_progress_refresh_and_original_start_restore(client, db_session, player_cast):
    s, c, headers = player_cast
    initial = await view(client, s, c, headers)
    assert initial['known'] and len(initial['targets']) == 2 and not initial['start_disabled_reason']
    req, first = await start(client, s, c, headers, initial)
    assert first['session_revision'] == initial['session_revision'] + 1
    assert await post(client, s, headers, 'start', req) == first
    for index in range(1, 10):
        state = await view(client, s, c, headers)
        assert state['casting']['credited_rounds'] == index and not state['continue_disabled_reason']
        payload = body(c, state, casting_id=first['casting_id'])
        result = await post(client, s, headers, 'continue', payload)
        assert result['session_revision'] == first['session_revision'] + index
        assert await post(client, s, headers, 'continue', payload) == result
    assert result['phase'] == 'completed'
    for entity in (s, c): await db_session.refresh(entity)
    assert world_tick(s) == 10 and broken(c)[0]['repaired'] and not broken(c)[1]['repaired']
    assert c.spell_slots == {'1st': 4, '2nd': 2} and c.equipment['gold'] == 5
    assert c.equipment['gear'][0]['quantity'] == 2 and c.equipment['gear'][1]['charges'] == 0
    restored = await view(client, s, c, headers)
    assert restored['casting']['target_name'] == 'Broken magic key' and len(restored['targets']) == 1
    assert (await post(client, s, headers, 'start', req))['phase'] == 'completed'
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert len([row for row in logs if (row.dice_result or {}).get('type') == 'mending']) == 1


@pytest.mark.parametrize('invalid', ['material', 'unlearned', 'silenced', 'stale_clock', 'target', 'client_dimensions'])
async def test_illegal_start_never_creates_progress_or_cost(client, db_session, player_cast, invalid):
    s, c, headers = player_cast
    initial = await view(client, s, c, headers)
    if invalid == 'material': c.equipment = {**c.equipment, 'gear': c.equipment['gear'][1:]}
    if invalid == 'unlearned': c.cantrips = []
    if invalid == 'silenced': c.conditions = ['silenced']
    await db_session.commit()
    req = body(c, initial, spell_name='Mending', target={'item_id': 'key-1', 'break_id': 'split'})
    if invalid == 'stale_clock': req['expected_world_tick'] = 99
    if invalid == 'target': req['target']['item_id'] = 'unknown'
    if invalid == 'client_dimensions': req['target']['dimensions_inches'] = [1, 1, 1]
    result = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers, json=req)
    assert result.status_code in (400, 409, 422), result.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert world_tick(s) == 0 and c.concentration is None
    assert not read_gameplay_state(s).adjudication.long_castings


async def test_cancel_persists_terminal_identity_without_refunding_elapsed_time(client, db_session, player_cast):
    s, c, headers = player_cast
    original, first = await start(client, s, c, headers)
    request = {'character_id': c.id, 'casting_id': first['casting_id'], 'request_id': str(uuid4())}
    stopped = await post(client, s, headers, 'cancel', request)
    assert stopped['phase'] == 'interrupted' and stopped['credited_rounds'] == 1
    assert await post(client, s, headers, 'cancel', request) == stopped
    assert (await post(client, s, headers, 'start', original))['phase'] == 'interrupted'
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert world_tick(s) == 1 and not broken(c)[0].get('repaired') and c.concentration is None
    assert not (await view(client, s, c, headers))['start_disabled_reason']


async def test_voluntary_ending_of_concentration_interrupts_long_cast_without_completion(
        client, db_session, player_cast):
    s, c, headers = player_cast
    original, first = await start(client, s, c, headers)
    url = f'/game/sessions/{s.id}/narrative-cantrip'
    projected = await client.get(f'{url}/{c.id}', headers=headers)
    assert projected.status_code == 200, projected.text
    state = projected.json()
    before = deepcopy((c.equipment, c.spell_slots))
    released = await client.post(url, headers=headers, json=body(c, {
        'clock': {'expected_world_tick': state['world_tick'],
                  'expected_session_revision': state['session_revision']},
    }, operation='end-concentration', concentration_ref=state['concentration']['reference']))
    assert released.status_code == 200, released.text
    assert released.json()['elapsed_seconds'] == 0
    recovered = await post(client, s, headers, 'start', original)
    assert recovered['casting_id'] == first['casting_id']
    assert recovered['phase'] == 'interrupted' and recovered['credited_rounds'] == 1
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert world_tick(s) == 1 and c.concentration is None
    assert (c.equipment, c.spell_slots) == before and not broken(c)[0].get('repaired')


@pytest.mark.parametrize('hidden', ['secret', 'private_other', 'far', 'missing_geometry'])
async def test_world_candidate_privacy_and_geometry(client, db_session, player_cast, hidden):
    s, c, headers = player_cast
    world_target(s, c)
    state = read_gameplay_state(s)
    entity = state.world.entities['physical-1']
    if hidden == 'secret': entity.visibility.scope = 'dm'
    if hidden == 'private_other':
        entity.visibility.scope, entity.visibility.character_ids = 'characters', ['other-player']
    if hidden == 'far': state.world.physical_scene.positions['physical-1'].x = 9
    if hidden == 'missing_geometry': state.world.physical_scene = None
    write_gameplay_state(s, state)
    await db_session.commit()
    state = await view(client, s, c, headers)
    assert not state['targets'] and 'Broken statue' not in str(state)


async def test_paged_candidates_do_not_disclose_private_inventory(client, db_session, player_cast):
    s, c, headers = player_cast
    peer = await companion(db_session, s, c)
    peer.equipment = {'gear': [{**deepcopy(c.equipment['gear'][1]), 'instance_id': 'private-key', 'name': 'Private hidden key'}]}
    s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    scene(s, c, {peer.id: {'x': 5, 'y': 6}})
    await db_session.commit()
    first = await view(client, s, c, headers, '?limit=1')
    second = await view(client, s, c, headers, '?limit=1&offset=1')
    assert first['next_offset'] == 1 and second['next_offset'] is None
    assert first['targets'][0]['target'] != second['targets'][0]['target']
    assert 'Private hidden key' not in str(first) + str(second)


async def test_visible_world_candidate_completes_via_public_commands_and_reads_do_not_mutate(client, db_session, player_cast):
    s, c, headers = player_cast
    target = world_target(s, c)
    await db_session.commit()
    initial = await view(client, s, c, headers)
    assert target in [item['target'] for item in initial['targets']]
    req = body(c, initial, spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', req)
    await db_session.refresh(s)
    saved = deepcopy(s.game_state)
    revision = s.session_revision
    for _ in range(3):
        current = await view(client, s, c, headers)
        assert current['casting']['credited_rounds'] == 1
    await db_session.refresh(s)
    assert s.game_state == saved and s.session_revision == revision
    for _ in range(9):
        current = await view(client, s, c, headers)
        result = await post(client, s, headers, 'continue', body(c, current, casting_id=first['casting_id']))
    assert result['phase'] == 'completed'
    await db_session.refresh(s)
    entity = read_gameplay_state(s).world.entities[target['entity_id']]
    repaired = {row.id: row.repaired for row in entity.physical_damage.breaks}
    assert repaired == {'split': True, 'dent': False}
    assert entity.state['hp_current'] == 3 and entity.state['magic_lost'] is True
    assert world_tick(s) == 10


async def test_public_combat_start_waits_for_reaction_and_cancel_closes_it(client, db_session, fighter_battle):
    from services.combat_turn_state_service import get_turn_state
    s, c, combat, headers = await battle_setup(db_session, fighter_battle)
    initial = await view(client, s, c, headers)
    original, first = await start(client, s, c, headers, initial)
    assert first['awaiting_reaction'] and first['combat_revision'] == initial['combat_revision'] + 1
    state = await view(client, s, c, headers)
    assert '反制' in state['continue_disabled_reason']
    stopped = await post(client, s, headers, 'cancel', {'request_id': str(uuid4()), 'character_id': c.id, 'casting_id': first['casting_id']})
    assert stopped['phase'] == 'interrupted' and not stopped['awaiting_reaction']
    for entity in (s, c, combat): await db_session.refresh(entity)
    assert s.game_state['enemies'][0]['spell_slots']['3rd'] == 1 and c.spell_slots['3rd'] == 2
    assert not get_turn_state(combat, c.id).get('pending_spell_reaction')
    assert (await post(client, s, headers, 'start', original))['phase'] == 'interrupted'


@pytest.mark.parametrize('fault', ['before_commit', 'after_commit'])
async def test_public_start_uncertain_commit_retries_original_once(client, db_session, player_cast, monkeypatch, fault):
    from sqlalchemy.ext.asyncio import AsyncSession
    s, c, headers = player_cast
    state = await view(client, s, c, headers)
    request = body(c, state, spell_name='Mending', target={'item_id': 'key-1', 'break_id': 'split'})
    commit = AsyncSession.commit
    async def fail(instance):
        if fault == 'after_commit': await commit(instance)
        raise RuntimeError('injected casting commit failure')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='injected'):
            await post(client, s, headers, 'start', request)
    first, second = await asyncio.gather(post(client, s, headers, 'start', request), post(client, s, headers, 'start', request))
    assert first == second and first['credited_rounds'] == 1
    await db_session.refresh(s)
    assert world_tick(s) == 1 and s.session_revision == state['session_revision'] + 1


async def test_lost_concentration_remains_confirmable_without_another_time_payment(client, db_session, player_cast):
    s, c, headers = player_cast
    _, first = await start(client, s, c, headers)
    await db_session.refresh(c)
    c.concentration = None
    await db_session.commit()
    state = await view(client, s, c, headers)
    assert state['casting']['interruption_reason'] == 'concentration_ended'
    assert not state['continue_disabled_reason']
    result = await post(client, s, headers, 'continue', body(c, state, casting_id=first['casting_id']))
    assert result['phase'] == 'interrupted'
    await db_session.refresh(s)
    assert world_tick(s) == 1
    assert not (await view(client, s, c, headers))['start_disabled_reason']


@pytest.mark.parametrize('identity', [123, 'x' * 101])
async def test_malformed_legacy_item_identity_is_not_a_candidate_or_a_server_error(client, db_session, player_cast, identity):
    s, c, headers = player_cast
    items = deepcopy(c.equipment['gear'])
    items.append({**deepcopy(items[1]), 'instance_id': identity, 'name': 'Invalid old item'})
    c.equipment = {**c.equipment, 'gear': items}
    await db_session.commit()
    state = await view(client, s, c, headers)
    assert len(state['targets']) == 2 and 'Invalid old item' not in str(state)


async def test_public_view_commands_and_receipts_follow_current_controller(client, db_session, player_cast, sample_user):
    from datetime import datetime
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    s, c, headers = player_cast
    guest = User(id=str(uuid4()), username='casting-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id = True, sample_user.id
    host_seat = SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='host', last_seen_at=datetime.utcnow())
    guest_seat = SessionMember(session_id=s.id, user_id=guest.id, role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([host_seat, guest_seat])
    await db_session.commit()
    original, first = await start(client, s, c, headers)
    await db_session.refresh(s)
    set_character_control(s, c, user_id=guest.id)
    host_seat.character_id, guest_seat.character_id = None, c.id
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    denied = await client.get(f'/game/sessions/{s.id}/casting/{c.id}', headers=headers)
    assert denied.status_code == 403 and 'Broken magic key' not in denied.text
    denied = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers, json=original)
    assert denied.status_code == 403
    state = await view(client, s, c, guest_headers)
    assert state['casting']['casting_id'] == first['casting_id'] and state['casting']['credited_rounds'] == 1
    restored = await post(client, s, guest_headers, 'start', original)
    assert restored['credited_rounds'] == 1
    request = {'character_id': c.id, 'casting_id': first['casting_id'], 'request_id': str(uuid4())}
    stopped = await post(client, s, guest_headers, 'cancel', request)
    assert stopped['phase'] == 'interrupted'
    denied = await client.post(f'/game/sessions/{s.id}/casting/cancel', headers=headers, json=request)
    assert denied.status_code == 403
