"""Exploration writes use real transactions and deterministic, offline DM output."""
import asyncio
import json
from copy import deepcopy
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from services.combat_concentration_effect_service import set_concentration_with_cleanup, track_concentration_condition
from services.concentration_identity_service import INSTANCE_KEY
from services.langgraph_client import langgraph_client
from services.state_applicator import StateApplicator
from tests.integration.test_know_your_enemy import observer  # noqa: F401
from tests.integration.test_long_casting_clock import companion

pytestmark = pytest.mark.integration


async def web(db, fixture):
    actor, session, auth = fixture
    peer = await companion(db, session, actor)
    await set_concentration_with_cleanup(db, session, actor, 'Web')
    for target in (actor, peer):
        target.conditions = ['restrained']
        track_concentration_condition(target, 'restrained', caster_id=actor.id,
                                      spell_name='Web', condition_preexisting=False)
    actor.spell_slots = {'2nd': 1}
    await db.commit()
    return peer, actor.class_resources[INSTANCE_KEY]['id']


async def test_legacy_exploration_concentration_projects_read_only_and_ends_without_position(
        client, db_session, observer):
    actor, session, headers = observer
    actor.concentration = 'Bless'
    await db_session.commit()
    original_resources = deepcopy(actor.class_resources)
    url = f'/game/sessions/{session.id}/narrative-cantrip'
    snapshot = await client.get(f'{url}/{actor.id}', headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    state = snapshot.json()
    assert not state['board'] and state['concentration']['spell_name'] == 'Bless'
    await db_session.refresh(actor)
    assert actor.class_resources == original_resources and INSTANCE_KEY not in original_resources
    body = {'operation': 'end-concentration', 'character_id': actor.id, 'request_id': str(uuid4()),
        'concentration_ref': state['concentration']['reference'], 'expected_world_tick': state['world_tick'],
        'expected_session_revision': state['session_revision']}
    assert (await client.post(url, headers=headers,
        json={**body, 'expected_session_revision': body['expected_session_revision'] + 1})).status_code == 409
    ended = await client.post(url, headers=headers, json=body)
    assert ended.status_code == 200, ended.text
    assert ended.json()['world_tick'] == state['world_tick']
    await db_session.refresh(actor)
    assert actor.concentration is None


def output(actor, delta, *, ai=False, check=False):
    changes = {'characters': [{'id': actor.id, **delta}]}
    return {'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': '探索后果已记录。',
        'needs_check': {'required': check, 'check_type': '察觉', 'dc': 15},
        'state_delta': {} if ai else changes,
        **({'ai_turns': [{'state_delta': changes}]} if ai else {}),
    })}


def action(actor, session):
    return {'session_id': session.id, 'character_id': actor.id,
            'action_text': '调查营地。', 'idempotency_key': str(uuid4())}


@pytest.mark.parametrize('ai', [False, True])
@pytest.mark.parametrize('delta', [
    {'conditions_add': ['stunned']}, {'conditions_add': ['paralyzed']},
    {'conditions_add': ['震慑']}, {'conditions_add': ['unconscious']},
    {'hp_change': -30}, {'hp_change': -100},
    {'hp_change': -30, 'death_saves': {'revived': True}},
])
async def test_writer_ends_actual_incapacity_and_all_linked_effects(db_session, observer, ai, delta):
    actor, session, _ = observer
    peer, old = await web(db_session, observer)
    result = await StateApplicator(db_session).apply(session, output(actor, delta, ai=ai)['result'], [actor, peer])
    await db_session.commit()
    for obj in (actor, peer, session): await db_session.refresh(obj)
    assert result.errors == []
    assert actor.concentration is None and actor.class_resources[INSTANCE_KEY]['id'] != old
    assert actor.class_resources[INSTANCE_KEY]['ended_spell']['spell_name'] == 'Web'
    assert all('restrained' not in target.conditions for target in (actor, peer))
    assert actor.spell_slots == {'2nd': 1}


@pytest.mark.parametrize('delta', [
    {'conditions_add': ['prone']}, {'concentration_set': 'Haste'},
    {'concentration_set': ''}, {'concentration_clear': True},
])
async def test_model_cannot_replace_or_end_paid_concentration(db_session, observer, delta):
    actor, session, _ = observer
    peer, old = await web(db_session, observer)
    await StateApplicator(db_session).apply(session, output(actor, delta)['result'], [actor, peer])
    await db_session.commit()
    for obj in (actor, peer): await db_session.refresh(obj)
    assert actor.concentration == 'Web' and actor.class_resources[INSTANCE_KEY]['id'] == old
    assert all('restrained' in target.conditions for target in (actor, peer))


