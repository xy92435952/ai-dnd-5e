import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import flag_modified

from api.auth import create_token
from models import Character, GameLog, SessionMember, User
from services.character_control_service import set_character_control
from services.langgraph_client import langgraph_client
from services.location_graph_service import build_location_graph_from_module
from services.ws_manager import ws_manager

pytestmark = pytest.mark.integration
SECRET = 'The eyes in the mural follow the sun.'
AUTHORED = 'A second seam runs under the frame.'


def auth(user):
    return {'Authorization': f'Bearer {create_token(str(user.id), user.username)}'}


def stub_dm(monkeypatch, candidates):
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The party examines the mural.',
        'needs_check': {'required': False}, 'state_delta': {}, 'skill_whispers': candidates,
    })})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    return dm


async def count_whispers(db, session):
    return await db.scalar(select(func.count()).select_from(GameLog)
        .where(GameLog.session_id == session.id, GameLog.role == 'whisper'))


async def test_solo_scene_whisper_and_exact_replay(
        client, db_session, sample_session, sample_user, sample_character, sample_module, monkeypatch):
    sample_module.parsed_content = {'scenes': [
        {'id': 'mural', 'name': 'Mural', 'passive_whispers': [
            {'id': 'seam', 'skill': 'perception', 'dc': 13, 'content': AUTHORED},
            {'id': 'too-hard', 'skill': 'arcana', 'dc': 25, 'content': 'Impossible clue'},
        ]},
        {'id': 'other', 'name': 'Other', 'passive_whispers': [
            {'skill': 'perception', 'dc': 8, 'content': 'Different scene'},
        ]},
    ]}
    flag_modified(sample_module, 'parsed_content')
    sample_session.game_state = {**sample_session.game_state,
        'location_graph': build_location_graph_from_module(sample_module.parsed_content)}
    flag_modified(sample_session, 'game_state')
    await db_session.commit()
    dm = stub_dm(monkeypatch, [{'skill': 'perception', 'dc': 13, 'content': SECRET},
                               {'skill': 'arcana', 'dc': 25, 'content': 'Unseen rumor'}])
    headers = auth(sample_user)
    body = {'session_id': sample_session.id, 'character_id': sample_character.id,
            'action_text': 'Examine the mural.', 'idempotency_key': str(uuid4())}
    response = await client.post('/game/action', headers=headers, json=body)
    assert response.status_code == 200, response.text
    rows = response.json()['skill_whispers']
    assert [row['content'] for row in rows] == [SECRET, AUTHORED]
    for row in rows:
        assert row['visibility'] == {'scope': 'party', 'character_ids': [sample_character.id]}
        assert row['dice_result']['passive_score'] == 13
        assert row['dice_result']['shared'] is True
        assert 'dc' not in row['dice_result']
    replay = await client.post('/game/action', headers=headers, json=body)
    assert replay.json() == response.json()
    assert dm.await_count == 1 and await count_whispers(db_session, sample_session) == 2
    detail = (await client.get(f'/game/sessions/{sample_session.id}', headers=headers)).json()
    assert detail['skill_whispers'] == rows
    assert 'triggered_scene_whispers' not in detail['game_state']
    assert all(text not in json.dumps(detail) for text in ('Impossible clue', 'Unseen rumor', 'Different scene'))

    stub_dm(monkeypatch, [])
    later = await client.post('/game/action', headers=headers, json={**body, 'idempotency_key': str(uuid4())})
    assert later.status_code == 200 and later.json()['skill_whispers'] == []
    assert await count_whispers(db_session, sample_session) == 2


@pytest.fixture
async def room(db_session, sample_session, sample_user, sample_character):
    guest = User(id=str(uuid4()), username='whisper-guest', password_hash='test-only')
    db_session.add(guest)
    await db_session.flush()
    seeker = Character(id=str(uuid4()), user_id=guest.id, session_id=sample_session.id, is_player=True,
        name='Guest Scholar', race='Human', char_class='Wizard', level=1,
        ability_scores={'wis': 8, 'int': 18}, proficient_skills=['奥秘'], hp_current=8, derived={'hp_max': 8})
    db_session.add(seeker)
    await db_session.flush()
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    sample_session.room_code = 'WHSP'
    sample_session.game_state = {**sample_session.game_state,
        'companion_ids': [seeker.id],
        'multiplayer': {'current_speaker_user_id': sample_user.id, 'game_started': True}}
    flag_modified(sample_session, 'game_state')
    db_session.add_all([
        SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=sample_character.id, role='host'),
        SessionMember(session_id=sample_session.id, user_id=guest.id, character_id=seeker.id, role='player'),
    ])
    set_character_control(sample_session, sample_character, user_id=sample_user.id)
    set_character_control(sample_session, seeker, user_id=guest.id)
    await db_session.commit()
    return sample_session, sample_user, sample_character, guest, seeker


