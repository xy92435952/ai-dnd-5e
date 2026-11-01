"""Candidate/command parity and private physical-target information boundaries."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_long_casting_player import player_cast, body, view, post  # noqa: F401
from tests.integration.test_mending_targets import world_target, companion, scene
from tests.integration.test_mending_fragments import fragments, finish  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_construct_mending import constructs  # noqa: F401
from tests.integration.test_authored_module_import import upload_env  # noqa: F401

pytestmark = pytest.mark.integration


async def arrange(db, s, c, holder):
    if holder == 'world':
        return world_target(s, c)
    equipment = deepcopy(c.equipment)
    item = equipment['gear'].pop()
    item['exposed'] = True
    c.equipment = equipment
    if holder == 'peer':
        peer = await companion(db, s, c)
        peer.equipment = {'gear': [item]}
        identity = peer.id
        s.game_state = {**s.game_state, 'companion_ids': [peer.id]}
    else:
        from services.weapon_bond_service import plane_of
        from services.world_state_service import current_location_id
        identity = 'ground-key'
        s.game_state = {**s.game_state, 'ground_items': [{'id': identity, 'status': 'available',
            'holder': 'ground', 'item': item, 'plane': plane_of(c, s),
            'location_id': current_location_id(s)}]}
    scene(s, c, {identity: {'x': 6, 'y': 5}})
    return {'item_id': 'key-1', 'break_id': 'split'}


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
@pytest.mark.parametrize('obscurity', ['blinded', 'fog', 'darkness'])
async def test_unperceived_targets_have_identical_candidate_and_direct_command_rules(
        client, db_session, player_cast, holder, obscurity):
    s, c, headers = player_cast
    target = await arrange(db_session, s, c, holder)
    state = read_gameplay_state(s)
    if obscurity == 'blinded':
        c.conditions = ['blinded']
    else:
        state.world.physical_scene.grid_data = {'6_5': obscurity}
    write_gameplay_state(s, state)
    await db_session.commit()
    before = deepcopy((s.game_state, c.equipment, c.concentration, c.spell_slots))
    fresh = await view(client, s, c, headers)
    assert not fresh['targets']
    req = body(c, fresh, spell_name='Mending', target=target)
    rejected = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers, json=req)
    assert rejected.status_code == 409, rejected.text
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert (s.game_state, c.equipment, c.concentration, c.spell_slots) == before


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
@pytest.mark.parametrize('sense', ['blindsight', 'truesight'])
async def test_invisible_physical_targets_can_be_repaired_with_an_applicable_sense(
        client, db_session, player_cast, holder, sense):
    from models import Character
    from sqlalchemy import select
    s, c, headers = player_cast
    target = await arrange(db_session, s, c, holder)
    c.derived = {**c.derived, 'senses': {sense: 10}}
    if holder == 'world':
        state = read_gameplay_state(s)
        state.world.entities['physical-1'].state['invisible'] = True
        write_gameplay_state(s, state)
    elif holder == 'peer':
        peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
        peer.conditions = ['invisible']
    else:
        gs = deepcopy(s.game_state)
        gs['ground_items'][0]['item']['invisible'] = True
        s.game_state = gs
    await db_session.commit()
    fresh = await view(client, s, c, headers)
    assert target in [row['target'] for row in fresh['targets']]
    req = body(c, fresh, spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', req)
    result = await finish(client, player_cast, first)
    assert result['phase'] == 'completed'
    assert (await post(client, s, headers, 'start', req))['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == 10


@pytest.mark.parametrize('status', ['blinded', 'invisible', 'hidden'])
async def test_own_items_remain_touchable_without_sight(client, db_session, player_cast, status):
    s, c, headers = player_cast
    c.conditions = [status]
    await db_session.commit()
    fresh = await view(client, s, c, headers)
    target = {'item_id': 'key-1', 'break_id': 'split'}
    assert target in [row['target'] for row in fresh['targets']]
    first = await post(client, s, headers, 'start', body(c, fresh, spell_name='Mending', target=target))
    assert (await finish(client, player_cast, first))['phase'] == 'completed'


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
async def test_hidden_oversized_break_cannot_be_probed_by_guessing_its_identity(
        client, db_session, player_cast, holder):
    from models import Character
    from sqlalchemy import select
    s, c, headers = player_cast
    target = await arrange(db_session, s, c, holder)
    c.conditions = ['blinded']
    if holder == 'world':
        state = read_gameplay_state(s)
        state.world.entities['physical-1'].physical_damage.breaks[0].dimensions_inches = [24, 0, 0]
        write_gameplay_state(s, state)
    elif holder == 'peer':
        peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
        eq = deepcopy(peer.equipment)
        eq['gear'][0]['physical_damage']['breaks'][0]['dimensions_inches'] = [24, 0, 0]
        peer.equipment = eq
    else:
        gs = deepcopy(s.game_state)
        gs['ground_items'][0]['item']['physical_damage']['breaks'][0]['dimensions_inches'] = [24, 0, 0]
        s.game_state = gs
    await db_session.commit()
    fresh = await view(client, s, c, headers)
    known = body(c, fresh, spell_name='Mending', target=target)
    unknown = deepcopy(known)
    unknown['target']['break_id'] = 'unknown-break'
    first = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers, json=known)
    second = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers, json=unknown)
    assert first.status_code == second.status_code == 409
    assert first.json() == second.json()


async def test_unseen_required_fragment_is_not_disclosed_through_a_visible_parent(client, db_session, fragments):
    setup, target = fragments
    s, c, headers = setup
    state = read_gameplay_state(s)
    state.world.physical_scene.grid_data = {'5_6': 'darkness'}
    write_gameplay_state(s, state)
    await db_session.commit()
    fresh = await view(client, s, c, headers)
    assert target not in [row['target'] for row in fresh['targets']]
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers,
        json=body(c, fresh, spell_name='Mending', target=target))
    assert response.status_code == 409
    assert 'Matching piece' not in response.text and 'fragment-1' not in response.text


@pytest.mark.parametrize('boundary', ['dm', 'other_character', 'concealed', 'closed_container',
    'wall', 'closed_corner', 'out_of_range', 'vertical_range', 'true_sight_blinded', 'darkvision_invisible'])
async def test_special_senses_do_not_override_permission_cover_or_their_actual_range(
        client, db_session, player_cast, boundary):
    s, c, headers = player_cast
    target = world_target(s, c)
    state = read_gameplay_state(s)
    entity, geometry = state.world.entities['physical-1'], state.world.physical_scene
    entity.state['invisible'] = True
    c.derived = {**c.derived, 'senses': {'blindsight': 5}}
    if boundary == 'dm': entity.visibility.scope = 'dm'
    if boundary == 'other_character':
        entity.visibility.scope, entity.visibility.character_ids = 'characters', ['other']
    if boundary == 'concealed': entity.state['hidden'] = True
    if boundary == 'closed_container': entity.state['inaccessible'] = True
    if boundary == 'wall': geometry.grid_data = {'6_5': 'wall'}
    if boundary == 'closed_corner':
        geometry.positions['physical-1'].y = 6
        geometry.grid_data = {'6_5': 'wall', '5_6': 'wall'}
    if boundary == 'out_of_range': geometry.positions['physical-1'].x = 7
    if boundary == 'vertical_range': geometry.positions['physical-1'].z = 5.1
    if boundary == 'true_sight_blinded':
        c.conditions = ['blinded']
        c.derived = {**c.derived, 'senses': {'truesight': 30}}
    if boundary == 'darkvision_invisible': c.derived = {**c.derived, 'senses': {'darkvision': 60}}
    write_gameplay_state(s, state)
    await db_session.commit()
    # Test the sensory distance independently of spell range using an already
    # supported 30-foot resolver, without fabricating Sorcerer learning here.
    from services.mending_target_service import locate_mending_target
    from services.mending_candidate_service import mending_candidates
    from schemas.physical_damage import MendingWorldTarget
    from fastapi import HTTPException
    candidates, _ = await mending_candidates(db_session, s, c, range_feet=30)
    assert not candidates
    with pytest.raises(HTTPException) as exc:
        await locate_mending_target(db_session, s, c, MendingWorldTarget.model_validate(target), range_feet=30)
    assert exc.value.status_code == 409
    assert world_tick(s) == 0 and not read_gameplay_state(s).adjudication.long_castings


@pytest.mark.parametrize('restore', [False, True])
async def test_moved_external_target_rechecks_detection_at_completion_and_never_restarts_on_replay(
        client, db_session, player_cast, restore):
    s, c, headers = player_cast
    target = world_target(s, c)
    await db_session.commit()
    original = body(c, await view(client, s, c, headers), spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', original)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    state.world.physical_scene.positions['physical-1'].y = 6
    write_gameplay_state(s, state)
    await db_session.commit()
    for _ in range(8):
        result = await post(client, s, headers, 'continue',
            body(c, await view(client, s, c, headers), casting_id=first['casting_id']))
        assert result['phase'] == 'casting'
    if restore:
        await db_session.refresh(c)
        c.derived = {**c.derived, 'senses': {'blindsight': 5}}
        await db_session.commit()
    final = body(c, await view(client, s, c, headers), casting_id=first['casting_id'])
    result = await post(client, s, headers, 'continue', final)
    assert result['phase'] == ('completed' if restore else 'interrupted')
    assert await post(client, s, headers, 'continue', final) == result
    assert (await post(client, s, headers, 'start', original))['phase'] == result['phase']
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks[0].repaired == restore
    assert world_tick(s) == 10


@pytest.mark.parametrize('sense', ['blindsight', 'truesight'])
async def test_invisible_required_fragment_joins_with_sense_and_remains_gone_on_reload(
        client, db_session, fragments, sense):
    setup, target = fragments
    s, c, headers = setup
    state = read_gameplay_state(s)
    state.world.entities['fragment-1'].state['invisible'] = True
    write_gameplay_state(s, state)
    c.derived = {**c.derived, 'senses': {sense: 5}}
    await db_session.commit()
    original = body(c, await view(client, s, c, headers), spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', original)
    assert (await finish(client, setup, first))['phase'] == 'completed'
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.entities['fragment-1'].physical_part.joined
    assert (await post(client, s, headers, 'start', original))['phase'] == 'completed'


async def test_special_sense_stays_with_the_character_across_formal_controller_handoff(
        client, db_session, player_cast, sample_user):
    from datetime import datetime
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    s, c, headers = player_cast
    target = world_target(s, c)
    state = read_gameplay_state(s)
    state.world.entities['physical-1'].state['invisible'] = True
    write_gameplay_state(s, state)
    c.derived = {**c.derived, 'senses': {'blindsight': 5}}
    c.conditions = ['blinded']
    guest = User(id=str(uuid4()), username='perception-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, guest.id, 'SENSE77'
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    db_session.add_all([
        SessionMember(session_id=s.id, user_id=sample_user.id, character_id=c.id, role='player', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id, user_id=guest.id, role='host', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    denied = await client.get(f'/game/sessions/{s.id}/casting/{c.id}', headers=guest_headers)
    assert denied.status_code == 403 and 'Broken statue' not in denied.text
    req = body(c, await view(client, s, c, headers), spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', req)
    left = await client.post(f'/game/rooms/{s.id}/leave', headers=headers)
    assert left.status_code == 200, left.text
    transfer = await client.post(f'/game/rooms/{s.id}/claim-character', headers=guest_headers,
        json={'character_id': c.id})
    assert transfer.status_code == 200, transfer.text
    denied = await client.post(f'/game/sessions/{s.id}/casting/start', headers=headers, json=req)
    assert denied.status_code == 403
    assert (await post(client, s, guest_headers, 'start', req))['casting_id'] == first['casting_id']
    assert (await finish(client, (s, c, guest_headers), first))['phase'] == 'completed'


async def test_ai_continues_invisible_world_repair_through_real_turns_without_model_selection(
        client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_ai_long_casting import mock_enemy_turn, ai
    from tests.integration.test_long_casting_handoff import control, reload
    from services.long_casting_clock_service import enter_combat_clock
    s, c, combat, headers = fighter_battle
    target = world_target(s, c)
    state = read_gameplay_state(s)
    state.world.entities['physical-1'].state['invisible'] = True
    write_gameplay_state(s, state)
    c.derived = {**c.derived, 'senses': {'blindsight': 5}}
    c.conditions = ['blinded']
    combat.entity_positions = {**combat.entity_positions, c.id: {'x': 5, 'y': 5}, 'physical-1': {'x': 6, 'y': 5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    decision = mock_enemy_turn(monkeypatch, c.id)
    original = body(c, await view(client, s, c, headers), spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', original)
    await control(client, s, c, headers)
    for round_number in range(1, 11):
        request, result = await ai(client, db_session, s, combat, headers)
        assert result['spell_result']['credited_rounds'] == round_number
        assert (await ai(client, db_session, s, combat, headers, request))[1] == result
        await ai(client, db_session, s, combat, headers)
    await reload(db_session, s, c)
    assert read_gameplay_state(s).world.entities['physical-1'].physical_damage.breaks[0].repaired
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].phase == 'completed'
    assert world_tick(s) == 10 and decision.await_count == 10


@pytest.mark.parametrize('sense', ['blindsight', 'truesight'])
async def test_linked_construct_invisibility_uses_same_sense_gate_in_combat_and_exploration(
        client, db_session, constructs, sense):
    from tests.integration.test_construct_mending import target_for, end_battle
    s, c, headers, combat, _ = constructs
    enemies = deepcopy(s.game_state['enemies'])
    enemies[0]['conditions'] = ['invisible']
    s.game_state = {**s.game_state, 'enemies': enemies}
    c.derived = {**c.derived, 'senses': {sense: 10}}
    await db_session.commit()
    target = target_for(s)
    assert target in [row['target'] for row in (await view(client, s, c, headers))['targets']]
    original = body(c, await view(client, s, c, headers), spell_name='Mending', target=target)
    first = await post(client, s, headers, 'start', original)
    await end_battle(client, constructs)
    assert (await finish(client, (s, c, headers), first))['phase'] == 'completed'
    await db_session.refresh(s)
    assert [row['hp_current'] for row in s.game_state['enemies']] == [4, 4]
