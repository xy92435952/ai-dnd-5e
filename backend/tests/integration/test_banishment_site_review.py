"""Real host site review/return HTTP, source preservation and fault recovery."""
from copy import deepcopy
from uuid import uuid4
import pytest

from services.banishment_continuation_service import LEDGER, records
from services.world_banishment_return_service import journal
from services.long_casting_clock_service import world_tick
from tests.integration.test_world_banishment_returns import prepare, command
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup(db, battle, *, hazard=False):
    session, _, _, _ = battle
    key, target, identity = await prepare(db, battle, character=False, reason='unknown')
    if hazard:
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena']['grid_data'] = {'6_5': {
            'terrain': 'hazard', 'label': 'Hidden flame', 'damage_dice': '1d6', 'damage_type': 'fire'}}
        session.game_state = {**session.game_state, LEDGER: ledger}
        await db.commit()
    return key, target, identity


async def view(client, battle, identity, headers=None):
    session, _, _, auth = battle
    return await client.get(f'/game/sessions/{session.id}/banishment-return-site/{identity}', headers=headers or auth)


def body(snapshot, **override):
    return {'return_id': snapshot['return_id'], 'token': snapshot['token'], 'request_id': str(uuid4()),
        'occupants': [{'id': item['id'], 'position': item['previous_position'], 'confirmed': True}
            for item in snapshot['occupants']], **override}


async def review(client, battle, payload, headers=None):
    session, _, _, auth = battle
    return await client.post(f'/game/sessions/{session.id}/banishment-return-site', headers=headers or auth, json=payload)


async def return_target(client, battle, identity):
    session, hero, _, headers = battle
    return await client.post(f'/game/sessions/{session.id}/banishment-returns', headers=headers, json=command(hero, identity))


async def test_unknown_site_can_be_reviewed_without_damage_then_returns_at_original_hazard(
        client, db_session, fighter_battle, combat_server_dice):
    session, hero, _, headers = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle, hazard=True)
    original = deepcopy((session.game_state, hero.class_resources, hero.hp_current))
    available = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert available.json()['entries'][0]['can_review_site']
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert len(snapshot.json()['occupants']) == 1 and snapshot.json()['occupants'][0]['name'] == hero.name
    assert 'Hidden flame' not in snapshot.text and hero.id not in snapshot.text
    await db_session.refresh(session)
    assert session.game_state == original[0]
    payload = body(snapshot.json())
    result = await review(client, fighter_battle, payload)
    assert result.status_code == 200 and result.json()['status'] == 'reviewed', result.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['arena']['valid'] and row['arena']['grid_data'] == original[0][LEDGER]['casts'][key]['arena']['grid_data']
    assert row['cast']['targets'][target]['origin'] == {'x': 6, 'y': 5}
    assert row['cast']['targets'][target]['world_return_reason'] == 'return_consequences'
    assert (hero.class_resources, hero.hp_current) == original[1:]
    assert not journal(session)['events'] and world_tick(session) == 0
    saved = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, payload)).json() == result.json()
    await db_session.refresh(session)
    assert session.game_state == saved
    combat_server_dice(damage=[5])
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
    await db_session.refresh(session)
    assert records(session)['actors'][target]['actor']['hp_current'] == 995
    after_return = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, payload)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == after_return
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'site_reviews' not in public.text and 'before_geometry' not in public.text and payload['token'] not in public.text


