"""Dueling is attached to the physical attack, including command/replay paths."""
import asyncio

import pytest

from services.dnd_rules import calc_derived, get_effective_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_commanders_strike import cross_ready, incoming_battle, begin  # noqa: F401
from tests.integration.test_movement_incoming_reactions import choice
from services.combat_commanders_service import PROMPT

pytestmark = pytest.mark.integration


def duelist(hero, name='Longsword', other=False):
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', 3
    hero.fighting_style = 'Dueling'
    hero.ability_scores = dict(str=16, dex=12, con=14, int=10, wis=10, cha=10)
    hero.equipment = {'weapons': [{'name': name, 'equipped': True, 'quantity': 1}],
        'shield': {'equipped': not other and name != 'Greatsword'}}
    if other: hero.equipment['weapons'].append({'name': 'Dagger', 'equipped': True})
    hero.class_resources = {}
    hero.derived = calc_derived('Fighter', 3, hero.ability_scores, 'Champion',
        fighting_style='Dueling', equipment=hero.equipment)


@pytest.mark.parametrize('name,other,ranged,critical,bonus,dice', [
    ('Longsword', False, False, False, 2, 1), ('Longsword', True, False, False, 0, 1),
    ('Greatsword', False, False, False, 0, 2), ('Javelin', False, True, False, 2, 1),
    ('Javelin', True, True, False, 0, 1), ('Longsword', False, False, True, 2, 2),
])
async def test_two_step_and_prediction_share_snapshot_and_repeat_damage_once(
        client, db_session, battle, sample_character, combat_server_dice, name, other, ranged, critical, bonus, dice):
    session, combat, headers, body, _ = battle
    hero = sample_character
    duelist(hero, name, other)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    prediction = await client.post(url + '/predict', headers=headers, json={
        'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk', 'is_ranged': ranged, 'weapon_name': name})
    assert prediction.status_code == 200, prediction.text
    assert prediction.json()['dueling_bonus'] == bonus
    assert prediction.json()['damage_min'] == (2 if name == 'Greatsword' else 1) + 3 + bonus
    combat_server_dice(d20=[20 if critical else 15], damage=[3])
    request = {**body, 'is_ranged': ranged, 'weapon_name': name}
    attack = await client.post(url + '/attack-roll', headers=headers, json=request)
    assert attack.status_code == 200, attack.text
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][hero.id]['pending_attack']['weapon_profile']['dueling_bonus'] == bonus
    # Even a later style/equipment change cannot rewrite the attack's saved grip.
    await db_session.refresh(hero)
    hero.fighting_style = 'Defense'
    hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True}]}
    await db_session.commit()
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    results = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    result = results[0].json()
    assert result['dueling_bonus'] == bonus
    assert result['total_damage'] == 3 * dice + 3 + bonus
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - result['total_damage']
    assert (await client.post(url + '/attack-roll', headers=headers, json=request)).status_code == 200


@pytest.mark.parametrize('other,bonus', [(False, 2), (True, 0)])
async def test_direct_attack_adds_dueling_only_once(client, db_session, battle, sample_character, combat_server_dice, other, bonus):
    session, _, headers, body, _ = battle
    duelist(sample_character, other=other)
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    url = f'/game/combat/{session.id}/action'
    request = {**body, 'action_text': 'attack'}
    result = await client.post(url, headers=headers, json=request)
    assert result.status_code == 200, result.text
    assert result.json()['damage'] == 6 + bonus
    assert (await client.post(url, headers=headers, json=request)).json() == result.json()


@pytest.mark.parametrize('other,bonus', [(False, 2), (True, 0)])
async def test_commanded_attack_uses_ally_style_and_preserves_original_receipt(
        client, db_session, cross_ready, combat_server_dice, other, bonus):
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body = await begin(client, db_session, cross_ready, declare=False)
    duelist(ally, other=other)
    await db_session.commit()
    assert (await client.post(url + '/maneuver', headers=host, json=body)).status_code == 200
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][ally.id][PROMPT]
    decision = {**choice(ally, combat, prompt, 'commanders_melee'), 'target_id': 'enemy'}
    combat_server_dice(d20=[15], damage=[3])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=guest, json=decision) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 30 - (6 + bonus + 3)
    assert combat.turn_states[ally.id]['reaction_used']
    assert (await client.post(url + '/reaction', headers=host, json=decision)).status_code == 403


