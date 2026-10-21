"""Reaction movement executor over real stored combatants and attack services.

This is not an HTTP maneuver test: trigger ownership/receipts belong to the
future Maneuvering Attack command, which will call this inside its transaction.
"""
from copy import deepcopy
from uuid import uuid4

import pytest
from fastapi import HTTPException

from models import Character
from services.combat_reaction_movement_service import plan_reaction_movement, execute_reaction_movement
from tests.integration.test_enemy_physical_weapons import enemy_battle  # noqa: F401

pytestmark = pytest.mark.integration


def line(*xs, y=5):
    return [{'x': x, 'y': y} for x in xs]


async def setup(db, fixture, *, extra=False, speed=30):
    session, hero, enemy, combat, headers = fixture
    enemy = deepcopy(enemy)
    hero.derived = {**hero.derived, 'base_speed': speed}
    enemies = [enemy]
    if extra:
        other = {**deepcopy(enemy), 'id': 'other', 'name': 'Other enemy'}
        other['equipment']['weapons'][0]['instance_id'] = 'other-sword'
        enemies.append(other)
        combat.turn_order = [*combat.turn_order, {'character_id': 'other', 'is_enemy': True}]
        combat.entity_positions = {**combat.entity_positions, 'other': {'x': 7, 'y': 6}}
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.turn_states = {**combat.turn_states, hero.id: {
        'movement_max': 12, 'base_movement_max': 6, 'movement_used': 12, 'reaction_used': False,
        'action_used': True, 'bonus_action_used': True, 'attacks_made': 2, 'attacks_max': 2}}
    await db.commit()
    return session, hero, enemy['id'], combat


@pytest.mark.parametrize('speed,path,cost', [(30, line(7, 8, 9), 15), (25, line(7, 8), 10), (0, [], 0)])
async def test_independent_allowance_preserves_turn_pools_and_spends_one_reaction(db_session, enemy_battle, speed, path, cost):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, speed=speed)
    before = deepcopy(combat.turn_states[actor.id])
    plan = await plan_reaction_movement(db_session, session=session, combat=combat, actor=actor, path=path)
    assert plan['budget_ft'] == speed / 2 and plan['cost_ft'] == cost
    assert combat.turn_states[actor.id] == before
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=path, protected_target_id=enemy_id)
    await db_session.commit()
    await db_session.refresh(combat)
    assert result['distance_ft'] == cost and result['cost_ft'] == cost
    assert combat.turn_states[actor.id] == {**before, 'reaction_used': True}
    assert not result['opportunity_results']
    with pytest.raises(HTTPException) as exc:
        await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
            path=[], protected_target_id=enemy_id)
    assert exc.value.status_code == 409


@pytest.mark.parametrize('kind', ['jump', 'bool', 'wall', 'corner', 'one_corner', 'occupied_end', 'too_far', 'zero', 'grappled', 'incapacitated', 'fear', 'reaction_used'])
async def test_invalid_route_never_spends_reaction_or_rolls(db_session, enemy_battle, monkeypatch, kind):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, speed=0 if kind == 'zero' else 30)
    path = line(7)
    if kind == 'jump': path = line(8)
    if kind == 'bool': path = [{'x': True, 'y': 5}]
    if kind == 'wall': combat.grid_data = {'7_5': 'wall'}
    if kind in {'corner', 'one_corner'}:
        path = [{'x': 7, 'y': 6}]
        combat.grid_data = {'7_5': 'wall', **({'6_6': 'wall'} if kind == 'corner' else {})}
    if kind == 'occupied_end': path = line(5)
    if kind == 'too_far': path = line(7, 8, 9, 10)
    if kind in {'grappled', 'incapacitated'}: actor.conditions = [kind]
    if kind == 'fear':
        actor.conditions = ['frightened']
        actor.condition_durations = {'frightened': {'source_id': enemy_id}}
        combat.entity_positions = {**combat.entity_positions, actor.id: {'x': 8, 'y': 5}}
        path = line(7)
    if kind == 'reaction_used':
        combat.turn_states = {**combat.turn_states, actor.id: {**combat.turn_states[actor.id], 'reaction_used': True}}
    await db_session.commit()
    before = deepcopy((combat.turn_states, combat.entity_positions, session.game_state))
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: (_ for _ in ()).throw(AssertionError('invalid route rolled')))
    with pytest.raises(HTTPException):
        await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor, path=path, protected_target_id=enemy_id)
    assert (combat.turn_states, combat.entity_positions, session.game_state) == before