async def test_ai_subdelta_cannot_mint_a_concentration(db_session, observer):
    actor, session, _ = observer
    await StateApplicator(db_session).apply(session,
        output(actor, {'concentration_set': 'Haste'}, ai=True)['result'], [actor])
    await db_session.commit(); await db_session.refresh(actor)
    assert actor.concentration is None and INSTANCE_KEY not in actor.class_resources


async def test_explicit_end_command_still_works_outside_combat_and_replays_safely(client, db_session, observer):
    actor, session, auth = observer
    peer, _ = await web(db_session, observer)
    body = {'character_id': actor.id, 'request_id': str(uuid4())}
    url = f'/game/combat/{session.id}/concentration/end'
    first = await client.post(url, headers=auth, json=body)
    assert first.status_code == 200 and first.json()['concentration_ended'], first.text
    for obj in (actor, peer, session): await db_session.refresh(obj)
    assert actor.concentration is None and peer.conditions == []
    await set_concentration_with_cleanup(db_session, session, actor, 'Web')
    await db_session.commit()
    new = deepcopy(actor.class_resources)
    assert (await client.post(url, headers=auth, json=body)).json() == first.json()
    await db_session.refresh(actor)
    assert actor.concentration == 'Web' and actor.class_resources == new


@pytest.mark.parametrize('ai', [False, True])
async def test_unresolved_check_does_not_end_concentration(db_session, observer, ai):
    actor, session, _ = observer
    peer, old = await web(db_session, observer)
    await StateApplicator(db_session).apply(session,
        output(actor, {'conditions_add': ['stunned']}, ai=ai, check=True)['result'], [actor, peer])
    await db_session.commit(); await db_session.refresh(actor)
    assert actor.concentration == 'Web' and actor.class_resources[INSTANCE_KEY]['id'] == old
    assert actor.conditions == ['restrained']


@pytest.mark.parametrize('after', [False, True])
async def test_http_commit_fault_and_concurrent_replay_do_not_end_later_cast(client, db_session, observer, monkeypatch, after):
    actor, session, auth = observer
    peer, old = await web(db_session, observer)
    dm = AsyncMock(return_value=output(actor, {'conditions_add': ['stunned']}))
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    body = action(actor, session)
    original = AsyncSession.commit
    injected = []
    async def fail(db):
        # /game/action records its in-flight receipt before applying the result.
        targets = [obj for obj in db.identity_map.values() if obj.__dict__.get('id') == actor.id]
        if not injected and targets and 'stunned' in (targets[0].__dict__.get('conditions') or []):
            injected.append(True)
            if after: await original(db)
            raise RuntimeError('exploration exit commit fault')
        await original(db)
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='exploration exit commit fault'):
            await client.post('/game/action', headers=auth, json=body)
    assert injected == [True]
    for obj in (actor, peer, session): await db_session.refresh(obj)
    assert (actor.concentration is None) is after
    assert ('restrained' not in peer.conditions) is after
    recovered = await asyncio.gather(*(client.post('/game/action', headers=auth, json=body) for _ in range(2)))
    assert all(response.status_code == 200 for response in recovered), [r.text for r in recovered]
    assert recovered[0].json() == recovered[1].json()
    for obj in (actor, peer, session): await db_session.refresh(obj)
    assert actor.concentration is None and peer.conditions == []
    actor.conditions = []
    await set_concentration_with_cleanup(db_session, session, actor, 'Web')
    peer.conditions = ['restrained']
    track_concentration_condition(peer, 'restrained', caster_id=actor.id, spell_name='Web', condition_preexisting=False)
    await db_session.commit()
    new = deepcopy(actor.class_resources)
    calls = dm.await_count
    again = await client.post('/game/action', headers=auth, json=body)
    assert again.status_code == 200 and again.json() == recovered[0].json(), again.text
    for obj in (actor, peer): await db_session.refresh(obj)
    assert actor.class_resources == new and actor.concentration == 'Web' and peer.conditions == ['restrained']
    assert dm.await_count == calls


