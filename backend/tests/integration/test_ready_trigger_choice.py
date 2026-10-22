"""Human Ready triggers are voluntary, persistent and owned by the moving parent."""
import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_ready_trigger_service import PROMPT, FRAME
from tests.integration.test_ready_precision import setup_ready, declare, incoming_battle  # noqa: F401
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401
from tests.integration.test_battle_master_maneuvering import maneuver_battle  # noqa: F401
from tests.integration.test_pushing_indomitable_hazards import pushing_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(client, db, battle, *, parry=False):
    session, hero, combat, headers, _ = battle
    actor, body, move = await setup_ready(db, battle, human=True)
    await declare(client, battle, body)
    await db.refresh(combat)
    combat.current_turn_index = 1
    if parry: hero.class_resources = {'maneuvers_known': ['parry'], 'superiority_dice_remaining': 2}
    await db.commit()
    return actor, move, f'/game/combat/{session.id}', headers


def choice(actor, combat, prompt, kind='ready_attack'):
    return {'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': kind,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': prompt['target_id']}


@pytest.mark.parametrize('kind', ['ready_attack', 'decline'])
@pytest.mark.parametrize('parry', [False, True])
async def test_choice_resumes_original_move_and_replays_without_extra_cost(client, db_session,
        incoming_battle, combat_server_dice, kind, parry):
    session, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle, parry=parry)
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    waiting = first.json()
    prompt = waiting['reaction_prompt']
    assert waiting['pending_movement'] and prompt['trigger'] == 'readied_attack'
    assert prompt['reactor_character_id'] == actor.id and prompt['resolution_stage'] == 'before_attack'
    assert waiting['ready_action_results'][0]['awaiting_attack']
    assert 'attack_result' not in waiting['ready_action_results'][0]
    assert FRAME not in str(waiting)
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 3 and hero.hp_current == 50
    assert not combat.turn_states[actor.id].get('reaction_used')
    assert combat.entity_positions[hero.id] == {'x': 6, 'y': 5}
    assert (await client.post(url + '/move', headers=headers, json=move)).json() == waiting
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['turn_states'][actor.id][PROMPT]['pending_reaction_id'] == prompt['pending_reaction_id']
    assert FRAME not in str(snapshot.json())
    blocked = await client.post(url + '/move', headers=headers, json={**move, 'request_id': str(uuid4())})
    assert blocked.status_code == 409
    command = choice(actor, combat, prompt, kind)
    combat_server_dice(d20=[10], damage=[6, 3])
    replies = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=command) for _ in range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert replies[0].json() == replies[1].json()
    result = replies[0].json()
    if parry and kind == 'ready_attack':
        assert result['pending_movement'] and result['reaction_prompt'].get('trigger') != 'readied_attack'
        defense = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'parry',
            'pending_reaction_id': result['reaction_prompt']['pending_reaction_id']}
        combat_server_dice(d20=[20], damage=[2])
        defended = await client.post(url + '/reaction', headers=headers, json=defense)
        assert defended.status_code == 200, defended.text
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    assert not final['pending_movement'] and len(final['ready_action_results']) == 1
    assert FRAME not in str(final)
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if kind == 'ready_attack' else 3)
    assert hero.hp_current == ((48 if parry else 44) if kind == 'ready_attack' else 50)
    assert bool(combat.turn_states[actor.id].get('reaction_used')) == (kind == 'ready_attack')
    assert ('ready_action' in combat.turn_states[actor.id]) == (kind == 'decline')
    if kind == 'ready_attack': assert FRAME not in combat.turn_states[actor.id]
    # The mover and reacting attacker receive different private snapshot views.
    recovered = (await client.post(url + '/reaction', headers=headers, json=command)).json()['movement_result']
    assert {k: v for k, v in recovered.items() if k != 'combat'} == {k: v for k, v in final.items() if k != 'combat'}