@pytest.mark.parametrize('kind,path,cost', [('difficult', line(7, 8), 15), ('crawl', line(7), 10),
    ('crawl_difficult', line(7), 15), ('stand', [], 15), ('exhaustion', line(7), 5)])
async def test_current_speed_and_additive_movement_costs(db_session, enemy_battle, kind, path, cost):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    if kind in {'crawl', 'crawl_difficult', 'stand'}: actor.conditions = ['prone']
    if kind in {'difficult', 'crawl_difficult'}: combat.grid_data = {'7_5': 'difficult'}
    if kind == 'exhaustion': actor.condition_durations = {'exhaustion_level': 2}
    await db_session.commit()
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=path, protected_target_id=enemy_id, stand_up=kind == 'stand')
    assert result['cost_ft'] == cost
    assert result['distance_ft'] == len(path) * 5
    assert ('prone' in (actor.conditions or [])) == kind.startswith('crawl')
    if kind == 'exhaustion': assert result['budget_ft'] == 7.5


@pytest.mark.parametrize('kind', ['normal', 'sentinel', 'down', 'blind', 'other_plane', 'old_mobile', 'current_mobile', 'old_disengage'])
async def test_only_hit_foe_is_exempt_and_threats_resolve_at_each_boundary(db_session, enemy_battle, combat_server_dice, kind):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, extra=True)
    state = deepcopy(session.game_state)
    other = state['enemies'][1]
    if kind == 'sentinel': other['traits'] = [{'name': 'Sentinel'}]
    if kind == 'down': actor.hp_current = 1
    if kind == 'blind': other['conditions'] = ['blinded']
    if kind == 'other_plane': other['class_resources'] = {'current_plane': 'ethereal'}
    session.game_state = state
    if kind in {'old_mobile', 'current_mobile', 'old_disengage'}:
        combat.turn_states = {**combat.turn_states, actor.id: {**combat.turn_states[actor.id],
            'mobile_opportunity_safe_targets': ['other'] if kind != 'old_disengage' else [], 'disengaged': kind == 'old_disengage'}}
    if kind == 'current_mobile': combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[2])
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    await db_session.commit()
    await db_session.refresh(actor)
    await db_session.refresh(combat)
    safe = kind in {'blind', 'other_plane', 'current_mobile'}
    assert len(result['opportunity_results']) == int(not safe)
    assert not combat.turn_states.get(enemy_id, {}).get('reaction_used')
    assert bool(combat.turn_states.get('other', {}).get('reaction_used')) == (not safe)
    assert result['to'] == {'x': 8 if kind in {'sentinel', 'down'} else 9, 'y': 5}
    assert result['stop_reason'] == ('sentinel' if kind == 'sentinel' else 'incapacitated' if kind == 'down' else None)
    assert combat.turn_states[actor.id]['movement_used'] == 12


async def test_per_cell_hazards_persist_and_do_not_reset_opportunity_damage(db_session, enemy_battle, combat_server_dice):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, extra=True)
    combat.grid_data = {'7_5': {'terrain': 'hazard', 'damage_dice': '1d6'},
                        '8_5': {'terrain': 'hazard', 'damage_dice': '1d6'}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[2])
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    await db_session.commit()
    await db_session.refresh(actor)
    assert len(result['hazards']) == 2 and len(result['opportunity_results']) == 1
    assert actor.hp_current == 89  # 2 + 2 terrain; authored greatsword 2d6+3 = 7.
    assert result['actor_state']['hp_current'] == 89


@pytest.mark.parametrize('small', [False, True])
async def test_dragged_creature_keeps_position_and_only_halves_speed_when_required(db_session, enemy_battle, small):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    state = deepcopy(session.game_state)
    target = state['enemies'][0]
    target.update(conditions=['grappled'], condition_durations={'grappled': {'source_id': actor.id}}, size='Tiny' if small else 'Medium')
    target['derived'] = {**target['derived'], 'size': target['size']}
    session.game_state = state
    await db_session.commit()
    path = line(7, 8, 9) if small else line(7)
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=path, protected_target_id=enemy_id)
    await db_session.commit()
    await db_session.refresh(combat)
    assert result['budget_ft'] == (15 if small else 7.5)
    assert combat.entity_positions[enemy_id] == {'x': path[-1]['x'] - 1, 'y': 5}


