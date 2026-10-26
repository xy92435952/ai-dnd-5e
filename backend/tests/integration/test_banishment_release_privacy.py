"""Release targets across private controllers and paths without save choices."""
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_banishment_ready_release import release_multi, answer, assert_public, BARDIC

pytestmark = pytest.mark.integration


def release_command(combat, caster, ward, other, prompt):
    return {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': ward.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'ready_spell_target_ids': [ward.id, other.id]}


@pytest.mark.parametrize('wait', [False, True])
@pytest.mark.parametrize('first_succeeds', [False, True])
async def test_multitarget_final_results_and_movement(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, wait, first_succeeds):
    _, caster, combat, headers, _, ward = shield_battle
    url, body, other, release = await release_multi(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    ward.class_resources = {'indomitable_remaining': 0}
    other.class_resources = {'indomitable_remaining': int(wait)}
    await db_session.commit()
    combat_server_dice(d20=[20 if first_succeeds else 2, 2])
    command = release_command(combat, caster, ward, other, release)
    result = await client.post(url+'/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    if wait:
        assert result.json()['pending_movement']
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][other.id]['pending_indomitable']
        result = await client.post(url+'/reaction', headers=headers, json=answer(combat, other, prompt, 'decline'))
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert_public(result.json())
    for obj in (combat, caster, ward, other): await db_session.refresh(obj)
    assert other.id not in combat.entity_positions
    if first_succeeds: assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    else: assert ward.id not in combat.entity_positions
    assert caster.spell_slots['5th'] == 1 and combat.turn_states[caster.id]['reaction_used']
    replay = await client.post(url+'/move', headers=headers, json=body)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    ready = replay.json()['ready_action_results'][-1]
    assert {row['target_id'] for row in ready['target_results']} == {ward.id, other.id}
    assert_public(replay.json())


async def test_multitarget_bardic_private_controllers_and_handoff(client, db_session, shield_battle,
        sample_user, combat_turn_intent, combat_server_dice, monkeypatch):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, body, other, release = await release_multi(client, db_session, shield_battle, monkeypatch, combat_turn_intent)
    await db_session.refresh(session)
    guests = [User(id=str(uuid4()), username=f'release-guest-{i}', password_hash='unused') for i in range(2)]
    db_session.add_all(guests)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow()))
    for guest, character in zip(guests, (ward, other)):
        character.user_id = guest.id
        character.class_resources = {'indomitable_remaining': 1, 'bardic_inspiration': {'die': 'd6', 'uses_remaining': 1}}
        set_character_control(session, character, user_id=guest.id)
        db_session.add(SessionMember(session_id=session.id, user_id=guest.id, character_id=character.id,
            role='player', last_seen_at=datetime.utcnow()))
    await db_session.commit()
    headers = [{'Authorization': f'Bearer {create_token(g.id, g.username)}'} for g in guests]
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, *(g.id for g in guests)]))
    combat_server_dice(d20=[2, 12], damage=[2, 4])
    result = await client.post(url+'/reaction', headers=host, json=release_command(combat, caster, ward, other, release))
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    assert BARDIC not in str(result.json())
    prompt = (await client.get(url, headers=headers[0])).json()['turn_states'][ward.id][BARDIC]
    command = answer(combat, ward, prompt, 'bardic_spell_save')
    assert (await client.post(url+'/reaction', headers=host, json=command)).status_code == 403
    assert (await client.post(url+'/reaction', headers=headers[1], json=command)).status_code == 403
    for viewer in (host, headers[1]): assert BARDIC not in str((await client.get(url, headers=viewer)).json())
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events
    for uid, event in events:
        assert_public(event)
        if uid != guests[0].id: assert BARDIC not in str(event) and '吟游激励d6' not in str(event)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=headers[0], json=command)).status_code == 403
    result = await client.post(url+'/reaction', headers=host, json=command)
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    prompt = (await client.get(url, headers=host)).json()['turn_states'][ward.id]['pending_indomitable']
    result = await client.post(url+'/reaction', headers=host, json=answer(combat, ward, prompt, 'decline'))
    assert result.status_code == 200 and result.json()['pending_movement'], result.text
    prompt = (await client.get(url, headers=headers[1])).json()['turn_states'][other.id][BARDIC]
    last = answer(combat, other, prompt, 'bardic_spell_save')
    assert (await client.post(url+'/reaction', headers=host, json=last)).status_code == 403
    result = await client.post(url+'/reaction', headers=headers[1], json=last)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert_public(result.json())
    for obj in (combat, ward, other, caster): await db_session.refresh(obj)
    assert ward.id not in combat.entity_positions and other.id in combat.entity_positions
    assert ward.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert other.class_resources['bardic_inspiration']['uses_remaining'] == 0
    assert caster.spell_slots['5th'] == 1
    assert (await client.post(url+'/reaction', headers=headers[1], json=last)).json() == result.json()
