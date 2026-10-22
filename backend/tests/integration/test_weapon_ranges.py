"""Weapon range agrees between previews, attacks and saved reaction attacks."""
import asyncio
from copy import deepcopy

import pytest

from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_ready_precision import setup_ready, declare, incoming_battle  # noqa: F401
from tests.integration.test_commanders_strike import begin, cross_ready  # noqa: F401

pytestmark = pytest.mark.integration


async def arm(db, battle, hero, weapon, distance, *, sharpshooter=False, advantage=False):
    session, combat, headers, body, _ = battle
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', 5
    hero.ability_scores = {'str': 16, 'dex': 14, 'con': 14, 'int': 10, 'wis': 10, 'cha': 10}
    hero.feats = ['Sharpshooter'] if sharpshooter else []
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores, 'Champion', feats=hero.feats)
    hero.equipment = {'weapons': [{'name': weapon, 'equipped': True, 'quantity': 1, 'ammo': 3}]}
    hero.class_resources = {}
    combat.entity_positions = {hero.id: {'x': 0, 'y': 5}, 'target': {'x': distance, 'y': 5}}
    state = deepcopy(session.game_state)
    state['enemies'][0]['conditions'] = ['restrained'] if advantage else []
    session.game_state = state
    await db.commit()
    return f'/game/combat/{session.id}', headers, {**body, 'action_type': 'ranged', 'weapon_name': weapon}