async def test_friend_space_is_difficult_and_cannot_be_endpoint(db_session, enemy_battle):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    friend = Character(id=str(uuid4()), session_id=session.id, name='Friend', char_class='Fighter', race='Human',
        is_player=False, level=1, hp_current=20, ability_scores=actor.ability_scores,
        derived={'base_speed': 30, 'hp_max': 20, 'ac': 10})
    db_session.add(friend)
    session.game_state = {**session.game_state, 'companion_ids': [friend.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': friend.id, 'is_companion': True}]
    combat.entity_positions = {**combat.entity_positions, friend.id: {'x': 7, 'y': 5}}
    await db_session.commit()
    with pytest.raises(HTTPException):
        await plan_reaction_movement(db_session, session=session, combat=combat, actor=actor, path=line(7))
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8), protected_target_id=enemy_id)
    assert result['cost_ft'] == 15


@pytest.mark.parametrize('lethal', [False, True])
async def test_protection_does_not_suppress_hit_foe_readied_attack(db_session, enemy_battle, combat_server_dice, lethal):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy['equipment'] = {'weapons': [{'name': 'Javelin', 'equipped': True, 'instance_id': 'prepared-javelin'}]}
    enemy['actions'] = [{'name': 'Javelin', 'required_weapon': 'Javelin', 'type': 'ranged_attack',
        'attack_bonus': 8, 'damage_dice': '1d6+3'}]
    session.game_state = state
    ready = build_ready_attack_payload(actor_id=enemy_id, actor_name=enemy['name'], target_id=actor.id,
        target_name=actor.name, is_ranged=True)
    ready['enemy_action'] = deepcopy(enemy['actions'][0])
    combat.turn_states = {**combat.turn_states, enemy_id: {'action_used': True, 'ready_action': ready}}
    if lethal: actor.hp_current = 4
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[2])
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    await db_session.commit()
    for row in (actor, session, combat): await db_session.refresh(row)
    assert not result['opportunity_results']
    applied = [row for row in result['ready_action_results'] if row.get('applied')]
    assert len(applied) == 1
    assert result['to'] == {'x': 7 if lethal else 9, 'y': 5}
    assert result['stop_reason'] == ('incapacitated' if lethal else None)
    assert actor.hp_current == (0 if lethal else 95)
    assert session.game_state['enemies'][0]['equipment']['weapons'] == []
    assert len(session.game_state['thrown_weapon_recovery_pool']['items']) == 1


@pytest.mark.parametrize('ready_speed', [0, 30])
async def test_another_readied_move_can_block_remaining_route_without_undoing_first_step(db_session, enemy_battle, ready_speed):
    from services.combat_ready_action_service import build_ready_move_payload
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, extra=True)
    # The physical-weapon fixture is stationary; this actor must actually have speed.
    game = deepcopy(session.game_state)
    next(enemy for enemy in game['enemies'] if enemy['id'] == 'other')['speed'] = ready_speed
    session.game_state = game
    ready = build_ready_move_payload(actor_id='other', actor_name='Other enemy', target_id=actor.id,
        target_name=actor.name, move_from={'x': 7, 'y': 6}, move_to={'x': 8, 'y': 5}, move_distance=1)
    combat.turn_states = {**combat.turn_states, 'other': {'action_used': True, 'movement_max': 6, 'movement_used': 0, 'ready_action': ready}}
    await db_session.commit()
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    await db_session.commit()
    await db_session.refresh(combat)
    if not ready_speed:
        assert result['path'] == line(7, 8, 9) and result['stop_reason'] is None
        assert combat.entity_positions['other'] == {'x': 7, 'y': 6}
        assert combat.turn_states['other']['ready_action_failed']
        # A stationary creature can still spend its unspent reaction on a later OA.
        assert any(attack['attacker_id'] == 'other' for attack in result['opportunity_results'])
        return
    assert result['path'] == line(7) and result['stop_reason'] == 'route_changed'
    assert result['cost_ft'] == 5 and combat.entity_positions['other'] == {'x': 8, 'y': 5}
    assert combat.turn_states[actor.id]['reaction_used'] and combat.turn_states['other']['reaction_used']


