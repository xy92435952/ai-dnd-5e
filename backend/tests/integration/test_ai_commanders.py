"""AI Commander's Strike pays a real attack and resumes after the ally acts."""
from copy import deepcopy

import pytest

from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_command(db, fixture, monkeypatch, *, level=10, automatic=False, ranged=False):
    from services.character_control_service import set_character_control
    session, combat, hero, actor, headers, _, _ = fixture
    url, body, decision = await setup_ai(db, fixture, monkeypatch, 'commanders', level=level)
    decision.return_value.update(maneuver_target_id=hero.id, commanders_is_ranged=ranged)
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'reaction_used': False}}
    hero.equipment = {'weapons': [{'name': 'Longbow' if ranged else 'Longsword', 'equipped': True,
        **({'ammo': 10} if ranged else {'attack_grip': 'one_handed'})}]}
    hero.class_resources = {}
    if automatic:
        set_character_control(session, hero, user_id=None)
    await db.commit()
    return url, body, decision


def choice(combat, hero, prompt, *, decline=False, ranged=False):
    return {'character_id': hero.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'target_id': 'target', 'reaction_type': 'decline' if decline else 'commanders_ranged' if ranged else 'commanders_melee'}


@pytest.mark.parametrize('level,faces', [(3, 8), (10, 10), (18, 12), (20, 12)])
@pytest.mark.parametrize('mode', ['human', 'auto', 'decline'])
async def test_ai_commander_forgoes_one_attack_and_ally_owns_reaction(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, level, faces, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch, level=level, automatic=mode == 'auto')
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['damage'] == 0
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert combat.current_turn_index == 2
    state = combat.turn_states[actor.id]
    assert state['attacks_made'] == state['attacks_forgone'] == 1 and state['bonus_action_used']
    assert actor.class_resources['superiority_dice_remaining'] == 2
    snapshot = await client.get(url, headers=headers)
    assert 'ai_attack_continuation' not in snapshot.text and 'pending_commanders_resolution' not in snapshot.text
    if mode != 'auto':
        assert first.json()['pending_save']
        assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409
        prompt = snapshot.json()['turn_states'][hero.id]['pending_commanders_attack']
        answer = choice(combat, hero, prompt, decline=mode == 'decline')
        reaction = await client.post(url + '/reaction', headers=headers, json=answer)
        assert reaction.status_code == 200 and reaction.json()['ai_turn_resumable'], reaction.text
        assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == reaction.json()
    else:
        assert first.json()['ai_turn_resumable'] and not first.json()['pending_save']
    await db_session.refresh(combat)
    assert combat.turn_states[hero.id]['reaction_used'] is (mode != 'decline')
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200, final.text
    attacks = 1 if level < 5 else 2 if level < 11 else 3 if level < 20 else 4
    assert final.json()['damage'] == (attacks - 1) * 9
    commanded = final.json()['commanders_result']['reaction_effect']
    damage = commanded.get('damage', 0)
    if mode != 'decline':
        assert commanded['maneuver_damage']['faces'] == faces and damage > 0
    await db_session.refresh(session)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - damage - (attacks - 1) * 9
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[actor.id]['attacks_made'] == attacks
    assert combat.turn_states[actor.id]['attacks_forgone'] == 1
    assert decision.await_count == 1


@pytest.mark.parametrize('mode', ['crit', 'miss', 'ranged', 'victory'])
async def test_commanded_attack_damage_does_not_replace_source_weapon_results(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch, ranged=mode == 'ranged')
    if mode == 'victory':
        game = deepcopy(session.game_state)
        game['enemies'][0]['hp_current'] = 1
        session.game_state = game
        await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    combat_server_dice(d20=[20 if mode == 'crit' else 1 if mode == 'miss' else 15], damage=[3])
    answer = choice(combat, hero, first.json()['reaction_prompt'], ranged=mode == 'ranged')
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and response.json()['ai_turn_resumable'], response.text
    assert not response.json()['combat_over']
    effect = response.json()['reaction_effect']
    if mode == 'crit': assert effect['maneuver_damage']['count'] == 2
    if mode == 'miss': assert effect['damage'] == 0
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200, final.text
    assert final.json()['damage'] == (0 if mode == 'victory' else 9)
    assert final.json()['combat_over'] is (mode == 'victory')
    if mode == 'ranged':
        await db_session.refresh(hero)
        assert hero.equipment['weapons'][0]['ammo'] == 9
    assert decision.await_count == 1


