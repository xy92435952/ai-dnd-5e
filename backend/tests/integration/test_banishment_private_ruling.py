"""Host-confirmed private house rule: once, atomic, private, and never a reroll."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import LEDGER, records, invalidate_banishment_geometry
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_banishment_return_service import journal
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_private_site_review import prepare
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def missing(db, battle):
    session, _, _, _ = battle
    key, target, identity = await prepare(db, battle)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions.pop('secret')
    write_gameplay_state(session, state)
    await db.commit()
    return key, target, identity


async def test_read_is_private_and_no_ruling_happens_without_explicit_confirmation(client, db_session, fighter_battle):
    session, _, _, headers = fighter_battle
    _, _, identity = await missing(db_session, fighter_battle)
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert 'Secret Sentinel' not in snapshot.text and '"secret"' not in snapshot.text
    assert 'unplaced_private' not in snapshot.text
    result = await review(client, fighter_battle, body(snapshot.json()))
    assert result.status_code == 422 and '明确勾选' in result.text
    await db_session.refresh(session)
    assert session.game_state == before
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'Secret Sentinel' not in public.text and 'private_site_rulings' not in public.text


async def test_ruling_is_saved_once_and_preserves_original_hazard_and_return(client, db_session, fighter_battle, combat_server_dice):
    session, hero, _, headers = fighter_battle
    key, target, identity = await missing(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    arena = ledger['casts'][key]['arena']
    arena['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20) if (x, y) not in {(5, 5), (6, 5)}}
    arena['grid_data']['5_5'] = {'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    original = deepcopy(records(session)['casts'][key])
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    request['occupants'][0]['position'] = {'x': 5, 'y': 5}
    result = await review(client, fighter_battle, request)
    assert result.status_code == 200 and result.json()['status'] == 'no_space', result.text
    await db_session.refresh(session)
    ruling = deepcopy(journal(session)['private_site_rulings'])
    assert ruling['secret']['position'] == {'x': 6, 'y': 5}
    assert records(session)['casts'][key]['arena']['positions']['secret'] == {'x': 6, 'y': 5}
    assert (await review(client, fighter_battle, request)).json() == result.json()
    second = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    second['occupants'][0]['position'] = None
    assert (await review(client, fighter_battle, second)).status_code == 200
    await db_session.refresh(session)
    assert journal(session)['private_site_rulings'] == ruling
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    await db_session.refresh(session)
    final = records(session)['casts'][key]
    assert final['cast']['targets'][target]['returned_position'] == {'x': 5, 'y': 5}
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    assert final['cast']['targets'][target]['origin'] == original['cast']['targets'][target]['origin']
    assert final['arena']['grid_data'] == original['arena']['grid_data'] and world_tick(session) == 0
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'private_site_rulings' not in public.text and 'Secret Sentinel' not in public.text


@pytest.mark.parametrize('after_commit', [False, True])
async def test_ruling_and_receipt_commit_together_and_recovery_does_not_regenerate(
        client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.game_routes import banishment_site_review as route
    from services import banishment_private_ruling_service as service
    session, _, _, _ = fighter_battle
    key, _, identity = await missing(db_session, fighter_battle)
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    commit, assign = route.commit_revisioned, service.assign_private_positions
    attempts = []
    def capture(*args):
        result = assign(*args); attempts.append(deepcopy(result)); return result
    async def interrupted(db, save, **kwargs):
        if after_commit: await commit(db, save, **kwargs)
        raise RuntimeError('private ruling interrupted')
    monkeypatch.setattr(service, 'assign_private_positions', capture)
    monkeypatch.setattr(route, 'commit_revisioned', interrupted)
    with pytest.raises(RuntimeError, match='private ruling interrupted'):
        await review(client, fighter_battle, request)
    monkeypatch.setattr(route, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert bool(journal(session).get('private_site_rulings')) is after_commit
    assert records(session)['casts'][key]['arena']['valid'] is after_commit
    result = await review(client, fighter_battle, request)
    assert result.status_code == 200, result.text
    assert len(attempts) == (1 if after_commit else 2)
    assert all(attempt == attempts[0] for attempt in attempts)
    await db_session.refresh(session)
    saved = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == saved


@pytest.mark.parametrize('kind', ['height', 'stale', 'other_frame', 'authored'])
async def test_opt_in_cannot_replace_an_existing_position(client, db_session, fighter_battle, sample_module, kind):
    session, _, _, _ = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle)
    state = read_gameplay_state(session)
    if kind == 'height': state.world.physical_scene.positions['secret'].z = 10
    if kind == 'other_frame': state.world.physical_scene.width = 10
    if kind == 'stale':
        state.world.physical_scene = None
        ledger = deepcopy(session.game_state[LEDGER]); ledger['casts'][key]['arena']['positions']['secret'] = {'x': 6, 'y': 5}
        session.game_state = {**session.game_state, LEDGER: ledger}
    if kind == 'authored':
        state.world.physical_scene.positions.pop('secret')
        sample_module.parsed_content = {**(sample_module.parsed_content or {}),
            'scenes': [{'physical_space': {'entities': {'secret': {'x': 6, 'y': 5}}}}]}
    write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 409, snapshot.text
    payload = {'return_id': identity, 'token': '0'*64, 'request_id': str(uuid4()), 'occupants': [], 'allow_private_ruling': True}
    assert (await review(client, fighter_battle, payload)).status_code == 409
    await db_session.refresh(session)
    assert session.game_state == before


async def test_full_board_cannot_erase_terrain_or_place_private_npc_outside(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await missing(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}
    session.game_state = {**session.game_state, LEDGER: ledger}; await db_session.commit()
    before = deepcopy(session.game_state)
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    request['occupants'][0]['position'] = None
    result = await review(client, fighter_battle, request)
    assert result.status_code == 409, result.text
    await db_session.refresh(session)
    assert session.game_state == before


async def test_once_record_survives_geometry_loss_and_old_request_cannot_restore_it(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await missing(db_session, fighter_battle)
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    ruling = deepcopy(journal(session)['private_site_rulings'])
    invalidate_banishment_geometry(session)
    ledger = deepcopy(session.game_state[LEDGER]); ledger['casts'][key]['arena']['positions'].pop('secret')
    session.game_state = {**session.game_state, LEDGER: ledger}; await db_session.commit()
    before = deepcopy(session.game_state)
    assert (await view(client, fighter_battle, identity)).status_code == 409
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == before and journal(session)['private_site_rulings'] == ruling


async def test_saved_ruling_still_requires_current_host_authority(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    _, _, identity = await missing(db_session, fighter_battle)
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    session.is_multiplayer = True; session.host_user_id = str(uuid4()); await db_session.commit()
    before = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 403
    await db_session.refresh(session)
    assert session.game_state == before


async def test_paid_cast_host_ruling_return_hazard_and_replay_preserve_single_cost(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    from schemas.gameplay import WorldEntity
    from services.world_banishment_return_service import return_id
    from tests.integration.test_banishment_cast import setup as paid_setup
    session, hero, combat, headers = fighter_battle
    url, cast = await paid_setup(db_session, fighter_battle, monkeypatch)
    session.current_scene = 'Mine'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine',
        'nodes': [{'id': 'mine', 'name': 'Mine'}], 'edges': []}}
    state = read_gameplay_state(session)
    for index in range(3):
        identity = f'unknown-{index}'
        state.world.entities[identity] = WorldEntity(id=identity, kind='npc', name=f'Private NPC {index}',
            location_id='mine', visibility={'scope': 'dm'}, state={'hidden': True})
    write_gameplay_state(session, state)
    combat.grid_data = {f'{x}_{y}': {'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
        for y in range(12) for x in range(20)}
    await db_session.commit()
    # No direct game writes after this setup; execute and recover real commands.
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    base = f'/game/sessions/{session.id}/banishment-returns'
    entry = (await client.get(base+'/'+hero.id, headers=headers)).json()['concentrations'][0]
    assert (await client.post(base, headers=headers, json={'character_id': hero.id,
        'return_id': entry['id'], 'operation': 'end_concentration', 'request_id': str(uuid4())})).status_code == 200
    identity = return_id(key, 'target')
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json(), allow_private_ruling=True)
    result = await review(client, fighter_battle, request)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    rulings = deepcopy(journal(session)['private_site_rulings'])
    assert len(rulings) == len({tuple(r['position'].values()) for r in rulings.values()}) == 3
    combat_server_dice(damage=[5])
    returning = {'character_id': hero.id, 'return_id': identity, 'request_id': str(uuid4())}
    returned = await client.post(base, headers=headers, json=returning)
    assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    final = records(session)['casts'][key]
    assert records(session)['actors']['target']['actor']['hp_current'] == 995
    assert final['cast']['targets']['target']['origin'] == original['cast']['targets']['target']['origin']
    assert final['cast']['concentration_instance_id'] == original['cast']['concentration_instance_id']
    assert hero.spell_slots['4th'] == 1 and world_tick(session) == 1
    before = deepcopy(session.game_state)
    assert (await client.post(base, headers=headers, json=returning)).json() == returned.json()
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == before and journal(session)['private_site_rulings'] == rulings
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'Private NPC' not in public.text and 'private_site_rulings' not in public.text
