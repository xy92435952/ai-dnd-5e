"""AI-controlled companions resume their paid movement before the saved attack."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from tests.ready_trigger_helpers import release_saved_ready, saved_defense

from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice  # noqa: F401
from tests.integration.test_ready_spell_shield import prepare

pytestmark = pytest.mark.integration


def private_paths(value, path='response'):
    if isinstance(value, dict):
        return [f'{path}.{key}' for key in value if key in {'ai_attack_continuation', 'pending_ready_spell_hit'}] + [
            item for key, child in value.items() for item in private_paths(child, f'{path}.{key}')]
    if isinstance(value, list):
        return [item for index, child in enumerate(value) for item in private_paths(child, f'{path}[{index}]')]
    return []


async def setup_ai_move(client, db, battle, turn_intent, monkeypatch, *, caster_kind='character', missile=False):
    session, caster, combat, headers, _, ward = battle
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 1, 'y': 1}, 'target': {'x': 5, 'y': 5}}
    await db.commit()
    url, _, source = await prepare(client, db, battle, turn_intent, caster_kind=caster_kind, missile=missile)
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': 'target', 'reason': 'fixed', '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    return url, {'expected_turn_token': f'1:1:{ward.id}'}, source, decision


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
@pytest.mark.parametrize('missile', [False, True])
@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_ai_move_pauses_for_readied_spell_then_resumes_saved_attack(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, caster_kind, missile, kind):
    session, _, combat, headers, _, ward = shield_battle
    url, request, source, decision = await setup_ai_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, caster_kind=caster_kind, missile=missile)
    combat_server_dice(d20=[10, 15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    await release_saved_ready(client, url, headers)
    assert waiting.status_code == 200, waiting.text
    data = waiting.json()
    assert data['pending_movement'] and data['next_turn_index'] == 1
    assert data['entity_positions'][ward.id] == {'x': 7, 'y': 5}
    assert not private_paths(data)
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id][PENDING_MOVE]
    assert not combat.turn_states[ward.id]['action_used']
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409

    prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
    answer = choice(ward, combat, prompt, kind)
    resumed = await client.post(url + '/reaction', headers=headers, json=answer)
    assert resumed.status_code == 200, resumed.text
    assert not resumed.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == resumed.json()
    await db_session.refresh(combat)
    parent = combat.turn_states[ward.id]['ai_attack_continuation']
    assert parent['movement']['completed']
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert combat.turn_states[source]['reaction_used']
    final = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert final.status_code == 200, final.text
    assert final.json()['next_turn_index'] == 2 and final.json()['damage'] > 0
    assert len(final.json()['ready_action_results']) == 1
    assert decision.await_count == 1
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == (100 if kind == 'shield' else 88 if missile else 94)
    assert ward.spell_slots == {'1st': 2 if kind == 'shield' else 3}
    assert 'ai_attack_continuation' not in combat.turn_states[ward.id]
    assert PENDING_MOVE not in combat.turn_states[ward.id]
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409

@pytest.mark.parametrize('stage', ['initial', 'choice', 'attack'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_ai_move_commit_fault_recovers_original_stage(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, stage, after_commit):
    from sqlalchemy.ext.asyncio import AsyncSession
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, missile=True)
    combat_server_dice(d20=[15], damage=[3])
    async def fault_call(endpoint, body):
        # Nested Ready defense now flushes inside its parent's atomic batch.
        # Inject at the actual transaction boundary, not an internal flush.
        commit = AsyncSession.commit
        calls = []
        async def fail(db):
            calls.append(True)
            if after_commit:
                await commit(db)
            raise RuntimeError('AI movement commit fault')
        monkeypatch.setattr(AsyncSession, 'commit', fail)
        with pytest.raises(RuntimeError, match='AI movement commit fault'):
            await client.post(url + endpoint, headers=headers, json=body)
        monkeypatch.setattr(AsyncSession, 'commit', commit)
        assert calls == [True]
    if stage == 'initial':
        await fault_call('/ai-turn', request)
        if not after_commit:
            await db_session.refresh(combat)
            assert combat.entity_positions[ward.id] == {'x': 8, 'y': 5}
            assert 'ai_attack_continuation' not in combat.turn_states[ward.id]
    if stage != 'initial' or not after_commit:
        waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
        assert waiting.status_code == 200, waiting.text
    await release_saved_ready(client, url, headers)
    snapshot = (await client.get(url, headers=headers)).json()
    answer = choice(ward, combat, snapshot['turn_states'][ward.id]['pending_attack_reaction'])
    if stage == 'choice':
        await fault_call('/reaction', answer)
        await db_session.refresh(ward)
        await db_session.refresh(combat)
        assert ward.spell_slots['1st'] == (2 if after_commit else 3)
        assert combat.entity_positions[ward.id] == {'x': 6 if after_commit else 7, 'y': 5}
    resolved = await client.post(url + '/reaction', headers=headers, json=answer)
    assert resolved.status_code == 200, resolved.text
    if stage == 'attack':
        await fault_call('/ai-turn', request)
    final = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert final.status_code == (409 if stage == 'attack' and after_commit else 200), final.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    await db_session.refresh(session)
    assert combat.current_turn_index == 2
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert ward.hp_current == 100 and ward.spell_slots['1st'] == 2
    assert decision.await_count == (2 if stage == 'initial' and not after_commit else 1)
    assert session.game_state['enemies'][0]['hp_current'] < 100


@pytest.mark.parametrize('mode', ['downed', 'no_spell', 'slot_lost', 'critical'])
async def test_ai_move_defense_boundaries(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, mode):
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch)
    if mode == 'no_spell': ward.known_spells = []
    if mode == 'downed': ward.hp_current = 1
    await db_session.commit()
    combat_server_dice(d20=[20 if mode == 'critical' else 10, 15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert response.status_code == 200, response.text
    released = await release_saved_ready(client, url, headers)
    if mode == 'no_spell' and released:
        response = await client.post(url + '/ai-turn', headers=headers, json=request)
    if mode != 'no_spell':
        if mode == 'slot_lost':
            await db_session.refresh(ward)
            ward.spell_slots = {'1st': 0}
            await db_session.commit()
        prompt = (await client.get(url, headers=headers)).json()['turn_states'][ward.id]['pending_attack_reaction']
        if mode == 'slot_lost': assert prompt['can_react'] and not prompt['options']
        resolved = await client.post(url + '/reaction', headers=headers, json=choice(ward, combat, prompt,
            'shield' if mode == 'critical' else 'decline'))
        assert resolved.status_code == 200 and not resolved.json()['pending_movement'], resolved.text
        assert not private_paths(resolved.json())
        response = await client.post(url + '/ai-turn', headers=headers, json=request)
        assert response.status_code == 200, response.text
    assert response.json()['next_turn_index'] == 2
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert combat.entity_positions[ward.id] == {'x': 7 if mode == 'downed' else 6, 'y': 5}
    assert not combat.turn_states[ward.id].get('ai_attack_continuation')
    if mode == 'downed':
        assert ward.hp_current == 0 and response.json()['damage'] == 0
    else:
        assert ward.hp_current == (88 if mode == 'critical' else 94)
    assert decision.await_count == 1


async def test_ai_movement_driver_transfer_projects_only_current_operator(client, db_session,
        shield_battle, sample_user, combat_turn_intent, combat_server_dice, monkeypatch):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.ws_manager import ws_manager
    session, caster, combat, host, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, missile=True)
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
    waiting = await client.post(url + '/ai-turn', headers=host, json=request)
    await release_saved_ready(client, url, host)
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


@pytest.mark.parametrize('caster_kind', ['character', 'enemy'])
async def test_reaction_mover_cannot_spend_a_second_reaction_on_shield(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, caster_kind):
    from services.combat_reaction_movement_service import execute_reaction_movement
    session, caster, combat, _, _, ward = shield_battle
    await prepare(client, db_session, shield_battle, combat_turn_intent, caster_kind=caster_kind, missile=True)
    for entity in (session, caster, combat, ward):
        await db_session.refresh(entity)
    combat_server_dice(damage=[3])
    moved = await execute_reaction_movement(db_session, session=session, combat=combat, actor=ward,
        path=[{'x': 7, 'y': 5}], protected_target_id='target')
    await db_session.commit()
    assert moved['distance_ft'] == 5 and len(moved['ready_action_results']) == 1
    assert not moved['ready_action_results'][0].get('reaction_prompt')
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert ward.hp_current == 88 and ward.spell_slots == {'1st': 3}, moved['ready_action_results']
    assert combat.turn_states[ward.id]['reaction_used'] and PENDING_MOVE not in combat.turn_states[ward.id]


@pytest.mark.parametrize('downed', [False, True])
async def test_ai_move_continues_into_hazard_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, downed):
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, missile=True)
    if downed: ward.hp_current = 1
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    await release_saved_ready(client, url, headers)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    # AI avoids known hazards when planning. Change the next square while its
    # frozen route waits for a reaction; resumption must evaluate the live terrain.
    await db_session.refresh(combat)
    combat.grid_data = {'6_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    answer = choice(ward, combat, await saved_defense(client, url, headers, ward))
    result = await client.post(url + '/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == result.json()
    await db_session.refresh(ward)
    assert ward.hp_current == (0 if downed else 97)
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    assert (done.json()['damage'] == 0) == downed
    await db_session.refresh(combat)
    assert not combat.turn_states[ward.id].get('ai_attack_continuation')
    assert decision.await_count == 1


async def test_two_readied_spells_share_ai_movement_parent(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(known_spells=['魔法飞弹'], spell_slots={'1st': 2},
        concentration=build_ready_spell_concentration_name('魔法飞弹'))
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    ready = build_ready_spell_payload(actor_id='target', actor_name=enemy['name'], target_id=ward.id,
        target_name=ward.name, spell_name='魔法飞弹', spell_level=1, slot_already_consumed=True)
    combat.turn_states = {**combat.turn_states, 'target': {'ready_action': ready}}
    await db_session.commit()
    combat_server_dice(d20=[10, 15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    await release_saved_ready(client, url, headers)
    assert waiting.status_code == 200, waiting.text
    first = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, await saved_defense(client, url, headers, ward), 'decline'))
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt']['trigger'] == 'magic_missile'
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409
    second = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, first.json()['reaction_prompt']))
    assert second.status_code == 200 and not second.json()['pending_movement'], second.text
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert len(done.json()['ready_action_results']) == 2
    assert [item['damage'] for item in done.json()['ready_action_results']] == [6, 0]
    assert decision.await_count == 1
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.turn_states[ward.id]['movement_used'] == 2 and ward.hp_current == 94


async def test_invalid_ai_approach_does_not_strand_turn(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    _, _, combat, headers, _, ward = shield_battle
    url, request, source, decision = await setup_ai_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    ward.conditions = ['frightened']
    ward.condition_durations = {'frightened': {'source_id': 'target', 'duration': 10}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    await db_session.refresh(combat)
    await db_session.refresh(ward)
    assert combat.entity_positions[ward.id] == {'x': 8, 'y': 5}
    assert not combat.turn_states[ward.id].get('ai_attack_continuation')
    assert not combat.turn_states[source].get('reaction_used')
    assert ward.hp_current == 100 and decision.await_count == 1


async def test_human_taking_control_finishes_move_without_old_ai_attack(client, db_session, shield_battle,
        sample_user, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.character_control_service import set_character_control
    session, _, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch, missile=True)
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    await release_saved_ready(client, url, headers)
    assert waiting.status_code == 200, waiting.text
    await db_session.refresh(session)
    set_character_control(session, ward, user_id=sample_user.id)
    await db_session.commit()
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, await saved_defense(client, url, headers, ward)))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.entity_positions[ward.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[ward.id]['movement_used'] == 2
    assert not combat.turn_states[ward.id]['action_used']
    assert 'ai_attack_continuation' not in combat.turn_states[ward.id]
    assert session.game_state['enemies'][0]['hp_current'] == 100
    rejected = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert rejected.status_code == 400, rejected.text
    assert decision.await_count == 1


def test_ordinary_move_without_request_id_never_creates_ai_parent():
    from types import SimpleNamespace
    from services.combat_ai_move_continuation_service import record_ai_move_result
    combat = SimpleNamespace(turn_states={'hero': {'movement_used': 2}})
    record_ai_move_result(combat, 'hero', SimpleNamespace(request_id=None), {})
    assert combat.turn_states == {'hero': {'movement_used': 2}}


@pytest.mark.parametrize('kind', ['shield', 'decline'])
async def test_ai_approach_opportunity_attack_uses_same_saved_parent(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind):
    session, caster, combat, headers, _, ward = shield_battle
    url, request, _, decision = await setup_ai_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    for entity in (session, caster, combat): await db_session.refresh(entity)
    caster.concentration = None
    state = deepcopy(combat.turn_states)
    state[caster.id].pop('ready_action', None)
    combat.turn_states = state
    guard = {'id': 'guard', 'name': 'Guard', 'hp_current': 100, 'conditions': [],
        'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 6},
        'actions': [{'name': 'Sword', 'type': 'melee', 'attack_bonus': 6, 'damage_dice': '1d6', 'damage_type': 'slashing'}]}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], guard]}
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 8, 'y': 6}}
    await db_session.commit()
    combat_server_dice(d20=[10, 15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=request)
    await release_saved_ready(client, url, headers)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(combat)
    assert combat.turn_states[ward.id][PENDING_MOVE]['phase'] == 'opportunity'
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 5}
    resolved = await client.post(url + '/reaction', headers=headers,
        json=choice(ward, combat, await saved_defense(client, url, headers, ward), kind))
    assert resolved.status_code == 200 and not resolved.json()['pending_movement'], resolved.text
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200 and done.json()['next_turn_index'] == 2, done.text
    assert len(done.json()['opportunity_attacks']) == 1
    assert not done.json()['ready_action_results']
    assert decision.await_count == 1
    await db_session.refresh(ward)
    await db_session.refresh(combat)
    assert (ward.hp_current == 100) == (kind == 'shield')
    assert combat.turn_states[ward.id]['movement_used'] == 2
