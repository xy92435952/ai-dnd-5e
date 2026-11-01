"""Completed exploration receipts project only their own live choice chain."""
import asyncio
import json
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.langgraph_client import langgraph_client
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.character_control_service import set_character_control
from services.exploration_reaction_service import pending_exploration_reaction, persist_pending_exploration_reaction
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_long_casting_clock import companion

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, monkeypatch, dice, *, feather=False, check=False, coordinated=False):
    actor, session, auth = fixture
    actor.char_class, actor.level = 'Fighter', 13
    actor.class_resources = {'indomitable_remaining': 2}
    actor.hp_current = 30
    if feather:
        peer = await companion(db, session, actor)
        peer.known_spells = peer.prepared_spells = ['Feather Fall']
        peer.spell_slots = {'1st': 2}
        peer.equipment = {'gear': ['Small Feather']}
        set_character_control(session, peer, user_id=session.user_id)
    if coordinated:
        from tests.integration.test_exploration_activity_continuation import peer_cast
        await peer_cast(db, session, actor)
    await db.commit()
    trap = {'id': 'receipt-trap', 'name': '坠落机关' if feather else '毒针', 'save_ability': 'dex', 'save_dc': 30,
            'damage_dice': '1d4', 'damage_type': 'fall' if feather else 'piercing', 'half_on_save': False,
            **({'conditions_on_fail': ['stunned']} if check else {}),
            **({'fall_distance_ft': 20} if feather else {})}
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': '调查结果已保存，等待原选择。', 'needs_check': {'required': False},
        'state_delta': {'time_cost_minutes': 2 if coordinated else 0,
                        'trap_triggers': [{'target_id': actor.id, 'trap': trap}]}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    dice(d20=[1], damage=[3])
    body = {'session_id': session.id, 'character_id': actor.id, 'action_text': '调查机关。', 'idempotency_key': str(uuid4())}
    if check:
        from services.adjudication_service import register_pending_check, store_check_result
        record = register_pending_check(session, {'required': True, 'check_type': '调查', 'dc': 12},
            character_id=actor.id, user_id=session.user_id, action_text=body['action_text'])
        store_check_result(session, record, {'d20': 17, 'total': 18, 'success': True, 'dc': 12, 'modifier': 1, 'skill': '调查'})
        body.update(resolution_id=record.id, action_source='system_action')
        await db.commit()
    first = await client.post('/game/action', headers=auth, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['pending_activity'] if coordinated else first.json()['exploration_reaction_prompt']
    await db.refresh(session)
    return body, first.json(), dm


def choice(prompt):
    return {'prompt_id': prompt['id'], 'character_id': prompt['reactor_character_id'], 'reaction_type': 'decline'}


async def test_completed_child_hides_prompt_in_root_receipt_without_mutating_history(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    done = await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))
    assert done.status_code == 200 and done.json()['exploration_reaction_prompt'] is None, done.text
    await db_session.refresh(session); await db_session.refresh(actor)
    saved = deepcopy(session.game_state)
    repeated = await asyncio.gather(*(client.post('/game/action', headers=auth, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in repeated)
    assert repeated[0].json() == repeated[1].json()
    assert repeated[0].json()['exploration_reaction_prompt'] is None
    assert repeated[0].json()['narrative'] == first['narrative']
    await db_session.refresh(session); await db_session.refresh(actor)
    assert session.game_state == saved and actor.hp_current == 27
    assert actor.class_resources['indomitable_remaining'] == 2
    dm.assert_awaited_once()


async def test_root_uses_live_peer_controller_without_persisting_during_replay(client, db_session, observer, monkeypatch, combat_server_dice):
    from api.auth import create_token
    from models import Character, User, SessionMember
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, feather=True)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    first_choice = choice(first['exploration_reaction_prompt'])
    next_response = await client.post(url, headers=auth, json=first_choice)
    assert next_response.status_code == 200, next_response.text
    next_prompt = next_response.json()['exploration_reaction_prompt']
    await db_session.refresh(session)
    peer = await db_session.get(Character, next_prompt['reactor_character_id'])
    guest = User(id=str(uuid4()), username='peer-receipt-guest', password_hash='unused')
    db_session.add(guest); await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, character_id=actor.id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=peer.id, role='player')])
    set_character_control(session, actor, user_id=session.user_id)
    set_character_control(session, peer, user_id=guest.id)
    await db_session.commit()
    before = deepcopy(session.game_state)
    assert pending_exploration_reaction(session)['reactor_user_id'] == session.user_id
    root = await client.post('/game/action', headers=auth, json=body)
    assert root.status_code == 200 and root.json()['exploration_reaction_prompt'] is None, root.text
    await db_session.refresh(session)
    assert session.game_state == before
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=guest_auth)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['game_state']['pending_exploration_reaction']['id'] == next_prompt['id']
    assert (await client.post(url, headers=auth, json=choice(next_prompt))).status_code == 403
    done = await client.post(url, headers=guest_auth, json=choice(next_prompt))
    assert done.status_code == 200 and done.json()['exploration_reaction_prompt'] is None, done.text
    assert (await client.post('/game/action', headers=auth, json=body)).json()['exploration_reaction_prompt'] is None
    await db_session.refresh(actor); await db_session.refresh(peer)
    assert actor.hp_current == 27 and peer.spell_slots == {'1st': 2}
    dm.assert_awaited_once()


