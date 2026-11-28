"""Native acceptance of action and attack economy under an active Slow."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401


pytestmark = pytest.mark.integration


@pytest.fixture
async def slowed_fighter(client, db_session, spell_battle, combat_server_dice, monkeypatch, request):
    session, hero, combat, headers, body = spell_battle
    hero.char_class = 'Fighter'
    hero.level = 5
    hero.known_spells = hero.prepared_spells = []
    hero.spell_slots = {}
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores)
    hero.hp_current = max(2, hero.derived['hp_max'] - 10)
    hero.class_resources = {'action_surge_remaining': 1, 'second_wind_used': False}
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    if getattr(request, 'param', None) == 'knight':
        hero.level = 7
        hero.subclass = 'Eldritch Knight'
        hero.derived = calc_derived('Fighter', 7, hero.ability_scores, hero.subclass)
        hero.cantrips = ['Fire Bolt']
        hero.known_spells = hero.prepared_spells = ['Scorching Ray', 'Magic Missile']
        hero.spell_slots = {'1st': 2, '2nd': 2}
    enemy = {**session.game_state['enemies'][0], 'known_spells': ['Slow'], 'spell_slots': {'3rd': 1}, 'level': 5,
        'derived': {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'},
        'equipment': {'gear': ['Component Pouch']}}
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_order = list(reversed(combat.turn_order))
    await db_session.commit()
    decide = AsyncMock(return_value={'action_type': 'spell', 'action_name': 'Slow',
        'target_id': hero.id, 'spell_level': 3, '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.attack_rolls.narrate_action', AsyncMock(return_value=''))
    combat_server_dice(d20=[1, 1, 1, 20, 20], damage=[4])
    url = f'/game/combat/{session.id}'
    slowed = await client.post(url + '/ai-turn', headers=headers,
        json={'combat_id': combat.id, 'expected_turn_token': turn_token(combat)})
    assert slowed.status_code == 200, slowed.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert 'slowed' in hero.conditions and combat.current_turn_index == 1
    base = {'combat_id': combat.id, 'entity_id': hero.id, 'expected_turn_token': turn_token(combat)}
    return session, hero, combat, headers, url, base


@pytest.mark.parametrize('bonus_first', [True, False])
async def test_slow_locks_the_first_spent_action_category(client, db_session, slowed_fighter, bonus_first):
    _, hero, combat, headers, url, base = slowed_fighter
    ordinary = ('/action', {**base, 'request_id': str(uuid4()), 'action_text': 'dodge'})
    bonus = ('/class-feature', {**base, 'request_id': str(uuid4()), 'feature_name': 'second_wind'})
    first, second = (bonus, ordinary) if bonus_first else (ordinary, bonus)
    action = await client.post(url + first[0], headers=headers, json=first[1])
    assert action.status_code == 200, action.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    before = deepcopy((hero.class_resources, hero.hp_current, combat.turn_states))
    rejected = await client.post(url + second[0], headers=headers, json=second[1])
    assert rejected.status_code == 400 and '迟缓' in rejected.text, rejected.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert (hero.class_resources, hero.hp_current, combat.turn_states) == before
    assert (await client.post(url + first[0], headers=headers, json=first[1])).json() == action.json()


async def test_slow_attack_miss_spends_the_attack_but_surge_still_allows_dash(
        client, db_session, slowed_fighter):
    _, hero, combat, headers, url, base = slowed_fighter
    attack = {**base, 'request_id': str(uuid4()), 'action_type': 'melee', 'target_id': 'target'}
    first = await client.post(url + '/attack-roll', headers=headers, json=attack)
    assert first.status_code == 200 and not first.json()['hit'], first.text
    surge = await client.post(url + '/class-feature', headers=headers, json={
        **base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
    assert surge.status_code == 200, surge.text
    second = await client.post(url + '/attack-roll', headers=headers,
        json={**attack, 'request_id': str(uuid4())})
    assert second.status_code == 400 and '迟缓' in second.text, second.text
    dash = await client.post(url + '/action', headers=headers, json={
        **base, 'request_id': str(uuid4()), 'action_text': 'dash'})
    assert dash.status_code == 200, dash.text
    state = dash.json()['turn_state']
    assert state['movement_max'] == 6 and state['action_used']
    from services.combat_turn_state_service import attacks_this_turn

    await db_session.refresh(combat)
    assert attacks_this_turn(combat.turn_states[hero.id]) == 1
    assert (await client.post(url + '/attack-roll', headers=headers, json=attack)).json() == first.json()


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
@pytest.mark.parametrize('spell_first', [True, False])
async def test_slow_weapon_and_spell_attacks_share_one_budget(
        client, db_session, slowed_fighter, spell_first):
    _, hero, combat, headers, url, base = slowed_fighter
    attack = ('/attack-roll', {**base, 'request_id': str(uuid4()), 'action_type': 'melee', 'target_id': 'target'})
    spell = ('/spell-roll', {'combat_id': combat.id, 'caster_id': hero.id, 'expected_turn_token': base['expected_turn_token'],
        'request_id': str(uuid4()), 'spell_name': 'Fire Bolt', 'spell_level': 0, 'target_id': 'target'})
    first, second = (spell, attack) if spell_first else (attack, spell)
    used = await client.post(url + first[0], headers=headers, json=first[1])
    assert used.status_code == 200, used.text
    if spell_first:
        confirmed = await client.post(url + '/spell-confirm', headers=headers,
            json={'pending_spell_id': used.json()['pending_spell_id']})
        assert confirmed.status_code == 200 and not confirmed.json().get('cancelled'), confirmed.text
    surge = await client.post(url + '/class-feature', headers=headers, json={
        **base, 'request_id': str(uuid4()), 'feature_name': 'action_surge'})
    assert surge.status_code == 200, surge.text
    rejected = await client.post(url + second[0], headers=headers, json=second[1])
    assert rejected.status_code == 400 and '迟缓' in rejected.text, rejected.text
    cast = await client.post(url + '/spell', headers=headers, json={
        **spell[1], 'request_id': str(uuid4()), 'spell_name': 'Magic Missile', 'spell_level': 1})
    assert cast.status_code == 200, cast.text
    await db_session.refresh(hero)
    assert hero.spell_slots['1st'] == 1


@pytest.mark.parametrize('slowed_fighter', ['knight'], indirect=True)
async def test_slow_scorching_ray_stops_after_first_miss(client, db_session, slowed_fighter, combat_server_dice):
    _, hero, combat, headers, url, base = slowed_fighter
    combat_server_dice(d20=[1], damage=[4])
    body = {'combat_id': combat.id, 'caster_id': hero.id, 'expected_turn_token': base['expected_turn_token'],
        'request_id': str(uuid4()), 'spell_name': 'Scorching Ray', 'spell_level': 2,
        'target_ids': ['target'], 'ray_targeting': 'sequential'}
    aim = await client.post(url + '/spell-roll', headers=headers, json=body)
    assert aim.status_code == 200, aim.text
    command = {'pending_spell_id': aim.json()['pending_spell_id']}
    cast = await client.post(url + '/spell-confirm', headers=headers, json=command)
    assert cast.status_code == 200 and not cast.json().get('reaction_prompt'), cast.text
    assert 'rays' in cast.json().get('dice_detail', {}), cast.json()
    rays = cast.json()['dice_detail']['rays']
    assert len(rays) == 1 and not rays[0]['attack_roll']['hit']
    assert cast.json()['dice_detail']['interrupted'] == {'reason': 'slow_attack_limit', 'remaining_rays': 2}
    await db_session.refresh(hero)
    assert hero.spell_slots['2nd'] == 1
    assert (await client.post(url + '/spell-confirm', headers=headers, json=command)).json() == cast.json()


@pytest.mark.parametrize('enemy_spell', [False, True])
async def test_slow_caps_native_enemy_attacks(client, db_session, spell_battle, combat_server_dice, monkeypatch, enemy_spell):
    from services.combat_turn_state_service import attacks_this_turn

    session, hero, combat, headers, spell = spell_battle
    hero.level = 5
    hero.known_spells = hero.prepared_spells = ['Slow']
    hero.spell_slots = {'3rd': 1}
    hero.derived = calc_derived('Wizard', 5, hero.ability_scores)
    enemies = deepcopy(session.game_state['enemies'])
    enemies[0].update(multiattack=3, speed=30, attack_bonus=12,
        ability_scores={'wis': 10}, damage_dice='1d6')
    if enemy_spell:
        enemies[0].update(level=5, known_spells=['Scorching Ray'], spell_slots={'2nd': 1},
            derived={**enemies[0]['derived'], 'spell_ability': 'int', 'spell_attack_bonus': 7})
    session.game_state = {**session.game_state, 'enemies': enemies}
    await db_session.commit()
    combat_server_dice(d20=[1, *([10] if enemy_spell else []), 15, 15, 15, 1], damage=[4, 4, 4])
    plan = {'action_type': 'attack', 'target_id': hero.id, '_planned': True}
    if enemy_spell:
        plan.update(action_type='spell', action_name='Scorching Ray', spell_level=2)
    decide = AsyncMock(return_value=plan)
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decide)
    monkeypatch.setattr('services.ai_combat_agent.calc_difficulty', lambda _: 'normal')
    monkeypatch.setattr('api.combat.ai_turn_attack.narrate_batch', AsyncMock(return_value=['']))
    url = f'/game/combat/{session.id}'
    cast = await client.post(url + '/spell', headers=headers, json={
        **spell, 'spell_name': 'Slow', 'spell_level': 3, 'aoe_center': '5_5'})
    assert cast.status_code == 200, cast.text
    assert not cast.json()['target_results'][0]['save']['success']
    step = await client.post(url + '/end-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()),
    })
    assert step.status_code == 200, step.text
    await db_session.refresh(combat)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'target'
    strike = await client.post(url + '/ai-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
    })
    assert strike.status_code == 200, strike.text
    await db_session.refresh(combat)
    if enemy_spell:
        await db_session.refresh(session)
        data = strike.json()['spell_result']['dice']
        assert len(data['rays']) == 1
        assert data['interrupted']['reason'] == 'slow_attack_limit'
        assert session.game_state['enemies'][0]['spell_slots'] == {'2nd': 0}
    else:
        assert attacks_this_turn(combat.turn_states['target']) == 1
    assert decide.await_count == 1


async def test_slow_ai_handoff_cannot_select_an_action_after_second_wind(
        client, db_session, slowed_fighter, monkeypatch, combat_server_dice):
    session, hero, combat, headers, url, base = slowed_fighter
    wind = await client.post(url + '/class-feature', headers=headers, json={
        **base, 'request_id': str(uuid4()), 'feature_name': 'second_wind'})
    assert wind.status_code == 200, wind.text
    handed = await client.post(f'/game/sessions/{session.id}/characters/{hero.id}/controller',
        headers=headers, json={'kind': 'ai', 'policy': 'automatic'})
    assert handed.status_code == 200, handed.text
    decision = AsyncMock(return_value={'action_type': 'dodge', '_planned': True})
    monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', decision)
    combat_server_dice(d20=[1])
    result = await client.post(url + '/ai-turn', headers=headers, json={
        'combat_id': combat.id, 'expected_turn_token': base['expected_turn_token']})
    assert result.status_code == 200, result.text
    await db_session.refresh(combat)
    state = combat.turn_states[hero.id]
    assert state['bonus_action_used'] and not state['action_used'] and not state['dodging']
    assert result.json()['damage'] == 0
    assert decision.await_count == 1
