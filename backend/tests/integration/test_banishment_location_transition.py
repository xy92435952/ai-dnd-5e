"""Location identity changes invalidate old occupancy regardless of DM action label."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.banishment_continuation_service import records
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import return_id
from tests.integration.test_banishment_continuation import stage
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('kind', ['movement', 'exploration', 'dialogue'])
@pytest.mark.parametrize('same_name', [False, True])
async def test_actual_location_change_preserves_waiting_effect_until_original_site_review(
        client, db_session, fighter_battle, monkeypatch, kind, same_name):
    session, hero, _, headers = fighter_battle
    key, _, target = await stage(db_session, fighter_battle, native='material', remove_enemies=True)
    original = deepcopy(records(session)['casts'][key]['cast'])
    slots = deepcopy(hero.spell_slots)
    async def action(label, *, location=None, minutes=0):
        delta = {'time_cost_minutes': minutes}
        if location:
            delta['scene_vibe'] = {'location_id': location,
                'location': 'Mine entrance' if location == 'mine' or same_name else 'Outside'}
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': label,
            'action_type': kind, 'needs_check': {'required': False}, 'state_delta': delta})})
        monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
        request = {'session_id': session.id, 'character_id': hero.id,
            'action_text': label, 'idempotency_key': str(uuid4())}
        response = await client.post('/game/action', headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert (await client.post('/game/action', headers=headers, json=request)).json() == response.json()
        assert dm.await_count == 1
        await db_session.refresh(session)

    await action('Leave the mine', location='outside')
    row = records(session)['casts'][key]
    assert row['cast'] == original and row['arena']['valid'] is False
    assert row['scope']['location_id'] == 'mine' and world_tick(session) == 0
    away = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert away.status_code == 200 and away.json()['entries'] == [], away.text
    await action('Wait outside for one minute', minutes=1)
    row = records(session)['casts'][key]
    assert world_tick(session) == 10 and row['clock']['remaining_rounds'] == 0
    assert row['cast']['targets'][target]['status'] == 'return_pending'
    assert row['cast']['targets'][target]['full_duration'] is True
    await action('Return to the original site', location='mine')
    identity = return_id(key, target)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    confirmation = await review(client, fighter_battle, body(snapshot.json()))
    assert confirmation.status_code == 200, confirmation.text
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['status'] == 'completed', returned.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast']['targets'][target]['returned_position'] == original['targets'][target]['origin']
    assert row['cast']['concentration_instance_id'] == original['concentration_instance_id']
    assert row['cast']['targets'][target]['full_duration'] is True
    assert hero.spell_slots == slots and world_tick(session) == 10
    assert records(session)['actors'][target]['actor']['hp_current'] == 1000


@pytest.mark.parametrize('operation', ['end', 'reenter'])
async def test_display_name_correction_keeps_paid_effect_at_same_location(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, operation):
    from tests.integration.test_banishment_cast import setup as paid_setup
    session, hero, combat, headers = fighter_battle
    url, cast = await paid_setup(db_session, fighter_battle, monkeypatch)
    session.current_scene = 'Old entrance display label'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine',
        'nodes': [{'id': 'mine', 'name': 'Mine entrance'}], 'edges': []}}
    await db_session.commit()
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    async def narrative(delta):
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': 'Continue at the entrance.',
            'action_type': 'dialogue', 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, **delta}})})
        monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
        request = {'session_id': session.id, 'character_id': hero.id,
            'action_text': 'Continue at the entrance', 'idempotency_key': str(uuid4())}
        response = await client.post('/game/action', headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert (await client.post('/game/action', headers=headers, json=request)).json() == response.json()
        assert dm.await_count == 1
        await db_session.refresh(session)
    await narrative({'scene_vibe': {'location_id': 'mine', 'location': 'Mine entrance'}})
    assert session.current_scene == 'Mine entrance'
    current = records(session)['casts'][key]
    assert current['scope'] == original['scope'] and current['cast'] == original['cast']
    assert current['arena']['valid'] is True
    return_url = f'/game/sessions/{session.id}/banishment-returns'
    visible = await client.get(return_url+'/'+hero.id, headers=headers)
    assert visible.status_code == 200 and len(visible.json()['entries']) == 1, visible.text
    if operation == 'end':
        ended = await client.post(return_url, headers=headers, json={'character_id': hero.id,
            'return_id': visible.json()['concentrations'][0]['id'], 'operation': 'end_concentration',
            'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
        await db_session.refresh(session)
        assert records(session)['casts'][key]['cast']['targets']['target']['status'] == 'returned'
    else:
        await narrative({'combat_trigger': True, 'initial_enemies': [{'name': 'New patrol', 'hp': 50}]})
        current = records(session)['casts'][key]
        assert current['phase'] == 'combat_owned' and current['combat_id'] == original['combat_id']
        assert current['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
        battle = (await client.get(url, headers=headers)).json()
        assert sum(turn['character_id'] == 'target' for turn in battle['turn_order']) == 1
        assert 'target' not in battle['entity_positions']
    await db_session.refresh(hero)
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1


@pytest.mark.parametrize('left_id,right_id,right_name,right_plane,expected', [
    ('mine', 'mine', 'Renamed entrance', 'material', True),
    ('mine', 'other-mine', 'Mine entrance', 'material', False),
    ('mine', 'mine', 'Mine entrance', 'astral', False),
    (None, None, 'Mine entrance', 'material', True),
    (None, 'mine', 'Mine entrance', 'material', False),
    (None, None, 'Renamed entrance', 'material', False),
])
def test_scope_cannot_join_other_places_planes_or_unidentified_legacy_records(
        left_id, right_id, right_name, right_plane, expected):
    from services.banishment_continuation_service import same_scope
    original = {'location_id': left_id, 'scene': 'Mine entrance', 'plane': 'material'}
    candidate = {'location_id': right_id, 'scene': right_name, 'plane': right_plane}
    assert same_scope(original, candidate) is expected