@pytest.mark.parametrize('legacy', [False, True])
async def test_full_site_can_stay_full_then_confirm_occupant_outside_without_changing_terrain(client, db_session, fighter_battle, legacy):
    session, hero, _, _ = fighter_battle
    key, target, identity = await setup(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    row['arena'].update(valid=True, positions={hero.id: {'x': 6, 'y': 5}},
        grid_data={f'{x}_{y}': 'wall' for y in range(12) for x in range(20) if (x, y) != (6, 5)})
    row['cast']['targets'][target]['world_return_reason'] = 'no_space'
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    first = body((await view(client, fighter_battle, identity)).json())
    assert (await review(client, fighter_battle, first)).json()['status'] == 'no_space'
    second = body((await view(client, fighter_battle, identity)).json())
    second['occupants'][0]['position'] = None
    assert (await review(client, fighter_battle, second)).json()['status'] == 'reviewed'
    # Old replay does not reinstall the earlier full-board occupancy.
    assert (await review(client, fighter_battle, first)).json()['status'] == 'no_space'
    if legacy:
        from services.world_banishment_return_service import save_journal
        await db_session.refresh(session)
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena'].pop('outside')
        session.game_state = {**session.game_state, LEDGER: ledger}
        saved = journal(session)
        for old in saved['site_reviews'].values():
            old['before_geometry'].pop('outside', None)
            old['after_geometry'].pop('outside', None)
        save_journal(session, saved)
        await db_session.commit()
    assert (await return_target(client, fighter_battle, identity)).json()['status'] == 'completed'
    await db_session.refresh(session)
    row_after = records(session)['casts'][key]
    assert row_after['cast']['targets'][target]['returned_position'] == {'x': 6, 'y': 5}
    assert row_after['arena']['grid_data'] == row['arena']['grid_data'] and hero.id not in row_after['arena']['positions']
    assert world_tick(session) == 0


@pytest.mark.parametrize('kind', ['omit', 'extra', 'duplicate', 'bounds', 'wall', 'terrain', 'unconfirmed', 'bool_coordinate'])
async def test_invalid_attestation_has_no_effect(client, db_session, fighter_battle, kind):
    session, _, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data'] = {'0_0': 'wall'}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    payload = body((await view(client, fighter_battle, identity)).json())
    if kind == 'omit': payload['occupants'] = []
    if kind == 'extra': payload['occupants'].append({'id': 'invented', 'position': None, 'confirmed': True})
    if kind == 'duplicate': payload['occupants'] *= 2
    if kind == 'bounds': payload['occupants'][0]['position'] = {'x': 39, 'y': 39}
    if kind == 'wall': payload['occupants'][0]['position'] = {'x': 0, 'y': 0}
    if kind == 'terrain': payload['grid_data'] = {}
    if kind == 'unconfirmed': payload['occupants'][0]['confirmed'] = False
    if kind == 'bool_coordinate': payload['occupants'][0]['position']['x'] = True
    before = deepcopy(session.game_state)
    response = await review(client, fighter_battle, payload)
    assert response.status_code == 422, response.text
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('kind', ['revision', 'terrain', 'scene', 'combat'])
async def test_changed_context_does_not_accept_old_attestation(client, db_session, fighter_battle, kind):
    session, _, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    payload = body((await view(client, fighter_battle, identity)).json())
    if kind == 'revision': session.session_revision += 1
    if kind == 'scene': session.current_scene = 'Another room'
    if kind == 'combat': session.combat_active = True
    if kind == 'terrain':
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena']['grid_data']['0_0'] = 'wall'
        session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    before = deepcopy(session.game_state)
    response = await review(client, fighter_battle, payload)
    assert response.status_code == 409, response.text
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('unknown', [False, True])
async def test_private_or_unidentified_occupant_never_exposes_position_or_gets_removed(client, db_session, fighter_battle, unknown):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, _, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    if unknown:
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['casts'][key]['arena']['positions']['secret'] = {'x': 3, 'y': 2}
        session.game_state = {**session.game_state, LEDGER: ledger}
    else:
        state = read_gameplay_state(session)
        state.world.entities['secret'] = WorldEntity(id='secret', name='Hidden Assassin', kind='npc', location_id='mine', state={'hidden': True})
        write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    response = await view(client, fighter_battle, identity)
    assert response.status_code == (409 if unknown else 200) and 'Hidden Assassin' not in response.text and 'secret' not in response.text
    if not unknown:
        assert (await review(client, fighter_battle, body(response.json()))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('after_commit', [False, True])
async def test_commit_failure_preserves_original_site_or_replays_saved_attestation(
        client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.game_routes import banishment_site_review as route
    session, _, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    payload = body((await view(client, fighter_battle, identity)).json())
    original = route.commit_revisioned
    async def fault(db, save, **kwargs):
        if after_commit: await original(db, save, **kwargs)
        raise RuntimeError('site response interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='site response interrupted'):
        await review(client, fighter_battle, payload)
    monkeypatch.setattr(route, 'commit_revisioned', original)
    await db_session.refresh(session)
    assert records(session)['casts'][key]['arena']['valid'] == after_commit
    assert (payload['request_id'] in journal(session).get('site_reviews', {})) == after_commit
    result = await review(client, fighter_battle, payload)
    assert result.status_code == 200, result.text
    assert (await review(client, fighter_battle, payload)).json() == result.json()


async def test_current_host_only_and_new_host_can_recover_without_owning_previous_actor(client, db_session, fighter_battle):
    from api.auth import create_token
    from models import User, SessionMember
    session, hero, _, _ = fighter_battle
    _, _, identity = await setup(db_session, fighter_battle)
    guest = User(id=str(uuid4()), username='site-host', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer = True
    session.host_user_id = session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    payload = body((await view(client, fighter_battle, identity)).json())
    assert (await view(client, fighter_battle, identity, auth)).status_code == 403
    assert (await review(client, fighter_battle, payload, auth)).status_code == 403
    assert (await review(client, fighter_battle, payload)).status_code == 200
    await db_session.refresh(session)
    session.host_user_id = guest.id
    await db_session.commit()
    assert (await review(client, fighter_battle, payload)).status_code == 403
    assert (await review(client, fighter_battle, payload, auth)).status_code == 200
    payload['occupants'][0]['position'] = None
    assert (await review(client, fighter_battle, payload, auth)).status_code == 409


async def test_unknown_movement_after_review_invalidates_it_and_does_not_get_undone_by_replay(client, db_session, fighter_battle):
    from services.gameplay_domain import invalidate_physical_scene
    session, _, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    payload = body((await view(client, fighter_battle, identity)).json())
    assert (await review(client, fighter_battle, payload)).status_code == 200
    await db_session.refresh(session)
    invalidate_physical_scene(session)
    await db_session.commit()
    assert records(session)['casts'][key]['cast']['targets']['target']['world_return_reason'] == 'unknown_geometry'
    assert (await view(client, fighter_battle, identity)).status_code == 200
    assert (await review(client, fighter_battle, payload)).status_code == 200
    result = await return_target(client, fighter_battle, identity)
    assert result.json()['status'] == 'waiting'
    await db_session.refresh(session)
    assert not records(session)['casts'][key]['arena']['valid']


@pytest.mark.parametrize('different_bounds', [False, True])
async def test_physical_touch_map_cannot_erase_original_danger_or_change_frame(client, db_session, fighter_battle, combat_server_dice, different_bounds):
    from schemas.physical_damage import PhysicalScene
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, hero, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle, hazard=True)
    state = read_gameplay_state(session)
    state.world.physical_scene = PhysicalScene(scene=session.current_scene, location_id='mine', plane='material',
        width=19 if different_bounds else 20, height=12, positions={hero.id: {'x': 5, 'y': 5}}, grid_data={'6_5': 'floor'})
    write_gameplay_state(session, state)
    await db_session.commit()
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert (snapshot.json()['width'], snapshot.json()['height']) == (20, 12)
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 200
    await db_session.refresh(session)
    assert read_gameplay_state(session).world.physical_scene is None
    assert records(session)['casts'][key]['arena']['grid_data']['6_5']['damage_dice'] == '1d6'
    combat_server_dice(damage=[5])
    assert (await return_target(client, fighter_battle, identity)).json()['damage'] == 5


async def test_new_known_occupant_must_be_included_and_cannot_overlap(client, db_session, fighter_battle):
    from schemas.gameplay import WorldEntity
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, _, _, _ = fighter_battle
    _, _, identity = await setup(db_session, fighter_battle)
    state = read_gameplay_state(session)
    state.world.entities['new-npc'] = WorldEntity(id='new-npc', name='Known guide', kind='npc', location_id='mine')
    write_gameplay_state(session, state)
    await db_session.commit()
    snapshot = (await view(client, fighter_battle, identity)).json()
    assert len(snapshot['occupants']) == 2
    payload = body(snapshot)
    for occupant in payload['occupants']: occupant['position'] = {'x': 5, 'y': 5}
    assert (await review(client, fighter_battle, payload)).status_code == 422
    payload['occupants'][1]['position'] = None
    assert (await review(client, fighter_battle, payload)).status_code == 200


async def test_review_handoff_keeps_original_hazard_save_and_child_choice(client, db_session, fighter_battle, combat_server_dice):
    from services.exploration_reaction_service import pending_exploration_reaction
    session, hero, _, headers = fighter_battle
    key, _, identity = await prepare(db_session, fighter_battle, character=True, reason='unknown', saving=True)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['grid_data'] = {'5_5': {'terrain': 'hazard', 'label': 'Saved flame',
        'damage_dice': '1d6', 'damage_type': 'fire', 'save_ability': 'dex', 'save_dc': 15, 'half_on_save': True}}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    hp = hero.hp_current
    payload = body((await view(client, fighter_battle, identity)).json())
    assert (await review(client, fighter_battle, payload)).status_code == 200
    combat_server_dice(d20=[1], damage=[5])
    response = await return_target(client, fighter_battle, identity)
    assert response.json()['status'] == 'awaiting_choice', response.text
    await db_session.refresh(session)
    pending = pending_exploration_reaction(session)
    saved = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, payload)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == saved
    child = {'prompt_id': pending['id'], 'character_id': hero.id, 'reaction_type': 'decline'}
    finished = await client.post(f'/game/sessions/{session.id}/exploration-reaction', headers=headers, json=child)
    assert finished.status_code == 200, finished.text
    await db_session.refresh(hero)
    assert hero.hp_current == hp - 5 and hero.class_resources['indomitable_remaining'] == 1


async def test_old_out_of_board_position_is_not_exposed_as_an_invalid_editable_coordinate(client, db_session, fighter_battle):
    session, hero, _, _ = fighter_battle
    key, _, identity = await setup(db_session, fighter_battle)
    ledger = deepcopy(session.game_state[LEDGER])
    ledger['casts'][key]['arena']['positions'][hero.id] = {'x': 80, 'y': 1}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db_session.commit()
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['occupants'][0]['previous_position'] is None
    assert (await review(client, fighter_battle, body(snapshot.json()))).status_code == 200
