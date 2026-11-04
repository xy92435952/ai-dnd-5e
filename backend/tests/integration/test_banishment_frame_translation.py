"""Explicit translation of a trusted current frame, preserving private evidence."""
from copy import deepcopy

import pytest

from services.banishment_continuation_service import records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_banishment_return_service import journal
from tests.integration.test_banishment_private_site_review import prepare
from tests.integration.test_banishment_site_review import view, body, review, return_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration
TRANSLATION = {'x': 4, 'y': 3, 'confirmed': True}


async def different_frame(db, battle, kind='npc'):
    session, _, _, _ = battle
    key, target, identity = await prepare(db, battle, kind=kind)
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    scene.width, scene.height = 10, 8
    scene.positions['secret'].x, scene.positions['secret'].y, scene.positions['secret'].z = 2, 2, 10
    scene.grid_data = {'0_0': 'wall'}
    write_gameplay_state(session, state)
    await db.commit()
    return key, target, identity


@pytest.mark.parametrize('kind', ['npc', 'object'])
async def test_confirmed_translation_retains_original_private_point_height_hazard_and_replay(
        client, db_session, fighter_battle, combat_server_dice, kind):
    session, _, _, headers = fighter_battle
    key, target, identity = await different_frame(db_session, fighter_battle, kind)
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['source_frame'] == {'width': 10, 'height': 8}
    assert 'secret' not in snapshot.text and 'Secret Sentinel' not in snapshot.text
    assert (await review(client, fighter_battle, body(snapshot.json(), allow_private_ruling=True))).status_code == 422
    await db_session.refresh(session)
    assert session.game_state == before
    request = body(snapshot.json(), frame_translation=TRANSLATION)
    conflict = deepcopy(request); conflict['occupants'][0]['position'] = {'x': 6, 'y': 5}
    assert (await review(client, fighter_battle, conflict)).status_code == 409
    accepted = await review(client, fighter_battle, request)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert row['arena']['positions']['secret'] == {'x': 6, 'y': 5, 'z': 10}
    assert row['arena']['grid_data']['4_3'] == 'wall'
    assert not journal(session).get('private_site_rulings')
    evidence = journal(session)['site_reviews'][request['request_id']]['frame_translation_evidence']
    assert evidence['source']['positions']['secret'] == {'x': 2, 'y': 2, 'z': 10}
    assert evidence['translation'] == TRANSLATION
    combat_server_dice(damage=[5])
    result = await return_target(client, fighter_battle, identity)
    assert result.status_code == 200 and result.json()['damage'] == 5, result.text
    await db_session.refresh(session)
    assert records(session)['casts'][key]['cast']['targets'][target]['returned_position'] == {'x': 5, 'y': 4}
    final = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == final
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert 'frame_translation_evidence' not in public.text and 'Secret Sentinel' not in public.text


