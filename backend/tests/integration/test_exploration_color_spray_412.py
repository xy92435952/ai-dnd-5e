"""Authoritative exploration Color Spray through its ordinary session API."""
from copy import deepcopy
from uuid import uuid4

import pytest

from schemas.physical_damage import TouchPosition
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_exploration_sleep_aim_405 import (  # noqa: F401
    sleep_aim_scene, player_cast,
)

from tests.integration.test_authored_npc_sleep_407 import workshop, upload_env  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def spray_scene(db_session, sleep_aim_scene):
    session, caster, ally, headers = sleep_aim_scene
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.hp_current = 22
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    scene.positions.update({
        caster.id: TouchPosition(x=24, y=3),
        ally.id: TouchPosition(x=26, y=3),
        'guard': TouchPosition(x=26, y=3, z=5),
        'hidden': TouchPosition(x=25, y=3),
        'blocked': TouchPosition(x=27, y=4),
    })
    scene.grid_data = {'26_4': 'wall'}
    write_gameplay_state(session, state)
    await db_session.commit()
    return session, caster, ally, headers


async def preview(client, setup, query='?direction=1_0'):
    session, caster, _, headers = setup
    return await client.get(f'/game/sessions/{session.id}/color-spray/{caster.id}{query}', headers=headers)


async def command_for(client, setup, **overrides):
    response = await preview(client, setup)
    assert response.status_code == 200, response.text
    view = response.json()
    return {'character_id': setup[1].id, 'request_id': str(uuid4()), 'spell_level': 2,
            'expected_session_revision': view['session_revision'], 'expected_world_tick': view['world_tick'],
            'direction': '1_0', **overrides}


async def cast_spray(client, setup, command, *, headers=None):
    session, _, _, authorized = setup
    return await client.post(f'/game/sessions/{session.id}/color-spray', headers=headers or authorized, json=command)


async def test_exploration_spray_real_preview_pool_receipt_and_clock(
        client, db_session, spray_scene, combat_server_dice):
    from services.exploration_interval_service import advance_exploration_interval

    session, caster, ally, _ = spray_scene
    before = deepcopy(session.game_state)
    response = await preview(client, spray_scene)
    assert response.status_code == 200, response.text
    view = response.json()
    assert view['preview']['actual_center'] == {'x': 24, 'y': 3, 'z': 0}
    assert {target['name'] for target in view['preview']['targets']} == {'Seen sentry', 'Visible ally'}
    assert 'Hidden sentry' not in response.text and 'guard-actor' not in response.text and 'grid_data' not in response.text
    await db_session.refresh(session)
    assert session.game_state == before
    body = await command_for(client, spray_scene)
    combat_server_dice(damage=[2])
    result = await cast_spray(client, spray_scene, body)
    assert result.status_code == 200, result.text
    applied = result.json()
    assert applied['status'] == 'resolved' and applied['elapsed_seconds'] == 6 and applied['world_tick'] == 1
    assert applied['rolls'] == [2] * 8
    assert applied['affected_names'] == ['Seen sentry', 'Visible ally']
    assert applied['remaining_slots'] == {'1st': 2, '2nd': 0}
    assert (await cast_spray(client, spray_scene, body)).json() == applied
    assert (await cast_spray(client, spray_scene, {**body, 'include_origin': True})).status_code == 409
    for model in (session, caster, ally):
        await db_session.refresh(model)
    assert world_tick(session) == 1 and ally.conditions == ['blinded'] and ally.hp_current == 7
    seen, hidden, blocked = session.game_state['enemies']
    assert seen['conditions'] == hidden['conditions'] == ['blinded']
    assert not blocked.get('conditions') and seen['hp_current'] == 5
    assert ally.condition_durations['blinded'] == {
        'spell_name': 'Color Spray', 'clock': 'caster_turn', 'expires_on': 'world_time', 'remaining_seconds': 6}
    assert 'color_spray_clock' not in result.text
    await advance_exploration_interval(db_session, session, 'spray-next-exploration-interval')
    assert world_tick(session) == 2 and not ally.conditions
    assert all(not enemy.get('conditions') for enemy in session.game_state['enemies'])


