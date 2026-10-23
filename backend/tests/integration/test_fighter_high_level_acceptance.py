from copy import deepcopy
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare(db, battle, level, ac):
    session, hero, combat, headers = battle
    hero.level = level
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, 'Champion')
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    hero.hp_current = hero.derived['hp_max']
    hero.class_resources = {'action_surge_remaining': 2 if level >= 17 else 1}
    game = deepcopy(session.game_state)
    game['enemies'][0].update(hp_current=10000, derived={'hp_max': 10000, 'ac': ac})
    session.game_state = game
    combat.turn_states = {}
    await db.commit()
    return f'/game/combat/{session.id}', {'combat_id': combat.id, 'entity_id': hero.id,
        'expected_turn_token': f'1:0:{hero.id}', 'request_id': str(uuid4())}


@pytest.mark.parametrize('level,d20,critical', [(3, 19, True), (3, 18, False), (14, 18, False),
    (15, 18, True), (20, 17, False), (20, 18, True)])
async def test_champion_critical_threshold_hits_high_ac_only_at_unlocked_level(
        client, db_session, fighter_battle, combat_server_dice, level, d20, critical):
    _, _, _, headers = fighter_battle
    url, base = await prepare(db_session, fighter_battle, level, ac=99)
    combat_server_dice(d20=[d20], damage=[4])
    body = {**base, 'target_id': 'target', 'action_type': 'melee'}
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    assert attack.json()['hit'] is critical and attack.json()['is_crit'] is critical
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == attack.json()
    if critical:
        command = {'pending_attack_id': attack.json()['pending_attack_id']}
        damaged = await client.post(url + '/damage-roll', headers=headers, json=command)
        assert damaged.status_code == 200, damaged.text
        assert damaged.json()['critical_damage_rolls'] == [4]
        assert (await client.post(url + '/damage-roll', headers=headers, json=command)).json() == damaged.json()


@pytest.mark.parametrize('level,surge_after', [(11, 0), (20, 0), (20, 3), (20, 4)])
async def test_high_level_extra_attack_and_surge_preserve_one_turn_limit(
        client, db_session, fighter_battle, combat_server_dice, level, surge_after):
    _, hero, _, headers = fighter_battle
    url, base = await prepare(db_session, fighter_battle, level, ac=10)
    combat_server_dice(d20=[15], damage=[4])
    attacks = 4 if level == 20 else 3

    async def attack():
        response = await client.post(url + '/attack-roll', headers=headers,
            json={**base, 'request_id': str(uuid4()), 'target_id': 'target', 'action_type': 'melee'})
        assert response.status_code == 200 and response.json()['hit'], response.text
        request = {'pending_attack_id': response.json()['pending_attack_id']}
        result = await client.post(url + '/damage-roll', headers=headers, json=request)
        assert result.status_code == 200, result.text
        assert (await client.post(url + '/damage-roll', headers=headers, json=request)).json() == result.json()

    for _ in range(surge_after): await attack()
    surge = {**base, 'feature_name': 'action_surge'}
    response = await client.post(url + '/class-feature', headers=headers, json=surge)
    assert response.status_code == 200, response.text
    assert (await client.post(url + '/class-feature', headers=headers, json=surge)).json() == response.json()
    for _ in range(attacks * 2 - surge_after): await attack()
    denied = await client.post(url + '/attack-roll', headers=headers,
        json={**base, 'request_id': str(uuid4()), 'target_id': 'target'})
    assert denied.status_code == 400
    denied_surge = await client.post(url + '/class-feature', headers=headers,
        json={**surge, 'request_id': str(uuid4())})
    assert denied_surge.status_code == 400
    await db_session.refresh(hero)
    assert hero.class_resources['action_surge_remaining'] == int(level >= 17)


@pytest.mark.parametrize('d20,critical', [(18, False), (19, False), (20, True)])
async def test_champion_weapon_critical_range_does_not_leak_into_cantrip(
        client, db_session, spell_battle, combat_server_dice, d20, critical):
    session, hero, _, headers, base = spell_battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', 20
    # A high elf Champion can have a wizard cantrip without taking a caster subclass.
    hero.race, hero.cantrips = 'High Elf', ['Fire Bolt']
    hero.derived = calc_derived('Fighter', 20, hero.ability_scores, 'Champion')
    game = deepcopy(session.game_state)
    game['enemies'][0]['derived']['ac'] = 99
    session.game_state = game
    await db_session.commit()
    combat_server_dice(d20=[d20], damage=[3])
    url = f'/game/combat/{session.id}'
    body = {**base, 'spell_name': '火焰射线', 'spell_level': 0}
    rolled = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()['hit'] is critical
    assert rolled.json()['is_crit'] is critical
    assert (await client.post(url + '/spell-roll', headers=headers, json=body)).json() == rolled.json()
    if critical:
        request = {'pending_spell_id': rolled.json()['pending_spell_id']}
        result = await client.post(url + '/spell-confirm', headers=headers, json=request)
        assert result.status_code == 200, result.text
        assert result.json()['damage'] == 24  # Four cantrip dice plus four critical dice.
        assert (await client.post(url + '/spell-confirm', headers=headers, json=request)).json() == result.json()
