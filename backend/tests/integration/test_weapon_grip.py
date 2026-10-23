import asyncio
from copy import deepcopy

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from schemas.gameplay import CharacterController
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_campaign_character_commands import intent
from tests.integration.test_commanders_strike import cross_ready, incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


def fighter(hero, name='Longsword', grip='one_handed'):
    hero.char_class, hero.subclass, hero.level = 'Fighter', 'Champion', 5
    hero.fighting_style = 'Great Weapon Fighting'
    hero.ability_scores = dict(str=16, dex=12, con=14, int=10, wis=10, cha=10)
    hero.equipment = {'weapons': [{'name': name, 'equipped': True, 'quantity': 1, 'grip': grip}]}
    hero.class_resources = {}
    hero.derived = calc_derived('Fighter', 5, hero.ability_scores, 'Champion',
        fighting_style=hero.fighting_style, equipment=hero.equipment)


async def grip_intent(client, hero, headers, grip='two_handed'):
    return await intent(client, hero, headers, item_name=hero.equipment['weapons'][0]['name'],
        item_index=0, item_snapshot=deepcopy(hero.equipment['weapons'][0]), grip=grip)


async def test_grip_command_is_free_between_attacks_and_replays_once(client, db_session, battle, sample_character):
    session, combat, headers, _, _ = battle
    hero = sample_character
    fighter(hero)
    state = {'attacks_made': 1, 'attacks_per_action': 2, 'action_used': False, 'object_interaction_used': True}
    combat.turn_states = {hero.id: state}
    await db_session.commit()
    body = await grip_intent(client, hero, headers)
    url = f'/characters/{hero.id}/weapon-grip'
    results = await asyncio.gather(*(client.post(url, headers=headers, json=body) for _ in range(2)))
    assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    assert results[0].json() == results[1].json()
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert hero.equipment['weapons'][0]['grip'] == 'two_handed'
    assert all(combat.turn_states[hero.id][key] == value for key, value in state.items())
    assert session.session_revision == body['expected_session_revision'] + 1
    character = (await client.get(f'/characters/{hero.id}', headers=headers)).json()
    assert character['derived']['weapon_grip_options'][0]['two_handed_dice'] == '1d10'
    assert (await client.post(url, headers=headers, json={**body, 'grip': 'one_handed'})).status_code == 409


@pytest.mark.parametrize('blocked', [False, True])
async def test_opportunity_attack_validates_grapple_hands_before_reaction_and_uses_gwf(
        db_session, cross_ready, combat_server_dice, blocked):
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    session, hero, ally, combat, _, _, _ = cross_ready
    fighter(hero, grip='two_handed')
    if blocked: hero.class_resources = {'rescue_target': 'other-person'}
    combat.turn_states = {hero.id: {}, ally.id: {}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 5, 'y': 5}, ally.id: {'x': 7, 'y': 5}, 'enemy': {'x': 8, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'hp_current': 100, 'derived': {'ac': 10, 'hp_max': 100}}]}
    await db_session.commit()
    combat_server_dice(d20=[15], damage=[1, 2])
    result = await resolve_opportunity_attacks(db_session, session, combat, 'enemy',
        {'x': 6, 'y': 5}, {'x': 8, 'y': 5}, combat.entity_positions, excluded_actor_ids=[ally.id])
    assert len(result) == (0 if blocked else 1)
    if not blocked: assert result[0]['result']['damage'] == 5
    await db_session.commit()
    await db_session.refresh(session)
    await db_session.refresh(combat)
    assert bool(combat.turn_states[hero.id].get('reaction_used')) is (not blocked)
    assert session.game_state['enemies'][0]['hp_current'] == (100 if blocked else 95)