async def test_completed_ai_receipt_does_not_resurrect_old_prompt(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    # A completed old takeover may contain a now-resolved private choice.
    # Exercise that persisted compatibility path through the real endpoint.
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    done = await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))
    assert done.status_code == 200, done.text
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=None)
    state = read_gameplay_state(session)
    key = str(uuid4())
    state.adjudication.takeovers[key] = {'user_id': session.user_id, 'character_id': actor.id,
        'phase': 'completed', 'response': first}
    write_gameplay_state(session, state)
    await db_session.commit()
    saved = deepcopy(session.game_state)
    replay = await client.post(f'/game/sessions/{session.id}/ai-takeover', headers=auth,
                              json={'character_id': actor.id, 'request_id': key})
    assert replay.status_code == 200 and replay.json()['exploration_reaction_prompt'] is None, replay.text
    await db_session.refresh(session); await db_session.refresh(actor)
    assert session.game_state == saved and actor.hp_current == 27
    dm.assert_awaited_once()


async def test_completed_check_continuation_recovers_after_its_consequence_incapacitates_actor(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, check=True)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    done = await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))
    assert done.status_code == 200, done.text
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 27 and 'stunned' in actor.conditions
    before = deepcopy(session.game_state)
    replay = await client.post('/game/action', headers=auth, json=body)
    assert replay.status_code == 200 and replay.json()['exploration_reaction_prompt'] is None, replay.text
    assert replay.json()['narrative'] == first['narrative']
    await db_session.refresh(session)
    assert session.game_state == before
    assert read_gameplay_state(session).adjudication.checks[body['resolution_id']].result['d20'] == 17
    dm.assert_awaited_once()


async def test_timed_narrative_receipt_projects_completed_child_without_advancing_time(client, db_session, observer, monkeypatch, combat_server_dice):
    from models import Character
    from tests.integration.test_long_casting_actions import command, request, probe
    from services.long_casting_clock_service import world_tick
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, coordinated=True)
    activity_id = first['pending_activity']['id']
    cast = next(row for row in read_gameplay_state(session).adjudication.long_castings.values() if row.phase == 'ready')
    peer = await db_session.get(Character, cast.caster_id)
    await command(db_session, session, request(session, peer, cast), resolve=probe)
    url = f'/characters/{actor.id}/narrative-activity'
    finished = await client.post(url, headers=auth, json={'activity_id': activity_id})
    assert finished.status_code == 200 and finished.json()['exploration_reaction_prompt'], finished.text
    reaction_url = f'/game/sessions/{session.id}/exploration-reaction'
    done = await client.post(reaction_url, headers=auth, json=choice(finished.json()['exploration_reaction_prompt']))
    assert done.status_code == 200, done.text
    await db_session.refresh(session); await db_session.refresh(actor)
    before, tick = deepcopy(session.game_state), world_tick(session)
    for path, payload in [(url, {'activity_id': activity_id}), ('/game/action', body)]:
        replay = await client.post(path, headers=auth, json=payload)
        assert replay.status_code == 200 and replay.json()['exploration_reaction_prompt'] is None, replay.text
    await db_session.refresh(session); await db_session.refresh(actor)
    assert session.game_state == before and world_tick(session) == tick and actor.hp_current == 27
    dm.assert_awaited_once()


