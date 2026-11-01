"""Real exploration routes pause every later consequence behind the saved choice."""
import asyncio
import json
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import GameLog
from services.langgraph_client import langgraph_client
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_exploration_receipt_projection import choice

pytestmark = pytest.mark.integration


async def begin(client, db, fixture, monkeypatch, dice, *, more_traps=False, transform=None):
    actor, session, auth = fixture
    actor.char_class, actor.level = 'Fighter', 13
    actor.class_resources = {'indomitable_remaining': 2}
    actor.hp_current = 30
    await db.commit()
    def trap(name):
        return {'target_id': actor.id, 'trap': {'id': name, 'name': name, 'save_ability': 'dex',
            'save_dc': 30, 'damage_dice': '1d4', 'damage_type': 'piercing', 'half_on_save': False}}
    data = {'action_type': 'exploration', 'narrative': '调查开始。', 'needs_check': {'required': False},
        'ai_turns': [
            {'actor_name': '先行者', 'narrative': '第一段完成。', 'state_delta': {'trap_triggers': [trap('first')]}},
            {'actor_name': '后行者', 'narrative': '后续行动完成。', 'state_delta': {'characters': [{'id': actor.id, 'hp_change': -4}],
                **({'trap_triggers': [trap('second')]} if more_traps else {})}}],
        'state_delta': {'time_cost_minutes': 1, 'scene_advance': True, 'new_scene_hint': '后续房间',
            **({'trap_triggers': [trap('third')]} if more_traps else {})},
        'campaign_delta': {'world_flags_set': {'queue_finished': True}},
        'player_choices': [{'text': '查看后续房间', 'kind': 'explore'}]}
    if transform:
        transform(data)
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps(data)})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    dice(d20=[1, 1, 1], damage=[3, 2, 1])
    body = {'session_id': session.id, 'character_id': actor.id, 'action_text': '调查机关。', 'idempotency_key': str(uuid4())}
    response = await client.post('/game/action', headers=auth, json=body)
    assert response.status_code == 200, response.text
    return body, response.json(), dm


async def test_waiting_choice_pauses_later_ai_damage_scene_and_logs(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    scene = session.current_scene
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice)
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 30
    assert session.current_scene == scene
    assert not (session.campaign_state or {}).get('world_flags', {}).get('queue_finished')
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    assert not any('后续行动完成' in log.content for log in logs)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    done = await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))
    assert done.status_code == 200, done.text
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 23
    assert session.current_scene == '后续房间'
    assert done.json()['exploration_reaction_prompt'] is None
    saved = deepcopy(session.game_state)
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 1
    repeated = await asyncio.gather(*(client.post('/game/action', headers=auth, json=body) for _ in range(2)))
    assert all(r.status_code == 200 and r.json()['exploration_reaction_prompt'] is None for r in repeated)
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 23 and session.game_state == saved
    dm.assert_awaited_once()


async def test_control_handoff_rejects_old_owner_and_continues_with_current_owner(client, db_session, observer, monkeypatch, combat_server_dice):
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, more_traps=True)
    guest = User(id=str(uuid4()), username='queue-guest', password_hash='unused')
    db_session.add(guest); await db_session.flush()
    await db_session.refresh(session)
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player')])
    set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}/exploration-reaction'
    payload = choice(first['exploration_reaction_prompt'])
    assert (await client.post(url, headers=auth, json=payload)).status_code == 403
    assert (await client.post('/game/action', headers=auth, json=body)).status_code == 403
    await db_session.refresh(actor)
    assert actor.hp_current == 30
    done = await client.post(url, headers=guest_auth, json=payload)
    assert done.status_code == 200, done.text
    next_prompt = done.json()['exploration_reaction_prompt']
    assert next_prompt['reactor_user_id'] == guest.id and next_prompt['trap_name'] == 'second'
    assert (await client.post(url, headers=auth, json=choice(next_prompt))).status_code == 403
    await db_session.refresh(actor)
    assert actor.hp_current == 23
    for headers in (auth, guest_auth):
        snapshot = (await client.get(f'/game/sessions/{session.id}', headers=headers)).json()
        assert 'exploration_consequences' not in json.dumps(snapshot)
    dm.assert_awaited_once()