@pytest.mark.parametrize('blocked', [False, True])
async def test_ai_character_respects_grip_without_spending_help_or_attack_on_invalid_weapon(
        db_session, cross_ready, combat_server_dice, monkeypatch, blocked):
    from unittest.mock import AsyncMock
    from api.combat import ai_turn_attack as attack
    from services.dnd_rules import get_effective_derived
    session, hero, ally, combat, _, _, _ = cross_ready
    fighter(ally, grip='two_handed')
    if blocked: ally.equipment = {**ally.equipment, 'shield': {}}
    combat.current_turn_index = 2
    combat.turn_states = {hero.id: {}, ally.id: {'being_helped': True}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 6, 'y': 4}, ally.id: {'x': 5, 'y': 5}, 'enemy': {'x': 6, 'y': 5}}
    await db_session.commit()
    monkeypatch.setattr(attack, 'advance_ai_turn', AsyncMock(return_value={}))
    monkeypatch.setattr(attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[15], damage=[1, 2])
    enemies = session.game_state['enemies']
    before_hp = enemies[0]['hp_current']
    result = await attack.handle_ai_attack_action(session_id=session.id, db=db_session, session=session,
        combat=combat, turn_order=combat.turn_order, next_index=0, actor_id=ally.id, actor_name=ally.name,
        is_enemy=False, e=None, achar=ally, actor_derived=get_effective_derived(ally), player=hero,
        companions_alive=[], enemies=enemies, enemies_alive=enemies,
        all_characters=[{'id': hero.id, 'hp_current': hero.hp_current}], positions=dict(combat.entity_positions),
        decided_target_id='enemy', decided_reason='local grip test', decision={'action_type': 'attack'})
    await db_session.refresh(session)
    await db_session.refresh(combat)
    if blocked:
        assert result['damage'] == 0
        assert session.game_state['enemies'][0]['hp_current'] == before_hp
        assert combat.turn_states[ally.id].get('attacks_made', 0) == 0
        assert combat.turn_states[ally.id]['being_helped'] is True
    else:
        assert session.game_state['enemies'][0]['hp_current'] == before_hp - 10


@pytest.mark.parametrize('blocker', ['shield', 'grapple', 'other_weapon', 'pending', 'snapshot', 'turn'])
async def test_grip_rejects_occupied_hand_and_stale_commands_without_mutation(client, db_session, battle, sample_character, blocker):
    session, combat, headers, _, _ = battle
    hero = sample_character
    fighter(hero)
    if blocker == 'shield': hero.equipment = {**hero.equipment, 'shield': {}}
    if blocker == 'other_weapon': hero.equipment['weapons'].append({'name': 'Dagger', 'equipped': True})
    if blocker == 'grapple':
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
            'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': hero.id}}}]}
    if blocker == 'pending': combat.turn_states = {hero.id: {'pending_attack': {'used': False, 'hit': True}}}
    await db_session.commit()
    body = await grip_intent(client, hero, headers)
    if blocker == 'snapshot': body['item_snapshot']['quantity'] = 10
    if blocker == 'turn': body['expected_turn_token'] = 'old'
    result = await client.post(f'/characters/{hero.id}/weapon-grip', headers=headers, json=body)
    assert result.status_code == (400 if blocker in {'shield', 'grapple', 'other_weapon'} else 409), result.text
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert hero.equipment['weapons'][0]['grip'] == 'one_handed'
    assert session.session_revision == body['expected_session_revision']


