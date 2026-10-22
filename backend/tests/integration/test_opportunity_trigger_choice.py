"""A human chooses whether to spend a reaction before an opportunity roll."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_opportunity_trigger_service import FRAME, PROMPT
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_opportunity_precision import prepare, choice, make_master

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('kind', ['opportunity_attack', 'decline', 'precision', 'legacy'])
async def test_trigger_is_voluntary_and_replay_resumes_original_move(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, kind):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == 'opportunity_attack_offer' and prompt['resolution_stage'] == 'before_attack'
    assert 'attack_result' not in prompt and FRAME not in str(first.json())
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert not combat.turn_states[actor.id]['reaction_used'] and actor.class_resources['superiority_dice_remaining'] == 3
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5} and session.game_state['enemies'][0]['hp_current'] == 100
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    assert FRAME not in str(snapshot)
    if kind == 'legacy':
        # Pending ordinary moves written before nested OA depth was introduced.
        states = deepcopy(combat.turn_states)
        states[actor.id][FRAME]['context'].pop('movement_depth')
        combat.turn_states = states
        await db_session.commit()
    command = choice(actor, combat, prompt, 'decline' if kind == 'decline' else 'opportunity_attack')
    combat_server_dice(d20=[10 if kind == 'precision' else 17], damage=[3])
    if kind == 'decline':
        from unittest.mock import Mock
        attack = Mock(side_effect=AssertionError('ignoring an opportunity must not roll'))
        monkeypatch.setattr('services.combat_opportunity_attack_service.svc.resolve_melee_attack', attack)
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    if kind == 'precision':
        assert result['reaction_prompt']['trigger'] == 'weapon_attack_roll' and result['pending_movement']
        combat_server_dice(d20=[1], damage=[5, 3])
        response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, result['reaction_prompt']))
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    replay = await client.post(url + '/reaction', headers=headers, json=command)
    assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert FRAME not in combat.turn_states[actor.id] and PROMPT not in combat.turn_states[actor.id]
    assert combat.turn_states[actor.id]['reaction_used'] == (kind != 'decline')
    assert actor.class_resources['superiority_dice_remaining'] == (2 if kind == 'precision' else 3)
    assert session.game_state['enemies'][0]['hp_current'] == (100 if kind == 'decline' else 94)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 200
    assert decision.await_count == 1


@pytest.mark.parametrize('change', ['reaction', 'incapacitated', 'weapon', 'target', 'identity', 'turn', 'position'])
async def test_invalid_acceptance_spends_nothing_and_unavailable_trigger_can_be_ignored(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, change):
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    command = choice(actor, combat, first.json()['reaction_prompt'], 'opportunity_attack')
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    if change == 'reaction': combat.turn_states = {**combat.turn_states, actor.id: {**combat.turn_states[actor.id], 'reaction_used': True}}
    if change == 'incapacitated': actor.conditions = ['stunned']
    if change == 'weapon': actor.equipment = {'weapons': [{'name': 'Glaive', 'equipped': True}]}
    if change == 'target': command['target_id'] = actor.id
    if change == 'identity': command['pending_reaction_id'] = str(uuid4())
    if change == 'turn': combat.round_number += 1
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 1, 'y': 1}}
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == 100 and actor.class_resources['superiority_dice_remaining'] == 3
    if change in {'reaction', 'incapacitated', 'weapon'}:
        if change != 'weapon':
            snapshot = (await client.get(url, headers=headers)).json()
            assert snapshot['turn_states'][actor.id][PROMPT]['options'] == []
        response = await client.post(url + '/reaction', headers=headers, json={**command, 'reaction_type': 'decline'})
        assert response.status_code == 200 and not response.json()['pending_movement'], response.text
        await db_session.refresh(combat)
        assert FRAME not in combat.turn_states[actor.id]


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('kind', ['opportunity_attack', 'decline'])
async def test_choice_commit_failure_preserves_cost_and_replay(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, after_commit, kind):
    from services import state_revision_service
    session, actor, combat, headers, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    command = choice(actor, combat, first.json()['reaction_prompt'], kind)
    commit = state_revision_service.commit_revisioned

    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY): return await commit(db, session, **kwargs)
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('opportunity trigger lost response')

    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[17], damage=[3])
    with pytest.raises(RuntimeError, match='opportunity trigger lost response'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    combat_server_dice(d20=[17], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    assert combat.turn_states[actor.id]['reaction_used'] == (kind == 'opportunity_attack')
    assert session.game_state['enemies'][0]['hp_current'] == (94 if kind == 'opportunity_attack' else 100)


@pytest.mark.parametrize('handoff', ['none', 'host', 'ai'])
async def test_offer_is_private_and_current_controller_can_resume(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, actor, combat, host, url, request, _ = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    _, hero, _, _, _, _ = shield_battle
    guest = User(id=str(uuid4()), username='trigger-guest', password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    actor.user_id, actor.is_player = guest.id, True
    set_character_control(session, actor, user_id=guest.id)
    db_session.add_all([SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=datetime.utcnow()), SessionMember(session_id=session.id, user_id=guest.id,
        character_id=actor.id, role='player', last_seen_at=datetime.utcnow())])
    await db_session.commit()
    auth = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    first = await client.post(url + '/ai-turn', headers=host, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt'] is None and PROMPT not in str(first.json())
    assert sent.await_count and all(FRAME not in str(call.args[2]) for call in sent.await_args_list)
    assert all(PROMPT not in str(call.args[2]) for call in sent.await_args_list if call.args[1] == hero.user_id)
    snapshot = (await client.get(url, headers=auth)).json()
    assert FRAME not in str(snapshot)
    prompt = snapshot['turn_states'][actor.id][PROMPT]
    command = choice(actor, combat, prompt, 'opportunity_attack')
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    if handoff != 'none':
        await db_session.refresh(session)
        set_character_control(session, actor, user_id=hero.user_id if handoff == 'host' else None)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=auth, json=command)).status_code == 403
    controller = auth if handoff == 'none' else host
    restored = (await client.get(url, headers=controller)).json()['turn_states'][actor.id][PROMPT]
    assert restored['pending_reaction_id'] == prompt['pending_reaction_id']
    combat_server_dice(d20=[17], damage=[3])
    response = await client.post(url + '/reaction', headers=controller, json=command)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert (await client.post(url + '/reaction', headers=controller, json=command)).json() == response.json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][0]['hp_current'] == 94 and combat.turn_states[actor.id]['reaction_used']
    assert actor.class_resources['superiority_dice_remaining'] == 3


async def test_ignored_offer_stays_ignored_while_another_actor_chooses_precision(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    from models import Character
    session, second, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    _, first_actor, _, _, _, _ = shield_battle
    make_master(session, first_actor)
    destination = Character(id=str(uuid4()), user_id=first_actor.user_id, session_id=session.id, name='AI destination',
        char_class='Fighter', race='Human', level=1, is_player=False, hp_current=30, ability_scores=first_actor.ability_scores,
        derived={'hp_max': 30, 'ac': 15}, conditions=[], class_resources={})
    db_session.add(destination)
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state['companion_ids'], destination.id]}
    combat.entity_positions = {**combat.entity_positions, first_actor.id: {'x': 8, 'y': 4}, destination.id: {'x': 5, 'y': 5}}
    decision.return_value = {**decision.return_value, 'target_id': destination.id}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    ignored = choice(first_actor, combat, first.json()['reaction_prompt'], 'decline')
    response = await client.post(url + '/reaction', headers=headers, json=ignored)
    assert response.status_code == 200, response.text
    offered = response.json()['reaction_prompt']
    assert offered['reactor_character_id'] == second.id and offered['trigger'] == 'opportunity_attack_offer'
    combat_server_dice(d20=[10])
    accepted = choice(second, combat, offered, 'opportunity_attack')
    response = await client.post(url + '/reaction', headers=headers, json=accepted)
    assert response.status_code == 200, response.text
    prompt = response.json()['reaction_prompt']
    assert prompt['trigger'] == 'weapon_attack_roll' and prompt['reactor_character_id'] == second.id
    await db_session.refresh(combat)
    assert combat.turn_states[first_actor.id][FRAME]['decision'] == 'decline'
    replay = await client.post(url + '/reaction', headers=headers, json=ignored)
    assert replay.status_code == 200 and replay.json()['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    combat_server_dice(d20=[1], damage=[5, 3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(second, combat, prompt))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert len(response.json()['movement_result']['opportunity_attacks']) == 1
    for command in (ignored, accepted):
        replay = await client.post(url + '/reaction', headers=headers, json=command)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert FRAME not in combat.turn_states[first_actor.id] and FRAME not in combat.turn_states[second.id]
    assert not combat.turn_states[first_actor.id]['reaction_used'] and combat.turn_states[second.id]['reaction_used']
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5} and session.game_state['enemies'][0]['hp_current'] == 94
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 200
    assert decision.await_count == 1


async def test_ignored_offer_preserves_reaction_for_later_enemy(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch):
    session, actor, combat, headers, url, request, decision = await prepare(client, db_session, shield_battle, combat_turn_intent, monkeypatch)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[1] = {**deepcopy(enemies[0]), 'id': 'backup', 'name': 'Second mover'}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_order = [*combat.turn_order, {**combat.turn_order[-1], 'character_id': 'backup', 'name': 'Second mover'}]
    combat.entity_positions = {**combat.entity_positions, 'backup': {'x': 8, 'y': 7}}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200, first.text
    ignored = choice(actor, combat, first.json()['reaction_prompt'], 'decline')
    response = await client.post(url + '/reaction', headers=headers, json=ignored)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    response = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert response.status_code == 200 and response.json()['next_turn_index'] == 3, response.text
    decision.return_value = {**decision.return_value, '_destination': {'x': 6, 'y': 6}}
    response = await client.post(url + '/ai-turn', headers=headers, json={'expected_turn_token': '1:3:backup'})
    assert response.status_code == 200 and response.json().get('pending_movement'), response.text
    prompt = response.json()['reaction_prompt']
    assert prompt['target_id'] == 'backup' and prompt['pending_reaction_id'] != ignored['pending_reaction_id']
    await db_session.refresh(combat)
    assert not combat.turn_states[actor.id]['reaction_used']
    combat_server_dice(d20=[17], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, 'opportunity_attack'))
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.turn_states[actor.id]['reaction_used'] and FRAME not in combat.turn_states[actor.id]
    assert [enemy['hp_current'] for enemy in session.game_state['enemies']] == [100, 94]
    assert decision.await_count == 2
