"""Monsters cross the same route triggers as player characters."""
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from tests.ready_trigger_helpers import post_ai_with_ready_release, release_saved_ready

from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_ai_ready_spell_movement import private_paths

pytestmark = pytest.mark.integration


async def setup_enemy_move(client, db, battle, turn_intent, monkeypatch, action, *, missile=True, ready=True):
    from services import ai_combat_agent
    from api.combat import ai_turn_attack
    from services.combat_turn_state_service import DEFAULT_TURN_STATE
    session, caster, combat, headers, _, ward = battle
    caster.known_spells = ['Magic Missile']
    enemy = {'id': 'target', 'name': 'Moving monster', 'hp_current': 100, 'speed': 30,
        'derived': {'hp_max': 100, 'ac': 10, 'attack_bonus': 0}, 'conditions': [], 'condition_durations': {},
        'actions': [{'name': 'Claw', 'type': 'melee', 'attack_bonus': 0, 'damage_dice': '1d4', 'damage_type': 'slashing'}]}
    session.game_state = {**session.game_state, 'enemies': [enemy,
        {'id': 'backup', 'name': 'Backup', 'hp_current': 100, 'derived': {'ac': 10}}]}
    combat.entity_positions = {caster.id: {'x': 5, 'y': 5}, 'target': {'x': 8, 'y': 5},
        ward.id: {'x': 1, 'y': 1}, 'backup': {'x': 18, 'y': 10}}
    await db.commit()
    url = f'/game/combat/{session.id}'
    if ready:
        declared = await client.post(url + '/ready-action', headers=headers, json={
            'entity_id': caster.id, 'action_type': 'spell', 'target_id': 'target',
            'trigger': 'target_moves', 'spell_name': '魔法飞弹' if missile else '火焰射线',
            'spell_level': 1 if missile else 0, 'expected_turn_token': f'1:0:{caster.id}'})
        assert declared.status_code == 200, declared.text
        assert (await client.post(url + '/end-turn', headers=headers, json=await turn_intent(session.id))).status_code == 200
    for entity in (session, combat, caster): await db.refresh(entity)
    combat.current_turn_index = 2
    combat.turn_states = {**combat.turn_states, 'target': deepcopy(DEFAULT_TURN_STATE)}
    await db.commit()
    decision = AsyncMock(return_value={'action_type': action, 'target_id': caster.id, 'reason': 'fixed',
        '_planned': True, '_destination': {'x': 6, 'y': 5}})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    return url, {'expected_turn_token': '1:2:target'}, decision


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
@pytest.mark.parametrize('missile', [True, False])
async def test_enemy_moves_through_readied_spell_once(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action, missile):
    session, caster, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, missile=missile)
    combat_server_dice(d20=[2] if missile else [10, 2], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['next_turn_index'] == 0 and not private_paths(done.json())
    assert len(done.json()['ready_action_results']) == 1
    assert done.json()['ready_action_results'][0]['damage'] == (12 if missile else 6)
    for entity in (session, combat, caster): await db_session.refresh(entity)
    assert session.game_state['enemies'][0]['hp_current'] == (88 if missile else 94)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 2
    assert combat.turn_states['target']['movement_max'] == (12 if action == 'dash' else 6)
    assert combat.turn_states['target']['action_used']
    assert 'ai_attack_continuation' not in combat.turn_states['target']
    assert decision.await_count == 1
    assert (await client.post(url + '/ai-turn', headers=headers, json=request)).status_code == 409


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
async def test_readied_damage_stops_monster_at_first_cell(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action):
    session, caster, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch, action)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 1
    session.game_state = {**session.game_state, 'enemies': enemies}
    hp_before = caster.hp_current
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and not done.json()['combat_over'], done.text
    for entity in (session, caster, combat): await db_session.refresh(entity)
    assert session.game_state['enemies'][0]['hp_current'] == 0
    assert combat.entity_positions['target'] == {'x': 7, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == 1
    assert caster.hp_current == hp_before and decision.await_count == 1
    assert not done.json()['attack_result']


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
@pytest.mark.parametrize('after_commit', [False, True])
async def test_enemy_movement_commit_fault_is_atomic(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action, after_commit):
    from api.combat import ai_turn
    session, _, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle, combat_turn_intent, monkeypatch, action)
    combat_server_dice(d20=[2, 2], damage=[3])
    original = ai_turn.commit_revisioned
    async def fail(db, session, **kwargs):
        if after_commit: await original(db, session, **kwargs)
        raise RuntimeError('enemy move commit fault')
    monkeypatch.setattr(ai_turn, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='enemy move commit fault'):
        await client.post(url + '/ai-turn', headers=headers, json=request)
    monkeypatch.setattr(ai_turn, 'commit_revisioned', original)
    if not after_commit:
        for entity in (session, combat): await db_session.refresh(entity)
        assert session.game_state['enemies'][0]['hp_current'] == 100
        assert combat.entity_positions['target'] == {'x': 8, 'y': 5}
    response = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert response.status_code == (409 if after_commit else 200), response.text
    released = await release_saved_ready(client, url, headers)
    assert released and not released.json()['pending_movement']
    final = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert final.status_code == 200, final.text
    for entity in (session, combat): await db_session.refresh(entity)
    assert session.game_state['enemies'][0]['hp_current'] == 88
    assert combat.turn_states['target']['movement_used'] == 2
    assert decision.await_count == (1 if after_commit else 2)


