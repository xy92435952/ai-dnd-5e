"""The real Mage Armor command can be interrupted only in trusted geometry."""
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException

from api.auth import create_token
from models import Character, SessionMember, User
from services import state_revision_service
from services.character_control_service import set_character_control
from services.exploration_counter_context import budget
from services.long_casting_clock_service import world_tick
from tests.integration.test_exploration_trap_attack_disarm_absorb_receipts_213 import (
    ENEMY, prepare_counter, setup_wizard,
)
from tests.integration.test_mending_targets import companion, scene


pytestmark = pytest.mark.integration


async def armor_intent(client, caster, headers):
    base = f'/characters/{caster.id}'
    response = await client.get(base, headers=headers)
    assert response.status_code == 200, response.text
    context = response.json()['command_context']
    intent = {key: context.get(key) for key in ('combat_id', 'expected_turn_token', 'expected_session_revision')}
    intent.update(request_id=str(uuid4()), operation='cast', target_id=caster.id, spell_level=1)
    return f'{base}/mage-armor', intent


@pytest.mark.parametrize('trusted_geometry', [True, False], ids=['visible', 'no-trusted-position'])
async def test_exploration_mage_armor_obeys_visible_counterspell(
        client, db_session, sample_session, sample_character, sample_user, trusted_geometry):
    session, caster = sample_session, sample_character
    setup_wizard(caster, ['Mage Armor'])
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    prepare_counter(session)
    if trusted_geometry:
        scene(session, caster, {ENEMY: {'x': 6, 'y': 5}})
    await db_session.commit()
    start_tick = world_tick(session)

    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    command_path, intent = await armor_intent(client, caster, headers)
    started = await client.post(command_path, headers=headers, json=intent)
    assert started.status_code == 200, started.text
    repeated = await client.post(command_path, headers=headers, json=intent)
    assert repeated.status_code == 200 and repeated.json() == started.json(), repeated.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1}
    assert world_tick(session) == start_tick + 1
    assert ('mage_armor' in caster.conditions) is not trusted_geometry
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0 if trusted_geometry else 1}


