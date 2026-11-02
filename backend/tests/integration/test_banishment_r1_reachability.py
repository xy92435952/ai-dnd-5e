"""Reproduce unresolved R1 states from historical writers and valid authored data.

The 409 cases document unfinished recovery, not acceptance of a playable path.
Replace their recovery assertions when the corresponding policy is implemented.
"""
from copy import deepcopy
from uuid import uuid4

import pytest

from schemas.authored_module import AuthoredContent
from services.banishment_continuation_service import records
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import return_id
from tests.fixtures.banishment_legacy_site import handoff_arena as old_handoff
from tests.integration.test_banishment_active_site_review import begin, travel
from tests.integration.test_banishment_cast import setup as paid_setup
from tests.integration.test_banishment_reentry_occupancy import start
from tests.integration.test_banishment_site_review import view
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def lost_identity(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice, *, private=False):
    session, hero, _, headers = fighter_battle
    # Run the exact historical writer, without editing the resulting ledger.
    with monkeypatch.context() as old:
        old.setattr('services.banishment_reentry_geometry_service.handoff_arena', old_handoff)
        key, identity = await begin(client, db_session, fighter_battle, old, combat_server_dice, private=private)
    row = records(session)['casts'][key]
    assert row['arena']['positions']['old-visitor'] == {'x': 7, 'y': 5}
    assert 'old-visitor' not in records(session)['actors']
    await travel(client, fighter_battle, monkeypatch, 'tower')
    # Historical setup had no identity-retention hook. All encounter writes
    # still use the actual endpoint and original explicit NPC source.
    with monkeypatch.context() as old:
        old.setattr('services.banishment_reentry_occupancy_service.retain_legacy_site_identities', lambda session: None)
        result, _, _ = await start(client, fighter_battle, old, combat_server_dice)
    assert result.status_code == 200, result.text
    current = (await client.get(f'/game/combat/{session.id}', headers=headers)).json()
    assert (await client.post(f'/game/combat/{session.id}/end', headers=headers, json={
        'combat_id': current['combat_id'], 'request_id': str(uuid4())})).status_code == 200
    await travel(client, fighter_battle, monkeypatch, 'mine')
    await db_session.refresh(session)
    before = deepcopy(session.game_state)
    assert not any(actor['id'] == 'old-visitor' for actor in session.game_state['enemies'])
    assert records(session)['casts'][key]['arena']['positions']['old-visitor'] == {'x': 7, 'y': 5}
    assert 'world-visitor' in read_gameplay_state(session).world.entities
    return key, identity, before


async def test_historical_writer_and_roster_replacement_can_lose_a_valid_bystander_identity(
        client, db_session, fighter_battle, monkeypatch, combat_server_dice):
    session, hero, _, _ = fighter_battle
    key, identity, before = await lost_identity(client, db_session, fighter_battle, monkeypatch, combat_server_dice)
    snapshot = await view(client, fighter_battle, identity)
    assert snapshot.status_code == 200
    await db_session.refresh(session); await db_session.refresh(hero)
    assert session.game_state == before
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术' and world_tick(session) == 1


@pytest.mark.parametrize('private', [False, True])
@pytest.mark.parametrize('height', [0, 10])
async def test_valid_authored_height_reaches_current_review_boundary_after_paid_travel(
        client, db_session, fighter_battle, sample_module, monkeypatch, combat_server_dice, private, height):
    session, hero, combat, headers = fighter_battle
    url, cast = await paid_setup(db_session, fighter_battle, monkeypatch)
    content = AuthoredContent.model_validate({'setting': 'Mine', 'plot_summary': 'Return to the mine.',
        'scenes': [
            {'id': 'mine', 'name': 'Mine', 'description': 'Original mine.', 'order': 0,
             'physical_space': {'width': 20, 'height': 12, 'party_start': [{'x': 5, 'y': 5}],
                 'entities': {'sentinel': {'x': 6, 'y': 5, 'z': height}}}},
            {'id': 'tower', 'name': 'Tower', 'description': 'Another location.', 'order': 1}],
        'gameplay_world': {'entities': {
            'mine': {'id': 'mine', 'name': 'Mine', 'kind': 'location'},
            'tower': {'id': 'tower', 'name': 'Tower', 'kind': 'location'},
            'sentinel': {'id': 'sentinel', 'name': 'High Sentinel', 'kind': 'npc', 'location_id': 'mine',
                'state': {'hidden': private}, 'visibility': {'scope': 'dm' if private else 'party'}}}}}, strict=True)
    sample_module.file_type = 'json'
    sample_module.parsed_content = {**content.model_dump(), 'authored_schema_version': 1, 'ruleset_id': 'dnd5e-2014'}
    session.current_scene = 'Mine'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'mine',
        'nodes': [{'id': 'mine', 'name': 'Mine'}, {'id': 'tower', 'name': 'Tower'}], 'edges': []}}
    state = read_gameplay_state(session)
    state.world.entities['sentinel'] = content.gameplay_world.entities['sentinel'].model_copy(deep=True)
    write_gameplay_state(session, state)
    await db_session.commit()
    # Seed ends here; the valid height is installed by real authored arrival.
    combat_server_dice(d20=[1])
    assert (await client.post(url+'/spell', headers=headers, json=cast)).status_code == 200
    assert (await client.post(url+'/end', headers=headers, json={
        'combat_id': combat.id, 'request_id': str(uuid4())})).status_code == 200
    await db_session.refresh(session)
    key, = records(session)['casts']
    original = deepcopy(records(session)['casts'][key])
    for location in ('tower', 'mine'):
        await travel(client, fighter_battle, monkeypatch, location)
    await db_session.refresh(session)
    point = read_gameplay_state(session).world.physical_scene.positions['sentinel']
    assert (point.x, point.y, point.z) == (6, 5, height)
    before = deepcopy(session.game_state)
    snapshot = await view(client, fighter_battle, return_id(key, 'target'))
    assert snapshot.status_code == 409, snapshot.text
    assert ('无法完整核实' in snapshot.json()['detail']) is False
    if private:
        assert 'High Sentinel' not in snapshot.text and 'sentinel' not in snapshot.text
    await db_session.refresh(session); await db_session.refresh(hero)
    assert session.game_state == before
    assert records(session)['casts'][key]['cast'] == original['cast']
    assert records(session)['casts'][key]['clock'] == original['clock']
    assert hero.spell_slots['4th'] == 1 and hero.concentration == '驱逐术' and world_tick(session) == 1
    base = f'/game/sessions/{session.id}/banishment-returns'
    entries = (await client.get(base+'/'+hero.id, headers=headers)).json()
    entry = next(item for item in entries['entries'] if item['id'] == return_id(key, 'target'))
    assert entry['can_review_site'] is False
    ended = await client.post(base, headers=headers, json={'character_id': hero.id,
        'return_id': entries['concentrations'][0]['id'], 'operation': 'end_concentration', 'request_id': str(uuid4())})
    assert ended.status_code == 200, ended.text
    await db_session.refresh(session); await db_session.refresh(hero)
    target = records(session)['casts'][key]['cast']['targets']['target']
    assert target['status'] == 'returned'
    assert target['origin'] == original['cast']['targets']['target']['origin']
    assert hero.spell_slots['4th'] == 1 and hero.concentration is None and world_tick(session) == 1
    assert read_gameplay_state(session).world.physical_scene.positions['sentinel'].z == height