async def test_declining_one_trigger_preserves_the_next_opportunity(client, db_session,
        incoming_battle, combat_server_dice):
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    first = (await client.post(url + '/move', headers=headers, json=move)).json()
    ignored = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, first['reaction_prompt'], 'decline'))
    assert ignored.status_code == 200 and not ignored.json()['pending_movement'], ignored.text
    second_move = {**move, 'to_x': 6, 'to_y': 4, 'request_id': str(uuid4())}
    second = await client.post(url + '/move', headers=headers, json=second_move)
    assert second.status_code == 200 and second.json()['pending_movement'], second.text
    next_prompt = second.json()['reaction_prompt']
    assert next_prompt['pending_reaction_id'] != first['reaction_prompt']['pending_reaction_id']
    combat_server_dice(d20=[10], damage=[6, 3])
    accepted = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, next_prompt))
    assert accepted.status_code == 200 and not accepted.json()['pending_movement'], accepted.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    assert hero.hp_current == 44 and actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('after_commit', [False, True])
@pytest.mark.parametrize('kind', ['ready_attack', 'decline'])
async def test_choice_commit_fault_preserves_trigger_and_cost(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, after_commit, kind):
    from services import state_revision_service
    _, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    first = (await client.post(url + '/move', headers=headers, json=move)).json()
    command = choice(actor, combat, first['reaction_prompt'], kind)
    commit = state_revision_service.commit_revisioned
    async def fault(db, session, **kwargs):
        if db.sync_session.info.get(state_revision_service.COMBAT_BATCH_KEY):
            return await commit(db, session, **kwargs)
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('ready trigger commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fault)
    combat_server_dice(d20=[10], damage=[6, 3])
    with pytest.raises(RuntimeError, match='ready trigger commit fault'):
        await client.post(url + '/reaction', headers=headers, json=command)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', commit)
    combat_server_dice(d20=[10], damage=[6, 3])
    recovered = await client.post(url + '/reaction', headers=headers, json=command)
    assert recovered.status_code == 200 and not recovered.json()['pending_movement'], recovered.text
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if kind == 'ready_attack' else 3)
    assert hero.hp_current == (44 if kind == 'ready_attack' else 50)


@pytest.mark.parametrize('change', ['target', 'position', 'turn', 'reaction', 'ready'])
async def test_stale_acceptance_cannot_consume_resources(client, db_session, incoming_battle, change):
    _, _, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    first = (await client.post(url + '/move', headers=headers, json=move)).json()
    command = choice(actor, combat, first['reaction_prompt'])
    await db_session.refresh(combat)
    if change == 'target': command['target_id'] = 'enemy'
    if change == 'position': combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 1, 'y': 1}}
    if change == 'turn': combat.round_number = 2
    if change in {'reaction', 'ready'}:
        states = deepcopy(combat.turn_states)
        if change == 'reaction': states[actor.id]['reaction_used'] = True
        else: states[actor.id].pop('ready_action')
        combat.turn_states = states
    await db_session.commit()
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 409, response.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    if change in {'reaction', 'ready'}:
        command['reaction_type'] = 'decline'
        ignored = await client.post(url + '/reaction', headers=headers, json=command)
        assert ignored.status_code == 200 and not ignored.json()['pending_movement'], ignored.text


@pytest.mark.parametrize('handoff', ['none', 'host', 'ai'])
async def test_private_trigger_and_replay_follow_current_operator(client, db_session, incoming_battle,
        combat_server_dice, monkeypatch, handoff):
    from datetime import datetime
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, hero, combat, _, _ = incoming_battle
    actor, move, url, host = await prepare(client, db_session, incoming_battle)
    guest = User(id=str(uuid4()), username='ready-trigger-guest', password_hash='unused')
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
    first = await client.post(url + '/move', headers=host, json=move)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['reaction_prompt'] is None and FRAME not in str(first.json())
    assert all(FRAME not in str(call.args[2]) for call in sent.await_args_list)
    assert all(PROMPT not in str(call.args[2]) for call in sent.await_args_list if call.args[1] == hero.user_id)
    prompt = (await client.get(url, headers=auth)).json()['turn_states'][actor.id][PROMPT]
    command = choice(actor, combat, prompt)
    assert (await client.post(url + '/reaction', headers=host, json=command)).status_code == 403
    if handoff != 'none':
        await db_session.refresh(session)
        set_character_control(session, actor, user_id=hero.user_id if handoff == 'host' else None)
        await db_session.commit()
        assert (await client.post(url + '/reaction', headers=auth, json=command)).status_code == 403
    combat_server_dice(d20=[10], damage=[6, 3])
    controller = auth if handoff == 'none' else host
    result = await client.post(url + '/reaction', headers=controller, json=command)
    assert result.status_code == 200 and not result.json()['pending_movement'], result.text
    assert FRAME not in str(result.json())
    assert (await client.post(url + '/reaction', headers=controller, json=command)).json() == result.json()
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and hero.hp_current == 44