async def test_later_ai_save_runs_once_only_after_human_choice(client, db_session, observer, monkeypatch, combat_server_dice):
    from tests.integration.test_long_casting_clock import companion
    actor, session, auth = observer
    peer = await companion(db_session, session, actor)
    peer.char_class, peer.level = 'Fighter', 13
    peer.class_resources = {'indomitable_remaining': 2}
    await db_session.commit()
    def ai(data):
        data['ai_turns'][1]['state_delta']['trap_triggers'] = [{'target_id': peer.id,
            'trap': {'id': 'ai-second', 'name': 'AI后续机关', 'save_ability': 'dex',
                'save_dc': 15, 'damage_dice': '1d4', 'half_on_save': False}}]
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, transform=ai)
    await db_session.refresh(peer)
    assert peer.class_resources['indomitable_remaining'] == 2
    combat_server_dice(d20=[1, 20], damage=[2])
    payload = choice(first['exploration_reaction_prompt'])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    for _ in range(2):
        done = await client.post(url, headers=auth, json=payload)
        assert done.status_code == 200 and done.json()['exploration_reaction_prompt'] is None, done.text
    await db_session.refresh(actor); await db_session.refresh(peer)
    assert actor.hp_current == 23 and peer.hp_current == 20
    assert peer.class_resources['indomitable_remaining'] == 1
    dm.assert_awaited_once()


async def test_disarm_failure_pauses_attack_remainder_without_repeating_disarm(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    def disarm(data):
        data['ai_turns'] = []
        trap = {'id': 'disarm-one', 'name': '拆除失败机关', 'save_dc': 30, 'disarm_dc': 30,
            'damage_dice': '1d4', 'half_on_save': False}
        data['ai_turns'] = [{'state_delta': {'trap_disarms': [{'actor_id': actor.id, 'trap': trap}]}},
            {'state_delta': {'trap_attacks': [{'target_id': actor.id,
                'trap': {'id': 'attack-two', 'name': '后续弩箭', 'attack_bonus': 100, 'damage_dice': '1d4'}}]}}]
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, transform=disarm)
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 30
    assert session.game_state['pending_exploration_reaction']['trigger_actor_user_id'] == session.user_id
    combat_server_dice(d20=[15], damage=[2])
    url = f'/game/sessions/{session.id}/exploration-reaction'
    payload = choice(first['exploration_reaction_prompt'])
    done = await client.post(url, headers=auth, json=payload)
    assert done.status_code == 200, done.text
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 25
    saved = deepcopy(session.game_state)
    assert (await client.post(url, headers=auth, json=payload)).status_code == 200
    await db_session.refresh(session); await db_session.refresh(actor)
    assert session.game_state == saved and actor.hp_current == 25
    dm.assert_awaited_once()


async def test_multiple_choices_keep_cursor_and_never_drop_later_traps(client, db_session, observer, monkeypatch, combat_server_dice):
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, more_traps=True)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    prompt = first['exploration_reaction_prompt']
    choices = []
    for expected_trap, expected_hp in [('second', 23), ('third', 21), (None, 20)]:
        payload = choice(prompt)
        choices.append(payload)
        responses = await asyncio.gather(*(client.post(url, headers=auth, json=payload) for _ in range(2)))
        assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
        assert responses[0].json() == responses[1].json()
        prompt = responses[0].json()['exploration_reaction_prompt']
        assert (prompt['trap_name'] if prompt else None) == expected_trap
        await db_session.refresh(actor); await db_session.refresh(session)
        assert actor.hp_current == expected_hp
        assert responses[0].json()['target_state']['hp_current'] == expected_hp
        root = (await client.post('/game/action', headers=auth, json=body)).json()
        assert root['exploration_reaction_prompt'] == prompt
        saved = deepcopy(session.game_state)
        # A separately constructed DB session can recover the persisted cursor.
        from models import Session
        async with AsyncSession(db_session.bind) as cold:
            loaded = await cold.get(Session, session.id)
            assert loaded.game_state == saved
        snapshot = (await client.get(f'/game/sessions/{session.id}', headers=auth)).json()
        assert 'exploration_consequences' not in json.dumps(snapshot)
        assert '后续行动完成' not in json.dumps(snapshot) if expected_trap == 'second' else True
    assert read_gameplay_state(session).adjudication.exploration_consequences is None
    assert read_gameplay_state(session).world.clock.elapsed_minutes == 1
    assert (session.campaign_state or {})['world_flags']['queue_finished'] is True
    assert session.game_state['last_turn']['player_choices'][0]['text'] == '查看后续房间'
    logs = list((await db_session.scalars(select(GameLog).where(GameLog.session_id == session.id))).all())
    for text in ('调查开始。', '第一段完成。', '后续行动完成。'):
        assert sum(log.content == text for log in logs) == 1
    for payload in choices:
        replay = await client.post(url, headers=auth, json=payload)
        assert replay.status_code == 200 and replay.json()['exploration_reaction_prompt'] is None
    await db_session.refresh(actor)
    assert actor.hp_current == 20 and actor.class_resources['indomitable_remaining'] == 2
    dm.assert_awaited_once()


