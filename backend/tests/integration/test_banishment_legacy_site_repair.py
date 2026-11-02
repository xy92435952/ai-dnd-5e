"""Explicit recovery of an actual historical writer's unidentifiable occupancy."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import records
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import journal
from tests.integration.test_banishment_r1_reachability import lost_identity
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_explicit_repair_archives_unknown_identity_and_preserves_real_cast_and_return(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, hero, combat, headers = fighter_battle
    combat.grid_data = {f'{x}_{y}': {'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
        for x in range(20) for y in range(12)}
    await db_session.commit()
    key, identity, before = await lost_identity(client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=True)
    original = deepcopy(records(session)['casts'][key])
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert 'old-visitor' not in snapshot.text and 'world-visitor' not in snapshot.text
    request = body(snapshot.json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, request)).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before
    request['allow_legacy_repair'] = True
    without_private = {**request, 'allow_private_ruling': False}
    assert (await review(client, fighter_battle, without_private)).status_code == 422
    response = await review(client, fighter_battle, request)
    assert response.status_code == 200, response.text
    await db_session.refresh(session); await db_session.refresh(hero)
    saved = deepcopy(journal(session))
    history = saved['legacy_site_repairs'][key]
    assert history['unknown_positions'] == {'old-visitor': {'x': 7, 'y': 5}}
    assert history['host_user_id'] == session.user_id and history['request_id'] == request['request_id']
    assert history['before_geometry'] == original['arena']
    current = records(session)['casts'][key]
    assert 'old-visitor' not in current['arena']['positions']
    assert 'world-visitor' in current['arena']['positions']
    assert current['cast'] == original['cast'] and current['clock'] == original['clock']
    assert current['arena']['grid_data'] == original['arena']['grid_data']
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术' and world_tick(session) == 1
    replay_state = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == replay_state
    altered = {**request, 'allow_legacy_repair': False}
    assert (await review(client, fighter_battle, altered)).status_code == 409
    # End the paid original concentration and settle the original hazard once.
    base = f'/game/sessions/{session.id}/banishment-returns'
    entries = (await client.get(base+'/'+hero.id, headers=headers)).json()
    command = {'character_id': hero.id, 'return_id': entries['concentrations'][0]['id'],
        'operation': 'end_concentration', 'request_id': str(uuid4())}
    combat_server_dice(damage=[3])
    ended = await client.post(base, headers=headers, json=command)
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    target = records(session)['casts'][key]['cast']['targets']['target']
    if target['status'] == 'return_pending':
        returned = await return_target(client, fighter_battle, identity)
        assert returned.status_code == 200, returned.text
        await db_session.refresh(session)
        target = records(session)['casts'][key]['cast']['targets']['target']
    assert target['status'] == 'returned'
    assert records(session)['actors']['target']['actor']['hp_current'] == 997
    assert target['origin'] == original['cast']['targets']['target']['origin']
    final = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    assert (await client.post(base, headers=headers, json=command)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == final and journal(session)['legacy_site_repairs'][key] == history
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'legacy_site_repairs' not in public.text and 'old-visitor' not in public.text
    assert read_gameplay_state(session).world.entities['world-visitor'].id == 'world-visitor'


@pytest.mark.parametrize('after_commit', [False, True])
async def test_legacy_archive_and_new_occupancy_commit_together_and_only_current_host_can_recover(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, after_commit):
    from api.game_routes import banishment_site_review as route
    session, _, _, _ = fighter_battle
    key, identity, before = await lost_identity(client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=True)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json(), allow_private_ruling=True, allow_legacy_repair=True)
    commit = route.commit_revisioned
    async def interrupted(db, save, **kwargs):
        if after_commit: await commit(db, save, **kwargs)
        raise RuntimeError('legacy repair interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', interrupted)
    with pytest.raises(RuntimeError, match='legacy repair interrupted'):
        await review(client, fighter_battle, request)
    monkeypatch.setattr(route, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert bool(journal(session).get('legacy_site_repairs')) is after_commit
    if not after_commit: assert session.game_state == before
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    history = deepcopy(journal(session)['legacy_site_repairs'][key])
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert journal(session)['legacy_site_repairs'][key] == history
    session.is_multiplayer = True; session.host_user_id = str(uuid4())
    await db_session.commit()
    before = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 403
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('boundary', ['current_physical', 'already_repaired'])
async def test_live_unknown_coordinates_and_second_repair_are_not_archived(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, boundary):
    from services.banishment_continuation_service import LEDGER, invalidate_banishment_geometry
    from services.gameplay_domain import write_gameplay_state
    from schemas.physical_damage import PhysicalScene
    session, _, _, _ = fighter_battle
    key, identity, _ = await lost_identity(client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=True)
    if boundary == 'current_physical':
        row = records(session)['casts'][key]
        state = read_gameplay_state(session)
        state.world.physical_scene = PhysicalScene(**row['scope'], width=20, height=12,
            positions={'old-visitor': {'x': 7, 'y': 5}})
        write_gameplay_state(session, state)
    else:
        request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True, allow_legacy_repair=True)
        assert (await review(client, fighter_battle, request)).status_code == 200
        await db_session.refresh(session)
        invalidate_banishment_geometry(session)
        ledger = deepcopy(records(session))
        ledger['casts'][key]['arena']['positions']['another-lost-id'] = {'x': 9, 'y': 5}
        session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    before = deepcopy(session.game_state)
    assert (await view(client, fighter_battle, identity)).status_code == 409
    await db_session.refresh(session)
    assert session.game_state == before