@pytest.mark.parametrize('legacy', [False, True])
async def test_transferred_actor_cannot_replay_private_old_action(client, db_session, observer, monkeypatch, combat_server_dice, legacy):
    from api.auth import create_token
    from models import User, SessionMember
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    assert first['actor_character_id'] == actor.id
    guest = User(id=str(uuid4()), username='receipt-guest', password_hash='unused')
    db_session.add(guest); await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player')])
    set_character_control(session, actor, user_id=guest.id)
    if legacy:
        state = deepcopy(session.game_state)
        state['action_idempotency'][body['idempotency_key']]['response'].pop('actor_character_id')
        session.game_state = state
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post('/game/action', headers=auth, json=body)).status_code == 403
    url = f'/game/sessions/{session.id}/exploration-reaction'
    assert (await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))).status_code == 403
    reply = await client.post(url, headers=guest_auth, json=choice(first['exploration_reaction_prompt']))
    assert reply.status_code == 200 and reply.json()['exploration_reaction_prompt'] is None, reply.text
    assert (await client.post('/game/action', headers=auth, json=body)).status_code == 403
    await db_session.refresh(actor)
    assert actor.hp_current == 27
    dm.assert_awaited_once()


async def test_root_and_old_child_follow_only_own_saved_chain(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, feather=True)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    original_choice = choice(first['exploration_reaction_prompt'])
    next_result = await client.post(url, headers=auth, json=original_choice)
    assert next_result.status_code == 200, next_result.text
    next_prompt = next_result.json()['exploration_reaction_prompt']
    assert next_prompt['type'] == 'feather_fall'
    root = await client.post('/game/action', headers=auth, json=body)
    assert root.status_code == 200 and root.json()['exploration_reaction_prompt'] == next_prompt
    done = await client.post(url, headers=auth, json=choice(next_prompt))
    assert done.status_code == 200 and done.json()['exploration_reaction_prompt'] is None
    await db_session.refresh(session); await db_session.refresh(actor)
    assert actor.hp_current == 27
    # A new, unrelated pending choice must not be injected into an old receipt.
    unrelated = {**next_prompt, 'id': 'unrelated-later-choice', 'trap_name': 'private later trap'}
    persist_pending_exploration_reaction(session, unrelated)
    await db_session.commit()
    for path, payload in [('/game/action', body), (url, original_choice), (url, choice(next_prompt))]:
        reply = await client.post(path, headers=auth, json=payload)
        assert reply.status_code == 200 and reply.json()['exploration_reaction_prompt'] is None, reply.text
        assert 'private later trap' not in reply.text
    await db_session.refresh(session); await db_session.refresh(actor)
    assert pending_exploration_reaction(session)['id'] == unrelated['id'] and actor.hp_current == 27
    dm.assert_awaited_once()


@pytest.mark.parametrize('after', [False, True])
async def test_projection_tracks_child_commit_boundary_and_never_rerolls(client, db_session, observer, monkeypatch, combat_server_dice, after):
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    payload = choice(first['exploration_reaction_prompt'])
    original = AsyncSession.commit
    async def fail(db):
        if after: await original(db)
        raise RuntimeError('receipt projection commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='receipt projection commit fault'):
            await client.post(url, headers=auth, json=payload)
    await db_session.refresh(actor)
    assert actor.hp_current == (27 if after else 30)
    replay = await client.post('/game/action', headers=auth, json=body)
    assert replay.status_code == 200
    assert (replay.json()['exploration_reaction_prompt'] is None) is after
    if not after: assert replay.json()['exploration_reaction_prompt']['save_result']['d20'] == 1
    done = await client.post(url, headers=auth, json=payload)
    assert done.status_code == 200
    assert (await client.post('/game/action', headers=auth, json=body)).json()['exploration_reaction_prompt'] is None
    await db_session.refresh(actor)
    assert actor.hp_current == 27 and actor.class_resources['indomitable_remaining'] == 2
    dm.assert_awaited_once()