@pytest.mark.parametrize('mode', ['ordinary', 'flyby', 'sentinel', 'lethal', 'disengage'])
async def test_monster_opportunity_stops_and_exemptions(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, mode):
    session, _, combat, headers, _, ward = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'disengage' if mode == 'disengage' else 'dash', ready=False)
    combat.entity_positions = {**combat.entity_positions, ward.id: {'x': 8, 'y': 6}}
    enemies = deepcopy(session.game_state['enemies'])
    if mode == 'flyby': enemies[0]['traits'] = [{'name': 'Flyby'}]
    if mode == 'lethal': enemies[0]['hp_current'] = 1
    if mode == 'sentinel': ward.feats = [{'name': 'Sentinel', 'effects': {'sentinel': True}}]
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    for entity in (session, combat): await db_session.refresh(entity)
    safe = mode in {'flyby', 'disengage'}
    assert len(done.json().get('opportunity_attacks') or []) == (0 if safe else 1)
    assert session.game_state['enemies'][0]['hp_current'] == (100 if safe else 0 if mode == 'lethal' else 99)
    stopped = mode in {'sentinel', 'lethal'}
    assert combat.entity_positions['target'] == {'x': 7 if stopped else 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == (1 if stopped else 2)
    if mode == 'sentinel': assert combat.turn_states['target']['movement_max'] == 0
    assert decision.await_count == 1


@pytest.mark.parametrize('speed', [0, 5, 10])
@pytest.mark.parametrize('action', ['attack', 'dash'])
async def test_monster_actual_speed_is_not_raised_to_twenty_feet(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, speed, action):
    session, _, combat, headers, _, _ = shield_battle
    url, request, _ = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action, ready=False)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['speed'] = speed
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    await db_session.refresh(combat)
    allowance = speed // 5 * (2 if action == 'dash' else 1)
    assert combat.turn_states['target']['movement_max'] == allowance
    assert combat.turn_states['target']['movement_used'] == min(2, allowance)
    assert combat.entity_positions['target'] == {'x': 8 - min(2, allowance), 'y': 5}


