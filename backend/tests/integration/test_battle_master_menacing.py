"""Menacing is a hit-bound save, with fear checked against live source visibility."""
from copy import deepcopy

import pytest

from services.combat_source_maneuver_service import apply_menacing, MENACING
from tests.integration.test_battle_master_trip import trip_battle, battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('kind', ['fail', 'success', 'immune', 'crit', 'huge', 'ranged'])
async def test_menacing_adds_weapon_damage_and_wisdom_save(client, db_session, trip_battle, monkeypatch, kind):
    session, combat, hero, headers, body, calls = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['menacing', 'rally']}
    state = deepcopy(session.game_state)
    if kind == 'huge': state['enemies'][0]['size'] = 'Huge'
    if kind == 'immune': state['enemies'][0]['condition_immunities'] = ['frightened']
    if kind == 'ranged':
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3, 'damage': '1d8', 'damage_type': 'piercing'}]}
        combat.entity_positions = {**combat.entity_positions, 'target': {'x': 9, 'y': 5}}
        body = {**body, 'action_type': 'ranged'}
    session.game_state = state
    await db_session.commit()
    dice = iter([20 if kind == 'crit' else 15, 20 if kind == 'success' else 1])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda low, high: next(dice) if high == 20 else 3)
    url = f'/game/combat/{session.id}'
    hit = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert hit.status_code == 200, hit.text
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'menacing_attack',
        'target_id': 'target', 'pending_reaction_id': hit.json()['reaction_prompt']['pending_reaction_id']}
    chosen = await client.post(url + '/reaction', headers=headers, json=choice)
    assert chosen.status_code == 200, chosen.text
    save = chosen.json()['maneuver']['save_result']
    if kind != 'immune': assert save['ability'] == 'wis'
    pending = {'pending_attack_id': hit.json()['pending_attack_id']}
    result = await client.post(url + '/damage-roll', headers=headers, json=pending)
    assert result.status_code == 200, result.text
    assert result.json()['maneuver_damage']['total'] == (6 if kind == 'crit' else 3)
    assert result.json()['maneuver_effect']['condition'] == (None if kind in {'success', 'immune'} else 'frightened')
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    enemy = session.game_state['enemies'][0]
    if kind not in {'success', 'immune'}:
        assert enemy['condition_durations'][MENACING]['sources'][hero.id]['turn_ends'] == 2
    assert enemy['hp_current'] < 100
    assert (await client.post(url + '/damage-roll', headers=headers, json=pending)).json() == result.json()


@pytest.mark.parametrize('kind,penalized', [('visible', True), ('invisible', False), ('wall', False)])
async def test_fear_prediction_and_weapon_roll_use_current_source(client, db_session, trip_battle, monkeypatch, kind, penalized):
    session, combat, hero, headers, body, _ = trip_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['rally']}
    source = {'id': 'fear-source', 'name': 'Frightener', 'hp_current': 20,
        'conditions': ['invisible'] if kind == 'invisible' else [], 'derived': {'ac': 10, 'hp_max': 20}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], source]}
    combat.entity_positions = {**combat.entity_positions, 'fear-source': {'x': 5, 'y': 8}}
    combat.grid_data = {'5_6': 'wall'} if kind == 'wall' else {}
    apply_menacing(hero, source_id='fear-source', combat=combat)
    await db_session.commit()
    d20s = iter([16, 3])
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *_: next(d20s))
    url = f'/game/combat/{session.id}'
    prediction = await client.post(url + '/predict', headers=headers,
        json={'attacker_id': hero.id, 'target_id': 'target', 'action_type': 'attack', 'is_ranged': False})
    assert prediction.status_code == 200, prediction.text
    assert ('attacker frightened' in prediction.json()['disadvantage_sources']) is penalized
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    assert attack.json()['d20'] == (3 if penalized else 16)
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == attack.json()