@pytest.mark.parametrize('stage', ['ai', 'reaction'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_command_commit_failure_and_lost_response_never_double_pay(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, stage, after_commit):
    from api.combat import ai_turn
    from services import combat_commanders_service
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch, ranged=True)
    module = ai_turn if stage == 'ai' else combat_commanders_service
    commit = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await commit(db, session, **kwargs)
        raise RuntimeError('command response lost')
    combat_server_dice(d20=[15], damage=[3])
    if stage == 'ai':
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='command response lost'):
            await client.post(url + '/ai-turn', headers=headers, json=body)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == (409 if stage == 'ai' and after_commit else 200), waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_commanders_attack']
    answer = choice(combat, hero, prompt, ranged=True)
    if stage == 'reaction':
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='command response lost'):
            await client.post(url + '/reaction', headers=headers, json=answer)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(hero)
        assert hero.equipment['weapons'][0]['ammo'] == (9 if after_commit else 10)
    release = await client.post(url + '/reaction', headers=headers, json=answer)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 9, final.text
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert actor.class_resources['superiority_dice_remaining'] == 2 and hero.equipment['weapons'][0]['ammo'] == 9
    assert session.game_state['enemies'][0]['hp_current'] == 100 - 9 - release.json()['reaction_effect']['damage']
    assert decision.await_count == (2 if stage == 'ai' and not after_commit else 1)


async def test_commanded_ally_owner_and_ai_driver_handoff(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    from datetime import datetime, timedelta
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.ws_manager import ws_manager
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch)
    guest = User(id=str(uuid4()), username=f'command-owner-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host = SessionMember(session_id=session.id, user_id=hero.user_id, role='host', last_seen_at=now)
    db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id,
        character_id=hero.id, role='player', last_seen_at=now)])
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    sent = AsyncMock()
    monkeypatch.setattr(ws_manager, 'send_to_user', sent)
    monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    events = [(call.args[1], call.args[2]) for call in sent.await_args_list]
    assert events and all('ai_attack_continuation' not in str(event) and 'pending_commanders_resolution' not in str(event)
        for _, event in events)
    assert all('pending_commanders_attack' not in str(event) and not event.get('reaction_prompt')
        for uid, event in events if uid == hero.user_id)
    assert any(event.get('reaction_prompt', {}).get('trigger') == 'commanders_strike'
        for uid, event in events if uid == guest.id)
    host_view = (await client.get(url, headers=headers)).json()
    assert 'pending_commanders_attack' not in host_view['turn_states'][hero.id]
    guest_view = (await client.get(url, headers=guest_headers)).json()
    answer = choice(combat, hero, guest_view['turn_states'][hero.id]['pending_commanders_attack'])
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    release = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    host.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    final = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 9, final.text
    assert decision.await_count == 1
    completed = [call.args[2] for call in sent.await_args_list if (call.args[2].get('dice_result') or {}).get('commanders_result')]
    assert completed and all(event['dice_result']['commanders_result']['actor_id'] == hero.id for event in completed)
    assert all(event['dice_result']['attack'] == final.json()['attack_result'] for event in completed)


@pytest.mark.parametrize('mode', ['used', 'dead', 'unperceived', 'outsider', 'no_dice', 'bonus_used', 'no_ammo'])
async def test_command_revalidates_plan_before_payment(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch, ranged=mode == 'no_ammo')
    if mode == 'used': combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': True}}
    if mode == 'dead': hero.hp_current = 0
    if mode == 'unperceived': hero.conditions = ['blinded', 'deafened']
    if mode == 'outsider': decision.return_value['maneuver_target_id'] = 'target'
    if mode == 'no_dice': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'bonus_used':
        # A previously composed plan spends its bonus on Rally first; the
        # command must revalidate the now-used bonus instead of paying again.
        actor.class_resources = {**actor.class_resources, 'maneuvers_known': ['commanders', 'rally']}
        hero.hp_current = 5
        decision.return_value.update(bonus_maneuver='rally', bonus_target_id=hero.id)
    if mode == 'no_ammo': hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 0}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and not first.json().get('pending_save'), first.text
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'no_dice' else 2 if mode == 'bonus_used' else 3)
    assert not combat.turn_states[actor.id].get('attacks_forgone')


