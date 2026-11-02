"""A trusted scene may recover occupancy, never erase the original return site."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.gameplay import WorldEntity
from schemas.physical_damage import PhysicalScene
from services.banishment_continuation_service import LEDGER, records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_site_review import setup, return_target, view
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def physical(db, session, key, *, change=None, hidden=False):
    row = records(session)['casts'][key]
    scene = {**row['scope'], 'width': 20, 'height': 12,
        'positions': deepcopy(row['arena']['positions']), 'grid_data': {}}
    if change:
        change(scene)
    state = read_gameplay_state(session)
    if hidden:
        state.world.entities['secret'] = WorldEntity(id='secret', name='Hidden Assassin', kind='npc',
            location_id=row['scope']['location_id'], state={'hidden': True})
    state.world.physical_scene = PhysicalScene.model_validate(scene)
    write_gameplay_state(session, state)
    await db.commit()


async def test_new_scene_layout_cannot_erase_original_return_hazard(
        client, db_session, fighter_battle, combat_server_dice):
    session, _, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle, hazard=True)
    await physical(db_session, session, key)
    combat_server_dice(damage=[5])
    before_tick = world_tick(session)
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['damage'] == 5, result.text
    await db_session.refresh(session)
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    assert world_tick(session) == before_tick


@pytest.mark.parametrize('invalid', ['bounds', 'height', 'hidden_missing', 'missing_occupant',
    'original_bounds_missing', 'origin_height'])
async def test_partial_or_different_frame_preserves_waiting_return(
        client, db_session, fighter_battle, invalid):
    session, hero, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle)
    if invalid in {'original_bounds_missing', 'origin_height'}:
        ledger = deepcopy(session.game_state[LEDGER])
        if invalid == 'original_bounds_missing':
            ledger['casts'][key]['arena'].pop('width')
        else:
            ledger['casts'][key]['cast']['targets'][target]['origin']['z'] = 10
        session.game_state = {**session.game_state, LEDGER: ledger}
    def change(scene):
        if invalid == 'bounds': scene['width'] = 10
        if invalid == 'height': scene['positions'][hero.id]['z'] = 10
        if invalid == 'missing_occupant': scene['positions'].pop(hero.id)
    await physical(db_session, session, key, change=change, hidden=invalid == 'hidden_missing')
    original = deepcopy(records(session)['casts'][key]['cast']['targets'][target]['origin'])
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['status'] == 'waiting', result.text
    await db_session.refresh(session)
    entry = records(session)['casts'][key]['cast']['targets'][target]
    assert entry['status'] == 'return_pending' and entry['origin'] == original
    assert records(session)['actors'][target]['actor']['hp_current'] == 1000


async def test_complete_private_occupancy_returns_without_revealing_hidden_actor(
        client, db_session, fighter_battle):
    session, hero, _, headers = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle)
    origin = records(session)['casts'][key]['cast']['targets'][target]['origin']
    await physical(db_session, session, key, hidden=True,
        change=lambda scene: scene['positions'].update(secret=origin))
    protected = await view(client, fighter_battle, identity)
    assert protected.status_code == 200 and 'Hidden Assassin' not in protected.text and 'secret' not in protected.text
    assert origin not in protected.json()['blocked']
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['status'] == 'completed', result.text
    await db_session.refresh(session)
    returned = records(session)['casts'][key]['cast']['targets'][target]['returned_position']
    assert returned != origin
    public = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert 'Hidden Assassin' not in public.text and 'secret' not in public.text


@pytest.mark.parametrize('old_occupant_height', [0, 10])
async def test_authored_location_reentry_supplies_private_occupancy_and_preserves_hazard(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice, old_occupant_height):
    from schemas.authored_module import AuthoredContent
    from services.langgraph_client import langgraph_client
    session, hero, _, headers = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle, hazard=True)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['positions'][hero.id]['z'] = old_occupant_height
    session.game_state = {**session.game_state, LEDGER: ledger}
    state = read_gameplay_state(session)
    state.world.entities['secret'] = WorldEntity(id='secret', name='Hidden Assassin', kind='npc',
        location_id='mine', state={'hidden': True})
    write_gameplay_state(session, state)
    content = AuthoredContent.model_validate({'setting': 'A verified return site', 'plot_summary': 'Visit and return.',
        'scenes': [
            {'id': 'mine', 'name': 'Mine entrance', 'description': 'The original entrance.', 'order': 0,
             'physical_space': {'width': 20, 'height': 12, 'party_start': [{'x': 5, 'y': 5}],
                 'entities': {'secret': {'x': 4, 'y': 4}}}},
            {'id': 'outside', 'name': 'Outside', 'description': 'Outside the entrance.', 'order': 1}],
        'gameplay_world': {'entities': {
            'mine': {'id': 'mine', 'name': 'Mine entrance', 'kind': 'location'},
            'outside': {'id': 'outside', 'name': 'Outside', 'kind': 'location'},
            'secret': {'id': 'secret', 'name': 'Hidden Assassin', 'kind': 'npc',
                'location_id': 'mine', 'state': {'hidden': True}}}}}, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine',
        'nodes': [{'id': 'mine', 'name': 'Mine entrance'}, {'id': 'outside', 'name': 'Outside'}], 'edges': []}}
    await db_session.commit()
    # Preparation ends here. Only HTTP movement may bind the authored positions.
    assert (await view(client, fighter_battle, identity)).status_code == 409
    original = deepcopy(records(session)['casts'][key]['cast'])
    for location, name in [('outside', 'Outside'), ('mine', 'Mine entrance')]:
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
            'narrative': 'Continue along the passage.', 'action_type': 'movement',
            'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0,
                'scene_vibe': {'location_id': location, 'location': name}}})})
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
        body = {'session_id': session.id, 'character_id': hero.id,
            'action_text': 'Enter ' + name, 'idempotency_key': str(uuid4())}
        response = await client.post('/game/action', headers=headers, json=body)
        assert response.status_code == 200, response.text
        assert (await client.post('/game/action', headers=headers, json=body)).json() == response.json()
        assert dm.await_count == 1
    await db_session.refresh(session)
    scene = read_gameplay_state(session).world.physical_scene
    assert scene is not None and scene.location_id == 'mine' and scene.positions['secret'].x == 4
    assert records(session)['casts'][key]['cast'] == original
    # The host still cannot see/edit the hidden occupant. The server retains its
    # authored location while exposing only the public roster for optional review.
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200 and 'Hidden Assassin' not in snapshot.text and 'secret' not in snapshot.text
    combat_server_dice(damage=[5])
    response = await return_target(client, fighter_battle, identity)
    assert response.status_code == 200 and response.json()['damage'] == 5, response.text
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert row['cast']['targets'][target]['returned_position'] == {'x': 6, 'y': 5}
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    assert world_tick(session) == 0


async def test_new_blocker_changes_nearest_cell_without_erasing_old_wall_or_hazard(
        client, db_session, fighter_battle, combat_server_dice):
    session, _, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle, hazard=True)
    ledger = deepcopy(session.game_state[LEDGER])
    grid = ledger['casts'][key]['arena']['grid_data']
    grid['5_4'] = 'wall'
    grid['6_4'] = deepcopy(grid['6_5'])
    session.game_state = {**session.game_state, LEDGER: ledger}
    await physical(db_session, session, key, change=lambda scene: scene['grid_data'].update({'6_5': 'wall'}))
    combat_server_dice(damage=[5])
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['damage'] == 5, result.text
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert row['cast']['targets'][target]['returned_position'] == {'x': 6, 'y': 4}
    assert row['arena']['grid_data']['6_5']['blocks_movement'] is True
    assert row['arena']['grid_data']['6_5']['damage_dice'] == '1d6'


async def test_new_unlocated_actor_also_invalidates_cached_occupancy(
        client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['valid'] = True
    session.game_state = {**session.game_state, LEDGER: ledger}
    state = read_gameplay_state(session)
    state.world.entities['secret'] = WorldEntity(id='secret', name='Hidden Assassin', kind='npc',
        location_id='mine', state={'hidden': True})
    write_gameplay_state(session, state)
    await db_session.commit()
    response = await return_target(client, fighter_battle, identity)
    assert response.status_code == 200 and response.json()['status'] == 'waiting', response.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'return_pending'