async def add_sentry(db, session, combat, hero, target):
    from models import Character
    from services.character_control_service import set_character_control
    from services.combat_ready_action_service import build_ready_attack_payload
    from services.dnd_rules import calc_derived
    scores = {'str': 16, 'dex': 16, 'con': 14, 'int': 10, 'wis': 10, 'cha': 10}
    actor = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id, name='Ready sentry',
        race='Human', char_class='Fighter', subclass='Battle Master', level=10, hp_current=50,
        ability_scores=scores, derived=calc_derived('Fighter', 10, scores, 'Battle Master'), is_player=False,
        conditions=[], condition_durations={}, equipment={'weapons': [{'name': 'Javelin', 'equipped': True}]},
        class_resources={'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3})
    db.add(actor)
    await db.flush()
    session.game_state = {**session.game_state, 'companion_ids': [*session.game_state.get('companion_ids', []), actor.id]}
    set_character_control(session, actor, user_id=hero.user_id)
    combat.turn_order = [*combat.turn_order, {'character_id': actor.id, 'name': actor.name}]
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 2, 'y': 5}}
    combat.turn_states = {**combat.turn_states, actor.id: {'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=actor.id, actor_name=actor.name,
            target_id=target.id, target_name=target.name, is_ranged=True, attack_maneuver='precision')}}
    await db.commit()
    return actor


