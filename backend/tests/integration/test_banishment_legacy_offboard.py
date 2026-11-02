"""Historical generated positions through actual combat and world commands."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.banishment_continuation_service import LEDGER, records
from services.world_banishment_return_service import return_id
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_cast import setup as paid_setup
from tests.integration.test_banishment_site_review import body, review, view, return_target, setup
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


def historical_positions(characters, enemies, encounter_template, **kwargs):
    """The no-template formation saved by 4143aab through cbca3b2."""
    assert encounter_template is None
    return {**{str(c.id): {'x': 2, 'y': 3+i} for i, c in enumerate(characters)},
        **{e['id']: {'x': 17, 'y': 8+i} for i, e in enumerate(enemies)}}


@pytest.mark.parametrize('host_review', [False, True])
@pytest.mark.parametrize('legacy_formation', [False, True])
async def test_generated_cast_keeps_origin_and_returns_once(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice,
        combat_turn_intent, host_review, legacy_formation):
    import services.game_combat_setup_service as setup_service
    session, hero, old_combat, headers = fighter_battle
    url, _ = await paid_setup(db_session, fighter_battle, monkeypatch)
    await db_session.delete(old_combat)
    session.combat_active = False
    session.current_scene = 'Mine entrance'
    session.game_state = {**session.game_state, 'enemies': [], 'location_graph': {
        'current_location_id': 'mine', 'nodes': [{'id': 'mine', 'name': 'Mine entrance'}], 'edges': []}}
    sample_module.parsed_content = {'scenes': [{'id': 'mine', 'name': 'Mine entrance', 'battlefield': {
        'theme': 'mine', 'cells': [{'x': 16, 'y': 11, 'terrain': 'hazard', 'label': 'Old fire',
            'damage_dice': '1d6', 'damage_type': 'fire'}]}}]}
    await db_session.commit()
    current_generator = setup_service._initial_combat_positions
    if legacy_formation:
        monkeypatch.setattr(setup_service, '_initial_combat_positions', historical_positions)
    async def narrative(kind, delta):
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': 'Continue in the mine.',
            'action_type': kind, 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, **delta}})})
        monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
        request = {'session_id': session.id, 'character_id': hero.id,
            'action_text': 'Continue in the mine', 'idempotency_key': str(uuid4())}
        result = await client.post('/game/action', headers=headers, json=request)
        assert result.status_code == 200, result.text
        assert (await client.post('/game/action', headers=headers, json=request)).json() == result.json()
        assert dm.await_count == 1
    combat_server_dice(d20=[20, 1, 1, 1, 1, 1])
    await narrative('combat', {'combat_trigger': True,
        'initial_enemies': [{'name': f'Guard {i}', 'hp': 1000} for i in range(5)]})
    monkeypatch.setattr(setup_service, '_initial_combat_positions', current_generator)
    battle = (await client.get(url, headers=headers)).json()
    origin = {'x': 17, 'y': 12} if legacy_formation else {'x': 16, 'y': 11}
    target = next(key for key, point in battle['entity_positions'].items() if point == origin)
    if not legacy_formation:
        points = [(p['x'], p['y']) for p in battle['entity_positions'].values()]
        assert len(points) == len(set(points)) == 6
        assert all(0 <= x < 20 and 0 <= y < 12 for x, y in points)
    assert battle['turn_order'][0]['character_id'] == hero.id
    moved = await client.post(url+'/move', headers=headers, json=await combat_turn_intent(session.id,
        {'entity_id': hero.id, 'to_x': 5, 'to_y': 3}))
    assert moved.status_code == 200, moved.text
    combat_server_dice(d20=[1])
    cast = await combat_turn_intent(session.id, {'entity_id': hero.id, 'caster_id': hero.id,
        'spell_name': '驱逐术', 'spell_level': 4, 'target_id': target})
    paid = await client.post(url+'/spell', headers=headers, json=cast)
    assert paid.status_code == 200, paid.text
    assert (await client.post(url+'/spell', headers=headers, json=cast)).json() == paid.json()
    ended = await client.post(url+'/end', headers=headers,
        json={'combat_id': cast['combat_id'], 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    assert original['cast']['targets'][target]['origin'] == origin
    if host_review:
        await narrative('movement', {})
    base = f'/game/sessions/{session.id}/banishment-returns'
    entries = (await client.get(base+'/'+hero.id, headers=headers)).json()
    end = {'character_id': hero.id, 'return_id': entries['concentrations'][0]['id'],
        'operation': 'end_concentration', 'request_id': str(uuid4())}
    assert (await client.post(base, headers=headers, json=end)).status_code == 200
    identity = return_id(key, target)
    if host_review:
        snapshot = await view(client, fighter_battle, identity)
        assert snapshot.status_code == 200, snapshot.text
        assert snapshot.json()['origin'] == origin
        assert (snapshot.json()['width'], snapshot.json()['height']) == (20, 12)
        confirmation = body(snapshot.json())
        assert (await review(client, fighter_battle, confirmation)).status_code == 200
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['status'] == 'completed', returned.text
    assert returned.json()['damage'] == 5
    assert (await return_target(client, fighter_battle, identity)).json()['damage'] == 5
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast']['targets'][target]['origin'] == original['cast']['targets'][target]['origin']
    assert row['cast']['targets'][target]['returned_position'] == {'x': 16, 'y': 11}
    assert row['arena']['grid_data'] == original['arena']['grid_data']
    assert row['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1


async def test_saved_compact_arena_keeps_its_extent_and_original_offboard_anchor(
        client, db_session, fighter_battle, combat_server_dice):
    # Snapshot compatibility: older world returns could save a compact physical
    # frame. This preparation is not presented as another paid-cast HTTP test.
    session, _, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    # Chebyshev distance from (17,12) first reaches x=7, y=2 with the
    # established y/x tie-break. Clamping the origin would wrongly pick (7,5).
    row['arena'].update(width=8, height=6, grid_data={'7_2': {
        'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}})
    row['cast']['targets'][target]['origin'] = {'x': 17, 'y': 12}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert (snapshot.json()['width'], snapshot.json()['height']) == (8, 6)
    assert snapshot.json()['origin'] == {'x': 17, 'y': 12}
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 200
    combat_server_dice(damage=[5])
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['damage'] == 5, result.text
    await db_session.refresh(session)
    current = records(session)['casts'][key]
    assert (current['arena']['width'], current['arena']['height']) == (8, 6)
    assert current['cast']['targets'][target]['origin'] == {'x': 17, 'y': 12}
    assert current['cast']['targets'][target]['returned_position'] == {'x': 7, 'y': 2}
    assert current['arena']['grid_data'] == row['arena']['grid_data']