async def test_long_cast_interrupts_without_paying_or_resurrecting(db_session, observer):
    from tests.integration.test_long_casting_actions import start, saved
    actor, session, _ = observer
    row = await start(db_session, session, actor)
    old = actor.class_resources[INSTANCE_KEY]['id']
    await StateApplicator(db_session).apply(session,
        output(actor, {'conditions_add': ['stunned']})['result'], [actor])
    await db_session.commit()
    for obj in (actor, session): await db_session.refresh(obj)
    assert actor.concentration is None and actor.class_resources[INSTANCE_KEY]['id'] != old
    assert saved(session, row).phase == 'interrupted' and saved(session, row).interruption_reason == 'incapacitated'
    assert actor.spell_slots == {'1st': 2}


async def test_incapacity_ends_retained_ready_hold(db_session, observer):
    from models import CombatState
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    actor, session, _ = observer
    combat = CombatState(id=str(uuid4()), session_id=session.id, turn_order=[], round_number=1,
                         current_turn_index=0, entity_positions={}, turn_states={}, grid_data={})
    db_session.add(combat)
    name = '准备法术: Fire Bolt'
    await set_concentration_with_cleanup(db_session, session, actor, name)
    save_turn_state(combat, actor.id, {'ready_action': {'action_type': 'spell', 'spell_name': 'Fire Bolt',
        'concentration_spell_name': name, 'slot_already_consumed': True}})
    await db_session.commit()
    await StateApplicator(db_session).apply(session, output(actor, {'conditions_add': ['stunned']})['result'], [actor])
    await db_session.commit(); await db_session.refresh(combat); await db_session.refresh(actor)
    assert actor.concentration is None
    state = get_turn_state(combat, actor.id)
    assert 'ready_action' not in state and state['ready_action_failed']['reason'] == 'incapacitated'


@pytest.mark.parametrize('takeover', [False, True])
async def test_real_action_and_ai_takeover_replay_after_incapacity(client, db_session, observer, monkeypatch, takeover):
    actor, session, auth = observer
    peer, _ = await web(db_session, observer)
    dm = AsyncMock(return_value=output(actor, {'conditions_add': ['stunned']}))
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    if takeover:
        from services.character_control_service import set_character_control
        set_character_control(session, actor, user_id=None)
        await db_session.commit()
        monkeypatch.setattr(langgraph_client, 'generate_takeover_action', AsyncMock(return_value='调查营地。'))
    body = {'character_id': actor.id, 'request_id': str(uuid4())} if takeover else action(actor, session)
    url = f'/game/sessions/{session.id}/ai-takeover' if takeover else '/game/action'
    first = await client.post(url, headers=auth, json=body)
    assert first.status_code == 200, first.text
    second = await client.post(url, headers=auth, json=body)
    assert second.status_code == 200 and second.json() == first.json(), second.text
    for obj in (actor, peer): await db_session.refresh(obj)
    assert actor.concentration is None and peer.conditions == []
    dm.assert_awaited_once()
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=auth)
    assert snapshot.status_code == 200 and INSTANCE_KEY not in snapshot.text


@pytest.mark.parametrize('deferred', [False, True])
@pytest.mark.parametrize('ai', [False, True])
async def test_trap_applies_exit_only_after_save_decision(client, db_session, observer, monkeypatch, combat_server_dice, deferred, ai):
    actor, session, auth = observer
    peer, old = await web(db_session, observer)
    actor.char_class, actor.level = 'Fighter', 9
    actor.class_resources = {**actor.class_resources, 'indomitable_remaining': 1 if deferred else 0}
    await db_session.commit()
    trap = {'id': 'sleep-trap', 'name': '休眠毒针', 'save_ability': 'con', 'save_dc': 30,
            'damage_dice': '1d4', 'damage_type': 'poison', 'half_on_save': False, 'conditions_on_fail': ['stunned']}
    data = {'action_type': 'exploration', 'narrative': '触发了毒针。', 'needs_check': {'required': False},
            'state_delta': {'trap_triggers': [{'target_id': actor.id, 'trap': trap}]}}
    if ai:
        data['ai_turns'] = [{'state_delta': data.pop('state_delta')}]
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', AsyncMock(return_value={'success': True, 'result': json.dumps(data)}))
    combat_server_dice(d20=[1], damage=[3])
    body = action(actor, session)
    first = await client.post('/game/action', headers=auth, json=body)
    assert first.status_code == 200, first.text
    await db_session.refresh(actor)
    if deferred:
        assert actor.concentration == 'Web' and actor.class_resources[INSTANCE_KEY]['id'] == old
        prompt = first.json()['exploration_reaction_prompt']
        choice = {'prompt_id': prompt['id'], 'character_id': actor.id, 'reaction_type': 'decline'}
        url = f'/game/sessions/{session.id}/exploration-reaction'
        done = await client.post(url, headers=auth, json=choice)
        assert done.status_code == 200, done.text
        assert done.json()['target_state']['concentration'] is None
        assert 'restrained' not in done.json()['target_state']['conditions']
        assert INSTANCE_KEY not in done.text and 'spell_identity' not in done.text
        assert (await client.post(url, headers=auth, json=choice)).json() == done.json()
    for obj in (actor, peer): await db_session.refresh(obj)
    assert actor.concentration is None and peer.conditions == [] and actor.hp_current == 27
    assert actor.class_resources['indomitable_remaining'] == (1 if deferred else 0)