@pytest.mark.parametrize('root_kind', ['normal', 'maneuver'])
async def test_ready_attack_choice_returns_through_nested_ready_movement(client, db_session,
        maneuver_battle, combat_server_dice, root_kind):
    from models import Character
    from tests.integration.test_ready_move_defenses import setup_chain
    session, combat, hero, _, headers, _, _ = maneuver_battle
    url, body, endpoint, ward, caster, _, _, _ = await setup_chain(client, db_session,
        maneuver_battle, root_kind=root_kind)
    states = deepcopy(combat.turn_states)
    states[str(caster)].pop('ready_action')
    combat.turn_states = states
    actor = await add_sentry(db_session, session, combat, hero, ward)
    first = await client.post(url + endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == actor.id
    command = choice(actor, combat, prompt)
    combat_server_dice(d20=[17], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=command)
    assert response.status_code == 200, response.text
    while response.json().get('reaction_prompt'):
        pending = response.json()['reaction_prompt']
        defender = await db_session.get(Character, pending['reactor_character_id'])
        response = await client.post(url + '/reaction', headers=headers, json=choice(defender, combat, pending, 'decline'))
        assert response.status_code == 200, response.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['reaction_used']
    assert not any(state.get('pending_movement_continuation') for state in combat.turn_states.values())
    replay = (await client.post(url + endpoint, headers=headers, json=body)).json()
    assert not replay.get('pending_movement')
    assert not (await client.post(url + '/reaction', headers=headers, json=command)).json().get('pending_movement')


async def test_ready_attack_choice_returns_to_paid_pushing_attack(client, db_session,
        pushing_battle, combat_server_dice):
    from models import Character
    from tests.integration.test_pushing_indomitable_hazards import prepare_hit
    session, combat, hero, ward, headers, url, _ = pushing_battle
    body = await prepare_hit(client, pushing_battle, combat_server_dice)
    for entity in (session, combat, hero, ward): await db_session.refresh(entity)
    combat.grid_data = {}
    actor = await add_sentry(db_session, session, combat, hero, ward)
    first = await client.post(url + '/damage-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_pushing'], first.text
    # The attack owner receives the sentry's choice through its saved pushing parent.
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][actor.id][PROMPT]
    command = choice(actor, combat, prompt)
    combat_server_dice(d20=[17], damage=[3])
    result = await client.post(url + '/reaction', headers=headers, json=command)
    assert result.status_code == 200, result.text
    while result.json().get('reaction_prompt'):
        pending = result.json()['reaction_prompt']
        defender = await db_session.get(Character, pending['reactor_character_id'])
        result = await client.post(url + '/reaction', headers=headers, json=choice(defender, combat, pending, 'decline'))
        assert result.status_code == 200, result.text
    final = (await client.post(url + '/damage-roll', headers=headers, json=body)).json()
    assert not final['pending_pushing'] and final['maneuver_effect']['distance_ft'] == 15
    assert final['damage_roll'] == first.json()['damage_roll']
    assert final['total_damage'] == first.json()['total_damage']
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_ignored_trigger_is_not_offered_again_after_another_sentry_pauses(client, db_session,
        incoming_battle, combat_server_dice):
    session, hero, combat, _, _ = incoming_battle
    actor, move, url, headers = await prepare(client, db_session, incoming_battle)
    second = await add_sentry(db_session, session, combat, hero, hero)
    first = (await client.post(url + '/move', headers=headers, json=move)).json()
    assert first['reaction_prompt']['reactor_character_id'] == actor.id
    ignored = await client.post(url + '/reaction', headers=headers,
        json=choice(actor, combat, first['reaction_prompt'], 'decline'))
    assert ignored.status_code == 200, ignored.text
    prompt = ignored.json()['reaction_prompt']
    assert prompt['reactor_character_id'] == second.id
    combat_server_dice(d20=[17], damage=[3])
    done = await client.post(url + '/reaction', headers=headers, json=choice(second, combat, prompt))
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    final = (await client.post(url + '/move', headers=headers, json=move)).json()
    assert len(final['ready_action_results']) == 2
    assert [entry['actor_id'] for entry in final['ready_action_results']] == [actor.id, second.id]
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
@pytest.mark.parametrize('kind', ['ready_attack', 'decline'])
async def test_enemy_ai_movement_waits_for_player_then_resumes_original_decision(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, action, kind):
    from tests.integration.test_ai_enemy_movement import setup_enemy_move
    from services.combat_ready_action_service import build_ready_attack_payload
    from services.dnd_rules import calc_derived
    session, actor, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, ready=False)
    actor.char_class, actor.subclass, actor.level = 'Fighter', 'Battle Master', 10
    actor.ability_scores = {**actor.ability_scores, 'str': 16}
    actor.derived = calc_derived('Fighter', 10, actor.ability_scores, actor.subclass)
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.class_resources = {'maneuvers_known': ['precision'], 'superiority_dice_remaining': 3}
    combat.turn_states = {**combat.turn_states, actor.id: {'action_used': True,
        'ready_action': build_ready_attack_payload(actor_id=actor.id, actor_name=actor.name,
            target_id='target', target_name='Moving monster', attack_maneuver='precision')}}
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_attack' and prompt['target_id'] == 'target'
    assert first.json()['entity_positions']['target'] == {'x': 6, 'y': 5}
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409
    combat_server_dice(d20=[17], damage=[3])
    answer = await client.post(url + '/reaction', headers=headers, json=choice(actor, combat, prompt, kind))
    assert answer.status_code == 200 and not answer.json()['pending_movement'], answer.text
    await db_session.refresh(actor)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if kind == 'ready_attack' else 3)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if kind == 'ready_attack' else 100)
    combat_server_dice(d20=[2], damage=[1])
    completed = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert completed.status_code == 200 and completed.json()['next_turn_index'] == 0, completed.text
    assert decision.await_count == 1
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if kind == 'ready_attack' else 100)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 2
