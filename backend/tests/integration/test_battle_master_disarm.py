"""Actual hit/save/damage commands move one real object, once."""
import asyncio
from copy import deepcopy

import pytest

from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('mode', ['weapon', 'gear', 'stack', 'huge', 'crit', 'ranged', 'success', 'legendary', 'resistance', 'decline', 'level3', 'level18'])
async def test_disarm_moves_selected_item_only_after_damage(client, db_session, trip_battle, monkeypatch, mode):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['disarm', 'rally']}
    if mode in {'level3', 'level18'}:
        from services.dnd_rules import calc_derived
        hero.level = 3 if mode == 'level3' else 18
        hero.derived = calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass)
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 3 if mode == 'stack' else 1},
        {'name': 'Dagger', 'equipped': True, 'quantity': 1}],
        'gear': [{'name': 'Torch', 'held': True}, {'name': 'Hidden key', 'held': False}],
        'shield': {'name': 'Shield', 'equipped': True}}
    if mode == 'huge': enemy['size'] = 'Huge'
    if mode == 'legendary': enemy['legendary_resistances'] = 1
    if mode == 'resistance': enemy['resistances'] = ['slashing']
    session.game_state = state
    if mode == 'ranged':
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 5}}
        body = {**body, 'action_type': 'ranged'}
    await db_session.commit()
    dice = iter([20 if mode == 'crit' else 15, 20 if mode == 'success' else 1])
    def rng(low, high):
        calls.append(high)
        return next(dice) if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    response = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert response.status_code == 200, response.text
    initial = response.json()
    prompt = initial['reaction_prompt']
    assert len(prompt['options']) == 3
    assert all(option['type'] == 'disarm_attack' for option in prompt['options'])
    assert len({option['maneuver_item_key'] for option in prompt['options']}) == 3
    assert 'Shield' not in str(prompt) and 'Hidden key' not in str(prompt)
    selected = prompt['options'][2 if mode == 'gear' else 1]
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'disarm_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target',
        'maneuver_item_key': selected['maneuver_item_key']}
    if mode == 'decline':
        choice['reaction_type'] = 'decline'
        choice.pop('maneuver_item_key')
    else:
        assert (await client.post(url + '/reaction', headers=headers, json={**choice, 'maneuver_item_key': 'invented'})).status_code == 409
    picked = await client.post(url + '/reaction', headers=headers, json=choice)
    assert picked.status_code == 200, picked.text
    assert (await client.post(url + '/reaction', headers=headers, json=choice)).json() == picked.json()
    await db_session.refresh(session)
    assert not session.game_state.get('ground_items')
    assert session.game_state['enemies'][0]['hp_current'] == 100
    if mode != 'decline':
        assert (await client.post(url + '/reaction', headers=headers, json={**choice,
            'maneuver_item_key': prompt['options'][0]['maneuver_item_key']})).status_code == 409
    damage_body = {'pending_attack_id': initial['pending_attack_id']}
    responses = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    for row in (session, combat, hero): await db_session.refresh(row)
    expected_damage = 21 if mode == 'crit' else 9 if mode == 'decline' else 8 if mode == 'ranged' else 6 if mode == 'resistance' else 12
    assert result['total_damage'] == expected_damage
    assert session.game_state['enemies'][0]['hp_current'] == 100 - expected_damage
    assert hero.class_resources['superiority_dice_remaining'] == (3 if mode == 'decline' else 2)
    assert combat.turn_states[hero.id]['reaction_used'] and combat.turn_states[hero.id]['attacks_made'] == 1
    drops = mode not in {'success', 'legendary', 'decline'}
    ground = session.game_state.get('ground_items', [])
    assert len(ground) == int(drops)
    if mode != 'decline':
        assert result['maneuver_effect']['dropped'] == drops
        assert result['maneuver_damage']['total'] == (6 if mode == 'crit' else 3)
        assert result['maneuver_damage']['faces'] == (8 if mode == 'level3' else 12 if mode == 'level18' else 10)
    if drops:
        assert ground[0]['position'] == combat.entity_positions['target']
        assert ground[0]['item']['instance_id'] == picked.json()['maneuver']['item_id']
        assert ground[0]['item']['name'] == ('Torch' if mode == 'gear' else 'Dagger')
        assert ground[0]['item']['quantity'] == 1
        remaining = session.game_state['enemies'][0]['equipment']
        assert remaining['shield']['equipped']
        assert sum(item.get('quantity', 1) for item in remaining['weapons']) == (3 if mode == 'stack' else 2 if mode == 'gear' else 1)
    assert calls.count(20) == (1 if mode == 'decline' else 2)

    if mode == 'weapon':
        from uuid import uuid4
        snapshot = (await client.get(url, headers=headers)).json()
        assert snapshot['ground_items'][0]['id'] == ground[0]['id']
        assert 'item' not in snapshot['ground_items'][0]
        command = {'request_id': str(uuid4()), 'expected_session_revision': session.session_revision,
            'combat_id': combat.id, 'expected_turn_token': f'1:0:{hero.id}', 'ground_item_id': ground[0]['id']}
        picked_up = await client.post(f'/characters/{hero.id}/ground-item', headers=headers, json=command)
        assert picked_up.status_code == 200, picked_up.text
        assert picked_up.json()['item_id'] == ground[0]['item']['instance_id']
        assert picked_up.json()['cost'] == 'object_interaction'
        assert (await client.post(f'/characters/{hero.id}/ground-item', headers=headers, json=command)).json() == picked_up.json()
        snapshot = (await client.get(url, headers=headers)).json()
        assert snapshot['ground_items'] == []
        await db_session.refresh(hero)
        assert len([item for item in hero.equipment['weapons'] if item.get('instance_id') == ground[0]['item']['instance_id']]) == 1


