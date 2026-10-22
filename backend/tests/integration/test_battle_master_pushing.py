"""Pushing changes positions, never inventing a new attack or movement turn."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode,distance,actual', [
    ('normal', 0, 0), ('normal', 5, 5), ('normal', 10, 10), ('normal', 15, 15),
    ('wall', 15, 5), ('occupied', 15, 5), ('success', 15, 0), ('huge', 15, 0),
    ('legendary', 15, 0), ('large', 15, 15),
    ('crit', 15, 15), ('ranged', 15, 15), ('hazard', 15, 15), ('grapple', 15, 15),
    ('ready', 15, 15), ('terrain', 15, 15), ('victory', 15, 15),
    ('ready_block', 15, 5),
    ('foreign', 15, 15),
])
async def test_pushing_moves_only_after_damage_and_replays_once(client, db_session, trip_battle, monkeypatch, mode, distance, actual):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing', 'rally']}
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    if mode == 'foreign':
        from models import Character
        from uuid import uuid4
        foreign = Character(id=str(uuid4()), user_id=hero.user_id, name='Other campaign', race='Human',
            char_class='Fighter', level=1, hp_current=10, conditions=['grappled'],
            ability_scores=dict(str=10, dex=10, con=10, int=10, wis=10, cha=10), derived={'hp_max': 10},
            condition_durations={'grappled': {'source_id': 'target'}})
        db_session.add(foreign)
        combat.entity_positions = {**combat.entity_positions, foreign.id: {'x': 6, 'y': 6}}
    if mode == 'huge': enemy['size'] = 'Huge'
    if mode == 'large': enemy['size'] = 'Large'
    if mode == 'legendary': enemy['legendary_resistances'] = 1
    if mode in {'hazard', 'victory'}:
        combat.grid_data = {f'{x}_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'} for x in (7, 8)}
        enemy['resistances'] = ['fire']
        if mode == 'victory': enemy['hp_current'] = 14
    if mode == 'wall': combat.grid_data = {'8_5': 'wall'}
    if mode == 'terrain':
        combat.grid_data = {'7_5': 'difficult', '8_5': 'difficult'}
        enemy['conditions'] = ['restrained', 'frightened']
        enemy['condition_durations'] = {'frightened_source_id': 'unrelated'}
    if mode == 'occupied': combat.entity_positions = {**combat.entity_positions, 'blocker': {'x': 8, 'y': 5}}
    if mode == 'grapple':
        # Holding this grapple occupies one hand; keep the attack legal while
        # testing that pushing beyond reach releases both grapple sources.
        hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'attack_grip': 'one_handed'}]}
        hero.conditions = ['grappled']
        hero.condition_durations = {'grappled': {'source_id': 'target'}}
        enemy['conditions'] = ['grappled']
        enemy['condition_durations'] = {'grappled': {'source_id': hero.id}}
    if mode in {'ready', 'ready_block'}:
        state['enemies'].append({'id': 'archer', 'name': 'Archer', 'hp_current': 30,
            'derived': {'ac': 12, 'hp_max': 30, 'attack_bonus': 5, 'damage_dice': '1d6', 'damage_modifier': 0},
            'actions': [{'name': 'Bow', 'damage': '1d6', 'attack_bonus': 5, 'range': 60}]})
        combat.entity_positions = {**combat.entity_positions, 'archer': {'x': 8, 'y': 7}}
        combat.turn_order = [*combat.turn_order, {'character_id': 'archer', 'is_enemy': True}]
        combat.turn_states = {**combat.turn_states, 'archer': {'movement_max': 6, 'ready_action': {
            'action_type': 'attack', 'trigger': 'target_moves', 'target_id': 'target', 'is_ranged': True}}}
        if mode == 'ready_block':
            combat.turn_states['archer']['ready_action'].update(action_type='move', move_to={'x': 8, 'y': 5})
    if mode == 'ranged':
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3, 'damage': '1d8', 'damage_type': 'piercing'}]}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 5}}
        body = {**body, 'action_type': 'ranged'}
    session.game_state = state
    await db_session.commit()
    start = dict(combat.entity_positions['target'])
    dice = iter([20 if mode == 'crit' else 15, *([15] if mode == 'terrain' else []), 20 if mode == 'success' else 1, 15, 15])
    def rng(low, high):
        calls.append(high)
        return next(dice) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    oa = AsyncMock(return_value=[]) if mode == 'ready_block' else AsyncMock(side_effect=AssertionError('forced movement provoked'))
    monkeypatch.setattr('api.combat._shared._resolve_opportunity_attacks', oa)
    url = f'/game/combat/{session.id}'
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    prompt = attack.json()['reaction_prompt']
    assert [o['maneuver_distance_ft'] for o in prompt['options']] == [0, 5, 10, 15]
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'maneuver_distance_ft': distance, 'target_id': 'target', 'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url + '/reaction', headers=headers, json={**choice, 'maneuver_distance_ft': 20})).status_code == 422
    selected = await client.post(url + '/reaction', headers=headers, json=choice)
    assert selected.status_code == 200, selected.text
    assert (await client.post(url + '/reaction', headers=headers, json=choice)).json() == selected.json()
    assert (await client.post(url + '/reaction', headers=headers, json={**choice, 'maneuver_distance_ft': 5 if distance == 0 else 0})).status_code == 409
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['entity_positions']['target'] == start
    assert snapshot['turn_states'][hero.id]['pending_attack']['maneuver']['distance_ft'] == distance
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    responses = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    effect = result['maneuver_effect']
    assert effect['distance_ft'] == actual
    assert result['maneuver_damage']['total'] == (6 if mode == 'crit' else 3)
    if mode != 'victory':
        await db_session.refresh(combat)
        assert combat.entity_positions['target'] == {'x': start['x'] + actual // 5, 'y': start['y']}
        assert combat.turn_states.get('target', {}).get('movement_used', 0) == 0
        assert combat.turn_states[hero.id]['reaction_used']
        assert combat.turn_states[hero.id]['attacks_made'] == 1
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    if mode == 'ready_block':
        # Ready now uses the shared per-cell reaction movement executor. This
        # route never leaves a hostile creature's reach, so it provokes no OA.
        oa.assert_not_called()
        assert combat.turn_states['archer']['reaction_used']
        assert effect['ready_action_results'][0]['distance_ft'] == 10
        assert combat.entity_positions['archer'] == {'x': 8, 'y': 5}
        assert any(s.get('target_id') == 'archer' and s.get('position') == {'x': 8, 'y': 5} for s in result['target_results'])
    else:
        oa.assert_not_called()
    if mode in {'hazard', 'victory'}:
        assert [h['final_damage'] for h in effect['hazards']] == [1, 1]
        assert result['target_new_hp'] == (0 if mode == 'victory' else 86)
        assert result['total_damage'] == 12  # Hazard damage stays separate from the weapon.
    if mode == 'victory': assert result['combat_over']
    if mode == 'grapple':
        assert 'grappled' not in hero.conditions
        assert 'grappled' not in session.game_state['enemies'][0]['conditions']
        assert any(s['target_id'] == hero.id and 'grappled' not in s['conditions'] for s in result['target_results'])
    if mode == 'foreign':
        await db_session.refresh(foreign)
        assert foreign.conditions == ['grappled']
        assert not any(s['target_id'] == foreign.id for s in result['target_results'])
    if mode in {'ready', 'ready_block'}:
        assert len(effect['ready_action_results']) == 1
        assert combat.turn_states['archer']['reaction_used']
    if mode not in {'success', 'huge', 'legendary'}:
        assert result['target_state']['position'] == {'x': start['x'] + actual // 5, 'y': 5}


@pytest.mark.parametrize('stage,when', [('choice', 'before'), ('choice', 'after'), ('damage', 'before'), ('damage', 'after')])
async def test_push_retry_survives_commit_fault(client, db_session, trip_battle, monkeypatch, stage, when):
    from api.combat import attack_rolls
    from services import combat_precision_attack_service
    session, combat, hero, headers, body, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    await db_session.commit()
    dice = iter([15, 1, 1])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: next(dice) if high == 20 else 3)
    url = f'/game/combat/{session.id}'
    attack = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': 'target', 'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id'], 'maneuver_distance_ft': 15}
    damage = {'pending_attack_id': attack['pending_attack_id']}
    if stage == 'damage':
        assert (await client.post(url + '/reaction', headers=headers, json=choice)).status_code == 200
    service = combat_precision_attack_service if stage == 'choice' else attack_rolls
    original = service.commit_revisioned
    async def fail(*args, **kwargs):
        if when == 'after': await original(*args, **kwargs)
        raise RuntimeError('push commit fault')
    monkeypatch.setattr(service, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='push commit fault'):
        await client.post(url + ('/reaction' if stage == 'choice' else '/damage-roll'), headers=headers, json=choice if stage == 'choice' else damage)
    monkeypatch.setattr(service, 'commit_revisioned', original)
    await db_session.refresh(combat)
    assert combat.entity_positions['target']['x'] == (9 if stage == 'damage' and when == 'after' else 6)
    assert (await client.post(url + '/reaction', headers=headers, json=choice)).status_code == 200
    result = await client.post(url + '/damage-roll', headers=headers, json=damage)
    assert result.status_code == 200, result.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.entity_positions['target']['x'] == 9
    assert session.game_state['enemies'][0]['hp_current'] == 88


async def test_pushing_character_through_hazards_consumes_temp_hp_and_breaks_concentration(client, db_session, trip_battle, monkeypatch):
    from uuid import uuid4
    from models import Character
    from services.dnd_rules import calc_derived
    from services.combat_concentration_effect_service import track_concentration_condition
    session, combat, hero, headers, body, _ = trip_battle
    scores = dict(str=10, dex=10, con=10, int=16, wis=10, cha=10)
    target = Character(id=str(uuid4()), session_id=session.id, user_id=hero.user_id,
        is_player=False, name='Ally caster', race='Human', char_class='Wizard', level=1,
        ability_scores=scores, derived={**calc_derived('Wizard', 1, scores), 'hp_max': 30, 'ac': 10},
        hp_current=30, concentration='Bless', class_resources={'temporary_hp': 14})
    db_session.add(target)
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['pushing']}
    hero.conditions = ['blessed']
    hero.condition_durations = {'blessed': 10}
    track_concentration_condition(hero, 'blessed', caster_id=target.id, spell_name='Bless', condition_preexisting=False)
    session.game_state = {**session.game_state, 'companion_ids': [target.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': target.id, 'is_player': False}]
    combat.entity_positions = {**combat.entity_positions, target.id: {'x': 5, 'y': 6}}
    combat.grid_data = {f'5_{y}': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'} for y in (7, 8)}
    await db_session.commit()
    dice = iter([15, 1, 20, 20, 1])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: next(dice) if high == 20 else 3)
    url = f'/game/combat/{session.id}'
    attack = await client.post(url + '/attack-roll', headers=headers, json={**body, 'target_id': target.id})
    assert attack.status_code == 200, attack.text
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'pushing_attack',
        'target_id': target.id, 'pending_reaction_id': attack.json()['reaction_prompt']['pending_reaction_id'], 'maneuver_distance_ft': 15}
    selected = await client.post(url + '/reaction', headers=headers, json=choice)
    assert selected.status_code == 200, selected.text
    result = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack.json()['pending_attack_id']})
    assert result.status_code == 200, result.text
    await db_session.refresh(target)
    await db_session.refresh(hero)
    assert target.hp_current == 26 and target.class_resources.get('temporary_hp', 0) == 0
    assert target.concentration is None and 'blessed' not in hero.conditions
    assert result.json()['target_new_hp'] == 26
    assert result.json()['target_state']['temporary_hp'] == 0
    assert result.json()['target_state']['concentration'] is None
    assert result.json()['target_state']['position'] == {'x': 5, 'y': 9}
    assert result.json()['maneuver_effect']['hazards'][-1]['concentration_check']['broke']
