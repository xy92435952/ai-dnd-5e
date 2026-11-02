"""Public host attestation can complement trusted private scene positions."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.gameplay import WorldEntity
from services.banishment_continuation_service import LEDGER, records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_banishment_return_service import journal
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_site_review import setup, view, body, review, return_target
from tests.integration.test_banishment_geometry_recovery import physical
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, *, kind='npc', partial=True):
    session, hero, _, _ = battle
    key, target, identity = await setup(db, battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data']['5_4'] = {
        'terrain': 'hazard', 'label': 'Old fire', 'damage_dice': '1d6', 'damage_type': 'fire'}
    session.game_state = {**session.game_state, LEDGER: ledger}
    def change(scene):
        scene['positions']['secret'] = {'x': 6, 'y': 5}
        if partial: scene['positions'].pop(hero.id)
    await physical(db, session, key, change=change)
    state = read_gameplay_state(session)
    state.world.entities['secret'] = WorldEntity(id='secret', kind=kind, name='Secret Sentinel',
        location_id='mine', state={'hidden': True}, visibility={'scope': 'dm'})
    write_gameplay_state(session, state)
    await db.commit()
    return key, target, identity


@pytest.mark.parametrize('kind', ['npc', 'object'])
async def test_public_review_keeps_trusted_private_occupancy_and_original_return_hazard(
        client, db_session, fighter_battle, combat_server_dice, kind):
    session, hero, _, headers = fighter_battle
    key, target, identity = await prepare(db_session, fighter_battle, kind=kind)
    original = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    snapshot = snapshot.json()
    assert [item['name'] for item in snapshot['occupants']] == [hero.name]
    assert {'x': 6, 'y': 5} not in snapshot['blocked']
    assert 'Secret Sentinel' not in str(snapshot) and 'secret' not in str(snapshot)
    await db_session.refresh(session)
    assert session.game_state == original
    request = body(snapshot)
    confirmation = await review(client, fighter_battle, request)
    assert confirmation.status_code == 200, confirmation.text
    assert 'Secret Sentinel' not in confirmation.text and 'secret' not in confirmation.text
    assert (await review(client, fighter_battle, request)).json() == confirmation.json()
    await db_session.refresh(session)
    reviewed = records(session)['casts'][key]['arena']
    assert reviewed['positions']['secret'] == {'x': 6, 'y': 5}
    assert reviewed['positions'][hero.id] == {'x': 5, 'y': 5}
    combat_server_dice(damage=[5])
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['damage'] == 5, result.text
    await db_session.refresh(session)
    current = records(session)['casts'][key]
    assert current['cast']['targets'][target]['returned_position'] == {'x': 5, 'y': 4}
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    assert current['arena']['grid_data'] == original[LEDGER]['casts'][key]['arena']['grid_data']
    assert current['cast']['concentration_instance_id'] == original[LEDGER]['casts'][key]['cast']['concentration_instance_id']
    assert world_tick(session) == 0
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public.status_code == 200
    assert 'Secret Sentinel' not in public.text and 'site_reviews' not in public.text


async def test_full_board_review_retains_private_proof_for_a_later_review(
        client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data'] = {
        f'{x}_{y}': 'wall' for y in range(12) for x in range(20) if (x, y) != (6, 5)}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    request = body((await view(client, fighter_battle, identity)).json())
    request['occupants'][0]['position'] = None
    confirmed = await review(client, fighter_battle, request)
    assert confirmed.status_code == 200 and confirmed.json()['status'] == 'no_space', confirmed.text
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.physical_scene is None
    second = await view(client, fighter_battle, identity)
    assert second.status_code == 200 and 'Secret Sentinel' not in second.text, second.text
    assert {'x': 6, 'y': 5} not in second.json()['blocked']
    again = await review(client, fighter_battle, body(second.json()))
    assert again.status_code == 200 and again.json()['status'] == 'no_space', again.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5}


@pytest.mark.parametrize('change', ['private_move', 'private_missing'])
async def test_private_geometry_change_invalidates_original_review_without_revealing_it(
        client, db_session, fighter_battle, change):
    session, _, _, _ = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json())
    state = read_gameplay_state(session)
    if change == 'private_move': state.world.physical_scene.positions['secret'].x = 7
    else: state.world.physical_scene.positions.pop('secret')
    write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    result = await review(client, fighter_battle, request)
    assert result.status_code == 409, result.text
    assert 'Secret Sentinel' not in result.text and 'secret' not in result.text
    await db_session.refresh(session)
    assert session.game_state == before
    assert request['request_id'] not in journal(session).get('site_reviews', {})


@pytest.mark.parametrize('after_commit', [False, True])
async def test_private_positions_and_review_receipt_commit_or_rollback_together(
        client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.game_routes import banishment_site_review as route
    session, _, _, _ = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle)
    request = body((await view(client, fighter_battle, identity)).json())
    commit = route.commit_revisioned
    async def interrupted(db, save, **kwargs):
        if after_commit: await commit(db, save, **kwargs)
        raise RuntimeError('private site commit interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', interrupted)
    with pytest.raises(RuntimeError, match='private site commit interrupted'):
        await review(client, fighter_battle, request)
    monkeypatch.setattr(route, 'commit_revisioned', commit)
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert row['arena']['valid'] is after_commit
    assert ('secret' in row['arena']['positions']) is after_commit
    assert (request['request_id'] in journal(session).get('site_reviews', {})) is after_commit
    recovered = await review(client, fighter_battle, request)
    assert recovered.status_code == 200 and 'Secret Sentinel' not in recovered.text
    assert (await review(client, fighter_battle, request)).json() == recovered.json()


async def test_public_placement_cannot_overwrite_a_trusted_private_occupant(
        client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    _, _, identity = await prepare(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json())
    request['occupants'][0]['position'] = {'x': 6, 'y': 5}
    before = deepcopy(session.game_state)
    result = await review(client, fighter_battle, request)
    assert result.status_code == 409, result.text
    assert 'Secret Sentinel' not in result.text and 'secret' not in result.text
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('kind', ['missing', 'height', 'other_frame', 'untrusted_cache'])
async def test_private_position_without_current_trust_keeps_original_waiting_record(
        client, db_session, fighter_battle, kind):
    session, _, _, _ = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle)
    state = read_gameplay_state(session)
    if kind == 'missing': state.world.physical_scene.positions.pop('secret')
    if kind == 'height': state.world.physical_scene.positions['secret'].z = 10
    if kind == 'other_frame': state.world.physical_scene.width = 10
    if kind == 'untrusted_cache':
        state.world.physical_scene = None
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena']['positions']['secret'] = {'x': 6, 'y': 5}
        session.game_state = {**session.game_state, LEDGER: ledger}
    write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == (200 if kind in {'missing', 'untrusted_cache'} else 409) and 'Secret Sentinel' not in snapshot.text
    if kind in {'missing', 'untrusted_cache'}:
        # The explicit house rule now offers a view, but never silently assigns.
        assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before


async def test_paid_cast_and_authored_arrival_can_review_a_new_public_npc_without_exposing_hidden_one(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice):
    from schemas.authored_module import AuthoredContent
    from tests.integration.test_banishment_cast import setup as paid_setup
    from services.world_banishment_return_service import return_id
    session, hero, combat, headers = fighter_battle
    url, cast = await paid_setup(db_session, fighter_battle, monkeypatch)
    content = AuthoredContent.model_validate({'setting': 'Mine', 'plot_summary': 'Travel and return.',
        'scenes': [
            {'id': 'mine', 'name': 'Mine entrance', 'description': 'Original mine.', 'order': 0,
             'physical_space': {'width': 20, 'height': 12, 'party_start': [{'x': 5, 'y': 5}],
                 'entities': {'secret': {'x': 6, 'y': 5}}}},
            {'id': 'outside', 'name': 'Outside', 'description': 'Outside the mine.', 'order': 1}],
        'gameplay_world': {'entities': {
            'mine': {'id': 'mine', 'name': 'Mine entrance', 'kind': 'location'},
            'outside': {'id': 'outside', 'name': 'Outside', 'kind': 'location'},
            'secret': {'id': 'secret', 'name': 'Secret Sentinel', 'kind': 'npc', 'location_id': 'mine',
                'state': {'hidden': True}, 'visibility': {'scope': 'dm'}}}}}, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.current_scene = 'Mine entrance'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine',
        'nodes': [{'id': 'mine', 'name': 'Mine entrance'}, {'id': 'outside', 'name': 'Outside'}], 'edges': []}}
    state = read_gameplay_state(session)
    state.world.entities['secret'] = content.gameplay_world.entities['secret'].model_copy(deep=True)
    write_gameplay_state(session, state)
    combat.grid_data = {**combat.grid_data, '5_4': {
        'terrain': 'hazard', 'label': 'Old fire', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    # Preparation ends here; all subsequent game writes are real HTTP commands.
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    async def narrative(kind, delta):
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': 'Continue at the mine.',
            'action_type': kind, 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, **delta}})})
        monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
        request = {'session_id': session.id, 'character_id': hero.id,
            'action_text': 'Continue', 'idempotency_key': str(uuid4())}
        result = await client.post('/game/action', headers=headers, json=request)
        assert result.status_code == 200, result.text
        assert (await client.post('/game/action', headers=headers, json=request)).json() == result.json()
        assert dm.await_count == 1
    for location, name in [('outside', 'Outside'), ('mine', 'Mine entrance')]:
        await narrative('movement', {'scene_vibe': {'location_id': location, 'location': name}})
    await narrative('dialogue', {'world_changes': {'entities': [
        {'id': 'guide', 'kind': 'npc', 'name': 'Known guide', 'location_id': 'mine'}]}})
    await db_session.refresh(session)
    physical_scene = read_gameplay_state(session).world.physical_scene
    assert physical_scene.positions['secret'].x == 6 and 'guide' not in physical_scene.positions
    base = f'/game/sessions/{session.id}/banishment-returns'
    entries = (await client.get(base+'/'+hero.id, headers=headers)).json()
    ended = await client.post(base, headers=headers, json={'character_id': hero.id,
        'return_id': entries['concentrations'][0]['id'], 'operation': 'end_concentration', 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    identity = return_id(key, 'target')
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200 and 'Secret Sentinel' not in snapshot.text, snapshot.text
    assert {item['name'] for item in snapshot.json()['occupants']} == {hero.name, 'Known guide'}
    request = body(snapshot.json())
    guide_id = next(item['id'] for item in snapshot.json()['occupants'] if item['name'] == 'Known guide')
    next(item for item in request['occupants'] if item['id'] == guide_id)['position'] = {'x': 7, 'y': 5}
    assert (await review(client, fighter_battle, request)).status_code == 200
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast']['targets']['target']['returned_position'] == {'x': 5, 'y': 4}
    assert row['arena']['positions']['secret'] == {'x': 6, 'y': 5}
    assert row['arena']['positions']['guide'] == {'x': 7, 'y': 5}
    assert row['cast']['targets']['target']['origin'] == original['cast']['targets']['target']['origin']
    assert row['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1