@pytest.mark.parametrize('critical', [False, True])
async def test_two_step_gwf_saves_grip_and_rerolls_once_despite_retry(client, db_session, battle, sample_character, combat_server_dice, critical):
    session, combat, headers, body, _ = battle
    hero = sample_character
    fighter(hero, grip='two_handed')
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    prediction = await client.post(url + '/predict', headers=headers, json={
        'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk', 'is_ranged': False, 'weapon_name': 'Longsword'})
    assert prediction.status_code == 200, prediction.text
    assert prediction.json()['damage_dice'] == '1d10+3'
    assert prediction.json()['great_weapon_fighting'] is True
    combat_server_dice(d20=[20 if critical else 15], damage=[1, 2, 2, 1])
    attack = await client.post(url + '/attack-roll', headers=headers, json={**body, 'weapon_name': 'Longsword'})
    assert attack.status_code == 200, attack.text
    snapshot = (await client.get(url, headers=headers)).json()['turn_states'][hero.id]['pending_attack']['weapon_profile']
    assert snapshot['grip'] == 'two_handed' and snapshot['great_weapon_fighting']
    await db_session.refresh(hero)
    hero.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True, 'grip': 'one_handed'}]}
    hero.fighting_style = 'Defense'
    await db_session.commit()
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    results = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    assert results[0].json() == results[1].json()
    waiting = results[0].json()
    assert waiting['pending_weapon_dice'] and waiting['pending_damage']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100
    prompt = waiting['reaction_prompt']
    assert prompt['faces'] == 10  # Keep the original two-handed Longsword profile.
    choice = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'gwf_reroll',
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target',
        'gwf_dice': [die['index'] for die in prompt['dice']]}
    choices = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=choice) for _ in range(2)))
    assert [r.status_code for r in choices] == [200, 200], [r.text for r in choices]
    assert choices[0].json() == choices[1].json()
    assert choices[0].json()['total_damage'] == (6 if critical else 5)
    replay = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert replay.status_code == 200 and replay.json()['total_damage'] == (6 if critical else 5)
    assert not replay.json()['pending_damage']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == (94 if critical else 95)


@pytest.mark.parametrize('path', ['attack-roll', 'action', 'predict'])
async def test_two_handed_attack_rechecks_shield_before_spending_ammo(client, db_session, battle, sample_character, path):
    session, combat, headers, body, _ = battle
    hero = sample_character
    fighter(hero, name='Longbow', grip='two_handed')
    hero.equipment = {**hero.equipment, 'weapons': [{**hero.equipment['weapons'][0], 'ammo': 10}], 'shield': {}}
    await db_session.commit()
    payload = {**body, 'is_ranged': True, 'weapon_name': 'Longbow'}
    if path == 'action': payload = {**body, 'is_ranged': True, 'action_text': 'attack'}
    if path == 'predict': payload = {'attacker_id': hero.id, 'target_id': 'target', 'action_key': 'atk', 'is_ranged': True, 'weapon_name': 'Longbow'}
    response = await client.post(f'/game/combat/{session.id}/{path}', headers=headers, json=payload)
    assert response.status_code == 400, response.text
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.equipment['weapons'][0]['ammo'] == 10
    assert not combat.turn_states.get(hero.id, {}).get('action_used')


@pytest.mark.parametrize('after_commit', [False, True])
async def test_grip_commit_failure_recovery_and_controller_transfer(client, db_session, battle, sample_character, sample_user, monkeypatch, after_commit):
    session, _, headers, _, _ = battle
    hero = sample_character
    fighter(hero)
    await db_session.commit()
    body = await grip_intent(client, hero, headers)
    url = f'/characters/{hero.id}/weapon-grip'
    original = AsyncSession.commit
    fail = True
    async def faulty_commit(db):
        nonlocal fail
        if fail and db.info.get('character_mutation_deferred_commit'):
            fail = False
            if after_commit: await original(db)
            raise RuntimeError('grip commit failure')
        return await original(db)
    monkeypatch.setattr(AsyncSession, 'commit', faulty_commit)
    with pytest.raises(RuntimeError, match='grip commit failure'):
        await client.post(url, headers=headers, json=body)
    await db_session.refresh(hero)
    assert hero.equipment['weapons'][0]['grip'] == ('two_handed' if after_commit else 'one_handed')
    await db_session.refresh(session)
    state = read_gameplay_state(session)
    state.controllers[hero.id] = CharacterController(kind='human', user_id='new-controller')
    write_gameplay_state(session, state)
    await db_session.commit()
    assert (await client.post(url, headers=headers, json=body)).status_code == 403
    state.controllers[hero.id] = CharacterController(kind='human', user_id=sample_user.id)
    write_gameplay_state(session, state)
    await db_session.commit()
    retry = await client.post(url, headers=headers, json=body)
    assert retry.status_code == 200, retry.text
    await db_session.refresh(session)
    assert session.session_revision == body['expected_session_revision'] + 1