@pytest.mark.parametrize('reply,force_failure', [
    ('counterspell', False), ('decline', False), ('counterspell', True),
], ids=['fourth-slot', 'decline', 'commit-retry'])
async def test_authorized_guest_controls_paid_mage_armor_window(
        client, db_session, sample_session, sample_character, sample_user, monkeypatch, reply, force_failure):
    session, caster = sample_session, sample_character
    setup_wizard(caster, ['Mage Armor'])
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    guest = User(id=str(uuid4()), username=f'armor-guest-{uuid4().hex[:8]}', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    reactor = await companion(db_session, session, caster)
    setup_wizard(reactor, ['Counterspell'])
    reactor.is_player, reactor.user_id = True, guest.id
    reactor.spell_slots = {'3rd': 1, '4th': 1}
    session.is_multiplayer, session.host_user_id, session.room_code = True, sample_user.id, 'AR316Q'
    session.game_state = {**session.game_state, 'companion_ids': [reactor.id],
        'multiplayer': {'game_started': True, 'current_speaker_user_id': sample_user.id}}
    set_character_control(session, reactor, user_id=guest.id)
    seen = datetime.now(UTC).replace(tzinfo=None)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id, role='host', last_seen_at=seen),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=reactor.id, role='player', last_seen_at=seen),
    ])
    scene(session, caster, {reactor.id: {'x': 6, 'y': 5}})
    await db_session.commit()
    start_tick = world_tick(session)

    host_headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    command_path, intent = await armor_intent(client, caster, host_headers)
    scene_path = f'/game/sessions/{session.id}'
    response = await client.post(command_path, headers=host_headers, json=intent)
    assert response.status_code == 200, response.text
    waited = response.json()
    assert waited['pending_counterspell'] and waited['elapsed_seconds'] == 0
    assert not waited.get('exploration_reaction_prompt')
    await db_session.refresh(caster)
    await db_session.refresh(session)
    assert 'mage_armor' not in caster.conditions and caster.spell_slots == {'1st': 1}
    assert world_tick(session) == start_tick
    repeated_wait = await client.post(command_path, headers=host_headers, json=intent)
    assert repeated_wait.status_code == 200 and repeated_wait.json() == waited

    host = await client.get(scene_path, headers=host_headers)
    observer = await client.get(scene_path, headers=guest_headers)
    assert host.status_code == observer.status_code == 200, (host.text, observer.text)
    assert not host.json()['game_state'].get('pending_exploration_reaction')
    prompt = observer.json()['game_state']['pending_exploration_reaction']
    assert prompt['type'] == 'counterspell' and prompt['caster_id'] == caster.id
    assert prompt['reactor_character_id'] == reactor.id
    assert {option['spell_slot_level'] for option in prompt['options']} == {3, 4}
    assert prompt['id'] not in host.text and prompt['id'] not in response.text
    reaction = {'prompt_id': prompt['id'], 'character_id': reactor.id, 'reaction_type': reply}
    if reply == 'counterspell':
        reaction['spell_slot_level'] = 4
    denied = await client.post(f'{scene_path}/exploration-reaction', headers=host_headers, json=reaction)
    assert denied.status_code == 403, denied.text
    if force_failure:
        await db_session.refresh(session)
        saved_pending = deepcopy(session.game_state)

        async def fail_before_commit(db, current_session, **changes):
            charged = await db.get(Character, reaction['character_id'])
            assert charged.spell_slots == {'3rd': 1, '4th': 0}
            assert world_tick(current_session) == start_tick + 1
            raise HTTPException(503, 'test Mage Armor settlement commit interruption')

        with monkeypatch.context() as fault:
            fault.setattr(state_revision_service, 'commit_revisioned', fail_before_commit)
            failed = await client.post(f'{scene_path}/exploration-reaction', headers=guest_headers, json=reaction)
            assert failed.status_code == 503, failed.text
        await db_session.rollback()
        for actor in (session, caster, reactor):
            await db_session.refresh(actor)
        assert session.game_state == saved_pending and world_tick(session) == start_tick
        assert reactor.id not in budget(session).used and reactor.spell_slots == {'3rd': 1, '4th': 1}
        assert caster.spell_slots == {'1st': 1} and 'mage_armor' not in caster.conditions
        still_waiting = await client.get(scene_path, headers=guest_headers)
        assert still_waiting.status_code == 200
        assert still_waiting.json()['game_state']['pending_exploration_reaction'] == prompt
        replay = await client.post(command_path, headers=host_headers, json=intent)
        assert replay.status_code == 200 and replay.json() == waited

    joined = await client.post(f'{scene_path}/exploration-reaction', headers=guest_headers, json=reaction)
    assert joined.status_code == 200, joined.text
    repeat_join = await client.post(f'{scene_path}/exploration-reaction', headers=guest_headers, json=reaction)
    assert repeat_join.status_code == 200 and repeat_join.json() == joined.json()

    terminal = await client.post(command_path, headers=host_headers, json=intent)
    assert terminal.status_code == 200, terminal.text
    final = terminal.json()
    assert not final['pending_counterspell'] and final['elapsed_seconds'] == 6
    assert final['counterspell_outcome'] == ('countered' if reply == 'counterspell' else 'resolved')
    latest = await client.get(scene_path, headers=guest_headers)
    assert latest.status_code == 200 and not latest.json()['game_state'].get('pending_exploration_reaction')
    for actor in (session, caster, reactor):
        await db_session.refresh(actor)
    assert world_tick(session) == start_tick + 1 and caster.spell_slots == {'1st': 1}
    assert ('mage_armor' in caster.conditions) is (reply == 'decline')
    assert reactor.spell_slots == {'3rd': 1, '4th': 0 if reply == 'counterspell' else 1}