@pytest.mark.parametrize('other,bonus', [(False, 2), (True, 0)])
async def test_opportunity_attack_combines_style_before_resistance(db_session, cross_ready, combat_server_dice, other, bonus):
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    session, hero, ally, combat, _, _, _ = cross_ready
    duelist(hero, other=other)
    combat.turn_states = {hero.id: {}, ally.id: {}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 5, 'y': 5}, ally.id: {'x': 7, 'y': 5}, 'enemy': {'x': 8, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'hp_current': 100, 'resistances': ['slashing'], 'derived': {'ac': 10, 'hp_max': 100}}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[3])
    result = await resolve_opportunity_attacks(db_session, session, combat, 'enemy',
        {'x': 6, 'y': 5}, {'x': 8, 'y': 5}, combat.entity_positions, excluded_actor_ids=[ally.id])
    assert len(result) == 1 and result[0]['result']['damage'] == (6 + bonus) // 2
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - (6 + bonus) // 2
    assert combat.turn_states[hero.id]['reaction_used']


@pytest.mark.parametrize('other,bonus', [(False, 2), (True, 0)])
async def test_ai_character_uses_the_same_one_weapon_check(
        client, db_session, cross_ready, combat_server_dice, monkeypatch, other, bonus):
    from unittest.mock import AsyncMock
    from api.combat import ai_turn_attack as attack
    session, hero, ally, combat, _, _, _ = cross_ready
    await begin(client, db_session, cross_ready, declare=False)
    duelist(ally, other=other)
    combat.current_turn_index = 2
    combat.turn_states = {hero.id: {}, ally.id: {}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 6, 'y': 4}, ally.id: {'x': 5, 'y': 5}, 'enemy': {'x': 6, 'y': 5}}
    await db_session.commit()
    monkeypatch.setattr(attack, 'advance_ai_turn', AsyncMock(return_value={}))
    monkeypatch.setattr(attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[15], damage=[3])
    enemies = session.game_state['enemies']
    result = await attack.handle_ai_attack_action(session_id=session.id, db=db_session, session=session,
        combat=combat, turn_order=combat.turn_order, next_index=0, actor_id=ally.id, actor_name=ally.name,
        is_enemy=False, e=None, achar=ally, actor_derived=get_effective_derived(ally), player=hero,
        companions_alive=[], enemies=enemies, enemies_alive=enemies,
        all_characters=[{'id': hero.id, 'hp_current': hero.hp_current}], positions=dict(combat.entity_positions),
        decided_target_id='enemy', decided_reason='local style test', decision={'action_type': 'attack'})
    assert result['damage'] == 6 + bonus
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 30 - (6 + bonus)


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_dueling_damage_commit_fault_preserves_one_result(
        client, db_session, battle, sample_character, combat_server_dice, monkeypatch, stage):
    from api.combat import attack_rolls
    session, combat, headers, body, _ = battle
    duelist(sample_character)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15], damage=[3])
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    commit = attack_rolls.commit_revisioned
    async def fault(db, current, **kwargs):
        if stage == 'after_commit': await commit(db, current, **kwargs)
        raise RuntimeError('dueling commit fault')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    with pytest.raises(RuntimeError, match='dueling commit fault'):
        await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (100 if stage == 'before_commit' else 92)
    results = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    assert results[0].json()['total_damage'] == 8
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 92


@pytest.mark.parametrize('critical,expected', [(False, 0), (True, 1)])
async def test_negative_ability_combines_dueling_before_zero_minimum(
        client, db_session, battle, sample_character, combat_server_dice, critical, expected):
    session, _, headers, body, _ = battle
    hero = sample_character
    duelist(hero)
    hero.ability_scores = {**hero.ability_scores, 'str': 4}
    hero.derived = calc_derived('Fighter', 3, hero.ability_scores, 'Champion',
        fighting_style='Dueling', equipment=hero.equipment)
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    preview = await client.post(url + '/predict', headers=headers, json={
        'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk'})
    assert preview.json()['damage_min'] == 0 and preview.json()['damage_dice'] == '1d8-1'
    combat_server_dice(d20=[20 if critical else 15], damage=[1])
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200, attack.text
    result = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack.json()['pending_attack_id']})
    assert result.status_code == 200, result.text
    assert result.json()['total_damage'] == expected
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - expected
