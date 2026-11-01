"""Paid contact permits later blind touch, without becoming general knowledge."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.gameplay_domain import read_gameplay_state, write_gameplay_state, public_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_long_casting_player import player_cast, view, body, post  # noqa: F401
from tests.integration.test_mending_perception import arrange
from tests.integration.test_mending_fragments import fragments, finish  # noqa: F401
from tests.integration.test_mending_metamagic import sorcerer
from tests.integration.test_mending_targets import world_target
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def start(client, setup, target, **options):
    s, c, h = setup
    req = body(c, await view(client, s, c, h), spell_name='Mending', target=target, **options)
    return req, await post(client, s, h, 'start', req)


@pytest.mark.parametrize('holder', ['world', 'peer', 'ground'])
@pytest.mark.parametrize('change', ['blinded', 'invisible', 'fog'])
async def test_real_initial_contact_allows_blind_completion_without_a_special_sense(
        client, db_session, player_cast, holder, change):
    from models import Character
    from sqlalchemy import select
    s, c, h = player_cast
    target = await arrange(db_session, s, c, holder)
    await db_session.commit()
    req, first = await start(client, player_cast, target)
    await db_session.refresh(s)
    state = read_gameplay_state(s)
    execution = state.adjudication.long_castings[first['casting_id']].execution
    assert execution.version == 5 and len(execution.contacts) == 1
    assert execution.contacts[0].target_key == ('world:physical-1' if holder == 'world' else 'item:key-1')
    if change == 'blinded':
        await db_session.refresh(c)
        c.conditions = ['blinded']
    elif change == 'fog':
        state.world.physical_scene.grid_data = {'6_5': 'fog'}
    elif holder == 'world':
        state.world.entities['physical-1'].state['invisible'] = True
    elif holder == 'peer':
        peer = await db_session.scalar(select(Character).where(Character.session_id == s.id, Character.id != c.id))
        peer.conditions = ['invisible']
    else:
        gs = deepcopy(s.game_state)
        gs['ground_items'][0]['item']['invisible'] = True
        s.game_state = gs
    write_gameplay_state(s, state)
    await db_session.commit()
    # Reload really serialized contacts; neither public state nor GET leaks them.
    await db_session.refresh(s)
    assert 'contacts' not in str(public_gameplay_state(s, viewer_character_id=c.id))
    assert 'contacts' not in str(await view(client, s, c, h))
    result = await finish(client, player_cast, first)
    assert result['phase'] == 'completed'
    assert (await post(client, s, h, 'start', req))['phase'] == 'completed'
    await db_session.refresh(s)
    assert world_tick(s) == 10
    # Contact is scoped to this casting. It cannot reveal another fracture.
    assert not (await view(client, s, c, h))['targets']


@pytest.mark.parametrize('change', ['caster_moves', 'target_moves', 'height', 'wall', 'private', 'concealed',
    'inaccessible', 'scene', 'new_damage', 'different_object', 'old_v4'])
async def test_contact_does_not_override_current_identity_geometry_or_permission(
        client, db_session, player_cast, change):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    req, first = await start(client, player_cast, target)
    await db_session.refresh(s)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    state = read_gameplay_state(s)
    entity, geometry = state.world.entities['physical-1'], state.world.physical_scene
    if change == 'caster_moves': geometry.positions[c.id].y = 6
    if change == 'target_moves': geometry.positions['physical-1'].y = 6
    if change == 'height': geometry.positions['physical-1'].z = 1
    if change == 'wall': geometry.grid_data = {'6_5': 'wall'}
    if change == 'private': entity.visibility.scope = 'dm'
    if change == 'concealed': entity.state['hidden'] = True
    if change == 'inaccessible': entity.state['inaccessible'] = True
    if change == 'scene': s.current_scene = geometry.scene = 'Another room'
    if change == 'new_damage': entity.physical_damage.breaks[0].description = 'A different fracture'
    if change == 'different_object':
        state.world.entities.pop('physical-1')
        entity.id = 'replacement'
        state.world.entities[entity.id] = entity
    if change == 'old_v4':
        execution = state.adjudication.long_castings[first['casting_id']].execution
        execution.version, execution.contacts = 4, []
    write_gameplay_state(s, state)
    await db_session.commit()
    result = await finish(client, player_cast, first)
    assert result['phase'] == 'interrupted'
    assert (await post(client, s, h, 'start', req))['phase'] == 'interrupted'
    await db_session.refresh(s)
    current = read_gameplay_state(s)
    assert not any(e.physical_damage.breaks[0].repaired for e in current.world.entities.values() if e.physical_damage)


@pytest.mark.parametrize('option', ['distant', 'subtle'])
async def test_distant_spelling_never_fabricates_contact_even_when_target_is_nearby(
        client, db_session, player_cast, option):
    s, c, h = player_cast
    target = world_target(s, c)
    sorcerer(c)
    await db_session.commit()
    _, first = await start(client, player_cast, target, metamagic=option)
    await db_session.refresh(s)
    await db_session.refresh(c)
    saved = read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution
    assert bool(saved.contacts) == (option == 'subtle')
    c.conditions = ['blinded']
    await db_session.commit()
    assert (await finish(client, player_cast, first))['phase'] == ('completed' if option == 'subtle' else 'interrupted')
    await db_session.refresh(c)
    assert c.class_resources['sorcery_points'] == 0


@pytest.mark.parametrize('moved', [False, True])
async def test_contact_includes_exact_required_parts_but_not_their_replacement_position(
        client, db_session, fragments, moved):
    setup, target = fragments
    s, c, h = setup
    _, first = await start(client, setup, target)
    await db_session.refresh(s)
    await db_session.refresh(c)
    state = read_gameplay_state(s)
    contacts = state.adjudication.long_castings[first['casting_id']].execution.contacts
    assert {row.target_key for row in contacts} == {'world:physical-1', 'part:fragment-1'}
    c.conditions = ['blinded']
    state.world.entities['fragment-1'].state['invisible'] = True
    if moved:
        state.world.physical_scene.positions['fragment-1'].x = 6
    write_gameplay_state(s, state)
    await db_session.commit()
    assert (await finish(client, setup, first))['phase'] == ('interrupted' if moved else 'completed')
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.entities['fragment-1'].physical_part.joined == (not moved)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_contact_and_first_cost_are_atomic_on_start_fault_and_original_retry(
        client, db_session, player_cast, monkeypatch, after_commit):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    req = body(c, await view(client, s, c, h), spell_name='Mending', target=target)
    commit = AsyncSession.commit
    async def fail(instance):
        if after_commit:
            await commit(instance)
        raise RuntimeError('contact commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='contact commit fault'):
            await post(client, s, h, 'start', req)
    await db_session.refresh(s)
    assert world_tick(s) == (1 if after_commit else 0)
    assert bool(read_gameplay_state(s).adjudication.long_castings) == after_commit
    first = await post(client, s, h, 'start', req)
    await db_session.refresh(s)
    await db_session.refresh(c)
    assert world_tick(s) == 1
    assert len(read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution.contacts) == 1
    c.conditions = ['blinded']
    await db_session.commit()
    assert (await finish(client, player_cast, first))['phase'] == 'completed'


async def test_clients_cannot_inject_contacts_or_use_a_previous_finished_cast_for_a_new_target(
        client, db_session, player_cast):
    s, c, h = player_cast
    target = world_target(s, c)
    await db_session.commit()
    fresh = await view(client, s, c, h)
    req = body(c, fresh, spell_name='Mending', target=target, contacts=[])
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
    assert response.status_code == 422
    req.pop('contacts')
    first = await post(client, s, h, 'start', req)
    assert (await finish(client, player_cast, first))['phase'] == 'completed'
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    fresh = await view(client, s, c, h)
    req.update(request_id=str(uuid4()), **fresh['clock'], target={**target, 'break_id': 'dent'})
    assert not fresh['targets']
    response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
    assert response.status_code == 409


async def test_ai_reuses_original_contact_after_blinding_and_never_relearns_it_from_the_model(
        client, db_session, fighter_battle, monkeypatch):
    from tests.integration.test_ai_long_casting import mock_enemy_turn, ai
    from tests.integration.test_long_casting_handoff import control, reload
    from services.long_casting_clock_service import enter_combat_clock
    s, c, combat, h = fighter_battle
    target = world_target(s, c)
    combat.entity_positions = {**combat.entity_positions, c.id: {'x':5,'y':5}, 'physical-1': {'x':6,'y':5}}
    enter_combat_clock(s, combat)
    await db_session.commit()
    decision = mock_enemy_turn(monkeypatch, c.id)
    req, first = await start(client, (s,c,h), target)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    await control(client, s, c, h)
    for number in range(1, 11):
        command, result = await ai(client, db_session, s, combat, h)
        assert result['spell_result']['credited_rounds'] == number
        assert (await ai(client, db_session, s, combat, h, command))[1] == result
        await ai(client, db_session, s, combat, h)
    await reload(db_session, s, c)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].phase == 'completed'
    assert world_tick(s) == 10 and decision.await_count == 10
    await control(client, s, c, h, 'human')
    assert (await post(client, s, h, 'start', req))['phase'] == 'completed'


async def test_formal_new_controller_inherits_same_character_contact_but_old_user_cannot_read_or_replay(
        client, db_session, player_cast, sample_user):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    s, c, h = player_cast
    target = world_target(s, c)
    host = User(id=str(uuid4()), username='contact-host', password_hash='unused')
    db_session.add(host)
    await db_session.flush()
    s.is_multiplayer, s.host_user_id, s.room_code = True, host.id, 'TOUCH78'
    s.game_state = {**s.game_state, 'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    db_session.add_all([
        SessionMember(session_id=s.id,user_id=sample_user.id,character_id=c.id,role='player',last_seen_at=datetime.utcnow()),
        SessionMember(session_id=s.id,user_id=host.id,role='host',last_seen_at=datetime.utcnow())])
    await db_session.commit()
    host_headers={'Authorization':f'Bearer {create_token(host.id,host.username)}'}
    req, first = await start(client, (s,c,h), target)
    await db_session.refresh(c)
    c.conditions = ['blinded']
    await db_session.commit()
    assert (await client.get(f'/game/sessions/{s.id}/casting/{c.id}',headers=host_headers)).status_code == 403
    assert (await client.post(f'/game/rooms/{s.id}/leave',headers=h)).status_code == 200
    claimed=await client.post(f'/game/rooms/{s.id}/claim-character',headers=host_headers,json={'character_id':c.id})
    assert claimed.status_code == 200, claimed.text
    assert (await client.get(f'/game/sessions/{s.id}/casting/{c.id}',headers=h)).status_code == 403
    assert (await client.post(f'/game/sessions/{s.id}/casting/start',headers=h,json=req)).status_code == 403
    assert (await view(client,s,c,host_headers))['casting']['touch_confirmed']
    assert (await finish(client,(s,c,host_headers),first))['phase'] == 'completed'


@pytest.mark.parametrize('version', [1, 2, 3, 4])
async def test_legacy_visible_cast_finishes_without_inventing_historical_contact(
        client, db_session, player_cast, version):
    s,c,h=player_cast
    target=await arrange(db_session,s,c,'ground')
    await db_session.commit()
    req,first=await start(client,player_cast,target)
    await db_session.refresh(s)
    state=read_gameplay_state(s)
    execution=state.adjudication.long_castings[first['casting_id']].execution
    execution.version,execution.contacts=version,[]
    if version<4:
        execution.learning_source=None
    write_gameplay_state(s,state)
    await db_session.commit()
    await db_session.refresh(s)
    assert not (await view(client,s,c,h))['casting']['touch_confirmed']
    assert (await finish(client,player_cast,first))['phase']=='completed'
    assert (await post(client,s,h,'start',req))['phase']=='completed'
    await db_session.refresh(s)
    assert read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution.contacts == []


@pytest.mark.parametrize('change', ['within_reach', 'out_of_reach', 'invisible'])
async def test_start_captures_contact_after_concentration_cleanup_and_rolls_back_if_now_invalid(
        client, db_session, player_cast, monkeypatch, change):
    from services import combat_concentration_effect_service as concentration
    s, c, h = player_cast
    target = world_target(s, c)
    sorcerer(c)
    await concentration.set_concentration_with_cleanup(db_session, s, c, 'Previous concentration')
    await db_session.commit()
    initial_state = deepcopy(s.game_state)
    initial_resources = deepcopy(c.class_resources)
    req = body(c, await view(client, s, c, h), spell_name='Mending', target=target, metamagic='subtle')
    cleanup = concentration.clear_concentration_effects_for_caster
    calls = []

    async def change_during_cleanup(db, session, caster_id, **options):
        result = await cleanup(db, session, caster_id, **options)
        calls.append(options['spell_name'])
        # Inject a trusted world change at the real cleanup boundary. No client
        # supplies coordinates or perception; this exercises start-time ordering.
        state = read_gameplay_state(session)
        if change == 'invisible':
            state.world.entities['physical-1'].state['invisible'] = True
        else:
            state.world.physical_scene.positions['physical-1'].y = 6 if change == 'within_reach' else 10
        write_gameplay_state(session, state)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(concentration, 'clear_concentration_effects_for_caster', change_during_cleanup)
        response = await client.post(f'/game/sessions/{s.id}/casting/start', headers=h, json=req)
    assert calls == ['Previous concentration']
    await db_session.refresh(s)
    await db_session.refresh(c)
    if change == 'within_reach':
        assert response.status_code == 200, response.text
        first = response.json()
        execution = read_gameplay_state(s).adjudication.long_castings[first['casting_id']].execution
        assert len(execution.contacts) == 1 and execution.contacts[0].destination.y == 6
    else:
        assert response.status_code == 409, response.text
        assert s.game_state == initial_state and c.class_resources == initial_resources
        assert c.concentration == 'Previous concentration' and world_tick(s) == 0
        # A failed start leaves neither paid contact nor an unusable request ID.
        first = await post(client, s, h, 'start', req)
        await db_session.refresh(c)
    assert c.class_resources['sorcery_points'] == 0
    c.conditions = ['blinded']
    await db_session.commit()
    assert (await finish(client, player_cast, first))['phase'] == 'completed'
    assert (await post(client, s, h, 'start', req))['phase'] == 'completed'
