"""Real HTTP AI turns with physical weapons and authoritative server dice."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4
import asyncio

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import create_token
from models import CombatState, SessionMember
from services.game_combat_setup_service import build_enemy_from_module
from services.combat_enemy_weapon_service import persist_enemy_weapons
from services.combat_held_item_service import drop_held_item, pickup_ground_item


@pytest.fixture
async def enemy_battle(db_session, sample_session, sample_character, sample_user, monkeypatch):
    from api.combat import ai_turn_attack
    from services import ai_combat_agent
    session, hero = sample_session, sample_character
    hero.hp_current = 100
    hero.derived = {**hero.derived, 'hp_max': 100, 'ac': 10, 'resistances': []}
    hero.class_resources = {}
    hero.known_spells, hero.prepared_spells, hero.cantrips = [], [], []
    enemy = build_enemy_from_module({'name': 'Weapon tester', 'hp': 100, 'ac': 12, 'speed': 0,
        'ability_scores': {'str': 16, 'dex': 12}, 'actions': [{'name': 'Greatsword',
            'type': 'melee_attack', 'attack_bonus': 8, 'damage_dice': '2d6+3', 'damage_type': 'slashing'}]})
    session.combat_active = True
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat = CombatState(session_id=session.id, round_number=1, current_turn_index=0,
        turn_order=[{'character_id': enemy['id'], 'name': enemy['name'], 'is_enemy': True},
            {'character_id': hero.id, 'name': hero.name, 'is_player': True}],
        grid_data={}, turn_states={enemy['id']: {'movement_max': 0, 'movement_used': 0}},
        entity_positions={enemy['id']: {'x': 5, 'y': 5}, hero.id: {'x': 6, 'y': 5}})
    db_session.add(combat)
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'attack', 'target_id': hero.id})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_turn_attack, 'narrate_batch', AsyncMock(return_value=['']))
    headers = {'Authorization': f'Bearer {create_token(sample_user.id, sample_user.username)}'}
    return session, hero, enemy, combat, headers


async def attack(client, battle):
    session, _, enemy, combat, headers = battle
    return await client.post(f'/game/combat/{session.id}/ai-turn', headers=headers,
        json={'expected_turn_token': f'1:0:{enemy["id"]}'})


@pytest.mark.parametrize('state,d20,expected', [
    ('held', 12, 7), ('held', 20, 11), ('dropped', 12, 4), ('picked_up', 12, 7),
])
@pytest.mark.parametrize('multiplayer', [False, True])
async def test_enemy_physical_weapon_controls_real_damage_and_retry(client, db_session, enemy_battle,
        sample_user, combat_server_dice, state, d20, expected, multiplayer):
    session, hero, enemy, combat, headers = enemy_battle
    if multiplayer:
        session.is_multiplayer, session.host_user_id = True, sample_user.id
        db_session.add(SessionMember(session_id=session.id, user_id=sample_user.id, character_id=hero.id, role='host'))
    weapon_id = enemy['equipment']['weapons'][0]['instance_id']
    if state != 'held':
        dropped = drop_held_item(session=session, combat=combat, entity=enemy, item_id=weapon_id)
        if state == 'picked_up':
            pickup_ground_item(session=session, combat=combat, entity=enemy, ground_item_id=dropped['ground_item_id'])
    await db_session.commit()
    combat_server_dice(d20=[d20], damage=[2])
    first, repeated = await asyncio.gather(attack(client, enemy_battle), attack(client, enemy_battle))
    assert sorted([first.status_code, repeated.status_code]) == [200, 409], (first.text, repeated.text)
    response = first if first.status_code == 200 else repeated
    assert response.json()['damage'] == expected
    for row in (hero, session, combat):
        await db_session.refresh(row)
    assert hero.hp_current == 100 - expected
    current = session.game_state['enemies'][0]
    assert current['physical_weapons_version'] == 1
    assert [weapon['instance_id'] for weapon in current['equipment']['weapons']] == ([] if state == 'dropped' else [weapon_id])
    before = deepcopy(session.game_state)
    assert (await client.get(f'/game/combat/{session.id}', headers=headers)).status_code == 200
    await db_session.refresh(session)
    assert session.game_state == before


async def test_enemy_switching_from_sword_to_bow_spends_action_without_attacking(client, db_session,
        enemy_battle, combat_server_dice):
    session, hero, enemy, combat, _ = enemy_battle
    enemy['actions'].append({'name': 'Longbow', 'required_weapon': 'Longbow', 'type': 'ranged_attack',
        'damage_dice': '1d8+1', 'attack_bonus': 7, 'range': 150})
    enemy['equipment']['weapons'].append({'name': 'Longbow', 'instance_id': 'bow', 'equipped': False, 'ammo': 3})
    persist_enemy_weapons(session, enemy)
    combat.entity_positions = {enemy['id']: {'x': 5, 'y': 5}, hero.id: {'x': 10, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[2])
    response = await attack(client, enemy_battle)
    assert response.status_code == 200, response.text
    for row in (hero, session, combat): await db_session.refresh(row)
    assert hero.hp_current == 100 and response.json()['attack_result'] == {}
    assert combat.turn_states[enemy['id']]['object_interaction_used']
    assert combat.turn_states[enemy['id']]['action_used']
    items = session.game_state['enemies'][0]['equipment']['weapons']
    assert not items[0]['equipped'] and items[1]['equipped'] and items[1]['ammo'] == 3


@pytest.mark.parametrize('skipped_first', [False, True])
async def test_enemy_ammo_is_not_recharged_when_multiattack_pauses_for_reaction(client, db_session,
        enemy_battle, combat_server_dice, skipped_first):
    session, hero, enemy, combat, headers = enemy_battle
    hero.char_class, hero.level = 'Wizard', 5
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
    enemy['actions'] = [{'name': 'Shortbow', 'required_weapon': 'Shortbow', 'type': 'ranged_attack',
        'damage_dice': '1d6+1', 'attack_bonus': 8, 'ammo': 3}]
    enemy['equipment']['weapons'] = [{'name': 'Shortbow', 'instance_id': 'bow', 'equipped': True, 'ammo': 3}]
    enemy['multiattack'] = enemy['attacks_max'] = 2
    if skipped_first:
        enemy['actions'].insert(0, {'name': 'Greatsword', 'required_weapon': 'Greatsword', 'type': 'melee_attack',
            'damage_dice': '2d6+3', 'attack_bonus': 8})
        enemy['multiattack_sequence'] = ['Greatsword', 'Shortbow']
    persist_enemy_weapons(session, enemy)
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.entity_positions = {enemy['id']: {'x': 5, 'y': 5}, hero.id: {'x': 6 if skipped_first else 10, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[2])
    first = await attack(client, enemy_battle)
    assert first.status_code == 200, first.text
    assert first.json()['reaction_prompt']
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == 2
    prompt = first.json()['reaction_prompt']
    reaction = await client.post(f'/game/combat/{session.id}/reaction', headers=headers, json={
        'character_id': hero.id, 'combat_id': combat.id, 'pending_reaction_id': prompt['pending_reaction_id'],
        'reaction_type': 'decline', 'target_id': enemy['id']})
    assert reaction.status_code == 200, reaction.text
    second = await attack(client, enemy_battle)
    assert second.status_code == 200, second.text
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == (2 if skipped_first else 1)
    assert bool(second.json()['reaction_prompt']) == (not skipped_first)


@pytest.mark.parametrize('after_commit', [False, True])
async def test_enemy_ammo_survives_commit_fault_without_duplicate_shot(client, db_session, enemy_battle,
        monkeypatch, combat_server_dice, after_commit):
    session, hero, enemy, combat, _ = enemy_battle
    enemy['actions'] = [{'name': 'Shortbow', 'required_weapon': 'Shortbow', 'type': 'ranged_attack',
        'damage_dice': '1d6+1', 'attack_bonus': 8}]
    enemy['equipment']['weapons'] = [{'name': 'Shortbow', 'instance_id': 'bow', 'equipped': True, 'ammo': 3}]
    persist_enemy_weapons(session, enemy)
    await db_session.commit()
    original, fail = AsyncSession.commit, True
    async def fault(db):
        nonlocal fail
        if fail:
            fail = False
            if after_commit: await original(db)
            raise RuntimeError('enemy shot commit fault')
        await original(db)
    monkeypatch.setattr(AsyncSession, 'commit', fault)
    combat_server_dice(d20=[12], damage=[2])
    with pytest.raises(RuntimeError, match='enemy shot commit fault'):
        await attack(client, enemy_battle)
    retry = await attack(client, enemy_battle)
    assert retry.status_code == (409 if after_commit else 200), retry.text
    for row in (hero, session, combat): await db_session.refresh(row)
    assert hero.hp_current == 97
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == 2


@pytest.mark.parametrize('state', ['held', 'dropped', 'hands_full'])
async def test_readied_weapon_revalidates_inventory_and_preserves_thrown_identity(client, db_session,
        enemy_battle, combat_server_dice, state):
    from services.combat_ready_action_service import build_ready_attack_payload
    session, hero, enemy, combat, headers = enemy_battle
    name = 'Longbow' if state == 'hands_full' else 'Javelin'
    enemy['actions'] = [{'name': name, 'required_weapon': name, 'type': 'ranged_attack',
        'damage_dice': '1d6+3', 'attack_bonus': 8}]
    enemy['equipment'] = {'weapons': [{'name': name, 'instance_id': 'readied-weapon', 'equipped': True}],
        'gear': [{'name': 'Torch', 'held': True}] if state == 'hands_full' else []}
    persist_enemy_weapons(session, enemy)
    if state == 'dropped':
        drop_held_item(session=session, combat=combat, entity=enemy, item_id='readied-weapon')
    combat.current_turn_index = 1
    ready = build_ready_attack_payload(actor_id=enemy['id'], actor_name=enemy['name'],
        target_id=hero.id, target_name=hero.name, is_ranged=True)
    ready['enemy_action'] = deepcopy(enemy['actions'][0])
    combat.turn_states = {enemy['id']: {'action_used': True, 'reaction_used': False, 'ready_action': ready},
        hero.id: {'movement_max': 6, 'movement_used': 0, 'disengaged': True}}
    await db_session.commit()
    revision = session.session_revision
    combat_server_dice(d20=[12], damage=[2])
    body = {'entity_id': hero.id, 'to_x': 7, 'to_y': 5, 'request_id': str(uuid4()),
        'combat_id': combat.id, 'expected_turn_token': f'1:1:{hero.id}'}
    url = f'/game/combat/{session.id}/move'
    response = await client.post(url, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert (await client.post(url, headers=headers, json=body)).json() == response.json()
    for row in (hero, session, combat): await db_session.refresh(row)
    if state == 'held':
        assert hero.hp_current == 95
        pool = session.game_state['thrown_weapon_recovery_pool']['items']
        assert len(pool) == 1 and pool[0]['item']['instance_id'] == 'readied-weapon'
        assert session.game_state['enemies'][0]['equipment']['weapons'] == []
        assert session.session_revision == revision + 1
        assert combat.turn_states[enemy['id']]['reaction_used']
    else:
        assert hero.hp_current == 100 and not response.json().get('ready_action_results')
        assert combat.turn_states[enemy['id']]['ready_action_expired']['reason'] == 'weapon_unavailable'


@pytest.mark.parametrize('state', ['held', 'dropped', 'grappling_companion'])
async def test_long_reach_opportunity_uses_current_physical_weapon(client, db_session, enemy_battle,
        combat_server_dice, state):
    session, hero, enemy, combat, headers = enemy_battle
    enemy['actions'] = [{'name': 'Glaive', 'required_weapon': 'Glaive', 'type': 'melee_attack',
        'damage_dice': '1d10+3', 'attack_bonus': 8, 'damage_type': 'slashing'}]
    enemy['equipment'] = {'weapons': [{'name': 'Glaive', 'instance_id': 'glaive', 'equipped': True}]}
    persist_enemy_weapons(session, enemy)
    if state == 'dropped':
        drop_held_item(session=session, combat=combat, entity=enemy, item_id='glaive')
    if state == 'grappling_companion':
        from models import Character
        companion = Character(id=str(uuid4()), session_id=session.id, name='Held ally',
            race='Human', char_class='Fighter', level=1, is_player=False,
            ability_scores=hero.ability_scores, derived=hero.derived, hp_current=20,
            conditions=['grappled'], condition_durations={'grappled': {'source_id': enemy['id']}})
        db_session.add(companion)
        session.game_state = {**session.game_state, 'companion_ids': [companion.id]}
    combat.current_turn_index = 1
    combat.entity_positions = {enemy['id']: {'x': 5, 'y': 5}, hero.id: {'x': 7, 'y': 5}}
    combat.turn_states = {enemy['id']: {'reaction_used': False}, hero.id: {'movement_max': 6, 'movement_used': 0}}
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[2])
    response = await client.post(f'/game/combat/{session.id}/move', headers=headers,
        json={'entity_id': hero.id, 'to_x': 8, 'to_y': 5, 'expected_turn_token': f'1:1:{hero.id}'})
    assert response.status_code == 200, response.text
    await db_session.refresh(hero)
    assert hero.hp_current == (95 if state == 'held' else 100)
