"""An AI's paid hit grants real, owner-bound half-speed movement."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_maneuver(db, fixture, monkeypatch, *, level=10, automatic=False, self_target=False):
    from services.character_control_service import set_character_control
    session, combat, hero, actor, headers, _, _ = fixture
    url, body, decision = await setup_ai(db, fixture, monkeypatch, 'maneuvering', level=level)
    decision.return_value['maneuver_target_id'] = actor.id if self_target else hero.id
    states = deepcopy(combat.turn_states)
    states[hero.id]['reaction_used'] = False
    combat.turn_states = states
    if automatic:
        set_character_control(session, hero, user_id=None)
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
    await db.commit()
    return url, body, decision


def move_choice(combat, hero, prompt, *, decline=False):
    return {'character_id': hero.id, 'combat_id': combat.id, 'target_id': 'target',
        'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'decline' if decline else 'maneuver_move',
        **({} if decline else {'maneuver_move_path': [{'x': 5, 'y': 4}, {'x': 5, 'y': 3}]})}


@pytest.mark.parametrize('critical', [False, True])
async def test_real_context_selects_bound_beneficiary_and_critical_die(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, critical):
    from services.combat_ai_options import build_decision_options, select_decision
    _, _, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch)
    async def choose(**kwargs):
        plans = build_decision_options(**{key: kwargs[key] for key in
            ('actor', 'actor_is_enemy', 'all_characters', 'all_enemies', 'positions', 'grid_data', 'battlefield')})
        plan = next(plan for plan in plans if plan.get('attack_maneuver') == 'maneuvering'
            and plan.get('maneuver_target_id') == hero.id)
        return select_decision(plans, {'option_id': plan['option_id'], 'maneuver_target_id': 'target',
            '_maneuver_spent': True, '_last_attack': True, 'damage': 999})
    decision.side_effect = choose
    combat_server_dice(d20=[15, 20 if critical else 15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['reaction_prompt']['reactor_character_id'] == hero.id
    maneuver = response.json()['maneuver_results'][0]
    assert maneuver['attack_index'] == 1 and maneuver['damage_roll']['count'] == (2 if critical else 1)
    assert response.json()['damage'] == (30 if critical else 21)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_automatic_move_protects_only_original_target_opportunity_attack(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch, self_target=True)
    actor.hp_current = 30
    enemy = {'id': 'guard', 'name': 'Guard', 'hp_current': 30,
        'derived': {'hp_max': 30, 'ac': 12, 'attack_bonus': 10, 'damage_dice': '1d6', 'damage_modifier': 0},
        'actions': [{'name': 'Spear', 'damage': '1d6', 'attack_bonus': 10, 'reach': 5}]}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'guard', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'guard': {'x': 4, 'y': 7}}
    combat.turn_states = {**combat.turn_states, 'guard': {'reaction_used': False}, 'target': {'reaction_used': False}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200 and not response.json().get('pending_movement'), response.text
    movement = response.json()['maneuver_effect']['movement']
    assert movement['distance_ft'] == 15 and len(movement['opportunity_results']) == 1
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert movement['opportunity_results'][0]['attacker_id'] == 'guard'
    # The guard is next in initiative, so its new turn restores its reaction.
    assert combat.current_turn_index == 3 and not combat.turn_states['guard']['reaction_used']
    assert not combat.turn_states['target']['reaction_used']
    assert actor.hp_current < 30 and actor.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == 1


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12'), (20, '1d12')])
@pytest.mark.parametrize('decline', [False, True])
async def test_human_move_preserves_paid_hit_and_original_ai_turn(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, level, die, decline):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch, level=level)
    count = 1 if level < 5 else 2 if level < 11 else 3 if level < 20 else 4
    combat_server_dice(d20=[15], damage=[3])
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    waiting = first.json()
    assert waiting['pending_movement'] and waiting['damage'] == count * 9 + 3
    assert waiting['maneuver_results'][0]['die'] == die
    assert waiting['maneuver_results'][0]['attack_index'] == count - 1
    waiting_replay = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting_replay.status_code == 200 and waiting_replay.json() == waiting
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200 and 'ai_attack_continuation' not in snapshot.text
    prompt = snapshot.json()['turn_states'][hero.id]['pending_maneuver_move']
    answer = move_choice(combat, hero, prompt, decline=decline)
    if not decline:
        preview = await client.post(url + '/reaction-move-preview', headers=headers, json=answer)
        assert preview.status_code == 200 and preview.json()['cost_ft'] == 10, preview.text
    responses = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(response.status_code == 200 for response in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    assert responses[0].json()['ai_turn_resumable'] and not responses[0].json()['combat_over']
    await db_session.refresh(combat)
    assert combat.current_turn_index == 2 and combat.turn_states[hero.id]['reaction_used'] is not decline
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200, final.text
    result = final.json()
    assert result['damage'] == count * 9 + 3 and not result.get('pending_movement')
    assert result['maneuver_effect']['declined'] is decline
    terminal_replay = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert terminal_replay.status_code == 200 and terminal_replay.json() == result
    if not decline:
        assert result['maneuver_effect']['movement']['distance_ft'] == 10
        assert any(row.get('target_id') == hero.id and row.get('position') == {'x': 5, 'y': 3}
            for row in result['target_results'])
    assert decision.await_count == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


async def test_nested_hazard_replays_movement_and_resumes_ai_once(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch)
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 1}
    original_hp = hero.hp_current
    combat.grid_data = {'5_4': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_ability': 'dex', 'save_dc': 15, 'save_half': True}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    answer = move_choice(combat, hero, waiting.json()['reaction_prompt'])
    combat_server_dice(d20=[1], damage=[3])
    moved = await client.post(url + '/reaction', headers=headers, json=answer)
    assert moved.status_code == 200 and moved.json()['pending_movement'], moved.text
    assert not moved.json()['ai_turn_resumable']
    prompt = moved.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw'
    ai_wait = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert ai_wait.status_code == 200 and ai_wait.json()['pending_movement']
    assert ai_wait.json()['reaction_prompt']['pending_reaction_id'] == prompt['pending_reaction_id']
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).json() == ai_wait.json()
    combat_server_dice(d20=[20], damage=[3])
    child = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': hero.id,
        'reaction_type': 'indomitable', 'pending_reaction_id': prompt['pending_reaction_id']}
    done = await client.post(url + '/reaction', headers=headers, json=child)
    assert done.status_code == 200 and done.json()['ai_turn_resumable'], done.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json()['ai_turn_resumable']
    assert (await client.post(url + '/reaction', headers=headers, json=child)).json() == done.json()
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 21, final.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    assert hero.hp_current == original_hp - 1 and hero.class_resources['indomitable_remaining'] == 0
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3}
    assert decision.await_count == 1


@pytest.mark.parametrize('stage', ['ai', 'move'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_commit_failure_and_lost_response_keep_paid_hit_once(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, stage, after_commit):
    from api.combat import ai_turn
    from services import combat_maneuvering_service
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch)
    module = ai_turn if stage == 'ai' else combat_maneuvering_service
    commit = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('maneuver response lost')
    combat_server_dice(d20=[15], damage=[3])
    if stage == 'ai':
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='maneuver response lost'):
            await client.post(url + '/ai-turn', headers=headers, json=body)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    assert waiting.json()['damage'] == 21
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).json() == waiting.json()
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_maneuver_move']
    answer = move_choice(combat, hero, prompt)
    if stage == 'move':
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='maneuver response lost'):
            await client.post(url + '/reaction', headers=headers, json=answer)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(combat)
        assert combat.entity_positions[hero.id] == {'x': 5, 'y': 3 if after_commit else 5}
    release = await client.post(url + '/reaction', headers=headers, json=answer)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    final = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 21, final.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == (2 if stage == 'ai' and not after_commit else 1)


@pytest.mark.parametrize('mode', ['auto_retreat', 'self_retreat', 'self_decline', 'victory', 'hazard', 'prone', 'zero_speed'])
async def test_ai_beneficiary_moves_or_declines_without_waiting_for_driver(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    self_target = mode.startswith('self_')
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch,
        automatic=not self_target, self_target=self_target)
    if mode == 'self_retreat':
        actor.hp_current = 5
    elif mode == 'self_decline':
        actor.hp_current = actor.derived['hp_max']
    elif mode == 'victory':
        game = deepcopy(session.game_state)
        game['enemies'][0]['hp_current'] = 10
        session.game_state = game
    elif mode == 'hazard':
        combat.grid_data = {'4_5': {'type': 'hazard', 'damage_dice': '10d6', 'damage_type': 'fire'}}
    elif mode == 'prone':
        hero.conditions = ['prone']
    elif mode == 'zero_speed':
        hero.derived = {**hero.derived, 'base_speed': 0}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == 21 and not result.get('pending_movement')
    assert result['combat_over'] is (mode == 'victory')
    effect = result['maneuver_effect']
    assert effect['declined'] is (mode in {'self_decline', 'zero_speed'})
    if mode not in {'self_decline', 'zero_speed'}:
        assert effect['movement']['distance_ft'] == (0 if mode == 'prone' else 15)
        assert effect['movement']['cost_ft'] == 15
    if mode == 'hazard':
        assert not effect['movement']['hazards']
        assert {'x': 4, 'y': 5} not in effect['movement']['path']
    if mode == 'prone':
        await db_session.refresh(hero)
        assert 'prone' not in hero.conditions
    assert decision.await_count == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('lethal', [False, True])
async def test_automatic_move_waits_for_real_ready_attack_and_keeps_original_hit(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, lethal):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch, self_target=True)
    actor.hp_current = 1 if lethal else 30
    hero.class_resources = {}
    hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
    states = deepcopy(combat.turn_states)
    states[hero.id]['ready_action'] = build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
        target_id=actor.id, target_name=actor.name, is_ranged=True)
    combat.turn_states = states
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    prompt = waiting.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_attack' and prompt['reactor_character_id'] == hero.id
    await db_session.refresh(combat)
    attack_id = combat.turn_states[actor.id]['ai_attack_continuation']['ai_aftermath_id']
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'target_id': actor.id,
        'reaction_type': 'ready_attack', 'pending_reaction_id': prompt['pending_reaction_id']}
    combat_server_dice(d20=[15], damage=[3])
    release = await client.post(url + '/reaction', headers=headers, json=answer)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == release.json()
    from services.combat_command_service import combat_receipt
    await db_session.refresh(actor)
    await db_session.refresh(session)
    receipt = combat_receipt(session, f'damage:{attack_id}').response
    assert receipt['actor_state']['hp_current'] == actor.hp_current
    completed = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert completed.status_code == 200 and completed.json()['damage'] == 21, completed.text
    movement = completed.json()['maneuver_effect']['movement']
    assert movement['distance_ft'] == (5 if lethal else 15)
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert (actor.hp_current == 0) is lethal
    assert hero.equipment['weapons'][0]['ammo'] == 9
    assert decision.await_count == 1


async def test_beneficiary_owner_and_ai_driver_remain_separate_after_handoff(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.character_control_service import set_character_control
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch)
    guest = User(id=str(uuid4()), username=f'maneuver-owner-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host = SessionMember(session_id=session.id, user_id=hero.user_id, role='host', last_seen_at=now)
    db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id,
        character_id=hero.id, role='player', last_seen_at=now)])
    set_character_control(session, hero, user_id=guest.id)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    host_view = (await client.get(url, headers=headers)).json()
    assert 'pending_maneuver_move' not in host_view['turn_states'][hero.id]
    guest_view = (await client.get(url, headers=guest_headers)).json()
    answer = move_choice(combat, hero, guest_view['turn_states'][hero.id]['pending_maneuver_move'])
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    release = await client.post(url + '/reaction', headers=guest_headers, json=answer)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    host.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    final = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert final.status_code == 200 and final.json()['damage'] == 21, final.text
    assert decision.await_count == 1


@pytest.mark.parametrize('mode', ['miss', 'used', 'dead', 'unperceived', 'outsider', 'removed', 'no_dice', 'ranged'])
async def test_hit_revalidates_beneficiary_without_spending_invalid_plan(client, db_session,
        maneuver_battle, monkeypatch, combat_server_dice, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_maneuver(db_session, maneuver_battle, monkeypatch)
    if mode == 'used':
        combat.turn_states = {**combat.turn_states, hero.id: {'reaction_used': True}}
    if mode == 'dead': hero.hp_current = 0
    if mode == 'unperceived': hero.conditions = ['blinded', 'deafened']
    if mode == 'outsider': decision.return_value['maneuver_target_id'] = 'target'
    if mode == 'removed': combat.turn_order = [entry for entry in combat.turn_order if entry['character_id'] != hero.id]
    if mode == 'no_dice': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'ranged':
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
    # Preserve the current actor index when changing the roster.
    combat.current_turn_index = next(index for index, entry in enumerate(combat.turn_order) if entry['character_id'] == actor.id)
    await db_session.commit()
    if mode == 'removed': body = {**body, 'expected_turn_token': f'1:{combat.current_turn_index}:{actor.id}'}
    combat_server_dice(d20=[1 if mode == 'miss' else 15], damage=[3])
    first = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert first.status_code == 200, first.text
    if mode == 'ranged':
        assert first.json()['pending_movement'] and first.json()['damage'] == 13
        await db_session.refresh(actor)
        assert actor.equipment['weapons'][0]['ammo'] == 8
    else:
        assert not first.json().get('pending_movement') and not first.json()['maneuver_results']
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'no_dice' else 3)