@pytest.mark.parametrize('after_commit', [False, True])
async def test_translation_and_audit_are_atomic_and_recoverable(
        client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.game_routes import banishment_site_review as route
    session, _, _, _ = fighter_battle
    _, _, identity = await different_frame(db_session, fighter_battle)
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json(), frame_translation=TRANSLATION)
    commit = route.commit_revisioned
    async def fault(db, save, **kwargs):
        if after_commit: await commit(db, save, **kwargs)
        raise RuntimeError('translation interrupted')
    monkeypatch.setattr(route, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='translation interrupted'):
        await review(client, fighter_battle, request)
    monkeypatch.setattr(route, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert bool(journal(session).get('frame_translations')) is after_commit
    if not after_commit: assert session.game_state == before
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    final = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == final


async def test_translation_does_not_clamp_an_outside_private_occupant(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    key, _, identity = await different_frame(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    request = body(snapshot.json(), frame_translation={'x': -4, 'y': 0, 'confirmed': True})
    response = await review(client, fighter_battle, request)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    row = records(session)['casts'][key]
    assert 'secret' in row['arena']['outside'] and 'secret' not in row['arena']['positions']


@pytest.mark.parametrize('selection', [
    {'x': 0.5, 'y': 0, 'confirmed': True}, {'x': True, 'y': 0, 'confirmed': True},
    {'x': '4', 'y': 0, 'confirmed': True}, {'x': 40, 'y': 0, 'confirmed': True},
    {'x': 4, 'y': 3, 'confirmed': False}, {'x': 4, 'y': 3},
    {'x': 4, 'y': 3, 'confirmed': True, 'scale': 2},
])
async def test_invalid_translation_is_rejected_before_writes(client, db_session, fighter_battle, selection):
    session, _, _, _ = fighter_battle
    _, _, identity = await different_frame(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    before = deepcopy(session.game_state)
    result = await review(client, fighter_battle, body(snapshot.json(), frame_translation=selection))
    assert result.status_code == 422, result.text
    await db_session.refresh(session)
    assert session.game_state == before


async def test_changed_source_requires_a_new_view(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    _, _, identity = await different_frame(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions['secret'].x = 3
    write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    result = await review(client, fighter_battle, body(snapshot.json(), frame_translation=TRANSLATION))
    assert result.status_code == 409, result.text
    await db_session.refresh(session)
    assert session.game_state == before


@pytest.mark.parametrize('kind', ['unknown', 'conflicting_alias'])
async def test_translation_cannot_hide_unidentified_or_conflicting_source_points_outside(
        client, db_session, fighter_battle, kind):
    from services.banishment_continuation_service import LEDGER
    from schemas.physical_damage import TouchPosition
    session, _, _, _ = fighter_battle
    _, _, identity = await different_frame(db_session, fighter_battle)
    snapshot = await view(client, fighter_battle, identity)
    state = read_gameplay_state(session)
    state.world.physical_scene.positions['other'] = TouchPosition(x=0, y=0)
    if kind == 'conflicting_alias':
        ledger = deepcopy(session.game_state[LEDGER])
        ledger['actors']['other'] = {'world_entity_id': 'secret',
            'actor': {'id': 'other', 'name': 'Secret Sentinel', 'hp_current': 10}}
        session.game_state = {**session.game_state, LEDGER: ledger}
    write_gameplay_state(session, state)
    await db_session.commit()
    before = deepcopy(session.game_state)
    request = body(snapshot.json(), frame_translation={'x': -1, 'y': 0, 'confirmed': True})
    assert (await view(client, fighter_battle, identity)).status_code == 409
    response = await review(client, fighter_battle, request)
    assert response.status_code == 409 and '无法完整核实' in response.text
    await db_session.refresh(session)
    assert session.game_state == before


async def test_same_source_cannot_be_realigned_and_first_audit_is_immutable(client, db_session, fighter_battle):
    session, _, _, _ = fighter_battle
    _, _, identity = await different_frame(db_session, fighter_battle)
    original_scene = read_gameplay_state(session).world.physical_scene.model_copy(deep=True)
    snapshot = await view(client, fighter_battle, identity)
    request = body(snapshot.json(), frame_translation=TRANSLATION)
    assert (await review(client, fighter_battle, request)).status_code == 200
    await db_session.refresh(session)
    first = deepcopy(journal(session)['frame_translations'])
    # A later arrival can reinstall exactly this source evidence; it cannot rewrite its mapping.
    state = read_gameplay_state(session)
    state.world.physical_scene = original_scene
    write_gameplay_state(session, state)
    await db_session.commit()
    waiting = await return_target(client, fighter_battle, identity)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(session)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    before = deepcopy(session.game_state)
    changed = body(snapshot.json(), frame_translation={**TRANSLATION, 'x': 5})
    assert (await review(client, fighter_battle, changed)).status_code == 409
    await db_session.refresh(session)
    assert session.game_state == before
    same = body(snapshot.json(), frame_translation=TRANSLATION)
    result = await review(client, fighter_battle, same)
    assert result.status_code == 200, result.text
    await db_session.refresh(session)
    assert journal(session)['frame_translations'] == first


@pytest.mark.parametrize('reenter', [False, True])
async def test_paid_cast_authored_travel_alignment_and_actual_return(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice, reenter):
    from uuid import uuid4
    from schemas.authored_module import AuthoredContent
    from services.long_casting_clock_service import world_tick
    from tests.integration.test_banishment_active_site_review import begin, travel
    from tests.integration.test_banishment_reentry_occupancy import start
    session, hero, combat, headers = fighter_battle
    content = AuthoredContent.model_validate({'setting': 'Mine', 'plot_summary': 'Travel and return.',
        'scenes': [
            {'id': 'mine', 'name': 'Mine', 'description': 'Original mine.', 'order': 0,
             'physical_space': {'width': 10, 'height': 8, 'party_start': [{'x': 1, 'y': 1}],
                 'entities': {'world-visitor': {'x': 2, 'y': 2, 'z': 10}}}},
            {'id': 'tower', 'name': 'Tower', 'description': 'Outside.', 'order': 1}],
        'gameplay_world': {'entities': {
            'mine': {'id': 'mine', 'name': 'Mine', 'kind': 'location'},
            'tower': {'id': 'tower', 'name': 'Tower', 'kind': 'location'},
            'world-visitor': {'id': 'world-visitor', 'name': 'Known Visitor', 'kind': 'npc',
                'location_id': 'mine', 'state': {'hidden': True}, 'visibility': {'scope': 'dm'}}}}}, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    combat.grid_data = {f'{x}_{y}': {'terrain': 'hazard', 'label': 'Original fire',
        'damage_dice': '1d6', 'damage_type': 'fire'} for y in range(12) for x in range(20)}
    await db_session.commit()
    # The fixture ends here; spell, travel, review, end and return use production HTTP.
    key, identity = await begin(client, db_session, fighter_battle, monkeypatch, combat_server_dice, private=True)
    original = deepcopy(records(session)['casts'][key])
    await travel(client, fighter_battle, monkeypatch, 'tower')
    await travel(client, fighter_battle, monkeypatch, 'mine')
    await db_session.refresh(session)
    scene = read_gameplay_state(session).world.physical_scene
    assert (scene.width, scene.height) == (10, 8) and scene.positions['world-visitor'].z == 10
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['source_frame'] == {'width': 10, 'height': 8}
    assert 'Known Visitor' not in snapshot.text and 'world-visitor' not in snapshot.text
    request = body(snapshot.json(), frame_translation=TRANSLATION)
    accepted = await review(client, fighter_battle, request)
    assert accepted.status_code == 200, accepted.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast'] == original['cast'] and row['clock'] == original['clock']
    assert row['arena']['positions']['world-visitor'] == {'x': 6, 'y': 5, 'z': 10}
    assert row['arena']['grid_data'] == original['arena']['grid_data']
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术' and world_tick(session) == 1
    if reenter:
        started, _, _ = await start(client, fighter_battle, monkeypatch, combat_server_dice)
        assert started.status_code == 200, started.text
        current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
        assert 'world-visitor' not in current['entity_positions'] and 'Known Visitor' not in str(current)
        await db_session.refresh(session)
        assert records(session)['casts'][key]['phase'] == 'combat_owned'
        assert records(session)['casts'][key]['arena']['positions']['world-visitor'] == {'x': 6, 'y': 5, 'z': 10}
        ended = await client.post(f'/game/combat/{session.id}/end', headers=headers,
            json={'combat_id': current['combat_id'], 'request_id': str(uuid4())})
        assert ended.status_code == 200, ended.text
    base = f'/game/sessions/{session.id}/banishment-returns'
    pending = (await client.get(base+'/'+hero.id, headers=headers)).json()
    combat_server_dice(damage=[3])
    end_request = {'character_id': hero.id, 'return_id': pending['concentrations'][0]['id'],
        'operation': 'end_concentration', 'request_id': str(uuid4())}
    ended = await client.post(base, headers=headers, json=end_request)
    assert ended.status_code == 200, ended.text
    returned = await return_target(client, fighter_battle, identity)
    assert returned.status_code == 200 and returned.json()['damage'] == 3, returned.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['cast']['targets']['target']['status'] == 'returned'
    assert row['cast']['targets']['target']['origin'] == original['cast']['targets']['target']['origin']
    assert records(session)['actors']['target']['actor']['hp_current'] == 997
    assert hero.spell_slots['4th'] == 1 and not hero.concentration
    final = deepcopy(session.game_state)
    assert (await review(client, fighter_battle, request)).status_code == 200
    assert (await client.post(base, headers=headers, json=end_request)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == final