@pytest.mark.parametrize('change, status', [('direction', 422), ('old_revision', 409), ('components', 400)])
async def test_invalid_exploration_spray_preserves_resources(client, db_session, spray_scene, change, status):
    session, caster, _, _ = spray_scene
    body = await command_for(client, spray_scene)
    if change == 'direction':
        body['direction'] = '0_0'
    elif change == 'old_revision':
        body['expected_session_revision'] += 1
    else:
        caster.equipment = {}
        await db_session.commit()
    response = await cast_spray(client, spray_scene, body)
    assert response.status_code == status, response.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert world_tick(session) == 0 and caster.spell_slots == {'1st': 2, '2nd': 1}


@pytest.mark.parametrize('answer', ['counterspell', 'decline'])
async def test_exploration_color_spray_paid_counterspell_and_exact_replay(
        client, db_session, spray_scene, sample_user, combat_server_dice, answer):
    from datetime import UTC, datetime

    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control

    session, caster, reactor, headers = spray_scene
    guest = User(id=str(uuid4()), username='spray-counter', password_hash='fixture-only')
    db_session.add(guest)
    await db_session.flush()
    reactor.is_player, reactor.user_id, reactor.char_class = True, guest.id, 'Wizard'
    reactor.known_spells = reactor.prepared_spells = ['Counterspell']
    reactor.spell_slots = {'3rd': 1}
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'SPR412'
    session.game_state = {**session.game_state,
        'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    set_character_control(session, reactor, user_id=guest.id)
    now = datetime.now(UTC).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host', last_seen_at=now),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=reactor.id, role='player', last_seen_at=now),
    ])
    await db_session.commit()
    combat_server_dice(damage=[2])
    body = await command_for(client, spray_scene)
    waiting = await cast_spray(client, spray_scene, body)
    assert waiting.status_code == 200, waiting.text
    waiting = waiting.json()
    assert waiting['status'] == 'pending_counterspell' and not waiting['rolls'] and waiting['world_tick'] == 0
    assert waiting['remaining_slots'] == {'1st': 2, '2nd': 0}
    assert (await cast_spray(client, spray_scene, body)).json() == waiting
    assert (await cast_spray(client, spray_scene, {**body, 'request_id': str(uuid4())})).status_code == 409
    path = f'/game/sessions/{session.id}'
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    owned = await client.get(path, headers=headers)
    assert not owned.json()['game_state'].get('pending_exploration_reaction')
    observed = await client.get(path, headers=guest_auth)
    assert observed.status_code == 200, observed.text
    prompt = observed.json()['game_state']['pending_exploration_reaction']
    assert prompt['reactor_character_id'] == reactor.id and prompt['type'] == 'counterspell'
    assert '_exploration_color_spray_counterspell' not in observed.text and 'instant_spell_id' not in prompt
    req = {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': answer}
    if answer == 'counterspell':
        req['spell_slot_level'] = 3
    assert (await client.post(path+'/exploration-reaction', headers=headers, json=req)).status_code == 403
    response = await client.post(path+'/exploration-reaction', headers=guest_auth, json=req)
    assert response.status_code == 200, response.text
    assert (await client.post(path+'/exploration-reaction', headers=guest_auth, json=req)).json() == response.json()
    terminal = (await cast_spray(client, spray_scene, body)).json()
    assert terminal['world_tick'] == 1 and terminal['elapsed_seconds'] == 6
    for model in (session, reactor, caster):
        await db_session.refresh(model)
    assert caster.spell_slots == {'1st': 2, '2nd': 0}
    if answer == 'counterspell':
        assert terminal['status'] == 'countered' and not terminal['rolls']
        assert reactor.spell_slots == {'3rd': 0} and not reactor.conditions
        assert not session.game_state['enemies'][0].get('conditions')
    else:
        assert terminal['status'] == 'resolved' and terminal['rolls'] == [2] * 8
        assert reactor.spell_slots == {'3rd': 1} and reactor.conditions == ['blinded']
        assert session.game_state['enemies'][0]['conditions'] == ['blinded']


@pytest.mark.parametrize('after_commit', [False, True])
async def test_exploration_spray_commit_fault_and_retry_from_original(
        client, db_session, spray_scene, combat_server_dice, monkeypatch, after_commit):
    from fastapi import HTTPException
    from services import state_revision_service

    session, caster, ally, _ = spray_scene
    real_commit = state_revision_service.commit_revisioned
    async def once(db, current, **kwargs):
        monkeypatch.setattr(state_revision_service, 'commit_revisioned', real_commit)
        if after_commit:
            await real_commit(db, current, **kwargs)
        raise HTTPException(503, 'isolated fixture fault')
    body = await command_for(client, spray_scene)
    combat_server_dice(damage=[2])
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', once)
    failed = await cast_spray(client, spray_scene, body)
    assert failed.status_code == 503
    for model in (session, caster, ally):
        await db_session.refresh(model)
    assert world_tick(session) == int(after_commit)
    assert caster.spell_slots == {'1st': 2, '2nd': int(not after_commit)}
    assert ('blinded' in (ally.conditions or [])) is after_commit
    success = await cast_spray(client, spray_scene, body)
    assert success.status_code == 200, success.text
    assert success.json()['rolls'] == [2] * 8
    assert success.json() == (await cast_spray(client, spray_scene, body)).json()
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2, '2nd': 0}