@pytest.mark.parametrize('ai', [False, True])
async def test_trap_attack_dropping_to_zero_cleans_effects(db_session, observer, combat_server_dice, ai):
    actor, session, _ = observer
    peer, _ = await web(db_session, observer)
    actor.hp_current = 3
    combat_server_dice(d20=[18], damage=[3])
    changes = {'trap_attacks': [{'target_id': actor.id, 'trap': {
        'id': 'dart', 'name': '毒针', 'attack_bonus': 20, 'damage_dice': '1d4', 'damage_type': 'piercing'}}]}
    data = {'narrative': '毒针命中。', 'needs_check': {'required': False}, 'state_delta': {} if ai else changes}
    if ai: data['ai_turns'] = [{'state_delta': changes}]
    await StateApplicator(db_session).apply(session, json.dumps(data), [actor, peer])
    await db_session.commit()
    for obj in (actor, peer): await db_session.refresh(obj)
    assert actor.hp_current == 0 and actor.concentration is None
    assert 'restrained' not in actor.conditions and peer.conditions == []


@pytest.mark.parametrize('after', [False, True])
async def test_reaction_transfer_fault_replay_preserves_new_cast(client, db_session, observer, monkeypatch, combat_server_dice, after):
    from api.auth import create_token
    from models import SessionMember, User
    from services.character_control_service import set_character_control
    from tests.integration.test_exploration_indomitable import trap
    actor, session, auth = observer
    actor.char_class, actor.level = 'Fighter', 13
    prompt, _ = await trap(db_session, observer, combat_server_dice)
    peer, _ = await web(db_session, observer)
    # The original failure was fixed at 7 damage. Falling to zero is a local
    # consequence of that saved damage, not a new model or client-supplied roll.
    actor.hp_current = 3
    guest = User(id=str(uuid4()), username='concentration-exit-guest', password_hash='unused')
    db_session.add(guest); await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, session.user_id
    db_session.add_all([SessionMember(session_id=session.id, user_id=session.user_id, role='host'),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player')])
    set_character_control(session, actor, user_id=guest.id)
    await db_session.commit()
    guest_auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    url = f'/game/sessions/{session.id}/exploration-reaction'
    body = {'prompt_id': prompt['id'], 'character_id': actor.id, 'reaction_type': 'decline'}
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    original = AsyncSession.commit
    async def fail(db):
        if after: await original(db)
        raise RuntimeError('exploration reaction commit fault')
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='exploration reaction commit fault'):
            await client.post(url, headers=guest_auth, json=body)
    for obj in (actor, peer, session): await db_session.refresh(obj)
    assert (actor.concentration is None) is after
    assert actor.hp_current == (0 if after else 3)
    results = await asyncio.gather(*(client.post(url, headers=guest_auth, json=body) for _ in range(2)))
    assert results[0].status_code == 200 and results[0].json() == results[1].json(), results[0].text
    for obj in (actor, peer, session): await db_session.refresh(obj)
    assert actor.hp_current == 0 and actor.concentration is None and peer.conditions == []
    assert actor.class_resources['indomitable_remaining'] == 1
    for headers in (auth, guest_auth):
        snap = await client.get(f'/game/sessions/{session.id}', headers=headers)
        assert snap.status_code == 200 and INSTANCE_KEY not in snap.text
    actor.hp_current, actor.conditions, actor.death_saves = 20, [], None
    await set_concentration_with_cleanup(db_session, session, actor, 'Web')
    await db_session.commit()
    new = deepcopy(actor.class_resources)
    assert (await client.post(url, headers=auth, json=body)).status_code == 403
    assert (await client.post(url, headers=guest_auth, json=body)).json() == results[0].json()
    await db_session.refresh(actor)
    assert actor.concentration == 'Web' and actor.class_resources == new and actor.hp_current == 20
