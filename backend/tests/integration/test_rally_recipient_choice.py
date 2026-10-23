import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from tests.integration.test_battle_master_rally import rally_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def offer(client, db, battle, previous=10):
    session, _, ally, combat, headers, body, _ = battle
    set_character_control(session, ally, user_id=session.user_id)
    ally.class_resources = {'temporary_hp': previous, 'temporary_hp_source': 'armor_of_agathys',
        'armor_of_agathys_damage': 10}
    ally.condition_durations = {'armor_of_agathys': {'remaining_rounds': 7}}
    combat.turn_states = {**combat.turn_states, ally.id: {'reaction_used': True}}
    await db.commit()
    result = await client.post(f'/game/combat/{session.id}/maneuver', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['pending_maneuver'], result.text
    prompt = result.json()['reaction_prompt']
    return {'character_id': ally.id, 'target_id': body['character_id'], 'combat_id': combat.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'rally_replace'}


@pytest.mark.parametrize('previous', [3, 8, 12])
@pytest.mark.parametrize('replace', [False, True])
async def test_recipient_can_keep_or_replace_any_pool_once(client, db_session, rally_battle, previous, replace):
    session, hero, ally, combat, headers, body, calls = rally_battle
    request = await offer(client, db_session, rally_battle, previous)
    url = f'/game/combat/{session.id}'
    await db_session.refresh(ally)
    assert ally.class_resources['temporary_hp'] == previous
    snap = (await client.get(url, headers=headers)).json()
    assert snap['reaction_pending']
    assert snap['turn_states'][ally.id]['pending_rally_choice']['new_temporary_hp'] == 8
    assert 'pending_rally_resolution' not in snap['turn_states'][ally.id]
    assert (await client.post(url + '/maneuver', headers=headers,
        json={**body, 'request_id': str(uuid4())})).status_code == 409
    request['reaction_type'] = 'rally_replace' if replace else 'decline'
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    await db_session.refresh(ally)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert ally.class_resources['temporary_hp'] == (8 if replace else previous)
    assert ally.class_resources['temporary_hp_source'] == ('rally' if replace else 'armor_of_agathys')
    assert ('armor_of_agathys_damage' in ally.class_resources) is (not replace)
    assert ('armor_of_agathys' in (ally.condition_durations or {})) is (not replace)
    assert combat.turn_states[ally.id]['reaction_used'] is True
    assert hero.class_resources['superiority_dice_remaining'] == 3 and calls == [8]
    original = (await client.post(url + '/maneuver', headers=headers, json=body)).json()
    assert not original['pending_maneuver'] and original['reaction_prompt'] is None
    assert original['target_state']['temporary_hp_after'] == (8 if replace else previous)
    session.combat_active = False
    await db_session.delete(combat)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == responses[0].json()


@pytest.mark.parametrize('after', [False, True])
async def test_recipient_choice_commit_fault_recovers_without_reroll(client, db_session, rally_battle, monkeypatch, after):
    from services import combat_rally_choice_service as choices
    session, hero, ally, combat, headers, _, calls = rally_battle
    request = await offer(client, db_session, rally_battle)
    original = choices.commit_revisioned
    async def fault(db, session, **kw):
        if after: await original(db, session, **kw)
        raise RuntimeError('rally choice fault')
    monkeypatch.setattr(choices, 'commit_revisioned', fault)
    url = f'/game/combat/{session.id}/reaction'
    with pytest.raises(RuntimeError, match='rally choice fault'):
        await client.post(url, headers=headers, json=request)
    monkeypatch.setattr(choices, 'commit_revisioned', original)
    await db_session.refresh(ally)
    assert ally.class_resources['temporary_hp'] == (8 if after else 10)
    restored = await client.post(url, headers=headers, json=request)
    assert restored.status_code == 200, restored.text
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 3 and calls == [8]


async def test_choice_moves_to_current_controller_and_rejects_foreign_or_tampered_requests(client, db_session, rally_battle):
    session, hero, ally, combat, headers, body, calls = rally_battle
    request = await offer(client, db_session, rally_battle)
    guest = User(id=str(uuid4()), username='rally-recipient', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, character_id=hero.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=ally.id, role='player')])
    set_character_control(session, ally, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/combat/{session.id}'
    snap = (await client.get(url, headers=headers)).json()
    assert 'pending_rally_choice' not in snap['turn_states'][ally.id]
    assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    for patch in [{'pending_reaction_id': 'stale'}, {'combat_id': 'foreign'}, {'target_id': ally.id}, {'reaction_type': 'parry'}]:
        assert (await client.post(url + '/reaction', headers=guest_headers, json={**request, **patch})).status_code == 409
    snap = (await client.get(url, headers=guest_headers)).json()
    assert snap['turn_states'][ally.id]['pending_rally_choice']['pending_reaction_id'] == request['pending_reaction_id']
    assert (await client.post(url + '/reaction', headers=guest_headers, json=request)).status_code == 200
    assert (await client.post(url + '/reaction', headers=headers, json=request)).status_code == 403
    assert (await client.post(url + '/maneuver', headers=guest_headers, json=body)).status_code == 403
    assert calls == [8]
