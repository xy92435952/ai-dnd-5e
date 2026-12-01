"""Player-controlled source ending after real combat exit; no extra time or cost."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import LEDGER, records
from services.world_banishment_return_service import journal, return_id
from services.long_casting_clock_service import world_tick
from tests.integration.test_banishment_combat_exit import prepare
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def stage(client, db, battle, *, native='astral', character=False, geometry='safe'):
    session, hero, combat, headers = battle
    _, target = await prepare(db, battle, native=native, character=character)
    response = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert response.status_code == 200, response.text
    await db.refresh(session)
    await db.refresh(hero)
    key, = records(session)['casts']
    ledger = deepcopy(session.game_state[LEDGER])
    row = ledger['casts'][key]
    origin = row['cast']['targets'][target]['origin']
    if geometry == 'unknown':
        row['arena']['valid'] = False
    elif geometry == 'full':
        row['arena']['grid_data'] = {f'{x}_{y}': 'wall' for y in range(12) for x in range(20)}
    elif geometry == 'hazard':
        row['arena']['grid_data'] = {f'{origin["x"]}_{origin["y"]}': {
            'terrain': 'hazard', 'label': 'Hot stone', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    session.game_state = {**session.game_state, LEDGER: ledger}
    await db.commit()
    body = {'character_id': hero.id, 'return_id': return_id(key, target),
        'request_id': str(uuid4()), 'operation': 'end_concentration'}
    return key, target, body


async def post(client, battle, body, headers=None):
    session, _, _, original_headers = battle
    return await client.post(f'/game/sessions/{session.id}/banishment-returns',
        headers=headers or original_headers, json=body)


async def view(client, battle):
    session, hero, _, headers = battle
    response = await client.get(f'/game/sessions/{session.id}/banishment-returns/{hero.id}', headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize('native', ['material', 'astral'])
async def test_explicit_end_after_exit_is_readonly_until_clicked_and_replays_without_cost(
        client, db_session, fighter_battle, native):
    session, hero, _, _ = fighter_battle
    key, target, body = await stage(client, db_session, fighter_battle, native=native)
    before = deepcopy((session.game_state, hero.class_resources, hero.spell_slots, hero.hp_current))
    snapshot = await view(client, fighter_battle)
    assert snapshot['concentrations'] == [{'id': body['return_id'], 'caster_name': hero.name,
        'can_end': True, 'disabled_reason': None}]
    general = await client.get(f'/game/sessions/{session.id}/narrative-cantrip/{hero.id}',
        headers=fighter_battle[3])
    assert general.status_code == 200 and 'concentration' not in general.json()
    await db_session.refresh(session)
    assert session.game_state == before[0]
    first = await post(client, fighter_battle, body)
    assert first.status_code == 200 and first.json()['status'] == 'concentration_ended', first.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert row['phase'] == 'finished' and row['cast']['targets'][target]['status'] == 'returned'
    assert not row['cast']['targets'][target]['full_duration']
    assert hero.concentration is None and world_tick(session) == 1
    assert (hero.spell_slots, hero.hp_current) == before[2:]
    assert (await view(client, fighter_battle))['concentrations'] == []
    after = deepcopy(session.game_state)
    assert (await post(client, fighter_battle, body)).json() == first.json()
    await db_session.refresh(session)
    assert session.game_state == after and journal(session)['requests'][body['request_id']] == body


@pytest.mark.parametrize('geometry,reason', [('unknown', 'unknown_geometry'), ('full', 'no_space'), ('hazard', 'return_consequences')])
async def test_ending_preserves_pending_geometry_and_never_rolls_hazard_implicitly(
        client, db_session, fighter_battle, combat_server_dice, geometry, reason):
    session, hero, _, _ = fighter_battle
    key, target, body = await stage(client, db_session, fighter_battle, geometry=geometry)
    combat_server_dice(damage=[5])
    response = await post(client, fighter_battle, body)
    assert response.status_code == 200, response.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    row = records(session)['casts'][key]
    assert hero.concentration is None and row['phase'] == 'return_pending'
    assert row['cast']['targets'][target]['world_return_reason'] == reason
    assert records(session)['actors'][target]['actor']['hp_current'] == 1000
    assert not journal(session)['events']
    snapshot = await view(client, fighter_battle)
    assert snapshot['concentrations'] == [] and snapshot['entries'][0]['can_resolve']
    if geometry == 'hazard':
        returned = await post(client, fighter_battle, {**body, 'operation': 'return', 'request_id': str(uuid4())})
        assert returned.status_code == 200 and returned.json()['damage'] == 5, returned.text
        await db_session.refresh(session)
        assert records(session)['actors'][target]['actor']['hp_current'] == 995
        assert (await post(client, fighter_battle, body)).status_code == 200
        assert world_tick(session) == 1


async def test_enemy_npc_source_is_not_owned_even_by_ai_driver(client, db_session, fighter_battle):
    _, _, body = await stage(client, db_session, fighter_battle, character=True)
    assert (await view(client, fighter_battle))['concentrations'] == []
    assert (await post(client, fighter_battle, body)).status_code == 403


@pytest.mark.parametrize('replayed', [False, True])
async def test_old_source_cannot_end_later_same_name_concentration(client, db_session, fighter_battle, replayed):
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    session, hero, _, _ = fighter_battle
    _, _, body = await stage(client, db_session, fighter_battle)
    if replayed:
        assert (await post(client, fighter_battle, body)).status_code == 200
        await db_session.refresh(session)
        await db_session.refresh(hero)
    await set_concentration_with_cleanup(db_session, session, hero, None)
    await set_concentration_with_cleanup(db_session, session, hero, 'Banishment')
    await db_session.commit()
    before = deepcopy((session.game_state, hero.class_resources))
    response = await post(client, fighter_battle, body)
    assert response.status_code == (200 if replayed else 409), response.text
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert hero.concentration == 'Banishment' and (session.game_state, hero.class_resources) == before


@pytest.mark.parametrize('after_commit', [False, True])
async def test_commit_fault_rolls_back_or_recovers_exact_stop(client, db_session, fighter_battle, monkeypatch, after_commit):
    from api.game_routes import banishment_returns as route
    session, hero, _, _ = fighter_battle
    _, _, body = await stage(client, db_session, fighter_battle)
    original = route.commit_revisioned
    async def fault(db, save, **kwargs):
        if after_commit:
            await original(db, save, **kwargs)
        raise RuntimeError('stop response lost')
    monkeypatch.setattr(route, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='stop response lost'):
        await post(client, fighter_battle, body)
    monkeypatch.setattr(route, 'commit_revisioned', original)
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert (hero.concentration is None) == after_commit
    assert (body['request_id'] in journal(session)['requests']) == after_commit
    first = await post(client, fighter_battle, body)
    assert first.status_code == 200, first.text
    assert (await post(client, fighter_battle, body)).json() == first.json()


async def test_current_control_rechecked_before_stop_replay(client, db_session, fighter_battle):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, hero, _, _ = fighter_battle
    _, _, body = await stage(client, db_session, fighter_battle)
    guest = User(id=str(uuid4()), username='source-guest', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer = True
    session.host_user_id = session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, role='player')])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await post(client, fighter_battle, body, guest_headers)).status_code == 403
    assert (await post(client, fighter_battle, body)).status_code == 200
    await db_session.refresh(session)
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    assert (await post(client, fighter_battle, body)).status_code == 403
    assert (await post(client, fighter_battle, body, guest_headers)).status_code == 200


async def test_same_request_id_cannot_change_operation(client, db_session, fighter_battle):
    _, _, body = await stage(client, db_session, fighter_battle, geometry='hazard')
    assert (await post(client, fighter_battle, body)).status_code == 200
    assert (await post(client, fighter_battle, {**body, 'operation': 'return'})).status_code == 409
    assert (await post(client, fighter_battle, {**body, 'operation': 'unsupported'})).status_code == 422


async def test_ai_companion_current_driver_can_end_source(client, db_session, fighter_battle):
    from services.character_control_service import set_character_control
    session, hero, _, _ = fighter_battle
    _, _, body = await stage(client, db_session, fighter_battle)
    set_character_control(session, hero, user_id=None)
    await db_session.commit()
    assert (await view(client, fighter_battle))['concentrations'][0]['can_end']
    assert (await post(client, fighter_battle, body)).status_code == 200


async def test_source_stays_operable_without_disclosing_hidden_target(client, db_session, fighter_battle):
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    session, _, _, _ = fighter_battle
    _, _, body = await stage(client, db_session, fighter_battle)
    state = read_gameplay_state(session)
    state.world.entities['sentinel'].state['hidden'] = True
    write_gameplay_state(session, state)
    await db_session.commit()
    snapshot = await view(client, fighter_battle)
    assert snapshot['entries'] == [] and len(snapshot['concentrations']) == 1
    assert 'sentinel' not in str(snapshot) and 'target' not in str(snapshot)
    assert (await post(client, fighter_battle, body)).status_code == 200


async def test_one_source_end_returns_all_targets_without_overlap(client, db_session, fighter_battle):
    from services.combat_banishment_service import begin_banishment, end_banishments_for_caster
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    session, hero, combat, headers = fighter_battle
    await prepare(db_session, fighter_battle)
    await end_banishments_for_caster(db_session, session=session, combat=combat, caster_id=hero.id)
    await set_concentration_with_cleanup(db_session, session, hero, 'Banishment')
    extra = {'id': 'second', 'name': 'Second guard', 'hp_current': 20, 'conditions': [],
        'derived': {'hp_max': 20}, 'class_resources': {'native_plane': 'material'}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], extra]}
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 7, 'y': 5}}
    await begin_banishment(db_session, session=session, combat=combat, caster_id=hero.id,
        target_ids=['target', 'second'], spell_level=5, cast_id='multiple')
    await db_session.commit()
    exited = await client.post(f'/game/combat/{session.id}/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert exited.status_code == 200, exited.text
    sources = (await view(client, fighter_battle))['concentrations']
    assert len(sources) == 1
    body = {'character_id': hero.id, 'return_id': sources[0]['id'], 'request_id': str(uuid4()), 'operation': 'end_concentration'}
    assert (await post(client, fighter_battle, body)).status_code == 200
    await db_session.refresh(session)
    row, = [row for row in records(session)['casts'].values() if row['cast_id'] == 'multiple']
    assert row['phase'] == 'finished'
    targets = list(row['cast']['targets'].values())
    assert all(target['status'] == 'returned' and not target['full_duration'] for target in targets)
    assert targets[0]['returned_position'] != targets[1]['returned_position']
