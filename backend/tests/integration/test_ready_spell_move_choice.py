"""Voluntary Ready release, paid spell energy and independent movement survive retries."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_ready_trigger_service import PROMPT, FRAME
from services.combat_move_continuation_service import PENDING_MOVE
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle, choice as shield_choice  # noqa: F401
from tests.integration.test_ready_trigger_choice import choice

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, action_type, turn_intent, *, missile=True):
    session, actor, combat, headers, _, mover = battle
    actor.known_spells = ['Shield', 'Magic Missile']
    combat.entity_positions = {**combat.entity_positions, mover.id: {'x': 8, 'y': 5}}
    await db.commit()
    url = f'/game/combat/{session.id}'
    body = {'entity_id': actor.id, 'target_id': mover.id, 'action_type': action_type,
        'combat_id': combat.id, 'request_id': str(uuid4()), 'expected_turn_token': f'1:0:{actor.id}'}
    if action_type == 'spell':
        body.update(spell_name='魔法飞弹' if missile else '火焰射线', spell_level=1 if missile else 0)
    else:
        body.update(move_to_x=5, move_to_y=3)
    declared = await client.post(url + '/ready-action', headers=headers, json=body)
    assert declared.status_code == 200, declared.text
    ended = await client.post(url + '/end-turn', headers=headers, json=await turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    await db.refresh(actor)
    move = {'entity_id': mover.id, 'to_x': 7, 'to_y': 5, 'combat_id': combat.id,
        'expected_turn_token': f'1:1:{mover.id}', 'request_id': str(uuid4())}
    return url, move, deepcopy(actor.spell_slots)


@pytest.mark.parametrize('action_type', ['spell', 'move'])
@pytest.mark.parametrize('accept', [True, False])
async def test_release_or_ignore_resumes_paid_parent_exactly_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, action_type, accept):
    _, actor, combat, headers, _, mover = shield_battle
    url, move, slots = await prepare(client, db_session, shield_battle, action_type, combat_turn_intent)
    if action_type == 'spell': assert slots == {'1st': 2}
    initial = await client.post(url + '/move', headers=headers, json=move)
    assert initial.status_code == 200, initial.text
    waiting = initial.json()
    prompt = waiting['reaction_prompt']
    assert waiting['pending_movement'] and prompt['trigger'] == f'readied_{action_type}'
    assert prompt['resolution_stage'] == 'before_ready_action'
    assert FRAME not in str(waiting) and PENDING_MOVE not in str(waiting)
    assert (await client.post(url + '/move', headers=headers, json=move)).json() == waiting
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.spell_slots == slots and not combat.turn_states[actor.id]['reaction_used']
    assert combat.entity_positions[actor.id] == {'x': 5, 'y': 5}
    wrong = choice(actor, combat, prompt, 'ready_attack')
    assert (await client.post(url + '/reaction', headers=headers, json=wrong)).status_code == 409
    command = choice(actor, combat, prompt, f'ready_{action_type}' if accept else 'decline')
    combat_server_dice(d20=[10], damage=[3])
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    if accept and action_type == 'spell':
        assert result['pending_movement']
        assert result['reaction_prompt']['resolution_stage'] == 'before_hit_confirmation'
        defended = await client.post(url + '/reaction', headers=headers,
            json=shield_choice(mover, combat, result['reaction_prompt']))
        assert defended.status_code == 200 and not defended.json()['pending_movement'], defended.text
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    assert not final['pending_movement'] and len(final['ready_action_results']) == 1
    assert FRAME not in str(final) and PENDING_MOVE not in str(final)
    await db_session.refresh(actor)
    await db_session.refresh(mover)
    await db_session.refresh(combat)
    state = combat.turn_states[actor.id]
    assert bool(state['reaction_used']) == accept
    assert bool(state.get('ready_action')) != accept
    assert actor.spell_slots == slots and mover.hp_current == 100
    assert not any(s.get(PENDING_MOVE) for s in combat.turn_states.values())
    if accept: assert FRAME not in state
    if action_type == 'spell':
        assert bool(actor.concentration) != accept
        assert mover.spell_slots == {'1st': 2 if accept else 3}
    else:
        assert combat.entity_positions[actor.id] == {'x': 5, 'y': 3 if accept else 5}
        if accept:
            child = final['ready_action_results'][0]
            assert child['distance_ft'] == child['cost_ft'] == 10
            assert child['budget_ft'] == 30
    recovered = (await client.post(url + '/reaction', headers=headers, json=command)).json()['movement_result']
    assert {k: v for k, v in recovered.items() if k != 'combat'} == {k: v for k, v in final.items() if k != 'combat'}


@pytest.mark.parametrize('action_type', ['spell', 'move'])
async def test_ignored_trigger_can_release_on_next_movement(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, action_type):
    _, actor, combat, headers, _, mover = shield_battle
    url, move, slots = await prepare(client, db_session, shield_battle, action_type, combat_turn_intent, missile=False)
    first = (await client.post(url + '/move', headers=headers, json=move)).json()
    ignored = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, first['reaction_prompt'], 'decline'))
    assert ignored.status_code == 200 and not ignored.json()['pending_movement'], ignored.text
    move = {**move, 'to_y': 4, 'request_id': str(uuid4())}
    second = (await client.post(url + '/move', headers=headers, json=move)).json()
    assert second['reaction_prompt']['pending_reaction_id'] != first['reaction_prompt']['pending_reaction_id']
    combat_server_dice(d20=[1], damage=[3])
    released = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, second['reaction_prompt'], f'ready_{action_type}'))
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.spell_slots == slots and actor.concentration is None
    assert combat.turn_states[actor.id]['reaction_used'] and FRAME not in combat.turn_states[actor.id]
    assert combat.entity_positions[mover.id] == {'x': 7, 'y': 4}


@pytest.mark.parametrize('clear_declaration', [False, True])
async def test_lost_concentration_rejects_release_but_allows_parent_to_continue(client, db_session,
        shield_battle, combat_turn_intent, clear_declaration):
    from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
    session, actor, combat, headers, _, mover = shield_battle
    url, move, slots = await prepare(client, db_session, shield_battle, 'spell', combat_turn_intent)
    waiting = (await client.post(url + '/move', headers=headers, json=move)).json()
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    marker, actor.concentration = actor.concentration, None
    if clear_declaration:
        await clear_ready_spell_for_lost_concentration(db_session, session, actor, concentration_spell_name=marker)
    await db_session.commit()
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id][PROMPT]
    assert prompt['pending_reaction_id'] == waiting['reaction_prompt']['pending_reaction_id']
    command = choice(actor, combat, prompt, 'ready_spell')
    assert (await client.post(url + '/reaction', headers=headers, json=command)).status_code == 409
    result = await client.post(url + '/reaction', headers=headers, json={**command, 'reaction_type': 'decline'})
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    assert actor.spell_slots == slots and mover.hp_current == 100
    state = combat.turn_states[actor.id]
    assert not state.get('reaction_used') and not state.get('ready_action')
    assert FRAME not in state and PROMPT not in state


@pytest.mark.parametrize('action_type', ['spell', 'move'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_choice_transaction_failure_replays_one_release(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action_type, after_commit):
    from services import state_revision_service
    _, actor, combat, headers, _, mover = shield_battle
    url, move, slots = await prepare(client, db_session, shield_battle, action_type, combat_turn_intent)
    # No Shield here: a failed transaction must roll back actual damage/movement as well.
    mover.known_spells = []
    await db_session.commit()
    waiting = (await client.post(url + '/move', headers=headers, json=move)).json()
    command = choice(actor, combat, waiting['reaction_prompt'], f'ready_{action_type}')
    original = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('ready release commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[10], damage=[3])
    with pytest.raises(RuntimeError, match='ready release commit fault'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    combat_server_dice(d20=[10], damage=[3])
    result = await client.post(url + '/reaction', headers=headers, json=command)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(mover)
    assert actor.spell_slots == slots and actor.concentration is None
    assert mover.hp_current == (88 if action_type == 'spell' else 100)
    assert FRAME not in combat.turn_states[actor.id]


@pytest.mark.parametrize('clear_declaration', [False, True])
async def test_concentration_lost_after_ignored_trigger_cleans_private_decision(client, db_session,
        shield_battle, combat_turn_intent, clear_declaration):
    from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
    session, actor, combat, headers, _, _ = shield_battle
    url, move, slots = await prepare(client, db_session, shield_battle, 'spell', combat_turn_intent)
    waiting = (await client.post(url + '/move', headers=headers, json=move)).json()
    ignored = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, waiting['reaction_prompt'], 'decline'))
    assert ignored.status_code == 200, ignored.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    marker, actor.concentration = actor.concentration, None
    if clear_declaration:
        await clear_ready_spell_for_lost_concentration(db_session, session, actor, concentration_spell_name=marker)
        assert FRAME not in combat.turn_states[actor.id]
    await db_session.commit()
    next_move = {**move, 'to_y': 4, 'request_id': str(uuid4())}
    result = await client.post(url + '/move', headers=headers, json=next_move)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert FRAME not in str(result.json()) and PROMPT not in str(result.json())
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.spell_slots == slots and FRAME not in combat.turn_states[actor.id]


@pytest.mark.parametrize('action_type', ['spell', 'move'])
@pytest.mark.parametrize('handoff', ['none', 'host', 'ai'])
async def test_ready_choice_privacy_and_control_handoff(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action_type, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, actor, combat, host, _, mover = shield_battle
    url, move, slots = await prepare(client, db_session, shield_battle, action_type, combat_turn_intent)
    await db_session.refresh(session)
    host_id = session.user_id
    guest = User(id=str(uuid4()), username='ready-release-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, host_id
    actor.user_id = guest.id
    mover.is_player, mover.known_spells = True, []
    set_character_control(session, actor, user_id=guest.id)
    set_character_control(session, mover, user_id=host_id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=host_id, character_id=mover.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[host_id, guest.id]))
    waiting = await client.post(url + '/move', headers=host, json=move)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert waiting.json()['reaction_prompt'] is None
    assert all(FRAME not in str(call.args[2]) for call in sent.await_args_list)
    assert all(PROMPT not in str(call.args[2]) for call in sent.await_args_list if call.args[1] == host_id)
    snapshot = (await client.get(url, headers=host)).json()
    assert PROMPT not in str(snapshot) and FRAME not in str(snapshot)
    prompt = (await client.get(url, headers=auth)).json()['turn_states'][actor.id][PROMPT]
    command = choice(actor, combat, prompt, f'ready_{action_type}')
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    if handoff != 'none':
        await db_session.refresh(session)
        set_character_control(session, actor, user_id=host_id if handoff == 'host' else None)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=auth, json=command)).status_code == 403
    combat_server_dice(d20=[10], damage=[3])
    controller = auth if handoff == 'none' else host
    done = await client.post(url + '/reaction', headers=controller, json=command)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    assert FRAME not in str(done.json())
    assert (await client.post(url + '/reaction', headers=controller, json=command)).json() == done.json()
    await db_session.refresh(actor)
    await db_session.refresh(mover)
    assert actor.spell_slots == slots and mover.hp_current == (88 if action_type == 'spell' else 100)


@pytest.mark.parametrize('action_type', ['spell', 'move'])
@pytest.mark.parametrize('accept', [True, False])
@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
async def test_enemy_ai_keeps_original_decision_through_ready_release(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action_type, accept, action):
    from tests.integration.test_ai_enemy_movement import setup_enemy_move
    from services.combat_ready_action_service import build_ready_move_payload
    session, actor, combat, headers, _, _ = shield_battle
    # This fixture declares a legal, paid EK spell through the HTTP endpoint.
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action)
    if action_type == 'move':
        actor.concentration = None
        state = deepcopy(combat.turn_states[actor.id])
        state['ready_action'] = build_ready_move_payload(actor_id=actor.id, actor_name=actor.name,
            target_id='target', target_name='Moving monster', move_from={'x': 5, 'y': 5},
            move_to={'x': 5, 'y': 3}, move_distance=2)
        combat.turn_states = {**combat.turn_states, actor.id: state}
        await db_session.commit()
    slots = deepcopy(actor.spell_slots)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == f'readied_{action_type}'
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409
    combat_server_dice(d20=[2], damage=[3])
    done = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, prompt, f'ready_{action_type}' if accept else 'decline'))
    # Ignoring the first step offers a new trigger at the next step of the same route.
    if not accept and done.status_code == 200 and done.json()['pending_movement']:
        following = done.json()['reaction_prompt']
        assert following['pending_reaction_id'] != prompt['pending_reaction_id']
        done = await client.post(url + '/reaction', headers=headers,
            json=choice(actor, combat, following, 'decline'))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    combat_server_dice(d20=[2], damage=[1])
    final = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert final.status_code == 200 and final.json()['next_turn_index'] == 0, final.text
    assert decision.await_count == 1
    await db_session.refresh(actor)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert actor.spell_slots == slots
    assert session.game_state['enemies'][0]['hp_current'] == (88 if action_type == 'spell' and accept else 100)
    assert combat.turn_states['target']['movement_used'] == 2
    assert not combat.turn_states['target'].get('ai_attack_continuation')
