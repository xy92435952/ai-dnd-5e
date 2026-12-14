import json
from uuid import uuid4

from sqlalchemy import select

from api.auth import create_token
from models import CombatState, GameLog, PlaytestFeedback, Session
from tests.integration.test_passive_whispers_api import room  # noqa: F401

PATH = '/feedback/reports'


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


async def test_viewer_snapshot_and_receipts(client, db_session, room):
    session, host, actor, guest, _ = room
    host_only = {'scope': 'private', 'visible_to_user_ids': [host.id]}
    session.game_state = {**session.game_state, 'last_turn': {
        'last_actor_user_id': host.id, 'visibility': {'scope': 'party'},
        'needs_check': {'required': True, 'check_id': 'pending', 'context': 'private check', 'ability': 'wis'},
    }}
    session.combat_active = True
    session.combat_revision = 12
    session.session_revision = 20
    db_session.add(CombatState(session_id=session.id, round_number=4, turn_order=[
        {'character_id': actor.id, 'name': actor.name, 'hidden_strategy': 'unseen'}]))
    logs = [GameLog(session_id=session.id, role='dm', content=f'visible-{i}') for i in range(8)]
    private = GameLog(session_id=session.id, role='whisper', content='secret whisper', visibility=host_only)
    hidden = GameLog(session_id=session.id, role='dm', content='secret truth', visibility={'scope': 'dm'})
    other = Session(user_id=host.id, module_id=session.module_id, save_name='Other table')
    db_session.add(other)
    await db_session.flush()
    foreign = GameLog(session_id=other.id, role='dm', content='other table')
    db_session.add_all([*logs, private, hidden, foreign])
    await db_session.commit()
    data = {'session_id': session.id, 'category': 'dm_ruling', 'comment': '  这个判罚有疑问  ',
            'client_context': {'surface': 'adventure', 'viewport_width': 390}}
    assert (await client.post(PATH, json=data)).status_code == 401
    stranger = {'Authorization': f'Bearer {create_token(str(uuid4()), "outsider")}'}
    assert (await client.post(PATH, json=data, headers=stranger)).status_code == 403
    assert (await client.get(PATH + '/mine', params={'session_id': session.id}, headers=stranger)).status_code == 403
    errors = [await client.post(PATH, json={**data, 'target_log_id': key}, headers=auth(guest))
              for key in (private.id, hidden.id, foreign.id, str(uuid4()))]
    assert all(response.status_code == 404 and response.json() == errors[0].json() for response in errors)
    response = await client.post(PATH, json={**data, 'target_log_id': logs[0].id}, headers=auth(guest))
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt['comment'] == data['comment'].strip() and receipt['captured_log_count'] == 6
    assert (receipt['session_revision'], receipt['combat_revision']) == (20, 12)
    assert 'server_snapshot' not in receipt and 'client_context' not in receipt
    snapshot = (await db_session.get(PlaytestFeedback, receipt['id'])).server_snapshot
    assert [log['id'] for log in snapshot['logs']] == [logs[0].id, *(log.id for log in logs[-5:])]
    assert snapshot['combat']['round_number'] == 4 and snapshot['combat']['actor']['character_id'] == actor.id
    assert not any(word in json.dumps(snapshot) for word in ('private check', 'secret', 'unseen'))
    assert (await client.get(PATH + '/mine', headers=auth(host))).json() == []
    assert (await client.get(PATH + '/mine', headers=auth(guest))).json() == [receipt]
    own = await client.post(PATH, json={**data, 'target_log_id': private.id}, headers=auth(host))
    assert own.status_code == 200 and own.json()['captured_log_count'] == 5
    snapshot = (await db_session.get(PlaytestFeedback, own.json()['id'])).server_snapshot
    assert snapshot['pending_check']['ability'] == 'wis' and 'secret whisper' in json.dumps(snapshot)
    await db_session.refresh(session)
    assert (session.session_revision, session.combat_revision) == (20, 12)
    assert session.game_state['last_turn']['needs_check']['check_id'] == 'pending'
    assert len((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all()) == 10


async def test_feedback_validation_and_no_session(client, sample_user):
    data = {'category': 'praise', 'comment': '精彩！'}
    for patch in ({'comment': '  '}, {'comment': 'a' * 2001}, {'category': 'invalid'},
                  {'target_log_id': 'foreign'}, {'server_snapshot': {}}, {'client_context': {'token': 'secret'}},
                  {'client_context': {'route': '/play?token=hidden'}}):
        assert (await client.post(PATH, json={**data, **patch}, headers=auth(sample_user))).status_code == 422
    response = await client.post(PATH, json=data, headers=auth(sample_user))
    assert response.status_code == 200 and response.json()['captured_log_count'] == 0
    assert (await client.get(PATH + '/mine?limit=51', headers=auth(sample_user))).status_code == 422
