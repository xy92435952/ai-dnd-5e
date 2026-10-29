"""Later discoveries and narrative events cannot undo saved planar absence."""
from copy import deepcopy
from datetime import datetime
import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.gameplay import WorldEntity, WorldPatch, WorldEvent
from services.banishment_world_service import LEDGER
from services.combat_banishment_service import (
    begin_banishment, end_banishments_for_caster, advance_banishments, retry_banishment_returns,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_state_service import apply_world_patch, advance_world_time
from tests.integration.test_banishment_world_presence import setup
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def late_setup(db, battle, *, ambiguous=False, no_identity=False):
    session, hero, combat, _ = battle
    await setup(db, battle)
    await end_banishments_for_caster(db, session=session, combat=combat, caster_id=hero.id)
    state = read_gameplay_state(session)
    state.world.entities.pop('sentinel')
    write_gameplay_state(session, state)
    enemies = deepcopy(session.game_state['enemies'])
    if no_identity:
        enemies[0].pop('source_monster_id')
    if ambiguous:
        enemies.append({**deepcopy(enemies[0]), 'id': 'duplicate'})
        combat.entity_positions = {**combat.entity_positions, 'duplicate': {'x': 7, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    hero.concentration = 'Banishment'
    await begin_banishment(db, session=session, combat=combat, caster_id=hero.id,
        target_ids=['target'], spell_level=4, cast_id='late-npc')
    await db.commit()


def discovered_patch(*, location='tavern', hp=7):
    return WorldPatch(entities=[WorldEntity(id='sentinel', kind='npc', name='Sentinel',
        location_id=location, state={'present': True, 'departed': False, 'current_plane': 'material',
            'hp': hp, 'hp_current': hp, 'dead': False, 'life_state': 'alive', 'mood': 'friendly'})])


@pytest.mark.parametrize('phase,event', [('active', False), ('return_pending', False),
    ('departed', False), ('departed', True), ('returned', False)])
async def test_late_discovery_obeys_latest_spell_and_preserves_return_origin(client, db_session, fighter_battle, phase, event):
    session, hero, combat, headers = fighter_battle
    await late_setup(db_session, fighter_battle)
    if phase == 'return_pending':
        combat.grid_data = {**combat.grid_data, **{f'{x}_{y}': 'wall' for x in range(20) for y in range(12)}}
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    elif phase == 'departed':
        combat.round_number = 11
        await advance_banishments(db_session, session=session, combat=combat)
        await db_session.commit()
        ended = await client.post(f'/game/combat/{session.id}/end', headers=headers,
            json={'combat_id': combat.id, 'request_id': str(uuid4())})
        assert ended.status_code == 200 and ended.json()['combat_over'], ended.text
        await db_session.refresh(session)
        # The next scene no longer keeps the old encounter's enemies in memory.
        session.game_state = {**session.game_state, 'enemies': []}
    elif phase == 'returned':
        await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
        # A later return is authoritative even if a historical departure remains.
        saved = deepcopy(session.game_state[LEDGER])
        next(row for row in saved.values() if row['cast_id'] != 'late-npc')['status'] = 'departed'
        session.game_state = {**session.game_state, LEDGER: saved}
    await db_session.commit()
    patch = discovered_patch()
    if event:
        state = read_gameplay_state(session)
        state.world.events['discovery'] = WorldEvent(id='discovery', due_minute=1,
            description='Learn the sentinel identity', effects=patch)
        write_gameplay_state(session, state)
        advance_world_time(session, 1, source_action_id='advance')
    else:
        apply_world_patch(session, patch, source_action_id='discovery')
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    if phase == 'returned':
        assert npc.location_id == 'tavern' and npc.state['present'] and npc.state['hp_current'] == 7
        return
    assert npc.location_id is None and not npc.state['present']
    assert npc.state['banishment_status'] == phase and npc.state['hp_current'] == 1000 and not npc.state['dead']
    entry = next(row for row in session.game_state[LEDGER].values() if row['cast_id'] == 'late-npc')
    assert entry['world_entity_id'] == 'sentinel'
    if phase in {'active', 'return_pending'}:
        if phase == 'active':
            await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
        else:
            combat.grid_data = {key: value for key, value in combat.grid_data.items() if value != 'wall'}
            await retry_banishment_returns(db_session, session=session, combat=combat)
        await db_session.commit()
        await db_session.refresh(session)
        npc = read_gameplay_state(session).world.entities['sentinel']
        assert npc.location_id == 'mine' and npc.state['present'] and npc.state['current_plane'] == 'material'
        assert not npc.state.get('banishment_status') and npc.state['mood'] == 'friendly'


@pytest.mark.parametrize('ambiguous,no_identity', [(True, False), (False, True)])
async def test_late_discovery_does_not_conflate_templates_or_names(db_session, fighter_battle, ambiguous, no_identity):
    session, _, _, _ = fighter_battle
    await late_setup(db_session, fighter_battle, ambiguous=ambiguous, no_identity=no_identity)
    apply_world_patch(session, discovered_patch(), source_action_id='unrelated-person')
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id == 'tavern' and npc.state['present'] and not npc.state.get('banishment_status')


@pytest.mark.parametrize('mature', [False, True])
async def test_absent_npc_cannot_be_killed_or_retyped_by_local_narrative(db_session, fighter_battle, mature):
    session, _, combat, _ = fighter_battle
    await setup(db_session, fighter_battle)
    if mature:
        combat.round_number = 11
        await advance_banishments(db_session, session=session, combat=combat)
    apply_world_patch(session, WorldPatch(entities=[WorldEntity(id='sentinel', name='Sentinel remains',
        kind='object', location_id='tavern', state={'hp_current': 0, 'hp': 0, 'dead': True, 'life_state': 'dead'})]),
        source_action_id='local-damage')
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.kind == 'npc' and npc.location_id is None
    assert npc.state['hp_current'] == 1000 and npc.state['life_state'] == 'alive' and not npc.state['dead']


async def test_banishment_copies_actual_injured_enemy_health_into_world(db_session, fighter_battle):
    session, hero, combat, _ = fighter_battle
    await setup(db_session, fighter_battle)
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 37
    session.game_state = {**session.game_state, 'enemies': enemies}
    hero.concentration = 'Banishment'
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['target'], spell_level=4, cast_id='injured-npc')
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.state['hp_current'] == 37 and npc.state['hp'] == 37 and not npc.state['dead']


async def test_paid_injury_updates_departure_health_before_a_later_world_patch(db_session, fighter_battle):
    from services.world_entity_reconciliation import sync_npc_combat_state
    session, _, _, _ = fighter_battle
    await setup(db_session, fighter_battle)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 31
    session.game_state = {**session.game_state, 'enemies': enemies}
    sync_npc_combat_state(session, enemies)
    apply_world_patch(session, discovered_patch(hp=999), source_action_id='stale-description')
    await db_session.commit()
    await db_session.refresh(session)
    npc = read_gameplay_state(session).world.entities['sentinel']
    assert npc.location_id is None and npc.state['hp_current'] == 31
    assert next(iter(session.game_state[LEDGER].values()))['world_health']['hp_current'] == 31


@pytest.mark.parametrize('fault', ['none', 'before', 'after'])
async def test_late_discovery_http_replay_and_commit_recovery(client, db_session, fighter_battle, monkeypatch, fault):
    from services import game_exploration_service as endpoint
    from services.langgraph_client import langgraph_client
    session, hero, combat, headers = fighter_battle
    await late_setup(db_session, fighter_battle)
    combat.round_number = 11
    await advance_banishments(db_session, session=session, combat=combat)
    await db_session.commit()
    ended = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert ended.status_code == 200 and ended.json()['combat_over'], ended.text
    await db_session.refresh(session)
    initial_time = read_gameplay_state(session).world.clock.elapsed_minutes
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'narrative': 'You learn who the missing sentinel was.', 'needs_check': {'required': False},
        'state_delta': {'world_changes': discovered_patch().model_dump(mode='json'), 'time_cost_minutes': 1}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    body = {'session_id': session.id, 'character_id': hero.id, 'action_text': 'Identify the absent sentinel',
        'idempotency_key': str(uuid4())}
    commit = endpoint.commit_revisioned
    if fault != 'none':
        async def failed_commit(db, session, **kwargs):
            if fault == 'after':
                await commit(db, session, **kwargs)
            raise RuntimeError('discovery commit fault')
        monkeypatch.setattr(endpoint, 'commit_revisioned', failed_commit)
        with pytest.raises(RuntimeError, match='discovery commit fault'):
            await client.post('/game/action', headers=headers, json=body)
        monkeypatch.setattr(endpoint, 'commit_revisioned', commit)
        await db_session.refresh(session)
        state = read_gameplay_state(session)
        assert ('sentinel' in state.world.entities) is (fault == 'after')
        entry = next(row for row in session.game_state[LEDGER].values() if row['cast_id'] == 'late-npc')
        assert (entry['world_entity_id'] == 'sentinel') is (fault == 'after')
    results = await asyncio.gather(*(client.post('/game/action', headers=headers, json=body) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [result.text for result in results]
    assert results[0].json() == results[1].json()
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    npc = state.world.entities['sentinel']
    assert npc.location_id is None and npc.state['banishment_status'] == 'departed'
    assert npc.state['hp_current'] == 1000 and not npc.state['dead']
    assert state.world.clock.elapsed_minutes == initial_time + 1
    assert dm.await_count == (2 if fault == 'before' else 1)
    saved = deepcopy(session.game_state)
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert all(private not in snapshot.text for private in (LEDGER, 'candidate_world_entity_id', 'world_health', 'destination_plane'))
    person = next(person for person in snapshot.json()['game_state']['npcs'] if person['id'] == 'sentinel')
    assert person['banishment'] == {'status': 'departed'} and 'location_id' not in person
    await db_session.refresh(session)
    assert session.game_state == saved


@pytest.mark.parametrize('private_npc', [False, True])
async def test_world_return_current_controller_and_ws_revision(client, db_session, fighter_battle, monkeypatch, private_npc):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, host_headers = fighter_battle
    await setup(db_session, fighter_battle)
    guest = User(id=str(uuid4()), username='world-return-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, role='host',
        last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=hero.id, role='player', last_seen_at=datetime.utcnow())])
    set_character_control(session, hero, user_id=guest.id)
    if private_npc:
        state = read_gameplay_state(session)
        state.world.entities['sentinel'].visibility.scope = 'dm'
        write_gameplay_state(session, state)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    # Complete the existing room bootstrap before measuring this command.
    for headers in (host_headers, guest_headers):
        snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert snapshot.status_code == 200, snapshot.text
    await db_session.refresh(session)
    before = session.session_revision
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    body = {'combat_id': combat.id, 'character_id': hero.id, 'request_id': str(uuid4())}
    url = f'/game/combat/{session.id}/concentration/end'
    assert (await client.post(url, headers=host_headers, json=body)).status_code == 403
    ended = await client.post(url, headers=guest_headers, json=body)
    assert ended.status_code == 200, ended.text
    assert (await client.post(url, headers=guest_headers, json=body)).json() == ended.json()
    await db_session.refresh(session)
    assert session.session_revision == before + 1
    assert read_gameplay_state(session).world.entities['sentinel'].location_id == 'mine'
    for headers in (host_headers, guest_headers):
        snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert snapshot.json()['session_revision'] == before + 1
        entities = snapshot.json()['game_state']['gameplay']['world']['entities']
        assert ('sentinel' in entities) is (not private_npc)
        assert LEDGER not in snapshot.text and 'world_health' not in snapshot.text
    packets = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert {user for user, _ in packets} == {hero.user_id, guest.id}
    assert all(packet['session_revision'] == before + 1 for _, packet in packets)
    assert all(private not in json.dumps(packet) for _, packet in packets
        for private in (LEDGER, 'candidate_world_entity_id', 'world_health', 'destination_plane'))
