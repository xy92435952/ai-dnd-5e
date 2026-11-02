"""Encounter admission recovers actual participants and retains private bystanders."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState
from services.banishment_continuation_service import records, LEDGER
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_banishment_private_site_review import prepare
from tests.integration.test_banishment_site_review import view
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def start(client, battle, monkeypatch, combat_server_dice, enemies=None):
    session, hero, _, headers = battle
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'narrative': 'Another encounter begins here.', 'action_type': 'combat',
        'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0,
            'combat_trigger': True, 'initial_enemies': enemies or [{'name': 'New guard', 'hp': 100}]}})})
    monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
    combat_server_dice(d20=[20, 1, 1])
    request = {'session_id': session.id, 'character_id': hero.id,
        'action_text': 'Face the encounter', 'idempotency_key': str(uuid4())}
    response = await client.post('/game/action', headers=headers, json=request)
    return response, request, dm


@pytest.mark.parametrize('kind', ['npc', 'object'])
@pytest.mark.parametrize('at_party_start', [False, True])
async def test_trusted_private_bystander_survives_reentry_without_public_position(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, combat_turn_intent, kind, at_party_start):
    session, hero, _, headers = fighter_battle
    key, target, _ = await prepare(db_session, fighter_battle, kind=kind)
    if at_party_start:
        state = read_gameplay_state(session)
        state.world.physical_scene.positions['secret'].x = 2
        state.world.physical_scene.positions['secret'].y = 3
        write_gameplay_state(session, state)
        await db_session.commit()
    response, request, dm = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert response.status_code == 200, response.text
    assert (await client.post('/game/action', headers=headers, json=request)).json() == response.json()
    assert dm.await_count == 1
    url = f'/game/combat/{session.id}'
    battle = await client.get(url, headers=headers)
    assert battle.status_code == 200 and 'Secret Sentinel' not in battle.text and '"secret"' not in battle.text
    if at_party_start:
        assert battle.json()['entity_positions'][hero.id] != {'x': 2, 'y': 3}
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.physical_scene is None
    combat_server_dice(damage=[5])
    request = await combat_turn_intent(session.id)
    result = await client.post(url+'/end-turn', headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert (await client.post(url+'/end-turn', headers=headers, json=request)).json() == result.json()
    await db_session.refresh(session)
    saved = records(session)['casts'][key]
    assert saved['cast']['targets'][target]['returned_position'] == ({'x': 6, 'y': 5} if at_party_start else {'x': 5, 'y': 4})
    assert next(actor for actor in session.game_state['enemies'] if actor['id'] == target)['hp_current'] == (1000 if at_party_start else 995)
    assert 'Secret Sentinel' not in result.text and '"secret"' not in result.text


@pytest.mark.parametrize('invalid', ['missing', 'height', 'different_frame', 'stale_cache'])
async def test_unknown_private_bystander_cannot_be_erased_by_starting_an_encounter(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, invalid):
    session, _, _, _ = fighter_battle
    key, _, _ = await prepare(db_session, fighter_battle)
    state = read_gameplay_state(session)
    if invalid == 'missing': state.world.physical_scene.positions.pop('secret')
    if invalid == 'height': state.world.physical_scene.positions['secret'].z = 10
    if invalid == 'different_frame': state.world.physical_scene.width = 10
    if invalid == 'stale_cache':
        state.world.physical_scene = None
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena']['positions']['secret'] = {'x': 6, 'y': 5}
        session.game_state = {**session.game_state, LEDGER: ledger}
    write_gameplay_state(session, state)
    await db_session.commit()
    original = deepcopy(records(session))
    response, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert response.status_code == 409, response.text
    assert 'Secret Sentinel' not in response.text and 'secret' not in response.text
    await db_session.refresh(session)
    assert records(session) == original and not session.combat_active
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None


@pytest.mark.parametrize('old_height', [0, 10])
async def test_actual_unique_world_npc_participation_recovers_its_missing_or_nonplanar_position(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice,
        combat_turn_intent, old_height):
    session, _, _, headers = fighter_battle
    key, target, identity = await prepare(db_session, fighter_battle)
    state = read_gameplay_state(session)
    if old_height: state.world.physical_scene.positions['secret'].z = old_height
    else: state.world.physical_scene.positions.pop('secret')
    write_gameplay_state(session, state)
    sample_module.parsed_content = {'monsters': [{'id': 'secret', 'name': 'Revealed sentinel', 'hp': 100}]}
    await db_session.commit()
    assert (await view(client, fighter_battle, identity)).status_code == (409 if old_height else 200)
    response, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice, ['Revealed sentinel'])
    assert response.status_code == 200, response.text
    url = f'/game/combat/{session.id}'
    snapshot = (await client.get(url, headers=headers)).json()
    await db_session.refresh(session)
    participant = next(actor for actor in session.game_state['enemies'] if actor.get('source_monster_id') == 'secret')
    assert participant['id'] in snapshot['entity_positions']
    command = await combat_turn_intent(session.id)
    result = await client.post(url+'/end-turn', headers=headers, json=command)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets'][target]['returned_position'] == {'x': 6, 'y': 5}


@pytest.mark.parametrize('scheduled', [False, True])
async def test_bystander_departure_and_return_invalidate_old_proof_then_actual_departure_unblocks_return(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, combat_turn_intent, scheduled):
    from schemas.gameplay import WorldPatch, WorldEvent
    from services.world_state_service import apply_world_patch, advance_world_time
    session, hero, _, headers = fighter_battle
    key, target, _ = await prepare(db_session, fighter_battle)
    response, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    # Exercise actual world-fact writes, without fabricating replacement coordinates.
    def relocate(location):
        apply_world_patch(session, WorldPatch.model_validate({'entities': [{'id': 'secret',
            'kind': 'npc', 'name': 'Secret Sentinel', 'location_id': location}]}), source_action_id=str(uuid4()))
    if scheduled:
        state = read_gameplay_state(session)
        for index, location in enumerate(('outside', 'mine')):
            identity = f'private-travel-{index}'
            state.world.events[identity] = WorldEvent(id=identity, due_minute=state.world.clock.elapsed_minutes,
                description='Private travel', visibility={'scope': 'dm'}, effects={'entities': [{'id': 'secret',
                    'kind': 'npc', 'name': 'Secret Sentinel', 'location_id': location}]})
        write_gameplay_state(session, state)
        advance_world_time(session, 0, source_action_id=str(uuid4()))
    else:
        for location in ('outside', 'mine'): relocate(location)
    await db_session.commit()
    assert not records(session)['casts'][key]['arena']['valid']
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url+'/end-turn', headers=headers, json=await combat_turn_intent(session.id))
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets'][target]['status'] == 'return_pending'
    assert next(actor for actor in session.game_state['enemies'] if actor['id'] == target)['hp_current'] == 1000
    relocate('outside')
    await db_session.commit()
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', AsyncMock(return_value={'action_type': 'dodge', '_planned': True}))
    current = (await client.get(url, headers=headers)).json()
    owner = current['turn_order'][current['current_turn_index']]['character_id']
    endpoint = '/end-turn' if owner == hero.id else '/ai-turn'
    resumed = await client.post(url+endpoint, headers=headers, json=await combat_turn_intent(session.id))
    assert resumed.status_code == 200, resumed.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets'][target]['returned_position'] == {'x': 6, 'y': 5}


async def test_reentry_rollback_keeps_the_original_private_proof_and_no_new_combat(
        db_session, fighter_battle):
    from services.game_combat_setup_service import init_combat
    from services.character_roster import CharacterRoster
    session, _, _, _ = fighter_battle
    await prepare(db_session, fighter_battle)
    before = deepcopy(session.game_state)
    await init_combat(session=session, initial_enemies=[{'name': 'New guard', 'hp': 100}],
        module=None, characters=await CharacterRoster(db_session, session).party(), db=db_session)
    assert session.combat_active and read_gameplay_state(session).world.physical_scene is None
    await db_session.rollback()
    await db_session.refresh(session)
    assert session.game_state == before and not session.combat_active
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None


@pytest.mark.parametrize('leave_again', [False, True])
async def test_paid_authored_arrival_retains_private_geometry_through_real_encounter_and_exit(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice, leave_again):
    from schemas.authored_module import AuthoredContent
    from tests.integration.test_banishment_cast import setup as paid_setup
    from services.world_banishment_return_service import return_id
    from services.long_casting_clock_service import world_tick
    from tests.integration.test_banishment_site_review import return_target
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
    # Initial preparation ends here; all later game writes go through HTTP.
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    for location, name in [('outside', 'Outside'), ('mine', 'Mine entrance')]:
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({'narrative': 'Continue along the passage.',
            'action_type': 'movement', 'needs_check': {'required': False}, 'state_delta': {
                'time_cost_minutes': 0, 'scene_vibe': {'location_id': location, 'location': name}}})})
        monkeypatch.setattr('services.langgraph_client.langgraph_client.call_dm_agent', dm)
        request = {'session_id': session.id, 'character_id': hero.id, 'action_text': 'Enter '+name,
            'idempotency_key': str(uuid4())}
        result = await client.post('/game/action', headers=headers, json=request)
        assert result.status_code == 200, result.text
    begun, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert begun.status_code == 200, begun.text
    battle = (await client.get(url, headers=headers)).json()
    if leave_again:
        exited = await client.post(url+'/end', headers=headers,
            json={'combat_id': battle['combat_id'], 'request_id': str(uuid4())})
        assert exited.status_code == 200, exited.text
        await db_session.refresh(session)
        assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5}
        base = f'/game/sessions/{session.id}/banishment-returns'
        entry = (await client.get(base+'/'+hero.id, headers=headers)).json()['concentrations'][0]
        ended = await client.post(base, headers=headers, json={'character_id': hero.id,
            'return_id': entry['id'], 'operation': 'end_concentration', 'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
        combat_server_dice(damage=[5])
        returned = await return_target(client, fighter_battle, return_id(key, 'target'))
        assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    else:
        combat_server_dice(damage=[5])
        ended = await client.post(url+'/concentration/end', headers=headers, json={
            'combat_id': battle['combat_id'], 'character_id': hero.id, 'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast']['targets']['target']['returned_position'] == {'x': 5, 'y': 4}
    assert row['cast']['targets']['target']['origin'] == original['cast']['targets']['target']['origin']
    assert row['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public.status_code == 200 and 'Secret Sentinel' not in public.text