@pytest.mark.parametrize('mode', ['shield', 'concentration', 'source_downed', 'source_stunned'])
async def test_commanded_attack_nested_reaction_finishes_before_original_ai_turn(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, mode):
    from uuid import uuid4
    from models import Character
    from services.character_control_service import set_character_control
    from services.dnd_rules import calc_derived
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch)
    target = actor
    if mode in {'shield', 'concentration'}:
        target = Character(id=str(uuid4()), session_id=session.id, name='Defender', race='Human',
            char_class='Wizard' if mode == 'shield' else 'Fighter', level=10,
            ability_scores=deepcopy(actor.ability_scores), hp_current=60,
            derived={**calc_derived('Wizard' if mode == 'shield' else 'Fighter', 10, actor.ability_scores), 'hp_max': 60, 'ac': 18},
            equipment={}, is_player=False, conditions=[], class_resources={'indomitable_remaining': 1},
            known_spells=['Shield'] if mode == 'shield' else [], spell_slots={'1st': 2},
            concentration='Bless' if mode == 'concentration' else None)
        db_session.add(target)
        await db_session.flush()
        set_character_control(session, target, user_id=session.user_id)
        session.game_state = {**session.game_state, 'companion_ids': [actor.id, target.id]}
        combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'name': target.name}]
        combat.entity_positions = {**combat.entity_positions, target.id: {'x': 4, 'y': 5}}
    elif mode == 'source_downed': actor.hp_current = 1
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    answer = {**choice(combat, hero, first.json()['reaction_prompt']), 'target_id': target.id}
    combat_server_dice(d20=[15, 1], damage=[3])
    reaction = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reaction.status_code == 200, reaction.text
    if mode in {'shield', 'concentration'}:
        assert reaction.json()['pending_save'] and not reaction.json()['ai_turn_resumable']
        assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409
        kind = 'shield' if mode == 'shield' else 'indomitable'
        prompt = reaction.json()['reaction_prompt']
        combat_server_dice(d20=[20], damage=[3])
        child = {'character_id': target.id, 'combat_id': combat.id, 'target_id': prompt.get('attacker_id') or target.id,
            'reaction_type': kind, 'pending_reaction_id': prompt['pending_reaction_id']}
        completed = await client.post(url + '/reaction', headers=headers, json=child)
        assert completed.status_code == 200 and completed.json()['ai_turn_resumable'], completed.text
        assert not completed.json()['pending_save']
        assert (await client.post(url + '/reaction', headers=headers, json=answer)).json()['ai_turn_resumable']
        assert (await client.post(url + '/reaction', headers=headers, json=child)).json() == completed.json()
    if mode == 'source_stunned':
        actor.conditions = ['stunned']
        await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200, final.text
    assert final.json()['damage'] == (0 if mode.startswith('source_') else 9)
    await db_session.refresh(actor)
    await db_session.refresh(target)
    await db_session.refresh(combat)
    assert 'ai_attack_continuation' not in combat.turn_states[actor.id]
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == 1
    if mode == 'shield':
        assert target.hp_current == 60 and target.spell_slots['1st'] == 1
        assert final.json()['commanders_result']['reaction_effect']['damage'] == 0
    if mode == 'concentration': assert target.concentration == 'Bless' and target.class_resources['indomitable_remaining'] == 0
    if mode == 'source_downed': assert actor.hp_current == 0


async def test_actual_context_server_plan_and_automatic_ally_response(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    from services.combat_ai_options import build_decision_options, select_decision
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch, automatic=True, ranged=True)
    async def choose(**kwargs):
        plans = build_decision_options(**{key: kwargs[key] for key in ('actor', 'actor_is_enemy', 'all_characters',
            'all_enemies', 'positions', 'grid_data', 'battlefield')})
        command = next(plan for plan in plans if plan.get('attack_maneuver') == 'commanders'
            and plan['commanders_is_ranged'])
        return select_decision(plans, {'option_id': command['option_id'], 'maneuver_target_id': actor.id, 'target_id': hero.id})
    decision.side_effect = choose
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['ai_turn_resumable'], first.text
    assert first.json()['dice_result']['commanders_result']['reaction_effect']['target_id'] == 'target'
    assert first.json()['commanders_result']['actor_id'] == hero.id
    enemy = next(entry for entry in first.json()['target_results'] if entry['target_id'] == 'target')
    await db_session.refresh(session)
    assert enemy['hp_current'] == session.game_state['enemies'][0]['hp_current']
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 9, final.text
    assert decision.await_count == 1


