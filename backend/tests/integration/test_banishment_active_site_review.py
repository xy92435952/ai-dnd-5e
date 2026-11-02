"""Review lost occupancy during an active spell without ending or recasting it."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.gameplay import WorldEntity
from services.banishment_continuation_service import LEDGER, records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import return_id, journal
from tests.integration.test_banishment_cast import setup as paid_setup
from tests.integration.test_banishment_site_review import view, body, review
from tests.integration.test_banishment_reentry_occupancy import start
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def begin(client, db, battle, monkeypatch, dice, *, private=False, unique=True):
    session, hero, combat, headers = battle
    url, cast = await paid_setup(db, battle, monkeypatch)
    session.current_scene = 'Mine'
    visitor = {'id': 'old-visitor', 'name': 'Known Visitor', 'hp_current': 100, 'hp_max': 100,
        'source_monster_id': 'world-visitor', 'derived': {'ac': 10}, 'conditions': []}
    enemies = [*session.game_state['enemies'], visitor]
    if not unique: enemies.append({**visitor, 'id': 'other-visitor'})
    session.game_state = {**session.game_state, 'enemies': enemies, 'location_graph': {
        'current_location_id': 'mine', 'nodes': [{'id': 'mine', 'name': 'Mine'}, {'id': 'tower', 'name': 'Tower'}], 'edges': []}}
    state = read_gameplay_state(session)
    state.world.entities['world-visitor'] = WorldEntity(id='world-visitor', kind='npc', name='Known Visitor',
        location_id='mine', visibility={'scope': 'dm' if private else 'party'}, state={'hidden': private})
    write_gameplay_state(session, state)
    combat.entity_positions = {**combat.entity_positions, 'old-visitor': {'x': 7, 'y': 5},
        **({'other-visitor': {'x': 8, 'y': 5}} if not unique else {})}
    combat.turn_order = [*combat.turn_order, {'character_id': 'old-visitor', 'is_enemy': True, 'initiative': 0}]
    await db.commit()
    dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db.refresh(session)
    key, = records(session)['casts']
    return key, return_id(key, 'target')


async def travel(client, battle, monkeypatch, location):
    session, hero, _, headers = battle
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': 'Travel onward.',
        'action_type': 'movement', 'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0,
            'scene_vibe': {'location_id': location, 'location': location.title()}}})})
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
    result = await client.post('/game/action', headers=headers, json={'session_id': session.id,
        'character_id': hero.id, 'action_text': 'Travel to '+location, 'idempotency_key': str(uuid4())})
    assert result.status_code == 200, result.text


async def revisit(client, db, battle, monkeypatch, dice, *, private=False):
    session, _, _, headers = battle
    key, identity = await begin(client, db, battle, monkeypatch, dice, private=private)
    await travel(client, battle, monkeypatch, 'tower')
    started, _, _ = await start(client, battle, monkeypatch, dice)
    assert started.status_code == 200, started.text
    current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert (await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': current['combat_id'], 'request_id': str(uuid4())})).status_code == 200
    await travel(client, battle, monkeypatch, 'mine')
    await db.refresh(session)
    return key, identity


async def test_paid_bystander_identity_survives_other_encounter_and_active_review_allows_reentry(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, hero, _, headers = fighter_battle
    key, identity = await revisit(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    before = deepcopy(records(session)['casts'][key])
    assert before['phase'] == 'active' and not before['arena']['valid']
    assert before['arena']['positions']['world-visitor'] == {'x': 7, 'y': 5}
    assert 'old-visitor' not in before['arena']['positions']
    assert 'old-visitor' not in records(session)['actors']
    entries = (await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)).json()['entries']
    entry = next(item for item in entries if item['id'] == identity)
    assert entry['status'] == 'active' and entry['can_review_site'] and not entry['can_resolve']
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert sum(item['name'] == 'Known Visitor' for item in snapshot.json()['occupants']) == 1
    request = body(snapshot.json())
    result = await review(client, fighter_battle, request)
    assert result.status_code == 200 and '原专注' in result.json()['message'], result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    after = records(session)['casts'][key]
    assert after['phase'] == 'active' and after['cast'] == before['cast'] and after['clock'] == before['clock']
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术' and world_tick(session) == 1
    assert after['arena']['positions']['world-visitor'] == {'x': 7, 'y': 5}
    assert not journal(session)['events']
    snapshot_after = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).json() == result.json()
    await db_session.refresh(session)
    assert session.game_state == snapshot_after
    resumed, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert resumed.status_code == 200, resumed.text
    current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert 'world-visitor' not in current['entity_positions'] and 'old-visitor' not in current['entities']
    await db_session.refresh(session)
    assert records(session)['casts'][key]['phase'] == 'combat_owned'
    assert records(session)['casts'][key]['arena']['positions']['world-visitor'] == {'x': 7, 'y': 5}
    ended = await client.post(f'/game/combat/{session.id}/concentration/end', headers=headers, json={
        'combat_id': current['combat_id'], 'character_id': hero.id, 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets']['target']['status'] == 'returned'


@pytest.mark.parametrize('private', [False, True])
async def test_handoff_maps_only_unambiguous_world_identity_without_publishing_private_one(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, private):
    session, _, _, headers = fighter_battle
    key, _ = await begin(client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=private, unique=False)
    positions = records(session)['casts'][key]['arena']['positions']
    assert 'world-visitor' not in positions
    assert positions['old-visitor'] == {'x': 7, 'y': 5} and positions['other-visitor'] == {'x': 8, 'y': 5}
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert '_banishment_continuations' not in public.text


async def test_private_bystander_does_not_become_public_after_roster_disappears(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, _, _, _ = fighter_battle
    key, identity = await revisit(client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=True)
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200 and 'Known Visitor' not in snapshot.text and 'world-visitor' not in snapshot.text
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before and 'world-visitor' in records(session)['casts'][key]['arena']['positions']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_active_review_fault_recovery_never_changes_source_or_clock(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, after_commit):
    from api.game_routes import banishment_site_review as route
    session, _, _, _ = fighter_battle
    key, identity = await revisit(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    original = deepcopy(records(session)['casts'][key])
    request = body((await view(client, fighter_battle, identity)).json())
    commit = route.commit_revisioned
    async def interrupted(db, save, **kwargs):
        if after_commit: await commit(db, save, **kwargs)
        raise RuntimeError('active review interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', interrupted)
    with pytest.raises(RuntimeError, match='active review interrupted'):
        await review(client, fighter_battle, request)
    monkeypatch.setattr(route, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['valid'] is after_commit
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    final = records(session)['casts'][key]
    assert final['cast'] == original['cast'] and final['clock'] == original['clock'] and final['phase'] == 'active'


async def test_legacy_unidentified_occupancy_is_preserved_instead_of_matching_a_name(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, _, _, _ = fighter_battle
    key, identity = await revisit(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    ledger = deepcopy(session.game_state[LEDGER])
    positions = ledger['casts'][key]['arena']['positions']
    positions['obsolete-id'] = positions.pop('world-visitor')
    session.game_state = {**session.game_state, LEDGER: ledger}; await db_session.commit()
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('new_private', [False, True])
async def test_active_review_requires_unknown_or_incomplete_geometry_and_does_not_execute_on_read(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, new_private):
    session, hero, _, headers = fighter_battle
    _, identity = await begin(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    if new_private:
        state = read_gameplay_state(session)
        state.world.entities['new-private'] = WorldEntity(id='new-private', kind='npc', name='Invisible witness',
            location_id='mine', visibility={'scope': 'dm'})
        write_gameplay_state(session, state); await db_session.commit()
    before = deepcopy(session.game_state)
    entries = (await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)).json()['entries']
    assert next(item for item in entries if item['id'] == identity)['can_review_site'] is new_private
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == (200 if new_private else 409), snapshot.text
    await db_session.refresh(session)
    assert session.game_state == before
    if new_private:
        result = await review(client, fighter_battle, body(snapshot.json(), allow_private_ruling=True))
        assert result.status_code == 200 and '原专注' in result.json()['message'], result.text
        await db_session.refresh(session)
        assert journal(session)['private_site_rulings']['new-private']['position']
