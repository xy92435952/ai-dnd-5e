"""AI's paid pushing hit resumes through the normal durable movement chain."""
from copy import deepcopy

import pytest

from services.combat_pushing_service import plan_push
from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_push(db, fixture, monkeypatch, *, level=10, ready=False):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = fixture
    url, body, decision = await setup_ai(db, fixture, monkeypatch, 'pushing', level=level)
    decision.return_value['maneuver_distance_ft'] = 15
    if ready:
        hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
        states = deepcopy(combat.turn_states)
        states[hero.id].update(reaction_used=False, ready_action=build_ready_attack_payload(
            actor_id=hero.id, actor_name=hero.name, target_id='target', target_name='Enemy', is_ranged=True))
        combat.turn_states = states
    await db.commit()
    plan = plan_push(combat, source_id=actor.id, target_id='target', distance_ft=15)
    return url, body, decision, plan


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12'), (20, '1d12')])
@pytest.mark.parametrize('success', [False, True])
async def test_push_is_last_attack_and_uses_shared_save_and_damage(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, level, die, success):
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _, plan = await setup_push(db_session, maneuver_battle, monkeypatch, level=level)
    count = 1 if level < 5 else 2 if level < 11 else 3 if level < 20 else 4
    combat_server_dice(d20=[*[15] * count, 20 if success else 1], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['damage'] == count * 9 + 3
    assert result['maneuver_results'][0]['attack_index'] == count - 1
    assert result['maneuver_results'][0]['die'] == die
    assert result['maneuver_effect']['distance_ft'] == (0 if success else plan['distance_ft'])
    await db_session.refresh(combat)
    await db_session.refresh(actor)
    assert combat.entity_positions['target'] == (plan['from'] if success else plan['to'])
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('stage', ['ai', 'child'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_paid_push_and_child_commit_faults_recover_once(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, stage, after_commit):
    from api.combat import ai_turn
    from services import combat_pushing_move_continuation_service as child
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision, plan = await setup_push(db_session, maneuver_battle, monkeypatch, ready=True)
    module = ai_turn if stage == 'ai' else child
    commit = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('pushing response lost')
    combat_server_dice(d20=[15, 15, 1], damage=[3])
    if stage == 'ai':
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='pushing response lost'):
            await client.post(url + '/ai-turn', headers=headers, json=body)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(actor)
        assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
        combat_server_dice(d20=[15, 15, 1], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == (409 if stage == 'ai' and after_commit else 200), waiting.text
    prompt = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_ready_trigger']
    command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    combat_server_dice(d20=[15], damage=[3])
    if stage == 'child':
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='pushing response lost'):
            await client.post(url + '/reaction', headers=headers, json=command)
        monkeypatch.setattr(module, 'commit_revisioned', commit)
        await db_session.refresh(hero)
        assert hero.equipment['weapons'][0]['ammo'] == (9 if after_commit else 10)
    release = await client.post(url + '/reaction', headers=headers, json=command)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == release.json()
    completed = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert completed.status_code == 200 and completed.json()['damage'] == 21, completed.text
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert hero.equipment['weapons'][0]['ammo'] == 9 and combat.entity_positions['target'] == plan['to']
    assert decision.await_count == (2 if stage == 'ai' and not after_commit else 1)


async def test_push_finishes_after_driver_handoff_without_new_decision(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision, _ = await setup_push(db_session, maneuver_battle, monkeypatch, ready=True)
    guest = User(id=str(uuid4()), username=f'push-driver-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=now)
    db_session.add_all([host, SessionMember(session_id=session.id, user_id=guest.id, role='player', last_seen_at=now)])
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    combat_server_dice(d20=[15, 15, 1], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    assert (await client.post(url + '/reaction', headers=guest_headers, json=command)).status_code == 403
    guest_view = (await client.get(url, headers=guest_headers)).json()
    assert 'pending_ready_trigger' not in guest_view['turn_states'][hero.id]
    combat_server_dice(d20=[15], damage=[3])
    release = await client.post(url + '/reaction', headers=headers, json=command)
    assert release.status_code == 200 and release.json()['ai_turn_resumable'], release.text
    host.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    done = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 21, done.text
    assert decision.await_count == 1


async def test_nested_ready_move_hazard_returns_to_paid_ai_push(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from services.combat_ready_action_service import build_ready_move_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision, plan = await setup_push(db_session, maneuver_battle, monkeypatch, ready=True)
    hero.class_resources = {**hero.class_resources, 'indomitable_remaining': 1}
    original_hp = hero.hp_current
    states = deepcopy(combat.turn_states)
    states[hero.id]['ready_action'] = build_ready_move_payload(actor_id=hero.id, actor_name=hero.name,
        target_id='target', target_name='Enemy', move_from=combat.entity_positions[hero.id],
        move_to={'x': 4, 'y': 5}, move_distance=1)
    combat.turn_states = states
    combat.grid_data = {'4_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire',
        'save_ability': 'dex', 'save_dc': 15, 'save_half': True}}
    await db_session.commit()
    combat_server_dice(d20=[15, 15, 1], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200, waiting.text
    prompt = waiting.json()['reaction_prompt']
    launch = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_move',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    combat_server_dice(d20=[1], damage=[3])
    moved = await client.post(url + '/reaction', headers=headers, json=launch)
    assert moved.status_code == 200, moved.text
    prompt = moved.json()['reaction_prompt']
    assert prompt['trigger'] == 'failed_saving_throw' and not moved.json()['ai_turn_resumable']
    command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'indomitable',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': hero.id}
    combat_server_dice(d20=[20], damage=[3])
    saved = await client.post(url + '/reaction', headers=headers, json=command)
    assert saved.status_code == 200 and saved.json()['ai_turn_resumable'], saved.text
    assert (await client.post(url + '/reaction', headers=headers, json=launch)).json()['ai_turn_resumable']
    await db_session.refresh(hero)
    assert hero.hp_current == original_hp - 1 and hero.class_resources['indomitable_remaining'] == 0
    done = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 21, done.text
    await db_session.refresh(hero)
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    # The next hero turn starts on that same hazard, causing a distinct second
    # save/damage event after the completed AI turn, not a replayed entry.
    assert hero.hp_current == original_hp - 2 and hero.class_resources['indomitable_remaining'] == 0
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions['target'] == plan['to'] and combat.entity_positions[hero.id] == {'x': 4, 'y': 5}
    assert decision.await_count == 1


@pytest.mark.parametrize('ranged', [False, True])
async def test_server_push_candidates_reject_model_distance_and_cost_overrides(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, ranged):
    from services.combat_ai_options import build_decision_options, select_decision
    _, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision, _ = await setup_push(db_session, maneuver_battle, monkeypatch)
    if ranged:
        actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
        await db_session.commit()
    async def choose(**kwargs):
        plans = build_decision_options(**{key: kwargs[key] for key in
            ('actor', 'actor_is_enemy', 'all_characters', 'all_enemies', 'positions', 'grid_data', 'battlefield')})
        plan = next(plan for plan in plans if plan.get('attack_maneuver') == 'pushing')
        return select_decision(plans, {'option_id': plan['option_id'], 'maneuver_distance_ft': 999,
            '_maneuver_spent': True, '_last_attack': True, 'damage': 999})
    decision.side_effect = choose
    combat_server_dice(d20=[15, 15, 1], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['maneuver_effect']['requested_distance_ft'] == 15
    assert response.json()['maneuver_results'][0]['attack_index'] == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2


@pytest.mark.parametrize('mode', ['crit', 'miss', 'huge', 'legendary', 'blocked', 'hazard', 'ranged'])
async def test_push_respects_final_hit_and_actual_route(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, mode):
    session, combat, _, actor, headers, _, _ = maneuver_battle
    url, body, _, plan = await setup_push(db_session, maneuver_battle, monkeypatch, level=3)
    game = deepcopy(session.game_state)
    if mode == 'huge': game['enemies'][0]['size'] = 'Huge'
    if mode == 'legendary': game['enemies'][0]['legendary_resistances'] = 1
    if mode == 'blocked': combat.grid_data = {f"{plan['path'][0]['x']}_{plan['path'][0]['y']}": 'wall'}
    if mode == 'hazard':
        combat.grid_data = {f"{point['x']}_{point['y']}": {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
            for point in plan['path'][:2]}
    if mode == 'ranged': actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 10}]}
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[20 if mode == 'crit' else 1 if mode == 'miss' else 15, 1], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    paid = mode not in {'miss', 'blocked'}
    await db_session.refresh(actor)
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if paid else 3)
    if paid:
        assert result['maneuver_effect']['distance_ft'] == (0 if mode in {'huge', 'legendary'} else 15)
    if mode == 'crit': assert result['damage'] == 21
    if mode == 'hazard':
        assert len(result['maneuver_effect']['hazards']) == 2
        assert session.game_state['enemies'][0]['hp_current'] == 82
        assert result['target_new_hp'] == 82
    if mode == 'ranged': assert actor.equipment['weapons'][0]['ammo'] == 9


@pytest.mark.parametrize('choice,victory,actor_condition', [
    ('ready_attack', False, None), ('decline', False, None), ('ready_attack', True, None),
    ('ready_attack', False, 'stunned'), ('ready_attack', False, 'unconscious'),
    ('ready_attack', True, 'unconscious')])
async def test_human_ready_choice_returns_to_original_ai_turn(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, choice, victory, actor_condition):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision, plan = await setup_push(db_session, maneuver_battle, monkeypatch, ready=True)
    if victory:
        game = deepcopy(session.game_state)
        game['enemies'][0]['hp_current'] = 22
        session.game_state = game
        await db_session.commit()
    combat_server_dice(d20=[15, 15, 1], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    waiting = response.json()
    assert waiting['pending_movement'] and waiting['reaction_prompt']['trigger'] == 'readied_attack'
    assert waiting['damage'] == 21 and waiting['next_turn_index'] == 2
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409
    snapshot = (await client.get(url, headers=headers)).json()
    assert 'ai_attack_continuation' not in str(snapshot) and 'pending_active_aftermath' not in str(snapshot)
    prompt = snapshot['turn_states'][hero.id]['pending_ready_trigger']
    command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'}
    combat_server_dice(d20=[15], damage=[3])
    release = await client.post(url + '/reaction', headers=headers, json=command)
    assert release.status_code == 200, release.text
    original = deepcopy(command)
    for _ in range(3):
        if not release.json()['pending_movement']:
            break
        # Ignoring one trigger preserves Ready; a later entered square offers
        # a new event. The parent must retain all ignored-event receipts.
        prompt = release.json()['reaction_prompt']
        command = {**command, 'pending_reaction_id': prompt['pending_reaction_id']}
        release = await client.post(url + '/reaction', headers=headers, json=command)
        assert release.status_code == 200, release.text
    assert release.json()['ai_turn_resumable'] and not release.json()['pending_movement']
    assert (await client.post(url + '/reaction', headers=headers, json=command)).json() == release.json()
    assert (await client.post(url + '/reaction', headers=headers, json=original)).json()['ai_turn_resumable']
    await db_session.refresh(combat)
    assert combat.current_turn_index == 2 and combat.entity_positions['target'] == plan['to']
    if actor_condition:
        # A paid attack must retain its result even if another intervening
        # effect incapacitates its source before the AI turn resumes.
        await db_session.refresh(actor)
        actor.conditions = [actor_condition]
        if actor_condition == 'unconscious':
            actor.hp_current = 0
        await db_session.commit()
    completed = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert completed.status_code == 200, completed.text
    assert completed.json()['damage'] == 21 and completed.json()['maneuver_effect']['distance_ft'] == 15
    assert completed.json()['combat_over'] is victory
    assert '等待途中效果' not in completed.json()['narration']
    assert decision.await_count == 1
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