@pytest.mark.parametrize('weapon,normal,maximum,distance', [
    (weapon, normal, maximum, distance)
    for weapon, normal, maximum in [('Dagger', 20, 60), ('Javelin', 30, 120), ('Shortbow', 80, 320), ('Longbow', 150, 600)]
    for distance in (normal // 5, normal // 5 + 1, maximum // 5, maximum // 5 + 1)])
async def test_preview_and_two_step_attack_share_normal_and_maximum_range(client, db_session,
        battle, sample_character, combat_server_dice, weapon, normal, maximum, distance):
    session, combat, _, _, _ = battle
    hero = sample_character
    url, headers, body = await arm(db_session, battle, hero, weapon, distance)
    preview = await client.post(url + '/predict', headers=headers, json={
        'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk', 'is_ranged': True, 'weapon_name': weapon})
    assert preview.status_code == 200, preview.text
    assert preview.json()['in_range'] is (distance * 5 <= maximum)
    penalty = distance * 5 > normal
    assert preview.json()['disadvantage'] is penalty
    assert preview.json()['weapon_range'] == {'normal': normal, 'long': maximum,
        'distance': distance * 5, 'disadvantage': penalty}
    combat_server_dice(d20=[15, 5], damage=[3])
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    if distance * 5 > maximum:
        assert first.status_code == 400 and '射程' in first.json()['detail'], first.text
        await db_session.refresh(hero)
        await db_session.refresh(combat)
        assert hero.equipment['weapons'][0]['ammo'] == 3 and hero.equipment['weapons'][0]['quantity'] == 1
        assert not combat.turn_states.get(hero.id, {}).get('action_used')
        assert not combat.turn_states.get(hero.id, {}).get('attacks_made')
        return
    assert first.status_code == 200, first.text
    attack = first.json()
    assert attack['disadvantage'] is penalty and attack['d20'] == (5 if penalty else 15)
    assert attack['dice_result']['attack']['weapon_range'] == preview.json()['weapon_range']
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == attack
    results = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': attack['pending_attack_id']}) for _ in range(2)))
    assert all(result.status_code == 200 for result in results), [result.text for result in results]
    assert results[0].json() == results[1].json()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - results[0].json()['total_damage']
    if weapon.endswith('bow'):
        assert hero.equipment['weapons'][0]['ammo'] == 2
    else:
        assert not hero.equipment['weapons']


@pytest.mark.parametrize('kind', ['sharpshooter', 'advantage'])
async def test_long_range_disadvantage_is_removed_or_cancelled_consistently(client, db_session,
        battle, sample_character, combat_server_dice, kind):
    hero = sample_character
    url, headers, body = await arm(db_session, battle, hero, 'Dagger', 5,
        sharpshooter=kind == 'sharpshooter', advantage=kind == 'advantage')
    preview = (await client.post(url + '/predict', headers=headers, json={
        'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk', 'is_ranged': True})).json()
    combat_server_dice(d20=[15, 1], damage=[3])
    result = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert not result.json()['disadvantage'] and not result.json()['advantage'] and result.json()['d20'] == 15
    assert not preview['disadvantage'] and not preview['advantage']
    assert ('long range' in result.json()['disadvantage_sources']) is (kind == 'advantage')


@pytest.mark.parametrize('after_commit', [False, True])
async def test_long_range_attack_retries_do_not_repay_the_thrown_weapon(client, db_session,
        battle, sample_character, monkeypatch, combat_server_dice, after_commit):
    from api.combat import attack_rolls
    hero = sample_character
    url, headers, body = await arm(db_session, battle, hero, 'Dagger', 5)
    commit = attack_rolls.commit_revisioned
    async def fault(db, session, **kwargs):
        if after_commit:
            await commit(db, session, **kwargs)
        raise RuntimeError('range attack commit fault')
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', fault)
    combat_server_dice(d20=[15], damage=[3])
    with pytest.raises(RuntimeError, match='range attack commit fault'):
        await client.post(url + '/attack-roll', headers=headers, json=body)
    monkeypatch.setattr(attack_rolls, 'commit_revisioned', commit)
    await db_session.refresh(hero)
    assert bool(hero.equipment['weapons']) is (not after_commit)
    result = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert result.status_code == 200 and result.json()['disadvantage'], result.text
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == result.json()
    await db_session.refresh(hero)
    assert not hero.equipment['weapons']


@pytest.mark.parametrize('distance', [5, 12, 13])
async def test_ready_trigger_waits_for_actual_thrown_range_and_resumes_original_move(client, db_session,
        incoming_battle, combat_server_dice, distance):
    session, hero, combat, headers, _ = incoming_battle
    actor, body, move = await setup_ready(db_session, incoming_battle, ranged=True, human=True)
    actor.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 1}]}
    actor.class_resources = {}
    hero.known_spells, hero.prepared_spells, hero.concentration = [], [], None
    hero.derived = {**hero.derived, 'ac': 10}
    body.pop('attack_maneuver', None)
    combat.entity_positions = {actor.id: {'x': 0, 'y': 5}, hero.id: {'x': distance + 1, 'y': 5},
        'enemy': {'x': 19, 'y': 11}}
    await db_session.commit()
    await declare(client, incoming_battle, body)
    await db_session.refresh(combat)
    combat.current_turn_index = 1
    await db_session.commit()
    move.update(to_x=distance, to_y=5)
    url = f'/game/combat/{session.id}'
    first = await client.post(url + '/move', headers=headers, json=move)
    assert first.status_code == 200, first.text
    if distance > 12:
        assert not first.json()['pending_movement']
        await db_session.refresh(actor)
        await db_session.refresh(combat)
        assert actor.equipment['weapons'][0]['quantity'] == 1
        assert 'ready_action' in combat.turn_states[actor.id] and not combat.turn_states[actor.id].get('reaction_used')
        return
    prompt = first.json()['reaction_prompt']
    assert prompt['trigger'] == 'readied_attack'
    combat_server_dice(d20=[15, 10], damage=[3])
    choice = {'character_id': actor.id, 'combat_id': combat.id, 'reaction_type': 'ready_attack',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': hero.id}
    released = await client.post(url + '/reaction', headers=headers, json=choice)
    assert released.status_code == 200 and not released.json()['pending_movement'], released.text
    root = (await client.post(url + '/move', headers=headers, json=move)).json()
    roll = root['ready_action_results'][0]['attack_result']
    assert roll['disadvantage'] and roll['weapon_range']['distance'] == distance * 5
    assert (await client.post(url + '/reaction', headers=headers, json=choice)).json() == released.json()
    await db_session.refresh(actor)
    await db_session.refresh(hero)
    assert not actor.equipment['weapons'] and hero.hp_current == 44


@pytest.mark.parametrize('distance', [5, 13])
async def test_commanders_choices_and_guest_attack_obey_same_range(client, db_session, cross_ready,
        combat_server_dice, distance):
    from services.combat_commanders_service import PROMPT
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body = await begin(client, db_session, cross_ready, mode='ranged', declare=False)
    ally.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True, 'quantity': 1}]}
    combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 5 + distance, 'y': 5}}
    await db_session.commit()
    declaration = await client.post(url + '/maneuver', headers=host, json=body)
    assert declaration.status_code == 200, declaration.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][ally.id][PROMPT]
    available = [option for option in prompt['options'] if option['type'] == 'commanders_ranged' and option['target_id'] == 'enemy']
    assert bool(available) is (distance <= 12)
    choice = {'character_id': ally.id, 'combat_id': combat.id, 'reaction_type': 'commanders_ranged',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'enemy'}
    assert (await client.post(url + '/reaction', headers=host, json=choice)).status_code == 403
    combat_server_dice(d20=[15, 10], damage=[3])
    result = await client.post(url + '/reaction', headers=guest, json=choice)
    if distance > 12:
        assert result.status_code in {400, 409}, result.text
        await db_session.refresh(ally)
        assert ally.equipment['weapons'][0]['quantity'] == 1
        return
    assert result.status_code == 200, result.text
    roll = result.json()['reaction_effect']['attack']
    assert roll['disadvantage'] and roll['weapon_range']['distance'] == 25
    assert (await client.post(url + '/reaction', headers=guest, json=choice)).json() == result.json()
    await db_session.refresh(ally)
    assert not ally.equipment['weapons']


@pytest.mark.parametrize('distance', [4, 5])
async def test_prone_target_does_not_cancel_long_range_disadvantage_in_preview(client, db_session,
        battle, sample_character, combat_server_dice, distance):
    session, _, _, _, _ = battle
    hero = sample_character
    url, headers, body = await arm(db_session, battle, hero, 'Dagger', distance)
    game = deepcopy(session.game_state)
    game['enemies'][0]['conditions'] = ['prone']
    session.game_state = game
    await db_session.commit()
    prediction = await client.post(url + '/predict', headers=headers, json={
        'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk', 'is_ranged': True})
    assert prediction.status_code == 200, prediction.text
    assert prediction.json()['disadvantage'] and not prediction.json()['advantage']
    combat_server_dice(d20=[15, 5], damage=[3])
    first = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert first.status_code == 200 and first.json()['disadvantage'] and first.json()['d20'] == 5, first.text
    assert 'target prone at range' in prediction.json()['disadvantage_sources']
