"""Paid casts can recover on the original board after an authored-map change."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.authored_module import AuthoredContent
from services.banishment_continuation_service import LEDGER, records
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import return_id
from tests.integration.test_banishment_cast import setup as paid_setup
from tests.integration.test_banishment_site_review import body, review, return_target, setup, view
from tests.integration.test_banishment_geometry_recovery import physical
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('width,height', [(10, 8), (30, 20)])
@pytest.mark.parametrize('elevation', [0, 10])
async def test_paid_cast_returns_after_host_reviews_original_board_in_different_authored_layout(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice,
        width, height, elevation):
    session, hero, combat, headers = fighter_battle
    url, cast = await paid_setup(db_session, fighter_battle, monkeypatch)
    content = AuthoredContent.model_validate({'setting': 'Return site', 'plot_summary': 'Travel and return.',
        'scenes': [
            {'id': 'mine', 'name': 'Mine entrance', 'description': 'The original site.', 'order': 0,
             'physical_space': {'width': width, 'height': height,
                 'party_start': [{'x': 1, 'y': 1, 'z': elevation}], 'grid_data': {'5_5': 'wall'}}},
            {'id': 'outside', 'name': 'Outside', 'description': 'Outside.', 'order': 1}],
        'gameplay_world': {'entities': {
            'mine': {'id': 'mine', 'name': 'Mine entrance', 'kind': 'location'},
            'outside': {'id': 'outside', 'name': 'Outside', 'kind': 'location'}}}}, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.current_scene = 'Mine entrance'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine',
        'nodes': [{'id': 'mine', 'name': 'Mine entrance'}, {'id': 'outside', 'name': 'Outside'}], 'edges': []}}
    combat.grid_data = {**combat.grid_data, '6_5': {
        'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    # After preparation, every gameplay mutation uses its real HTTP command.
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    identity = return_id(key, 'target')
    for location, name in [('outside', 'Outside'), ('mine', 'Mine entrance')]:
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': 'Continue along the path.',
            'action_type': 'movement', 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, 'scene_vibe': {'location_id': location, 'location': name}}})})
        monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
        request = {'session_id': session.id, 'character_id': hero.id,
            'action_text': 'Enter '+name, 'idempotency_key': str(uuid4())}
        response = await client.post('/game/action', headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert (await client.post('/game/action', headers=headers, json=request)).json() == response.json()
        assert dm.await_count == 1
    await db_session.refresh(session)
    physical = read_gameplay_state(session).world.physical_scene
    assert physical.width == width and physical.height == height and physical.positions[hero.id].z == elevation
    entries = (await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)).json()
    end = {'character_id': hero.id, 'return_id': entries['concentrations'][0]['id'],
        'operation': 'end_concentration', 'request_id': str(uuid4())}
    assert (await client.post(f'/game/sessions/{session.id}/banishment-returns', headers=headers, json=end)).status_code == 200
    assert (await return_target(client, fighter_battle, identity)).json()['status'] == 'waiting'
    await db_session.refresh(session)
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    snapshot = snapshot.json()
    assert (snapshot['width'], snapshot['height']) == (20, 12)
    assert snapshot['origin'] == original['cast']['targets']['target']['origin']
    assert snapshot['occupants'][0]['previous_position'] == original['arena']['positions'][hero.id]
    assert {'x': 5, 'y': 5} not in snapshot['blocked']  # Other map's wall must not be imported.
    await db_session.refresh(session)
    assert session.game_state == before
    payload = body(snapshot)
    confirmation = await review(client, fighter_battle, payload)
    assert confirmation.status_code == 200, confirmation.text
    assert (await review(client, fighter_battle, payload)).json() == confirmation.json()
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast']['targets']['target']['returned_position'] == original['cast']['targets']['target']['origin']
    assert row['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
    assert row['arena']['grid_data'] == original['arena']['grid_data']
    assert records(session)['actors']['target']['actor']['hp_current'] == 995
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1
    assert read_gameplay_state(session).world.physical_scene is None


@pytest.mark.parametrize('invalid', ['missing_origin', 'missing_x', 'string_x', 'bool_x', 'height', 'missing_bounds'])
async def test_unrecoverable_record_returns_diagnostic_without_mutating_or_guessing(
        client, db_session, fighter_battle, invalid):
    session, _, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    if invalid == 'missing_bounds': row['arena'].pop('width')
    elif invalid == 'missing_origin': row['cast']['targets'][target].pop('origin')
    elif invalid == 'missing_x': row['cast']['targets'][target]['origin'].pop('x')
    else: row['cast']['targets'][target]['origin'].update(
        {'x': '6'} if invalid == 'string_x' else {'x': True} if invalid == 'bool_x' else {'z': 10})
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    before = deepcopy(session.game_state)
    result = await view(client, fighter_battle, identity)
    assert result.status_code == 409, result.text
    assert '原场地' in result.text or '原返场起点' in result.text
    await db_session.refresh(session)
    assert session.game_state == before


async def test_different_map_does_not_grant_the_host_unknown_private_occupancy(
        client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    await physical(db_session, session, key, hidden=True,
        change=lambda scene: scene.update(width=10, height=8))
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200 and 'Hidden Assassin' not in snapshot.text
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before
    assert (await return_target(client, fighter_battle, identity)).json()['status'] == 'waiting'


async def test_legacy_unbounded_touch_map_is_not_used_as_original_board_hints(
        client, db_session, fighter_battle):
    session, hero, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    original = deepcopy(records(session)['casts'][key]['arena'])
    await physical(db_session, session, key, change=lambda scene: scene.update(
        width=None, height=None, positions={hero.id: {'x': 1, 'y': 1}}, grid_data={'5_5': 'wall'}))
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['occupants'][0]['previous_position'] == original['positions'][hero.id]
    assert {'x': 5, 'y': 5} not in snapshot.json()['blocked']
    payload = body(snapshot.json())
    assert (await review(client, fighter_battle, payload)).status_code == 200
    assert (await return_target(client, fighter_battle, identity)).json()['status'] == 'completed'
