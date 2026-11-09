"""Ordinary spell HTTP/WS/snapshot records share the actual persisted log identity."""
from copy import deepcopy

import pytest

from models import SessionMember
from services.character_control_service import set_character_control
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_c208_poison_spray import poison_battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('is_player', [True, False])
async def test_prepare_result_replay_and_snapshot_share_log_identity(
        client, db_session, poison_battle, sample_user, combat_server_dice, monkeypatch, is_player):
    from api.combat import _shared

    session, caster, _, headers, body = poison_battle
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    caster.is_player = is_player
    set_character_control(session, caster, user_id=sample_user.id, policy='manual')
    db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id,
        character_id=caster.id, role='host'))
    await db_session.commit()
    events = []

    async def capture(_session, _combat, payload, _db):
        events.append(deepcopy(payload))

    monkeypatch.setattr(_shared, '_send_combat_payload', capture)
    combat_server_dice(d20=[20], damage=[4])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    prepare = prepared.json()
    assert prepare.get('log_id'), prepare
    assert (await client.post(url + '/spell-roll', headers=headers, json=body)).json() == prepare
    request = {'pending_spell_id': prepare['pending_spell_id']}
    confirmed = await client.post(url + '/spell-confirm', headers=headers, json=request)
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()
    assert result.get('log_id') and result['log_id'] != prepare['log_id']
    assert result['damage'] == 0
    assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    logs = {entry['id']: entry for entry in snapshot.json()['logs']}
    expected_role = 'player' if is_player else f'companion_{caster.name}'
    assert len(events) == 2
    for response, event in zip([prepare, result], events):
        saved = logs[response['log_id']]
        assert event['log_id'] == saved['id']
        assert event['log_role'] == response['log_role'] == saved['role'] == expected_role
        assert event['narration'] == response['narration'] == saved['content']
    assert len([entry for entry in logs.values() if entry['log_type'] == 'combat']) == 2