async def test_sentinel_stops_later_threats_before_they_spend_reactions(db_session, enemy_battle, combat_server_dice):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, extra=True)
    state = deepcopy(session.game_state)
    state['enemies'][1]['traits'] = [{'name': 'Sentinel'}]
    late = {**deepcopy(state['enemies'][1]), 'id': 'late', 'name': 'Late threat', 'traits': []}
    late['equipment']['weapons'][0]['instance_id'] = 'late-weapon'
    state['enemies'].append(late)
    session.game_state = state
    combat.turn_order = [*combat.turn_order, {'character_id': 'late', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'late': {'x': 7, 'y': 4}}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[2])
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    assert [row['attacker_id'] for row in result['opportunity_results']] == ['other']
    assert result['stop_reason'] == 'sentinel' and not combat.turn_states.get('late', {}).get('reaction_used')


async def test_transaction_rollback_restores_path_hp_and_all_reactions(db_session, enemy_battle, combat_server_dice):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle, extra=True)
    combat.grid_data = {'7_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    original = deepcopy((combat.turn_states, combat.entity_positions, actor.hp_current, session.game_state))
    combat_server_dice(d20=[15], damage=[2])
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    assert result['path'] == line(7, 8, 9)
    await db_session.flush()
    await db_session.rollback()
    for row in (actor, session, combat): await db_session.refresh(row)
    assert (combat.turn_states, combat.entity_positions, actor.hp_current, session.game_state) == original
    again = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    await db_session.commit()
    assert again['distance_ft'] == 15


async def test_new_speed_limit_after_trigger_stops_remaining_steps(db_session, enemy_battle, monkeypatch):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    async def slow_after_move(**_):
        actor.derived = {**actor.derived, 'base_speed': 10}
        return []
    monkeypatch.setattr('services.combat_ready_action_service.resolve_ready_actions_for_movement', slow_after_move)
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8, 9), protected_target_id=enemy_id)
    assert result['path'] == line(7) and result['stop_reason'] == 'speed_reduced'
    assert result['cost_ft'] == 5


@pytest.mark.parametrize('size,allowed', [('Tiny', True), ('Huge', True), ('Small', False), ('Large', False)])
async def test_hostile_space_requires_two_size_difference(db_session, enemy_battle, size, allowed):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    state = deepcopy(session.game_state)
    state['enemies'][0]['derived']['size'] = size
    session.game_state = state
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 7, 'y': 5}}
    await db_session.commit()
    if not allowed:
        with pytest.raises(HTTPException):
            await plan_reaction_movement(db_session, session=session, combat=combat, actor=actor, path=line(7, 8))
        assert not combat.turn_states[actor.id]['reaction_used']
        return
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7, 8), protected_target_id=enemy_id)
    assert result['cost_ft'] == 15


async def test_grapple_beyond_adjacent_square_is_translated_not_silently_abandoned(db_session, enemy_battle):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    state = deepcopy(session.game_state)
    state['enemies'][0].update(conditions=['grappled'], condition_durations={'grappled': {'source_id': actor.id}})
    actor.derived = {**actor.derived, 'grapple_reach_ft': 10}
    session.game_state = state
    combat.entity_positions = {**combat.entity_positions, enemy_id: {'x': 4, 'y': 5}}
    await db_session.commit()
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7), protected_target_id=enemy_id)
    assert result['budget_ft'] == 7.5
    assert combat.entity_positions[enemy_id] == {'x': 5, 'y': 5}


async def test_rescue_drag_uses_separate_budget_without_healing_or_losing_link(db_session, enemy_battle):
    session, actor, enemy_id, combat = await setup(db_session, enemy_battle)
    friend = Character(id=str(uuid4()), session_id=session.id, name='Downed', char_class='Fighter', race='Human',
        is_player=False, level=1, hp_current=0, ability_scores=actor.ability_scores,
        derived={'base_speed': 30, 'hp_max': 20, 'ac': 10}, conditions=['unconscious'],
        class_resources={'assisted_by': actor.id})
    actor.class_resources = {'rescue_target': friend.id}
    db_session.add(friend)
    session.game_state = {**session.game_state, 'companion_ids': [friend.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': friend.id, 'is_companion': True}]
    combat.entity_positions = {**combat.entity_positions, friend.id: {'x': 6, 'y': 6}}
    await db_session.commit()
    result = await execute_reaction_movement(db_session, session=session, combat=combat, actor=actor,
        path=line(7), protected_target_id=enemy_id)
    await db_session.commit()
    for row in (combat, actor, friend): await db_session.refresh(row)
    assert result['budget_ft'] == 7.5 and combat.entity_positions[friend.id] == {'x': 7, 'y': 6}
    assert actor.class_resources['rescue_target'] == friend.id and friend.class_resources['assisted_by'] == actor.id
    assert friend.hp_current == 0 and 'unconscious' in friend.conditions
