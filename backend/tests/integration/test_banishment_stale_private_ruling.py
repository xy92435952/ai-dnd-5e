"""Explicit renewed private placements preserve history and original return costs."""
from copy import deepcopy

import pytest

from services.banishment_continuation_service import LEDGER, records, invalidate_banishment_geometry
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_banishment_return_service import journal, save_journal
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_private_site_review import prepare
from tests.integration.test_banishment_private_ruling import missing
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def stale(db, battle):
    session, _, _, _ = battle
    key, target, identity = await prepare(db, battle)
    state = read_gameplay_state(session)
    state.world.physical_scene = None
    write_gameplay_state(session, state)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['positions']['secret'] = {'x': 6, 'y': 5}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db.commit()
    return key, target, identity


async def test_stale_private_position_requires_opt_in_and_preserves_original_evidence(
        client, db_session, fighter_battle, combat_server_dice):
    session, hero, _, headers = fighter_battle
    key, target, identity = await stale(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    arena = ledger['casts'][key]['arena']
    arena['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20)
        if (x, y) not in {(5, 5), (6, 5)}}
    arena['grid_data']['5_5'] = {'terrain': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    original = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert 'secret' not in snapshot.text and 'Secret Sentinel' not in snapshot.text
    await db_session.refresh(session)
    assert session.game_state == original
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 422
    request = body(snapshot.json(), allow_private_ruling=True)
    request['occupants'][0]['position'] = {'x': 5, 'y': 5}
    result = await review(client, fighter_battle, request)
    assert result.status_code == 200 and result.json()['status'] == 'no_space', result.text
    await db_session.refresh(session)
    saved = journal(session)
    audit = saved['private_site_ruling_history']['secret'][-1]
    assert audit['rule'] == 'private-site-renewal-v2'
    assert audit['previous_position_evidence']['position'] == {'x': 6, 'y': 5}
    assert saved['site_reviews'][request['request_id']]['before_geometry'] == original[LEDGER]['casts'][key]['arena']
    expected_cast = deepcopy(original[LEDGER]['casts'][key]['cast'])
    expected_cast['targets'][target]['world_return_reason'] = 'no_space'
    assert records(session)['casts'][key]['cast'] == expected_cast
    again = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    again['occupants'][0]['position'] = None
    assert (await review(client, fighter_battle, again)).status_code == 200
    await db_session.refresh(session)
    assert journal(session)['private_site_ruling_history'] == saved['private_site_ruling_history']
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    await db_session.refresh(session)
    final = records(session)['casts'][key]
    assert final['cast']['targets'][target]['returned_position'] == {'x': 5, 'y': 5}
    assert final['cast']['targets'][target]['origin'] == original[LEDGER]['casts'][key]['cast']['targets'][target]['origin']
    assert final['arena']['grid_data'] == arena['grid_data'] and world_tick(session) == 0
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    unchanged = deepcopy(session.game_state)
    replay = await review(client, fighter_battle, request)
    assert replay.status_code == 200
    assert {k: v for k, v in replay.json().items() if k != 'session_revision'} == {
        k: v for k, v in result.json().items() if k != 'session_revision'}
    await db_session.refresh(session)
    assert session.game_state == unchanged
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'private_site_ruling_history' not in public.text and 'Secret Sentinel' not in public.text


async def test_legacy_first_ruling_is_immutable_and_renewals_append_after_invalidation(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await missing(db_session, fighter_battle)
    first = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, first)).status_code == 200
    await db_session.refresh(session)
    saved = journal(session)
    saved.pop('private_site_ruling_history', None)  # The actual v1 save format.
    save_journal(session, saved)
    original_audit = deepcopy(saved['private_site_rulings']['secret'])
    invalidate_banishment_geometry(session)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['positions'].pop('secret')
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    second = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, second)).status_code == 200
    await db_session.refresh(session)
    audits = journal(session)
    assert audits['private_site_rulings']['secret'] == original_audit
    assert audits['private_site_ruling_history']['secret'][0] == original_audit
    assert len(audits['private_site_ruling_history']['secret']) == 2
    invalidate_banishment_geometry(session)
    await db_session.commit()
    before_replay = deepcopy(session.game_state)
    for request in (first, second):
        assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == before_replay
    assert not records(session)['casts'][key]['arena']['valid']
    third = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, third)).status_code == 200
    await db_session.refresh(session)
    assert journal(session)['private_site_ruling_history']['secret'][:2] == audits['private_site_ruling_history']['secret']
    assert len(journal(session)['private_site_ruling_history']['secret']) == 3


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('height', [0, 10])
async def test_renewal_and_history_are_atomic_and_retry_never_rerolls(client, db_session, fighter_battle, monkeypatch, after_commit, height):
    from api.game_routes import banishment_site_review as route
    from services import banishment_private_ruling_service as service
    session, _, _, _ = fighter_battle
    key, _, identity = await stale(db_session, fighter_battle)
    if height:
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena']['positions']['secret']['z'] = height
        session.game_state = {**session.game_state, LEDGER: ledger}
        await db_session.commit()
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json(), allow_private_ruling=True)
    commit, assign = route.commit_revisioned, service.assign_private_positions
    attempts = []
    def capture(*args):
        result = assign(*args); attempts.append(deepcopy(result)); return result
    async def interrupted(db, save, **kwargs):
        if after_commit: await commit(db, save, **kwargs)
        raise RuntimeError('renewal interrupted')
    monkeypatch.setattr(service, 'assign_private_positions', capture)
    monkeypatch.setattr(route, 'commit_revisioned', interrupted)
    with pytest.raises(RuntimeError, match='renewal interrupted'):
        await review(client, fighter_battle, request)
    monkeypatch.setattr(route, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert bool(journal(session).get('private_site_ruling_history')) is after_commit
    assert records(session)['casts'][key]['arena']['valid'] is after_commit
    assert (await review(client, fighter_battle, request)).status_code == 200
    assert len(attempts) == (1 if after_commit else 2)
    assert all(value == attempts[0] for value in attempts)
    await db_session.refresh(session)
    before = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('cause', ['travel', 'world_events'])
async def test_paid_active_spell_can_resume_after_real_private_position_invalidation(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, cause):
    from uuid import uuid4
    from schemas.gameplay import WorldEvent
    from services.world_state_service import advance_world_time
    from tests.integration.test_banishment_active_site_review import begin, revisit
    from tests.integration.test_banishment_reentry_occupancy import start
    session, hero, _, headers = fighter_battle
    key, identity = await (revisit if cause == 'travel' else begin)(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=True)
    if cause == 'world_events':
        state = read_gameplay_state(session)
        for index, location in enumerate(('outside', 'mine')):
            event_id = f'private-move-{index}'
            state.world.events[event_id] = WorldEvent(id=event_id, due_minute=state.world.clock.elapsed_minutes,
                description='Private travel', visibility={'scope': 'dm'}, effects={'entities': [{
                    'id': 'world-visitor', 'kind': 'npc', 'name': 'Known Visitor', 'location_id': location}]})
        write_gameplay_state(session, state)
        advance_world_time(session, 0, source_action_id=str(uuid4()))
        await db_session.commit()
    original = deepcopy(records(session)['casts'][key])
    assert original['phase'] == 'active' and not original['arena']['valid']
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200 and 'Known Visitor' not in snapshot.text, snapshot.text
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 422
    request = body(snapshot.json(), allow_private_ruling=True)
    result = await review(client, fighter_battle, request)
    assert result.status_code == 200, result.text
    await db_session.refresh(session); await db_session.refresh(hero)
    after = records(session)['casts'][key]
    assert after['cast'] == original['cast'] and after['clock'] == original['clock']
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术' and world_tick(session) == 1
    audit = journal(session)['private_site_ruling_history']['world-visitor'][-1]
    assert audit['previous_position_evidence']['position'] == {'x': 7, 'y': 5}
    assert journal(session)['site_reviews'][request['request_id']]['before_geometry'] == original['arena']
    resumed, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
    assert resumed.status_code == 200, resumed.text
    current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert 'world-visitor' not in current['entity_positions']
    ended = await client.post(f'/game/combat/{session.id}/concentration/end', headers=headers, json={
        'combat_id': current['combat_id'], 'character_id': hero.id, 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets']['target']['status'] == 'returned'
    before = deepcopy(session.game_state)
    replay = await review(client, fighter_battle, request)
    assert replay.status_code == 200
    assert {k: v for k, v in replay.json().items() if k != 'session_revision'} == {
        k: v for k, v in result.json().items() if k != 'session_revision'}
    await db_session.refresh(session)
    assert session.game_state == before


async def test_full_board_rejects_renewal_without_changing_old_history_or_geometry(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await stale(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}
    session.game_state = {**session.game_state, LEDGER: ledger}; await db_session.commit()
    before = deepcopy(session.game_state)
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    request['occupants'][0]['position'] = None
    assert (await review(client, fighter_battle, request)).status_code == 409
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('kind', ['invalid_height', 'conflict', 'anonymous', 'object', 'current_other_frame'])
async def test_renewal_does_not_guess_identity_height_or_replace_current_evidence(client, db_session, fighter_battle, kind):
    session, _, _, _ = fighter_battle
    key, _, identity = await stale(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER]); arena = ledger['casts'][key]['arena']
    state = read_gameplay_state(session)
    if kind == 'invalid_height': arena['positions']['secret']['z'] = -1
    if kind == 'conflict':
        ledger['actors']['alias'] = {'world_entity_id': 'secret', 'actor': {'id': 'alias', 'name': 'Secret Sentinel', 'hp_current': 10}}
        arena['positions']['alias'] = {'x': 7, 'y': 5}
    if kind == 'anonymous': state.world.entities.pop('secret')
    if kind == 'object': state.world.entities['secret'].kind = 'object'
    if kind == 'current_other_frame':
        from tests.integration.test_banishment_geometry_recovery import physical
        await physical(db_session, session, key, change=lambda s: s.update(width=10, positions={'secret': {'x': 2, 'y': 2}}))
        state = read_gameplay_state(session)
    session.game_state = {**session.game_state, LEDGER: ledger}
    write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == (200 if kind in {'anonymous', 'current_other_frame'} else 409)
    if kind in {'anonymous', 'current_other_frame'}:
        assert (await review(client, fighter_battle, body(snapshot.json(), allow_private_ruling=True))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before


async def test_changed_private_evidence_invalidates_token_and_current_host_is_required(client, db_session, fighter_battle):
    from uuid import uuid4
    session, _, _, _ = fighter_battle
    key, _, identity = await stale(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json(), allow_private_ruling=True)
    ledger = deepcopy(session.game_state[LEDGER]); ledger['casts'][key]['arena']['positions']['secret']['x'] = 8
    session.game_state = {**session.game_state, LEDGER: ledger}; await db_session.commit()
    assert (await review(client, fighter_battle, request)).status_code == 409
    request = body((await view(client, fighter_battle, identity)).json(), allow_private_ruling=True)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    session.is_multiplayer = True; session.host_user_id = str(uuid4()); await db_session.commit()
    before = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 403
    await db_session.refresh(session)
    assert session.game_state == before