@pytest.mark.parametrize('incapacitated', [False, True])
async def test_disarm_respects_weapon_bond_without_cancelling_extra_damage(client, db_session, trip_battle, monkeypatch, incapacitated):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['disarm']}
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy.update(char_class='Fighter', subclass='Eldritch Knight', level=3,
        class_resources={'weapon_bonds': [{'weapon_id': 'bound', 'name': 'Dagger'}]},
        equipment={'weapons': [{'name': 'Dagger', 'instance_id': 'bound', 'quantity': 1, 'equipped': True}]})
    enemy['derived'] = {**enemy['derived'], 'subclass_effects': {'weapon_bond': True}}
    if incapacitated: enemy['conditions'] = ['stunned']
    session.game_state = state
    await db_session.commit()
    dice = iter([15, 1, 1])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: next(dice) if high == 20 else 3)
    url = f'/game/combat/{session.id}'
    hit = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    prompt = hit['reaction_prompt']
    selected = await client.post(url + '/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'disarm_attack', 'target_id': 'target',
        'pending_reaction_id': prompt['pending_reaction_id'], 'maneuver_item_key': prompt['options'][0]['maneuver_item_key']})
    assert selected.status_code == 200, selected.text
    result = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': hit['pending_attack_id']})
    assert result.status_code == 200 and result.json()['total_damage'] == 12, result.text
    assert result.json()['maneuver_effect']['dropped'] == incapacitated
    if not incapacitated: assert result.json()['maneuver_effect']['weapon_bond_protected']
    await db_session.refresh(session)
    assert len(session.game_state.get('ground_items', [])) == int(incapacitated)