async def test_multiplayer_action_replay_projection_and_share(
        client, db_session, room, monkeypatch):
    session, host, hero, guest, scholar = room
    notify = AsyncMock(return_value=True)
    broadcast = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', notify)
    monkeypatch.setattr(ws_manager, 'broadcast', broadcast)
    # Each scene clue is delivered only to the party member whose own skill passes.
    dm = stub_dm(monkeypatch, [{'skill': 'perception', 'dc': 13, 'content': SECRET},
                               {'skill': 'arcana', 'dc': 16, 'content': 'Only the scholar reads the seal.'}])
    empty = GameLog(session_id=session.id, role='dm', log_type='narrative', content='Private with no viewer.',
                    visibility={'scope': 'private', 'visible_to_user_ids': []})
    db_session.add(empty)
    await db_session.commit()

    # The known public sync intent bypasses the multiplayer table planning model;
    # the ordinary action route still performs ownership, settlement and receipts.
    from api.game_routes import actions
    monkeypatch.setattr(actions, 'is_stage8_public_combat_sync_action', lambda _: True)
    payload = {'session_id': session.id, 'character_id': hero.id,
               'action_text': 'Inspect the mural.', 'idempotency_key': str(uuid4())}
    response = await client.post('/game/action', headers=auth(host), json=payload)
    assert response.status_code == 200, response.text
    host_row, = response.json()['skill_whispers']
    assert host_row['content'] == SECRET
    assert host_row['visibility'] == {'scope': 'private', 'visible_to_user_ids': [host.id], 'character_ids': [hero.id]}
    assert not host_row['dice_result']['shared'] and 'dc' not in host_row['dice_result']
    await db_session.refresh(session)
    settlement_revision = session.session_revision
    replay = await client.post('/game/action', headers=auth(host), json=payload)
    assert replay.json() == response.json() and dm.await_count == 1
    unauthorized = await client.post('/game/action', headers=auth(guest), json=payload)
    assert unauthorized.status_code in {403, 409} and SECRET not in unauthorized.text

    detail_path = f'/game/sessions/{session.id}'
    details = {user.id: (await client.get(detail_path, headers=auth(user))).json() for user in (host, guest)}
    assert details[host.id]['skill_whispers'] == [host_row]
    guest_row, = details[guest.id]['skill_whispers']
    assert guest_row['dice_result']['character_id'] == scholar.id
    assert guest_row['content'] not in json.dumps(details[host.id])
    assert SECRET not in json.dumps(details[guest.id])
    assert all('Private with no viewer.' not in json.dumps(detail) for detail in details.values())
    directed = [call.args for call in notify.await_args_list if getattr(call.args[-1], 'reason', '') == 'skill_whisper']
    assert len(directed) == 1 and directed[0][:2] == (session.id, guest.id)
    assert directed[0][2].session_revision == settlement_revision
    assert guest_row['content'] not in directed[0][2].model_dump_json()

    from services import llm
    journal_model = AsyncMock(side_effect=lambda messages: SimpleNamespace(content=messages[-1].content))
    monkeypatch.setattr(llm, 'get_llm', lambda **kwargs: SimpleNamespace(ainvoke=journal_model))
    journal = await client.post(f'{detail_path}/journal', headers=auth(host))
    assert journal.status_code == 200 and SECRET not in journal.json()['journal']
    persisted = (await client.get(detail_path, headers=auth(guest))).json()
    assert SECRET not in json.dumps(persisted)

    share = f'{detail_path}/whispers/{host_row["id"]}/share'
    before = details[host.id]['session_revision']
    forbidden = await client.post(share, headers=auth(guest))
    assert forbidden.status_code == 403 and SECRET not in forbidden.text
    assert (await client.post(f'{detail_path}/whispers/{empty.id}/share', headers=auth(host))).status_code == 404
    assert (await client.post(f'{detail_path}/whispers/missing/share', headers=auth(host))).status_code == 404
    published = await client.post(share, headers=auth(host))
    assert published.status_code == 200, published.text
    result = published.json()
    assert result['session_revision'] == before + 1
    assert result['log']['visibility'] == {'scope': 'party', 'character_ids': [hero.id],
        'shared_by_user_id': host.id, 'shared_from_user_ids': [host.id]}
    assert result['log']['dice_result']['shared_by_user_id'] == host.id
    assert result['log']['dice_result']['shared'] is True
    assert (await client.post(share, headers=auth(host))).json() == result
    assert (await client.post(share, headers=auth(guest))).status_code == 403
    fresh = (await client.get(detail_path, headers=auth(guest))).json()
    assert result['log'] in fresh['skill_whispers']
    assert any(row['id'] == host_row['id'] for row in fresh['logs'])
    assert fresh['session_revision'] == result['session_revision']
    updates = [call.args[-1] for call in broadcast.await_args_list
               if isinstance(call.args[-1], dict) and call.args[-1].get('reason') == 'skill_whisper_shared']
    assert len(updates) == 1 and updates[0]['session_revision'] == result['session_revision']
    journal = await client.post(f'{detail_path}/journal', headers=auth(guest))
    assert journal.status_code == 200 and SECRET in journal.json()['journal']
    assert guest_row['content'] not in journal.json()['journal']
    assert await count_whispers(db_session, session) == 2