@pytest.mark.parametrize('ending', ['expiry', 'encounter'])
async def test_authored_spray_preserves_identity_and_short_world_deadline(
        client, db_session, workshop, combat_server_dice, ending):
    from models import Module
    from services.exploration_interval_service import advance_exploration_interval
    from services.game_combat_setup_service import init_combat
    from tests.integration.test_authored_npc_sleep_407 import retained_sentry

    session, caster, _, headers = workshop
    caster.known_spells = caster.prepared_spells = ['Color Spray']
    caster.equipment = {'gear': ['Tricolor Sand']}
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[caster.id] = TouchPosition(x=1, y=5)
    write_gameplay_state(session, state)
    await db_session.commit()
    shown = await preview(client, workshop)
    assert shown.status_code == 200, shown.text
    assert shown.json()['preview']['targets'] == [{'name': '黄铜构装守卫'}]
    combat_server_dice(damage=[2], d20=[18, 10, 10])
    body = await command_for(client, workshop, spell_level=1)
    response = await cast_spray(client, workshop, body)
    assert response.status_code == 200, response.text
    assert response.json()['affected_names'] == ['黄铜构装守卫']
    assert response.json()['rolls'] == [2] * 6
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.equipment == {'gear': ['Tricolor Sand']}
    sentry = retained_sentry(session)
    identity = sentry['id']
    assert sentry['conditions'] == ['blinded'] and sentry['hp_current'] == 3
    assert sentry['equipment']['weapons'][0]['instance_id'] == 'workshop-dagger'
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert snapshot.status_code == 200
    assert identity not in snapshot.text and 'color_spray_clock' not in snapshot.text
    if ending == 'encounter':
        module = await db_session.get(Module, session.module_id)
        await init_combat(session=session, initial_enemies=[{'monster_id': 'sentinel'}],
            characters=[caster], module=module, db=db_session)
        actual, = session.game_state['enemies']
        assert actual['id'] == identity and actual['conditions'] == ['blinded']
        assert actual['condition_durations']['blinded']['expires_on'] == 'world_time'
        assert world_tick(session) == 1
    else:
        await advance_exploration_interval(db_session, session, 'authored-spray-next-interval')
        assert world_tick(session) == 2
        module = await db_session.get(Module, session.module_id)
        await init_combat(session=session, initial_enemies=[{'monster_id': 'sentinel'}],
            characters=[caster], module=module, db=db_session)
        actual, = session.game_state['enemies']
        assert 'blinded' not in actual.get('conditions', []) and actual['hp_current'] == 3
