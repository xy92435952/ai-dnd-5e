"""AI spell hits wait for the defender without repeating AI, dice, or payment."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def ai_shield_battle(db_session, shield_battle, monkeypatch):
    from services import ai_combat_agent
    session, _, combat, headers, _, ward = shield_battle
    enemy = {'id': 'target', 'name': 'Enemy mage', 'hp_current': 100,
        'known_spells': ['火焰射线', '魔法飞弹'], 'spell_slots': {'1st': 2},
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 14, 'spell_attack_bonus': 6},
        'conditions': []}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = [combat.turn_order[-1], combat.turn_order[0], combat.turn_order[1]]
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': '火焰射线',
        'target_id': ward.id, 'reason': 'fixed test', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    import api.combat.ai_turn_spell as endpoint
    monkeypatch.setattr(endpoint, 'narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, combat, headers, ward, decision


@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('mode', ['shield', 'decline', 'critical', 'slot_lost', 'reaction_lost'])
async def test_ai_spell_waits_and_resumes_once(client, db_session, ai_shield_battle,
        combat_server_dice, monkeypatch, missile, mode):
    session, combat, headers, ward, decision = ai_shield_battle
    if missile:
        decision.return_value['action_name'] = '魔法飞弹'
    combat_server_dice(d20=[20 if mode == 'critical' else 10], damage=[3])
    import importlib
    damage_service = importlib.import_module('services.dnd_rules' if missile else 'services.spell_service')
    damage = Mock(wraps=damage_service.roll_dice)
    monkeypatch.setattr(damage_service, 'roll_dice', damage)
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_save'] and waiting.json()['pending_defense']
    assert '护盾术' in waiting.json()['narration']
    assert damage.call_count == 0
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ai_spell_continuation' not in str(snapshot)
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    assert [o['type'] for o in prompt['options']] == ['shield']
    assert 'pending_spell_id' not in prompt
    assert combat.current_turn_index == 0
    assert (await client.post(url + '/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})).status_code == 409
    await db_session.refresh(combat)
    saved = deepcopy(combat.turn_states['target']['ai_spell_continuation'])
    original_roll = saved['hit_resolution'].get('attack_roll')
    if missile:
        assert original_roll is None and 'attack_roll' not in prompt
    if mode == 'slot_lost':
        ward.spell_slots = {'1st': 0}
    if mode == 'reaction_lost':
        combat.turn_states = {**combat.turn_states, ward.id: {**combat.turn_states[ward.id], 'reaction_used': True}}
    await db_session.commit()
    request = choice(ward, combat, prompt, 'decline' if mode in {'decline', 'slot_lost', 'reaction_lost'} else 'shield')
    if mode in {'slot_lost', 'reaction_lost'}:
        failed = await client.post(url + '/reaction', headers=headers, json={**request, 'reaction_type': 'shield'})
        assert failed.status_code == 409, failed.text
        fallback = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        assert fallback['can_react'] and not fallback['options']
    a, b = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=request) for _ in range(2)))
    assert a.status_code == b.status_code == 200, (a.text, b.text)
    assert a.json() == b.json()
    result = a.json()
    blocked = mode == 'shield' or (missile and mode == 'critical')
    assert (result['damage'] == 0) == blocked
    assert result['target_state']['hp_current'] == 100 - result['damage']
    assert result['target_state']['spell_slots'] == result['remaining_slots']
    assert not result['pending_save'] and not result['pending_defense']
    assert bool(damage.call_count) == (not blocked)
    if not missile:
        assert result['attack_result']['d20'] == original_roll['d20']
        assert result['attack_result'].get('d20_rolls') == original_roll.get('d20_rolls')
        assert result['attack_result']['is_crit'] == (mode == 'critical')
    await db_session.refresh(session)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1 if missile else 2}
    assert ward.hp_current == 100 - result['damage']
    assert ward.spell_slots == {'1st': 0 if mode == 'slot_lost' else 3 if mode in {'decline', 'reaction_lost'} else 2}
    assert combat.current_turn_index == 1
    assert not combat.turn_states['target'].get('ai_spell_continuation')
    assert not combat.turn_states[ward.id].get('pending_attack_reaction')
    assert decision.await_count == 1


@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('mode', ['no_slot', 'no_spell', 'used', 'incapacitated'])
async def test_unavailable_shield_does_not_pause_ai(client, db_session, ai_shield_battle,
        combat_server_dice, missile, mode):
    session, combat, headers, ward, decision = ai_shield_battle
    if missile: decision.return_value['action_name'] = '魔法飞弹'
    if mode == 'no_slot': ward.spell_slots = {'1st': 0}
    if mode == 'no_spell': ward.known_spells = []
    if mode == 'used': combat.turn_states = {ward.id: {'reaction_used': True}}
    if mode == 'incapacitated': ward.conditions = ['incapacitated']
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    done = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})
    assert done.status_code == 200, done.text
    assert not done.json()['pending_save'] and done.json()['damage'] > 0
    assert decision.await_count == 1


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_ai_shield_choice_survives_commit_failure(client, db_session, ai_shield_battle,
        combat_server_dice, monkeypatch, after_commit, kind):
    session, combat, headers, ward, decision = ai_shield_battle
    decision.return_value['action_name'] = '魔法飞弹'
    combat_server_dice(damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200, waiting.text
    request = choice(ward, combat, waiting.json()['reaction_prompt'], kind)
    import services.combat_ai_spell_save_decision_service as resume
    commit = resume.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('injected choice connection failure')
    monkeypatch.setattr(resume, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='injected choice'):
        await client.post(url + '/reaction', headers=headers, json=request)
    monkeypatch.setattr(resume, 'commit_revisioned', commit)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    await db_session.refresh(session)
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert ward.hp_current == 100 - done.json()['damage']
    assert combat.current_turn_index == 1 and decision.await_count == 1


@pytest.mark.parametrize('missile', [False, True])
async def test_ai_shield_current_controller_and_private_ws(client, db_session, ai_shield_battle,
        shield_battle, sample_user, combat_server_dice, monkeypatch, missile):
    from datetime import datetime
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, host, ward, decision = ai_shield_battle
    _, player, _, _, _, _ = shield_battle
    if missile: decision.return_value['action_name'] = '魔法飞弹'
    guest = User(id=str(uuid4()), username='ai-shield-guest', password_hash='not-a-login')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    ward.is_player, ward.user_id = True, guest.id
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, character_id=player.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=host, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200 and waiting.json()['reaction_prompt'] is None, waiting.text
    snapshot = (await client.get(url, headers=guest_headers)).json()
    assert 'ai_spell_continuation' not in str(snapshot)
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('ai_spell_continuation' not in str(data) for _, data in events)
    assert all('pending_attack_reaction' not in str(data) for uid, data in events if uid == sample_user.id)
    assert any('pending_attack_reaction' in str(data) for uid, data in events if uid == guest.id)
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    done = await client.post(url + '/reaction', headers=host, json=answer)
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    assert (await client.post(url + '/reaction', headers=host, json=answer)).json() == done.json()
    assert decision.await_count == 1


async def test_pending_ai_hit_rejects_forged_identity_and_keeps_original_cast(client, db_session,
        ai_shield_battle, combat_server_dice, monkeypatch):
    session, combat, headers, ward, decision = ai_shield_battle
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200, waiting.text
    request = choice(ward, combat, waiting.json()['reaction_prompt'], 'decline')
    for changed in ({'pending_reaction_id': 'forged'}, {'combat_id': 'old'},
            {'pending_spell_id': 'forged'}, {'target_id': ward.id}, {'reaction_type': 'hellish_rebuke'}):
        failed = await client.post(url + '/reaction', headers=headers, json={**request, **changed})
        assert failed.status_code == 409, failed.text
    await db_session.refresh(session)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['derived'].update(spell_attack_bonus=99, spell_save_dc=99)
    enemies[0]['level'] = 20
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    # No fresh attack roll or model decision is allowed after the saved trigger.
    import services.combat_ai_spell_service as service
    monkeypatch.setattr(service, '_roll_ai_spell_attack', AsyncMock(side_effect=AssertionError('rerolled attack')))
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['attack_result']['attack_total'] == 16 and done.json()['damage'] == 3
    assert decision.await_count == 1


async def test_shield_expires_on_immediately_following_defender_turn(client, db_session,
        ai_shield_battle, combat_server_dice):
    session, combat, headers, ward, _ = ai_shield_battle
    combat.turn_order = [combat.turn_order[0], combat.turn_order[2], combat.turn_order[1]]
    await db_session.commit()
    combat_server_dice(d20=[10])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200, waiting.text
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, waiting.json()['reaction_prompt']))
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    await db_session.refresh(ward)
    assert 'shield_spell' not in ward.conditions
    assert 'shield_spell' not in done.json()['target_state']['conditions']
    assert 'shield_spell' not in done.json()['target_state']['condition_durations']


@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_paid_ai_attack_spell_keeps_slot_payment_once(client, db_session, ai_shield_battle,
        combat_server_dice, kind):
    session, combat, headers, ward, decision = ai_shield_battle
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['known_spells'].append('灵能之触')
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 7, 'y': 5}}
    await db_session.commit()
    decision.return_value['action_name'] = '灵能之触'
    combat_server_dice(d20=[10], damage=[3])
    url = f'/game/combat/{session.id}'
    waiting = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:0:target'})
    assert waiting.status_code == 200 and waiting.json()['pending_save'], waiting.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    request = choice(ward, combat, waiting.json()['reaction_prompt'], kind)
    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['damage'] == (0 if kind == 'shield' else 9)
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert decision.await_count == 1


async def test_lost_initial_ai_response_recovers_saved_prompt_without_redeciding(client, db_session,
        ai_shield_battle, combat_server_dice, monkeypatch):
    session, combat, headers, ward, decision = ai_shield_battle
    decision.return_value['action_name'] = '魔法飞弹'
    combat_server_dice(damage=[3])
    # The outer AI command now owns the real commit for all its movement/action stages.
    import api.combat.ai_turn as endpoint
    commit = endpoint.commit_revisioned
    async def lost(db, session, **kwargs):
        await commit(db, session, **kwargs)
        raise RuntimeError('lost initial AI response')
    monkeypatch.setattr(endpoint, 'commit_revisioned', lost)
    url = f'/game/combat/{session.id}'
    request = {'expected_turn_token': '1:0:target'}
    with pytest.raises(RuntimeError, match='lost initial AI'):
        await client.post(url + '/ai-turn', headers=headers, json=request)
    monkeypatch.setattr(endpoint, 'commit_revisioned', commit)
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409
    snapshot = (await client.get(url, headers=headers)).json()
    prompt = snapshot['turn_states'][ward.id]['pending_attack_reaction']
    done = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt))
    assert done.status_code == 200 and done.json()['damage'] == 0, done.text
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert ward.spell_slots == {'1st': 2} and decision.await_count == 1


async def test_missed_ai_spell_does_not_offer_shield(client, ai_shield_battle, combat_server_dice):
    session, _, headers, _, decision = ai_shield_battle
    combat_server_dice(d20=[1])
    done = await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': '1:0:target'})
    assert done.status_code == 200, done.text
    assert not done.json()['pending_save'] and not done.json()['reaction_prompt']
    assert done.json()['damage'] == 0 and not done.json()['attack_result']['hit']
    assert decision.await_count == 1