@pytest.mark.parametrize('lethal', [False, True])
async def test_skirmisher_ready_spell_triggers_during_reposition(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, lethal):
    session, _, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'attack')
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(tactical_role='skirmisher', hp_current=1 if lethal else 100,
        actions=[{'name': 'Bow', 'type': 'ranged_attack', 'attack_bonus': 0, 'damage_dice': '1d4', 'damage_type': 'piercing'}])
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    for entity in (session, combat): await db_session.refresh(entity)
    assert len(done.json()['ready_action_results']) == 1
    assert session.game_state['enemies'][0]['hp_current'] == (0 if lethal else 88)
    assert done.json()['skirmisher_reposition']['steps'] == (1 if lethal else 3)
    assert combat.turn_states['target']['movement_used'] == (1 if lethal else 3)
    assert combat.turn_states['target']['attacks_made'] == 1 and decision.await_count == 1
    assert combat.entity_positions['target'] == done.json()['skirmisher_reposition']['to']


@pytest.mark.parametrize('dead', [False, True])
async def test_restored_post_attack_move_finishes_without_repeating_attack(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, dead):
    session, caster, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'attack', ready=False)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 0 if dead else 100
    session.game_state = {**session.game_state, 'enemies': enemies}
    caster.hp_current -= 5
    current_hp = caster.hp_current
    combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 4}}
    attack = {'d20': 15, 'attack_total': 20, 'target_ac': 15, 'hit': True, 'is_crit': False}
    saved = {'target_id': caster.id, 'target_name': caster.name, 'target_new_hp': current_hp,
        'target_state': None, 'damage': 5, 'attack_result': attack, 'narrations': ['Saved attack.'],
        'concentration_checks': [], 'ready_results': [], 'opportunities': []}
    combat.turn_states = {**combat.turn_states, 'target': {**combat.turn_states['target'],
        'action_used': True, 'attacks_made': 1, 'movement_used': 1,
        'ai_attack_continuation': {'target_id': caster.id, 'decision': decision.return_value, 'reason': 'fixed',
            'total_attacks': 1, 'attacks_completed': 1, 'post_attack': saved,
            'reposition': {'from': {'x': 8, 'y': 5}, 'x': 11, 'y': 2, 'steps': 3},
            'movement': {'request_id': 'stored-server-move', 'completed': True,
                'result': {'movement': {'distance_ft': 5, 'movement_cost': 1}}}}}}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[4])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and not private_paths(done.json()), done.text
    assert done.json()['damage'] == 5 and done.json()['attack_result'] == attack
    for entity in (combat, caster): await db_session.refresh(entity)
    assert combat.current_turn_index == 0 and caster.hp_current == current_hp
    assert combat.entity_positions['target'] == {'x': 9, 'y': 4}
    assert combat.turn_states['target']['movement_used'] == 1
    assert not combat.turn_states['target'].get('ai_attack_continuation')
    assert decision.await_count == 0


async def test_ai_flag_cannot_bypass_session_access(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch):
    from uuid import uuid4
    from models import User
    from api.auth import create_token
    _, _, combat, headers, _, _ = shield_battle
    stranger = User(id=str(uuid4()), username='movement-outsider', password_hash='unused')
    db_session.add(stranger)
    await db_session.commit()
    headers = {'Authorization': f'Bearer {create_token(stranger.id, stranger.username)}'}
    url, _, _ = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'dash', ready=False)
    response = await client.post(url + '/move', headers=headers, json={'entity_id': 'target',
        'to_x': 7, 'to_y': 5, 'combat_id': combat.id, 'expected_turn_token': '1:2:target',
        'request_id': 'unauthorized-monster-move', 'ai_controlled': True})
    assert response.status_code in {403, 404, 422}, response.text
    await db_session.refresh(combat)
    assert combat.entity_positions['target'] == {'x': 8, 'y': 5}


