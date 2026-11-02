"""Approved conservative XY reservations retain trusted occupants' true height."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_banishment_return_service import journal
from tests.integration.test_banishment_private_site_review import prepare
from tests.integration.test_banishment_reentry_occupancy import start
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def elevated(db, battle, *, public=False):
    session, _, _, _ = battle
    key, target, identity = await prepare(db, battle)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions['secret'].z = 10
    if public:
        state.world.entities['secret'].visibility.scope = 'party'
        state.world.entities['secret'].state['hidden'] = False
    write_gameplay_state(session, state)
    await db.commit()
    return key, target, identity


@pytest.mark.parametrize('public', [False, True])
async def test_review_and_return_preserve_height_and_project_occupied_cell(
        client, db_session, fighter_battle, combat_server_dice, public):
    session, _, _, headers = fighter_battle
    key, target, identity = await elevated(db_session, fighter_battle, public=public)
    original = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    if not public:
        assert 'Secret Sentinel' not in snapshot.text and 'secret' not in snapshot.text
        assert {'x': 6, 'y': 5} not in snapshot.json()['blocked']
    await db_session.refresh(session)
    assert session.game_state == original
    request = body(snapshot.json())
    if public:
        next(item for item in request['occupants'] if item['id'] == next(
            entry['id'] for entry in snapshot.json()['occupants'] if entry['name'] == 'Secret Sentinel'))['position'] = {'x': 6, 'y': 5}
    else:
        conflicting = deepcopy(request)
        conflicting['occupants'][0]['position'] = {'x': 6, 'y': 5}
        assert (await review(client, fighter_battle, conflicting)).status_code == 409
    accepted = await review(client, fighter_battle, request)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
    assert not journal(session).get('private_site_rulings')  # Existing height is never a new placement.
    combat_server_dice(damage=[5])
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['damage'] == 5, result.text
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert row['cast']['targets'][target]['returned_position'] == {'x': 5, 'y': 4}
    assert row['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
    before = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == before
    response = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'site_reviews' not in response.text
    if not public: assert 'Secret Sentinel' not in response.text


async def test_private_height_survives_reentry_return_and_exit_without_becoming_a_public_token(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, combat_turn_intent):
    session, hero, _, headers = fighter_battle
    key, target, _ = await elevated(db_session, fighter_battle)
    result, command, dm = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert result.status_code == 200, result.text
    assert (await client.post('/game/action', headers=headers, json=command)).json() == result.json()
    assert dm.await_count == 1
    base = f'/game/combat/{session.id}'
    snapshot = (await client.get(base, headers=headers)).json()
    assert 'secret' not in snapshot['entities'] and 'secret' not in snapshot['entity_positions']
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
    combat_server_dice(damage=[5])
    response = await client.post(base+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert row['cast']['targets'][target]['returned_position'] == {'x': 5, 'y': 4}
    assert row['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
    ended = await client.post(base+'/end', headers=headers, json={
        'combat_id': snapshot['combat_id'], 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}


@pytest.mark.parametrize('height', [True, -1, float('nan'), float('inf'), 10001, 10**400, '10', None])
def test_conservative_projection_rejects_invalid_height(height):
    from services.banishment_return_geometry_service import occupancy_position, planar_frame
    point = {'x': 6, 'y': 5, 'z': height}
    assert not occupancy_position(point)
    assert not planar_frame({'width': 20, 'height': 12, 'positions': {'npc': point}}, {'cast': {'targets': {}}})


async def test_elevated_public_object_blocks_its_projected_cell(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle, kind='object')
    state = read_gameplay_state(session)
    state.world.physical_scene.positions['secret'].z = 10
    state.world.entities['secret'].visibility.scope = 'party'
    state.world.entities['secret'].state['hidden'] = False
    write_gameplay_state(session, state)
    await db_session.commit()
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert {'x': 6, 'y': 5} in snapshot.json()['blocked']
    request = body(snapshot.json())
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