@pytest.mark.parametrize('step,when', [('choice', 'before'), ('choice', 'after'), ('damage', 'before'), ('damage', 'after')])
async def test_disarm_commit_fault_preserves_one_item_and_one_resource_use(client, db_session, trip_battle, monkeypatch, step, when):
    from services import combat_precision_attack_service
    from api.combat import attack_rolls
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['disarm']}
    state = deepcopy(session.game_state)
    state['enemies'][0]['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    session.game_state = state
    await db_session.commit()
    def rng(low, high):
        value = 15 if not calls else 1
        calls.append(high)
        return value if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', rng)
    url = f'/game/combat/{session.id}'
    hit = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    prompt = hit['reaction_prompt']
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'disarm_attack', 'target_id': 'target',
        'pending_reaction_id': prompt['pending_reaction_id'], 'maneuver_item_key': prompt['options'][0]['maneuver_item_key']}
    damage_body = {'pending_attack_id': hit['pending_attack_id']}
    module = combat_precision_attack_service if step == 'choice' else attack_rolls
    original = module.commit_revisioned
    async def fail(db, session, **kwargs):
        if when == 'after': await original(db, session, **kwargs)
        raise RuntimeError('disarm fault')
    if step == 'damage': assert (await client.post(url + '/reaction', headers=headers, json=choice)).status_code == 200
    monkeypatch.setattr(module, 'commit_revisioned', fail)
    with pytest.raises(RuntimeError, match='disarm fault'):
        await client.post(url + ('/reaction' if step == 'choice' else '/damage-roll'), headers=headers,
            json=choice if step == 'choice' else damage_body)
    monkeypatch.setattr(module, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if step == 'choice' and when == 'before' else 2)
    assert len(session.game_state.get('ground_items', [])) == int(step == 'damage' and when == 'after')
    if step == 'choice': assert (await client.post(url + '/reaction', headers=headers, json=choice)).status_code == 200
    result = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert result.status_code == 200 and result.json()['maneuver_effect']['dropped'], result.text
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == result.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert len(session.game_state['ground_items']) == 1
    assert session.game_state['enemies'][0]['equipment']['weapons'] == []
    assert hero.class_resources['superiority_dice_remaining'] == 2


async def test_stale_disarm_choice_cannot_select_a_replacement_same_name_item(client, db_session, trip_battle, monkeypatch):
    session, combat, hero, headers, body, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['disarm']}
    state = deepcopy(session.game_state)
    state['enemies'][0]['equipment'] = {'weapons': [{'name': 'Dagger', 'equipped': True}]}
    session.game_state = state
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: 15 if high == 20 else 3)
    url = f'/game/combat/{session.id}'
    hit = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    prompt = hit['reaction_prompt']
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'disarm_attack', 'target_id': 'target',
        'pending_reaction_id': prompt['pending_reaction_id'], 'maneuver_item_key': prompt['options'][0]['maneuver_item_key']}
    assert (await client.post(url + '/reaction', headers=headers, json={k: v for k, v in choice.items() if k != 'maneuver_item_key'})).status_code == 422
    assert (await client.post(url + '/reaction', headers=headers, json={**choice, 'reaction_type': 'decline'})).status_code == 422
    state = deepcopy(session.game_state)
    state['enemies'][0]['equipment']['weapons'][0]['instance_id'] = 'replacement'
    session.game_state = state
    await db_session.commit()
    refused = await client.post(url + '/reaction', headers=headers, json=choice)
    assert refused.status_code == 409, refused.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == 3
    assert not session.game_state.get('ground_items')
    assert (await client.post(url + '/reaction', headers=headers, json={**{k: v for k, v in choice.items() if k != 'maneuver_item_key'}, 'reaction_type': 'decline'})).status_code == 200


@pytest.mark.parametrize('mode', ['shield_only', 'packed', 'hidden_item', 'plane'])
async def test_disarm_never_offers_worn_packed_hidden_or_cross_plane_items(client, db_session, trip_battle, monkeypatch, mode):
    session, combat, hero, headers, body, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['disarm']}
    state = deepcopy(session.game_state)
    enemy = state['enemies'][0]
    enemy['equipment'] = {'shield': {'name': 'Shield', 'equipped': True}, 'weapons': [], 'gear': []}
    if mode != 'shield_only':
        enemy['equipment']['weapons'] = [{'name': 'Dagger', 'equipped': mode != 'packed', 'hidden': mode == 'hidden_item'}]
    if mode == 'plane': enemy['class_resources'] = {'current_plane': 'astral'}
    session.game_state = state
    await db_session.commit()
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: 15 if high == 20 else 3)
    result = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert not result.json().get('pending_maneuver')
    assert not result.json().get('reaction_prompt')
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 3