@pytest.mark.parametrize('lethal', [False, True])
async def test_monster_crossed_hazards_apply_per_cell_without_stale_hp_restore(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch, lethal):
    session, _, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'disengage', ready=False)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['hp_current'] = 1 if lethal else 100
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {cell: {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}
        for cell in ('7_5', '6_5')}
    await db_session.commit()
    combat_server_dice(damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    for entity in (session, combat): await db_session.refresh(entity)
    assert session.game_state['enemies'][0]['hp_current'] == (0 if lethal else 94)
    assert combat.entity_positions['target'] == {'x': 7 if lethal else 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == (1 if lethal else 2)
    assert not combat.turn_states['target'].get('ai_attack_continuation') and decision.await_count == 1


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage'])
async def test_monster_stands_once_before_route(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action):
    session, _, combat, headers, _, _ = shield_battle
    url, request, _ = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, action)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['conditions'] = ['prone']
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    for entity in (session, combat): await db_session.refresh(entity)
    assert combat.turn_states['target']['movement_used'] == 5
    assert 'prone' not in session.game_state['enemies'][0]['conditions']
    assert session.game_state['enemies'][0]['hp_current'] == 88


async def test_unreachable_ready_attack_remains_held_until_target_enters_reach(client, db_session,
        shield_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, _ = shield_battle
    url, request, _ = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'dash', ready=False)
    combat.current_turn_index = 0
    await db_session.commit()
    declared = await client.post(url + '/ready-action', headers=headers, json={
        'entity_id': caster.id, 'action_type': 'attack', 'target_id': 'target',
        'trigger': 'target_moves', 'expected_turn_token': f'1:0:{caster.id}'})
    assert declared.status_code == 200, declared.text
    await db_session.refresh(combat)
    combat.current_turn_index = 2
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert len(done.json()['ready_action_results']) == 1
    assert done.json()['ready_action_results'][0]['awaiting_attack']
    prompt = done.json()['reaction_prompt']
    accepted = await client.post(url + '/reaction', headers=headers, json={
        'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target'})
    assert accepted.status_code == 200, accepted.text
    done = await client.post(url + '/ai-turn', headers=headers, json=request)
    assert done.status_code == 200, done.text
    assert done.json()['ready_action_results'][0]['applied']
    await db_session.refresh(combat)
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}


@pytest.mark.parametrize('terrain', ['wall', 'difficult'])
async def test_monster_disengage_route_validates_before_standing(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, terrain):
    session, _, combat, headers, _, _ = shield_battle
    url, request, _ = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'disengage', ready=False)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0]['conditions'] = ['prone']
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.grid_data = {'7_5': terrain}
    await db_session.commit()
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200, done.text
    for entity in (session, combat): await db_session.refresh(entity)
    assert combat.entity_positions['target'] == {'x': 8 if terrain == 'wall' else 6, 'y': 5}
    assert combat.turn_states['target']['movement_used'] == (0 if terrain == 'wall' else 6)
    assert ('prone' in session.game_state['enemies'][0]['conditions']) == (terrain == 'wall')


@pytest.mark.parametrize('action', ['attack', 'dash', 'disengage', 'skirmisher'])
async def test_last_monster_dies_mid_move_and_cleans_up_battle(client, db_session, shield_battle,
        combat_turn_intent, combat_server_dice, monkeypatch, action):
    from sqlalchemy import select
    from models import CombatState
    session, caster, combat, headers, _, _ = shield_battle
    url, request, decision = await setup_enemy_move(client, db_session, shield_battle,
        combat_turn_intent, monkeypatch, 'attack' if action == 'skirmisher' else action)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['hp_current'] = 1
    if action == 'skirmisher':
        enemy.update(tactical_role='skirmisher', actions=[{'name': 'Bow', 'type': 'ranged_attack',
            'attack_bonus': 0, 'damage_dice': '1d4', 'damage_type': 'piercing'}])
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    hp_before = caster.hp_current
    await db_session.commit()
    combat_server_dice(d20=[2], damage=[3])
    done = await post_ai_with_ready_release(client, url, headers=headers, json=request)
    assert done.status_code == 200 and done.json()['combat_over'], done.text
    assert done.json()['outcome'] == 'victory' and not private_paths(done.json())
    for entity in (session, caster): await db_session.refresh(entity)
    assert not session.combat_active and caster.hp_current == hp_before
    assert await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id)) is None
    assert decision.await_count == 1