@pytest.mark.parametrize('lethal', [False, True])
async def test_remaining_attack_movement_waits_for_ready_without_repeating_command(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, lethal):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_command(db_session, maneuver_battle, monkeypatch)
    actor.hp_current = 1 if lethal else 30
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
    combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 3, 'y': 6}}
    states = deepcopy(combat.turn_states)
    states[hero.id]['ready_action'] = build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
        target_id=actor.id, target_name=actor.name, is_ranged=True)
    combat.turn_states = states
    await db_session.commit()
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    decline = choice(combat, hero, first.json()['reaction_prompt'], decline=True)
    released = await client.post(url + '/reaction', headers=headers, json=decline)
    assert released.status_code == 200 and released.json()['ai_turn_resumable'], released.text
    moving = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert moving.status_code == 200 and moving.json()['pending_movement'], moving.text
    prompt = moving.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == hero.id
    assert moving.json()['commanders_result']['reaction_effect']['reaction_type'] == 'decline'
    combat_server_dice(d20=[15], damage=[3])
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': actor.id,
        'reaction_type': 'ready_attack', 'pending_reaction_id': prompt['pending_reaction_id']}
    response = await client.post(url + '/reaction', headers=headers, json=answer)
    assert response.status_code == 200 and not response.json()['pending_movement'], response.text
    assert not response.json().get('reaction_prompt')
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == response.json()
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == (0 if lethal else 9), final.text
    assert final.json()['dice_result']['commanders_result']['reaction_effect']['reaction_type'] == 'decline'
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert hero.equipment['weapons'][0]['ammo'] == 9
    assert 'ai_attack_continuation' not in combat.turn_states[actor.id]
    assert decision.await_count == 1


@pytest.mark.parametrize('multiplayer', [False, True])
async def test_manual_attack_then_ai_command_and_surge_survive_driver_handoff(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, multiplayer):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from unittest.mock import AsyncMock
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    from services.combat_turn_state_service import attacks_this_turn
    from services.ws_manager import ws_manager
    from tests.integration.test_ai_control_handoff_budget import attack
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decisions = await setup_command(db_session, maneuver_battle, monkeypatch)
    actor.class_resources = {**actor.class_resources, 'action_surge_remaining': 1}
    owner_headers = headers
    host = None
    if multiplayer:
        now = datetime.utcnow()
        guest = User(id=str(uuid4()), username=f'budget-owner-{uuid4()}', password_hash='unused')
        db_session.add(guest)
        session.is_multiplayer, session.host_user_id = True, hero.user_id
        host = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id, role='host', last_seen_at=now)
        db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id,
            character_id=actor.id, role='player', last_seen_at=now)])
        set_character_control(session, actor, user_id=guest.id)
        owner_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
        monkeypatch.setattr(ws_manager, 'online_users', AsyncMock(return_value=[hero.user_id, guest.id]))
    else:
        set_character_control(session, actor, user_id=hero.user_id)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    base = {**body, 'entity_id': actor.id, 'combat_id': combat.id}
    await attack(client, url, base, owner_headers)
    await db_session.refresh(session)
    manual_damage = 100 - session.game_state['enemies'][0]['hp_current']
    paid = await client.post(url + '/class-feature', headers=owner_headers,
        json={**base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
    assert paid.status_code == 200, paid.text
    changed = await client.post(f'/game/sessions/{session.id}/characters/{actor.id}/controller',
        headers=owner_headers, json={'kind': 'ai', 'policy': 'automatic'})
    assert changed.status_code == 200, changed.text
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    await db_session.refresh(combat)
    state = combat.turn_states[actor.id]
    assert state['attacks_made'] == 2 and state['additional_actions_remaining'] == 1
    assert state['ai_attack_continuation']['attacks_completed'] == 2
    snapshot = await client.get(url, headers=headers)
    assert all(private not in snapshot.text for private in ('ai_action_in_progress', 'ai_continue_turn', 'ai_start_token'))
    prompt = snapshot.json()['turn_states'][hero.id]['pending_commanders_attack']
    answer = choice(combat, hero, prompt)
    reacted = await client.post(url + '/reaction', headers=headers, json=answer)
    assert reacted.status_code == 200, reacted.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == reacted.json()
    if multiplayer:
        host.last_seen_at = now - timedelta(minutes=10)
        await db_session.commit()
        assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    final = await client.post(url + '/ai-turn', headers=owner_headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 18, final.text
    assert final.json()['commanders_result']['actor_id'] == hero.id
    await db_session.refresh(combat)
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert attacks_this_turn(combat.turn_states[actor.id]) == 3
    assert combat.turn_states[actor.id]['bonus_action_used']
    assert actor.class_resources['action_surge_remaining'] == 0
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert decisions.await_count == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100 - manual_damage - 18 - final.json()['commanders_result']['reaction_effect']['damage']
    assert (await client.post(url + '/ai-turn', headers=owner_headers, json=body)).status_code == 409
