"""Standalone hazard waits recover without repeating the turn or teleport."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_indomitable_hazards import hazard_battle, choice  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_turn_start_indomitable_hazards import turn_hazard_battle, turn_request  # noqa: F401
from tests.integration.test_arcane_charge_indomitable import charge_battle  # noqa: F401
from tests.integration.test_hazard_concentration_choices import prepare_family, hazard_from_root
from tests.integration.test_banishment_moving_hazards import absent
from tests.integration.test_banishment_hit_protection_recovery import forbid_roll
from services.combat_death_save_service import turn_token

pytestmark = pytest.mark.integration


@pytest.fixture(params=['turn_start', 'delay_turn', 'arcane_charge'])
def standalone_family(request):
    return request.param, request.getfixturevalue('charge_battle' if request.param == 'arcane_charge' else 'turn_hazard_battle')


async def start(client, db, family, dice, phase):
    name, fixture = family
    kind = 'arcane_charge' if name == 'arcane_charge' else 'turn_start'
    case = await prepare_family(client, db, (kind, fixture), dice, environment_save=phase == 'hazard')
    session, actor, combat, headers, url, endpoint, command = case
    if name == 'delay_turn': endpoint = '/delay-turn'
    case = session, actor, combat, headers, url, endpoint, command
    if phase == 'hazard':
        actor.concentration = None
        await db.commit()
    dice(d20=[1], damage=[5])
    first = await client.post(url+endpoint, headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db.refresh(combat)
    assert bool(combat.turn_states[actor.id]['pending_indomitable']['continuation'].get('hazard_concentration')) is (phase != 'hazard')
    return case, first.json()['reaction_prompt']


async def finish(client, case, body):
    _, _, _, headers, url, endpoint, command = case
    replies = await asyncio.gather(*(client.post(url+'/reaction', headers=headers, json=body) for _ in range(2)))
    assert all(r.status_code == 200 for r in replies), [r.text for r in replies]
    result = replies[0].json()
    assert result == replies[1].json() and not result['pending_save']
    assert (await client.post(url+'/reaction', headers=headers, json=body)).json() == result
    root = await client.post(url+endpoint, headers=headers, json=command)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    return result, root.json()


@pytest.mark.parametrize('phase', ['hazard', 'ended', 'valid'])
@pytest.mark.parametrize('removed', [False, True])
@pytest.mark.parametrize('decision', ['indomitable', 'decline'])
async def test_absent_standalone_hazard_preserves_paid_turn_and_costs(client, db_session, standalone_family,
        combat_server_dice, monkeypatch, phase, removed, decision):
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, phase)
    session, actor, combat, headers, url, *_ = case
    await absent(db_session, case, phase, removed)
    for entity in (actor, combat): await db_session.refresh(entity)
    hp, resources, state, token = actor.hp_current, deepcopy(actor.class_resources), deepcopy(combat.turn_states[actor.id]), turn_token(combat)
    public = (await client.get(url, headers=headers)).json()['turn_states'][actor.id]['pending_indomitable']
    assert 'continuation' not in str(public)
    if phase != 'valid':
        assert public['cancelled_action'] == ('hazard' if phase == 'hazard' else 'concentration')
        assert not public['options']
    if phase == 'valid' and decision == 'indomitable':
        combat_server_dice(d20=[18], damage=[1])
    else:
        monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result, root = await finish(client, case, choice(actor, combat, prompt, decision))
    for entity in (actor, combat): await db_session.refresh(entity)
    assert actor.hp_current == hp and turn_token(combat) == token and actor.id not in combat.entity_positions
    for key in ('movement_used', 'reaction_used', 'bonus_action_used', 'action_surge_used_this_turn',
                'arcane_charge_used', 'additional_actions_remaining', 'attacks_made'):
        assert combat.turn_states[actor.id].get(key) == state.get(key)
    expected = deepcopy(resources)
    if phase == 'valid' and decision == 'indomitable': expected['indomitable_remaining'] -= 1
    assert actor.class_resources == expected
    assert actor.concentration == ('Bless' if phase == 'valid' and decision == 'indomitable' else None)
    assert not combat.turn_states[actor.id].get('pending_indomitable')
    kind = 'arcane_charge' if standalone_family[0] == 'arcane_charge' else 'turn_start'
    hazard = hazard_from_root(kind, root)
    assert hazard['rolled_damage'] == 5
    if phase == 'hazard':
        assert hazard['cancelled'] and hazard['final_damage'] == 0 and not hazard['applied']
        assert hazard['saving_throw']['d20'] == prompt['save_result']['d20']
    elif phase == 'ended':
        assert hazard['final_damage'] == 5 and hazard['concentration_choice_cancelled']
        assert hazard['concentration_check']['original_save']['d20'] == prompt['save_result']['d20']
    else:
        assert hazard['final_damage'] == 5 and hazard['concentration_check']['broke'] == (decision == 'decline')
    if phase != 'valid': assert result['cancelled'] and not result.get('dice_roll')
    if kind == 'arcane_charge': assert root['actor_state']['position'] is None


@pytest.mark.parametrize('phase', ['hazard', 'ended'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_cancellation_recovers_commit_failures_without_repeating_parent(client, db_session,
        standalone_family, combat_server_dice, monkeypatch, phase, after_commit):
    from services import arcane_charge_hazard_service, state_revision_service
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, phase)
    session, actor, combat, headers, url, *_ = case
    await absent(db_session, case, phase)
    for entity in (actor, combat): await db_session.refresh(entity)
    hp, resources, token = actor.hp_current, deepcopy(actor.class_resources), turn_token(combat)
    module = arcane_charge_hazard_service if standalone_family[0] == 'arcane_charge' else state_revision_service
    original = module.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await original(db, session, **kwargs)
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('standalone hazard response lost')
    monkeypatch.setattr(module, 'commit_revisioned', fault)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    body = choice(actor, combat, prompt)
    with pytest.raises(RuntimeError, match='standalone hazard response lost'):
        await client.post(url+'/reaction', headers=headers, json=body)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[actor.id].get('pending_indomitable')) is (not after_commit)
    await finish(client, case, body)
    for entity in (actor, combat): await db_session.refresh(entity)
    assert actor.hp_current == hp and actor.class_resources == resources and turn_token(combat) == token


@pytest.mark.parametrize('change', ['identity', 'target', 'spell', 'turn', 'position', 'missing_without_marker', 'invalid_die'])
async def test_cancelled_hazard_still_binds_original_event(client, db_session, standalone_family,
        combat_server_dice, monkeypatch, change):
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, 'hazard')
    session, actor, combat, headers, url, *_ = case
    await absent(db_session, case, 'hazard')
    for entity in (actor, combat): await db_session.refresh(entity)
    body = choice(actor, combat, prompt)
    if change == 'identity': body['pending_reaction_id'] += '-wrong'
    if change == 'target': body['target_id'] = 'foreign'
    if change == 'spell': body['pending_spell_id'] = 'foreign-spell'
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 19, 'y': 11}}
    if change == 'missing_without_marker':
        actor.class_resources = {key: value for key, value in actor.class_resources.items() if key != 'banishment'}
        body['reaction_type'] = 'decline'
    if change == 'invalid_die': body['indomitable_die'] = 'other'
    await db_session.commit()
    before = deepcopy((actor.class_resources, actor.hp_current, combat.turn_states, combat.entity_positions))
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(url+'/reaction', headers=headers, json=body)
    assert result.status_code == (400 if change == 'invalid_die' else 409), result.text
    for entity in (actor, combat): await db_session.refresh(entity)
    assert (actor.class_resources, actor.hp_current, combat.turn_states, combat.entity_positions) == before


@pytest.mark.parametrize('decision', ['indomitable', 'decline'])
async def test_changed_concentration_is_preserved_when_old_choice_closes(client, db_session, standalone_family,
        combat_server_dice, monkeypatch, decision):
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, 'ended')
    _, actor, combat, *_ = case
    await absent(db_session, case, 'ended')
    actor.concentration = 'Shield of Faith'
    await db_session.commit()
    hp, resources = actor.hp_current, deepcopy(actor.class_resources)
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    await finish(client, case, choice(actor, combat, prompt, decision))
    await db_session.refresh(actor)
    assert actor.hp_current == hp and actor.class_resources == resources and actor.concentration == 'Shield of Faith'


@pytest.mark.parametrize('phase', ['ended', 'valid'])
@pytest.mark.parametrize('decision', ['indomitable', 'decline'])
async def test_environment_and_concentration_receipts_finish_together(client, db_session, standalone_family,
        combat_server_dice, monkeypatch, phase, decision):
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, 'hazard')
    session, actor, combat, headers, url, *_ = case
    await db_session.refresh(actor)
    actor.concentration = 'Bless'
    await db_session.commit()
    first_choice = choice(actor, combat, prompt, 'decline')
    combat_server_dice(d20=[1], damage=[1])
    second = await client.post(url+'/reaction', headers=headers, json=first_choice)
    assert second.status_code == 200 and second.json()['pending_save'], second.text
    await absent(db_session, case, phase)
    await db_session.refresh(actor)
    hp = actor.hp_current
    if phase == 'valid' and decision == 'indomitable': combat_server_dice(d20=[18], damage=[1])
    else: monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result, root = await finish(client, case, choice(actor, combat, second.json()['reaction_prompt'], decision))
    old = (await client.post(url+'/reaction', headers=headers, json=first_choice)).json()
    assert not old['pending_save'] and not old['reaction_prompt']
    assert old['reaction_effect']['hazard'] == result['reaction_effect']['hazard']
    kind = 'arcane_charge' if standalone_family[0] == 'arcane_charge' else 'turn_start'
    assert hazard_from_root(kind, root) == result['reaction_effect']['hazard']
    await db_session.refresh(actor)
    assert actor.hp_current == hp


async def test_after_closing_absent_hazard_the_turn_can_continue(client, db_session, standalone_family,
        combat_server_dice, monkeypatch):
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, 'hazard')
    _, actor, combat, headers, url, *_ = case
    await absent(db_session, case, 'hazard')
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    await finish(client, case, choice(actor, combat, prompt))
    await db_session.refresh(combat)
    token = turn_token(combat)
    reply = await client.post(url+'/end-turn', headers=headers, json=turn_request(combat))
    assert reply.status_code == 200 and not reply.json()['pending_save'], reply.text
    await db_session.refresh(combat)
    assert turn_token(combat) != token and combat.turn_order[combat.current_turn_index]['character_id'] != actor.id


@pytest.mark.parametrize('phase', ['hazard', 'ended'])
async def test_cancelled_choice_privacy_handoff_and_deferred_boss_window(client, db_session, standalone_family,
        combat_server_dice, monkeypatch, sample_user, phase):
    from datetime import datetime
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    case, prompt = await start(client, db_session, standalone_family, combat_server_dice, phase)
    session, actor, combat, host, url, endpoint, command = case
    await absent(db_session, case, phase)
    await db_session.refresh(session)
    guest = User(id=str(uuid4()), username='standalone-hazard-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, sample_user.id
    set_character_control(session, actor, user_id=guest.id)
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'legendary_action_uses': 3, 'legendary_action_uses_remaining': 3,
        'legendary_actions': [{'id': 'detect', 'name': 'Detect', 'cost': 1}]}]}
    db_session.add_all([SessionMember(session_id=session.id, user_id=sample_user.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id, character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    body = choice(actor, combat, prompt)
    assert 'pending_indomitable' not in str((await client.get(url, headers=host)).json())
    view = (await client.get(url, headers=auth)).json()
    assert view['turn_states'][actor.id]['pending_indomitable']['cancellation_reason'] == 'participant_absent'
    assert 'continuation' not in str(view)
    assert (await client.post(url+'/reaction', headers=host, json=body)).status_code == 403
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[sample_user.id, guest.id]))
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    result = await client.post(url+'/reaction', headers=auth, json=body)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    assert not result.json().get('legendary_action_prompt')
    assert (await client.post(url+'/reaction', headers=auth, json=body)).json() == result.json()
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('continuation' not in str(data) and 'hazard_receipts' not in str(data) for _, data in events)
    assert all(not data.get('legendary_action_prompt') for uid, data in events if uid == guest.id)
    if standalone_family[0] != 'arcane_charge':
        assert any(data.get('legendary_action_prompt') for uid, data in events if uid == sample_user.id)
    parent_headers = auth if standalone_family[0] == 'arcane_charge' else host
    root = await client.post(url+endpoint, headers=parent_headers, json=command)
    assert root.status_code == 200 and not root.json()['pending_save'], root.text
    await db_session.refresh(session)
    set_character_control(session, actor, user_id=sample_user.id)
    await db_session.commit()
    assert (await client.post(url+'/reaction', headers=auth, json=body)).status_code == 403
    assert (await client.post(url+'/reaction', headers=host, json=body)).status_code == 200


@pytest.mark.parametrize('phase', ['hazard', 'ended'])
async def test_ai_parent_does_not_decide_again_when_next_actor_leaves(client, db_session, turn_hazard_battle,
        combat_server_dice, monkeypatch, phase):
    from unittest.mock import AsyncMock
    from services import ai_combat_agent
    session, hero, actor, combat, headers, url = turn_hazard_battle
    combat.turn_order = [combat.turn_order[-1], combat.turn_order[1], combat.turn_order[0]]
    if phase == 'ended':
        actor.concentration = 'Bless'
        combat.grid_data = {key: {k: v for k, v in cell.items() if k not in {'save_dc', 'save_ability'}}
            for key, cell in combat.grid_data.items()}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'dodge', 'target_id': hero.id, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[5])
    command = {'expected_turn_token': turn_token(combat)}
    first = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    case = session, actor, combat, headers, url, '/ai-turn', command
    await absent(db_session, case, phase)
    await db_session.refresh(actor)
    hp = actor.hp_current
    monkeypatch.setattr('services.dnd_dice.random.randint', forbid_roll)
    body = choice(actor, combat, first.json()['reaction_prompt'])
    result = await client.post(url+'/reaction', headers=headers, json=body)
    assert result.status_code == 200 and not result.json()['pending_save'], result.text
    assert (await client.post(url+'/reaction', headers=headers, json=body)).json() == result.json()
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 409
    for entity in (actor, combat): await db_session.refresh(entity)
    assert actor.hp_current == hp and actor.class_resources['indomitable_remaining'] == 2
    assert combat.current_turn_index == 1 and actor.id not in combat.entity_positions and decision.await_count == 1
