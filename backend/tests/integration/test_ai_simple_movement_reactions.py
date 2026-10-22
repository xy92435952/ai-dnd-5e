"""Paid AI Dash/Disengage survive readied spells and defensive choices."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from tests.ready_trigger_helpers import post_ai_with_ready_release, release_saved_ready, saved_defense

from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ai_ready_spell_movement import setup_ai_move, private_paths

pytestmark = pytest.mark.integration


async def setup_simple(client, db, battle, turn_intent, monkeypatch, action, **kwargs):
    url, request, source, decision = await setup_ai_move(client, db, battle, turn_intent, monkeypatch, **kwargs)
    decision.return_value = {'action_type': action, 'target_id': 'target', 'reason': 'fixed',
        '_planned': True, '_destination': {'x': 6, 'y': 5}}
    return url, request, source, decision


@pytest.mark.parametrize('action', ['dash', 'disengage'])
@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [True, False])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_simple_move_defense_retains_paid_action(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action, caster_kind, missile, kind):
    session, _, combat, headers, _, ward = shield_battle
    url, request, source, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, caster_kind=caster_kind, missile=missile)
    combat_server_dice(d20=[10], damage=[3])
    waiting = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert waiting.status_code == 200, waiting.text
    assert waiting.json()['pending_movement'] and waiting.json()['next_turn_index'] == 1
    assert not private_paths(waiting.json())
    await db_session.refresh(combat)
    state = combat.turn_states[ward.id]
    assert state['action_used'] and state['movement_used'] == 1
    assert state['movement_max'] == (12 if action == 'dash' else 6)
    assert bool(state.get('disengaged')) == (action == 'disengage')
    assert state['ai_attack_continuation']['action_type'] == action
    assert (await post_ai_with_ready_release(client, url, headers=headers, json=request)).status_code == 409
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, kind)
    resolved = await client.post(url + '/reaction', headers=headers, json=answer)
    assert resolved.status_code == 200 and not resolved.json()['pending_movement'], resolved.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == resolved.json()
    await db_session.refresh(combat)
    assert combat.turn_states[source]['reaction_used']
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    assert len(done.json()['ready_action_results']) == 1 and not private_paths(done.json())
    for entity in (session, combat, ward): await db_session.refresh(entity)
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert combat.turn_states[ward.id]['movement_max'] == (12 if action == 'dash' else 6)
    assert combat.turn_states[ward.id]['action_used']
    assert PENDING_MOVE not in combat.turn_states[ward.id]
    assert 'ai_attack_continuation' not in combat.turn_states[ward.id]
    assert ward.hp_current == (100 if kind == 'shield' else 88 if missile else 94)
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert decision.await_count == 1
    assert (await post_ai_with_ready_release(client, url, headers=headers, json=request)).status_code == 409


@pytest.mark.parametrize('action', ['dash', 'disengage'])
@pytest.mark.parametrize('stage', ['initial', 'choice', 'finish'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_paid_simple_action_commit_recovery(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action, stage, after_commit):
    from api.combat import ai_turn
    from services import state_revision_service
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, missile=True)
    combat_server_dice(damage=[3])
    async def fault(endpoint, body, module):
        original = module.commit_revisioned
        async def fail(db, session, **kwargs):
            if after_commit: await original(db, session, **kwargs)
            raise RuntimeError('simple movement commit fault')
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='simple movement commit fault'):
            await client.post(url + endpoint, headers=headers, json=body)
        monkeypatch.setattr(module, 'commit_revisioned', original)
    if stage == 'initial':
        await fault('/ai-turn', request, ai_turn)
        if not after_commit:
            await db_session.refresh(combat)
            assert combat.entity_positions[ward.id] == {'x': 8, 'y': 5}
            assert not combat.turn_states[ward.id]['action_used']
    if stage != 'initial' or not after_commit:
        assert (await post_ai_with_ready_release(client, url, headers=headers, json=request)).status_code == 200
    await release_saved_ready(client, url, headers)
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    if stage == 'choice': await fault('/reaction', answer, state_revision_service)
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 200
    if stage == 'finish': await fault('/ai-turn', request, ai_turn)
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == (409 if stage == 'finish' and after_commit else 200), done.text
    for entity in (session, combat, ward): await db_session.refresh(entity)
    assert combat.current_turn_index == 2 and ward.spell_slots['1st'] == 2
    assert ward.hp_current == 100 and combat.turn_states[ward.id]['movement_used'] == 2
    assert combat.turn_states[ward.id]['movement_max'] == (12 if action == 'dash' else 6)
    assert combat.turn_states[ward.id]['action_used']
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert decision.await_count == (2 if stage == 'initial' and not after_commit else 1)


@pytest.mark.parametrize('action', ['dash', 'disengage'])
@pytest.mark.parametrize('mode', ['prone', 'downed', 'invalid', 'no_reaction'])
async def test_simple_move_stops_costs_and_end_turn_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action, mode):
    from api.combat import ai_turn_actions
    session, _, combat, headers, _, ward = shield_battle
    url, request, source, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, missile=True)
    tick = AsyncMock(wraps=ai_turn_actions.resolve_ai_end_of_turn)
    monkeypatch.setattr(ai_turn_actions, 'resolve_ai_end_of_turn', tick)
    if mode == 'prone': ward.conditions = ['prone']
    if mode == 'downed': ward.hp_current = 1
    if mode == 'no_reaction': ward.known_spells = []
    if mode == 'invalid':
        ward.conditions = ['frightened']
        ward.condition_durations = {'frightened': {'source_id': 'target', 'duration': 10}}
    await db_session.commit()
    combat_server_dice(damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    if mode not in {'invalid', 'no_reaction'}:
        assert done.json()['pending_movement'] and tick.await_count == 0
        response = await client.post(url + '/reaction', headers=headers,
            json=choice(ward, combat, await saved_defense(client, url, headers, ward), 'decline' if mode == 'downed' else 'shield'))
        assert response.status_code == 200, response.text
        done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
        assert done.status_code == 200, done.text
    assert done.json()['next_turn_index'] == 2 and not private_paths(done.json())
    assert tick.await_count == (0 if mode == 'downed' else 1)
    for entity in (ward, combat, session): await db_session.refresh(entity)
    assert combat.entity_positions[ward.id] == {'x': 8 if mode == 'invalid' else 7 if mode == 'downed' else 6, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == (0 if mode == 'invalid' else 1 if mode == 'downed' else 5 if mode == 'prone' else 2)
    assert combat.turn_states[ward.id]['action_used']
    assert 'ai_attack_continuation' not in combat.turn_states[ward.id]
    assert bool(combat.turn_states[source].get('reaction_used')) == (mode != 'invalid')
    assert ward.hp_current == (0 if mode == 'downed' else 88 if mode == 'no_reaction' else 100)
    assert (mode != 'prone') or 'prone' not in ward.conditions
    assert session.game_state['enemies'][0]['hp_current'] == 100 and decision.await_count == 1


async def test_dash_moves_past_ordinary_speed_after_pause(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    _, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'dash', missile=True)
    await db_session.refresh(combat)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 0, 'y': 5}}
    await db_session.commit()
    combat_server_dice(damage=[3])
    waiting = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    resolved = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, await saved_defense(client, url, headers, ward)))
    assert resolved.status_code == 200, resolved.text
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 1, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == 7
    assert combat.turn_states[ward.id]['movement_max'] == 12 and decision.await_count == 1


@pytest.mark.parametrize('action', ['dash', 'disengage'])
async def test_human_takeover_retains_already_paid_simple_action(client, db_session, shield_battle,
        sample_user, combat_turn_intent, combat_server_dice, monkeypatch, action):
    from services.character_control_service import set_character_control
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, missile=True)
    combat_server_dice(damage=[3])
    waiting = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    resolved = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, await saved_defense(client, url, headers, ward)))
    assert resolved.status_code == 200 and not resolved.json()['pending_movement'], resolved.text
    await db_session.refresh(combat)
    assert combat.current_turn_index == 1 and combat.turn_states[ward.id]['action_used']
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert combat.turn_states[ward.id]['movement_max'] == (12 if action == 'dash' else 6)
    assert 'ai_attack_continuation' not in combat.turn_states[ward.id]
    assert (await post_ai_with_ready_release(client, url, headers=headers, json=request)).status_code == 400
    assert decision.await_count == 1


@pytest.mark.parametrize('action', ['dash', 'disengage'])
async def test_disengage_suppresses_only_opportunity_attacks(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action):
    session, caster, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action)
    for entity in (session, caster, combat): await db_session.refresh(entity)
    caster.concentration = None
    states = deepcopy(combat.turn_states)
    states[caster.id].pop('ready_action', None)
    combat.turn_states = states
    guard = {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 6},
        'actions': [{'name': 'Sword', 'type': 'melee', 'attack_bonus': 6, 'damage_dice': '1d6', 'damage_type': 'slashing'}]}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 8, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[10], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    if action == 'dash':
        assert done.json()['pending_movement']
        await db_session.refresh(combat)
        assert combat.turn_states[ward.id][PENDING_MOVE]['phase'] == 'opportunity'
        resolved = await client.post(url + '/reaction', headers=headers,
            json=choice(ward, combat, await saved_defense(client, url, headers, ward)))
        assert resolved.status_code == 200, resolved.text
        done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    assert len(done.json().get('opportunity_attacks') or []) == (1 if action == 'dash' else 0)
    for entity in (ward, combat): await db_session.refresh(entity)
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == (2 if action == 'dash' else 3)
    assert combat.turn_states[ward.id]['movement_used'] == 2 and decision.await_count == 1


@pytest.mark.parametrize('action', ['dash', 'disengage'])
async def test_simple_movement_driver_transfer_preserves_action(client, db_session,
        shield_battle, sample_user, combat_turn_intent, combat_server_dice, monkeypatch, action):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, request, _, decision = await setup_simple(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, missile=True)
    guest = User(id=str(uuid4()), username='ai-move-guest', password_hash='unused')
    host_member = SessionMember(session_id=session.id, user_id=sample_user.id, character_id=caster.id,
        role='host', last_seen_at=datetime.utcnow())
    guest_member = SessionMember(session_id=session.id, user_id=guest.id,
        role='player', last_seen_at=datetime.utcnow())
    db_session.add_all([guest, host_member, guest_member])
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    combat_server_dice(d20=[15], damage=[3])
    waiting = await post_ai_with_ready_release(client, url, headers=host, json=request)
    assert waiting.status_code == 200, waiting.text
    answer = choice(ward, combat, await saved_defense(client, url, host, ward))
    assert (await client.post(url + '/reaction', headers=guest_headers, json=answer)).status_code == 403
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert not private_paths(guest_view) and 'pending_attack_reaction' not in str(guest_view)
    await db_session.refresh(host_member)
    host_member.last_seen_at = datetime.utcnow() - timedelta(minutes=5)
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=host, json=answer)).status_code == 403
    resolved = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert resolved.status_code == 200, resolved.text
    assert not private_paths(resolved.json())
    assert (await client.post(url + '/ai-turn', headers=host, json=request)).status_code == 403
    final = await client.post(url + '/ai-turn', headers=guest_headers, json=request)
    assert final.status_code == 200 and final.json()['next_turn_index'] == 2, final.text
    assert decision.await_count == 1
    events = [call.args[2] for call in sent.await_args_list]
    assert events and all(not private_paths(event) for event in events)

    await db_session.refresh(combat)
    assert combat.turn_states[ward.id]['action_used']
    assert combat.turn_states[ward.id]['movement_max'] == (12 if action == 'dash' else 6)