@pytest.mark.parametrize('after', [False, True])
async def test_child_commit_fault_keeps_cursor_rolls_and_later_damage_atomic(client, db_session, observer, monkeypatch, combat_server_dice, after):
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, more_traps=True)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    payload = choice(first['exploration_reaction_prompt'])
    original = AsyncSession.commit
    async def fail(db):
        if after:
            await original(db)
        raise RuntimeError('consequence commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='consequence commit fault'):
            await client.post(url, headers=auth, json=payload)
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == (23 if after else 30)
    pending = session.game_state['pending_exploration_reaction']
    assert pending['trap_name'] == ('second' if after else 'first')
    assert pending['trap_resolution']['save']['d20'] == 1
    saved = deepcopy(session.game_state)
    root = await client.post('/game/action', headers=auth, json=body)
    assert root.status_code == 200
    await db_session.refresh(session)
    assert session.game_state == saved  # Reading cannot run a cursor.
    done = await client.post(url, headers=auth, json=payload)
    assert done.status_code == 200 and done.json()['exploration_reaction_prompt']['trap_name'] == 'second'
    await db_session.refresh(actor)
    assert actor.hp_current == 23
    dm.assert_awaited_once()


async def test_feather_child_chain_retains_the_same_remainder(client, db_session, observer, monkeypatch, combat_server_dice):
    from tests.integration.test_long_casting_clock import companion
    from services.character_control_service import set_character_control
    actor, session, auth = observer
    peer = await companion(db_session, session, actor)
    peer.known_spells = peer.prepared_spells = ['Feather Fall']
    peer.spell_slots, peer.equipment = {'1st': 2}, {'gear': ['Small Feather']}
    set_character_control(session, peer, user_id=session.user_id)
    await db_session.commit()
    def fall(data):
        data['ai_turns'][0]['state_delta']['trap_triggers'][0]['trap'].update(damage_type='fall', fall_distance_ft=20)
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, transform=fall)
    url = f'/game/sessions/{session.id}/exploration-reaction'
    feather = await client.post(url, headers=auth, json=choice(first['exploration_reaction_prompt']))
    assert feather.status_code == 200, feather.text
    prompt = feather.json()['exploration_reaction_prompt']
    assert prompt['type'] == 'feather_fall'
    await db_session.refresh(actor); await db_session.refresh(session)
    assert actor.hp_current == 30
    assert read_gameplay_state(session).adjudication.exploration_consequences.waiting_prompt_id == prompt['id']
    done = await client.post(url, headers=auth, json={**choice(prompt), 'reaction_type': 'feather_fall'})
    assert done.status_code == 200, done.text
    await db_session.refresh(actor); await db_session.refresh(peer)
    assert actor.hp_current == 26 and peer.spell_slots['1st'] == 1
    assert done.json()['exploration_reaction_prompt'] is None
    assert (await client.post('/game/action', headers=auth, json=body)).json()['exploration_reaction_prompt'] is None
    dm.assert_awaited_once()


async def test_combat_begins_only_after_last_choice_and_replay_keeps_encounter(client, db_session, observer, monkeypatch, combat_server_dice):
    def combat(data):
        data['state_delta'].update(combat_trigger=True, initial_enemies=[{'name': '后续卫兵', 'hp': 12, 'ac': 12}])
    actor, session, auth = observer
    body, first, dm = await begin(client, db_session, observer, monkeypatch, combat_server_dice, transform=combat)
    await db_session.refresh(session)
    assert not session.combat_active and not first['combat_triggered']
    url = f'/game/sessions/{session.id}/exploration-reaction'
    payload = choice(first['exploration_reaction_prompt'])
    done = await client.post(url, headers=auth, json=payload)
    assert done.status_code == 200, done.text
    assert done.json()['combat_triggered'] is True
    from models import CombatState
    encounters = list((await db_session.scalars(select(CombatState).where(CombatState.session_id == session.id))).all())
    assert len(encounters) == 1
    for _ in range(2):
        assert (await client.post(url, headers=auth, json=payload)).status_code == 200
        assert (await client.post('/game/action', headers=auth, json=body)).status_code == 200
    again = list((await db_session.scalars(select(CombatState).where(CombatState.session_id == session.id))).all())
    assert [c.id for c in again] == [c.id for c in encounters]
    await db_session.refresh(actor)
    assert actor.hp_current == 23
    dm.assert_awaited_once()
