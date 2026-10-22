"""AI Sweeping Attack keeps its own second target and one shared hit roll."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_ai_battle_master import setup_ai, maneuver_battle, trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


async def setup_sweep(db, fixture, monkeypatch, *, level=10):
    session, combat, hero, actor, headers, _, _ = fixture
    url, body, decision = await setup_ai(db, fixture, monkeypatch, 'sweeping', level=level)
    decision.return_value['maneuver_target_id'] = 'second'
    game = deepcopy(session.game_state)
    game['enemies'].append({'id': 'second', 'name': 'Second enemy', 'hp_current': 30,
        'derived': {'hp_max': 30, 'ac': 10}})
    session.game_state = game
    combat.turn_order = [*combat.turn_order, {'character_id': 'second', 'is_enemy': True, 'initiative': 0}]
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 6, 'y': 6}}
    await db.commit()
    return url, body, decision


@pytest.mark.parametrize('level,die', [(3, '1d8'), (10, '1d10'), (18, '1d12')])
@pytest.mark.parametrize('roll', [15, 20])
async def test_shared_roll_and_single_die_damage_only_second_target(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, level, die, roll):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_sweep(db_session, maneuver_battle, monkeypatch, level=level)
    combat_server_dice(d20=[roll], damage=[3])
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == 200, result.text
    value = result.json()
    summary = value['sweeping_attack']
    attacks = 1 if level < 5 else 2 if level < 11 else 3
    assert value['damage'] == attacks * (15 if roll == 20 else 9)
    assert summary['attack_total'] == value['attack_result']['attack_total']
    assert summary['total_damage'] == 3 and summary['damage_roll']['rolls'] == [3]
    assert value['maneuver_results'][0]['die'] == die and len(value['maneuver_results']) == 1
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert session.game_state['enemies'][1]['hp_current'] == 27
    assert value['target_results'][0]['target_id'] == 'second' and value['target_results'][0]['hp_current'] == 27
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 409


@pytest.mark.parametrize('mode,damage', [('high_ac', 0), ('resistance', 1), ('immune', 0),
    ('vulnerable', 6), ('first_miss', 3), ('last_enemies', 3)])
async def test_sweep_uses_second_defenses_and_survives_primary_kill(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, mode, damage):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, _ = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    game = deepcopy(session.game_state)
    if mode == 'high_ac': game['enemies'][1]['derived']['ac'] = 40
    if mode == 'resistance': game['enemies'][1]['resistances'] = ['slashing']
    if mode == 'immune': game['enemies'][1]['immunities'] = ['slashing']
    if mode == 'vulnerable': game['enemies'][1]['vulnerabilities'] = ['slashing']
    if mode == 'last_enemies':
        for enemy in game['enemies']: enemy['hp_current'] = 1
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[1, 15] if mode == 'first_miss' else [15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['sweeping_attack']['total_damage'] == damage
    assert result['sweeping_attack']['hit'] is (mode != 'high_ac')
    assert result['combat_over'] is (mode == 'last_enemies')
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 2
    if mode == 'first_miss':
        assert not result['attack_result']['hit'] and result['maneuver_results'][0]['attack_index'] == 1


@pytest.mark.parametrize('mode', ['unlearned', 'empty', 'ranged', 'hidden', 'moved', 'dead', 'other_plane', 'friendly', 'miss'])
async def test_no_valid_secondary_means_plain_attack_without_substitution(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, mode):
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    if mode == 'unlearned': actor.class_resources = {**actor.class_resources, 'maneuvers_known': []}
    if mode == 'empty': actor.class_resources = {**actor.class_resources, 'superiority_dice_remaining': 0}
    if mode == 'ranged': actor.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 20}]}
    if mode == 'friendly': decision.return_value['maneuver_target_id'] = hero.id
    if mode == 'moved': combat.entity_positions = {**combat.entity_positions, 'second': {'x': 12, 'y': 12}}
    game = deepcopy(session.game_state)
    if mode == 'hidden': game['enemies'][1]['conditions'] = ['invisible']
    if mode == 'dead': game['enemies'][1]['hp_current'] = 0
    if mode == 'other_plane': game['enemies'][1]['class_resources'] = {'current_plane': 'ethereal'}
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[1 if mode == 'miss' else 15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200 and not response.json()['maneuver_results'], response.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (0 if mode == 'empty' else 3)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_sweep_commit_fault_never_duplicates_second_damage(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, after_commit):
    from api.combat import ai_turn
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    commit = ai_turn.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('sweep response lost')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='sweep response lost'):
        await client.post(url + '/ai-turn', headers=headers, json=body)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', commit)
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][1]['hp_current'] == (27 if after_commit else 30)
    assert actor.class_resources['superiority_dice_remaining'] == (2 if after_commit else 3)
    result = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert result.status_code == (409 if after_commit else 200), result.text
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][1]['hp_current'] == 27
    assert actor.class_resources['superiority_dice_remaining'] == 2
    assert decision.await_count == (1 if after_commit else 2)


async def test_two_drivers_cannot_spend_sweep_twice(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    session, _, _, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    combat_server_dice(d20=[15], damage=[3])
    results = await asyncio.gather(*(client.post(url + '/ai-turn', headers=headers, json=body) for _ in range(2)))
    assert sorted(result.status_code for result in results) == [200, 409]
    await db_session.refresh(session)
    await db_session.refresh(actor)
    assert session.game_state['enemies'][1]['hp_current'] == 27
    assert actor.class_resources['superiority_dice_remaining'] == 2 and decision.await_count == 1


async def test_real_candidates_bind_both_targets_and_ignore_model_overrides(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch):
    from services.combat_ai_options import build_decision_options, select_decision
    _, _, hero, _, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    async def choose(**kwargs):
        plans = build_decision_options(**{key: kwargs[key] for key in
            ('actor', 'actor_is_enemy', 'all_characters', 'all_enemies', 'positions', 'grid_data', 'battlefield')})
        plan = next(plan for plan in plans if plan.get('attack_maneuver') == 'sweeping'
            and plan['target_id'] == 'target' and plan['maneuver_target_id'] == 'second')
        assert any(plan['action_type'] == 'attack' and not plan.get('attack_maneuver') for plan in plans)
        return select_decision(plans, {'option_id': plan['option_id'], 'maneuver_target_id': hero.id,
            'attack_maneuver': 'pushing', 'damage': 999, '_maneuver_spent': True})
    decision.side_effect = choose
    combat_server_dice(d20=[15], damage=[3])
    response = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['target_id'] == 'target' and response.json()['sweeping_attack']['target_id'] == 'second'


@pytest.mark.parametrize('invalidated', [False, True])
async def test_approach_pause_driver_handoff_and_current_secondary_legality(client, db_session,
        maneuver_battle, combat_server_dice, monkeypatch, invalidated):
    from datetime import datetime, timedelta
    from uuid import uuid4
    from api.auth import create_token
    from models import User, SessionMember
    from services.combat_ready_action_service import build_ready_attack_payload
    session, combat, hero, actor, headers, _, _ = maneuver_battle
    url, body, decision = await setup_sweep(db_session, maneuver_battle, monkeypatch)
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 10, 'y': 6},
        'second': {'x': 10, 'y': 5}}
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': []}
    states = deepcopy(combat.turn_states)
    states[hero.id].update(reaction_used=False, ready_action=build_ready_attack_payload(
        actor_id=hero.id, actor_name=hero.name, target_id=actor.id, target_name=actor.name))
    combat.turn_states = states
    guest = User(id=str(uuid4()), username=f'sweep-driver-{uuid4()}', password_hash='unused')
    db_session.add(guest)
    session.is_multiplayer, session.host_user_id = True, hero.user_id
    now = datetime.utcnow()
    host_member = SessionMember(session_id=session.id, user_id=hero.user_id, character_id=hero.id,
        role='host', last_seen_at=now)
    db_session.add_all([host_member, SessionMember(session_id=session.id, user_id=guest.id,
        role='player', last_seen_at=now)])
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    waiting = await client.post(url + '/ai-turn', headers=headers, json=body)
    assert waiting.status_code == 200 and waiting.json()['pending_movement'], waiting.text
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == 3
    if invalidated:
        await db_session.refresh(combat)
        combat.entity_positions = {**combat.entity_positions, 'second': {'x': 12, 'y': 12}}
        await db_session.commit()
    prompt = waiting.json()['reaction_prompt']
    command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': actor.id}
    released = await client.post(url + '/reaction', headers=headers, json=command)
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    host_member.last_seen_at = now - timedelta(minutes=10)
    await db_session.commit()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    assert (await client.post(url + '/ai-turn', headers=headers, json=body)).status_code == 403
    done = await client.post(url + '/ai-turn', headers=guest_headers, json=body)
    assert done.status_code == 200 and done.json()['damage'] == 18, done.text
    assert bool(done.json().get('sweeping_attack')) is not invalidated
    await db_session.refresh(actor)
    assert actor.class_resources['superiority_dice_remaining'] == (3 if invalidated else 2)
    assert decision.await_count == 1
