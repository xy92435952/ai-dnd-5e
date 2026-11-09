"""Readied weapon hits during normal movement share durable incoming reactions."""
from copy import deepcopy

import pytest

from services.combat_move_continuation_service import PENDING_MOVE
from services.combat_ready_action_service import build_ready_attack_payload
from services.dnd_rules import get_effective_derived
from tests.integration.test_movement_incoming_reactions import prepare, choice, incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def prepare_ready(db, fixture, *, evasive=False):
    session, hero, combat, _, _ = fixture
    body = await prepare(db, fixture, evasive=evasive)
    body.update(to_x=6, to_y=5)
    combat.entity_positions = {hero.id: {'x': 7, 'y': 5}, 'enemy': {'x': 5, 'y': 5}}
    ready = build_ready_attack_payload(actor_id='enemy', actor_name='Ready foe', target_id=hero.id,
        target_name=hero.name, trigger_match='enters_reach')
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': ready}}
    await db.commit()
    return body


@pytest.mark.parametrize('kind', ['parry', 'decline', 'evasive', 'prone', 'critical', 'resistance', 'hazard', 'downed'])
async def test_ready_hit_pauses_at_actual_destination_and_resumes_without_moving_twice(client, db_session, incoming_battle, combat_server_dice, kind):
    session, hero, combat, headers, decision = incoming_battle
    body = await prepare_ready(db_session, incoming_battle, evasive=kind == 'evasive')
    if kind == 'prone': hero.conditions = ['prone']
    if kind == 'resistance': hero.derived = {**hero.derived, 'resistances': ['slashing']}
    if kind == 'hazard': combat.grid_data = {'6_5': {'type': 'hazard', 'damage_dice': '1d6', 'damage_type': 'fire'}}
    if kind == 'downed': hero.hp_current = 1
    await db_session.commit()
    base_ac = get_effective_derived(hero)['ac']
    combat_server_dice(d20=[20 if kind == 'critical' else 19], damage=[2, 6] if kind == 'evasive' else [6])
    url = f'/game/combat/{session.id}'
    first_response = await client.post(url + '/move', headers=headers, json=body)
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert first['pending_movement'] and first['x'] == 6 and not first['opportunity_attacks']
    assert first['movement_used'] == (4 if kind == 'prone' else 1)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == (1 if kind == 'downed' else 30)
    frame = combat.turn_states[hero.id][PENDING_MOVE]
    assert frame['phase'] == 'ready' and frame['movement_start'] == {'x': 7, 'y': 5}
    assert combat.entity_positions[hero.id] == {'x': 6, 'y': 5}
    assert combat.turn_states['enemy']['reaction_used'] and 'ready_action' not in combat.turn_states['enemy']
    raw = combat.turn_states[hero.id]['pending_attack_reaction']['events'][0]['damage']
    assert first['ready_action_results'][0]['attack_result']['target_ac'] == base_ac + (2 if kind == 'evasive' else 0)
    assert first['reaction_prompt']['player_ac'] == base_ac + (2 if kind == 'evasive' else 0)
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == first
    combat_server_dice(d20=[20], damage=[3])
    reaction = choice(hero, combat, first['reaction_prompt'], 'decline' if kind in {'decline', 'downed'} else 'parry')
    response = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['pending_movement']
    assert result['entity_positions'][hero.id] == {'x': 6, 'y': 5}
    assert result['turn_state']['movement_used'] == first['movement_used']
    moved = result['movement_result']
    assert moved['movement']['from'] == {'x': 7, 'y': 5}
    assert len(moved['ready_action_results']) == 1
    assert not moved['ready_action_results'][0]['awaiting_damage']
    assert moved['ready_action_results'][0]['turn_state']['ready_action_resolved']['awaiting_damage'] is False
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == result
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    await db_session.refresh(hero)
    damage = max(0, raw - (0 if kind in {'decline', 'downed'} else 5))
    if kind == 'resistance': damage //= 2
    hazard = int((moved.get('hazard_result') or {}).get('damage', 0))
    if kind == 'hazard': assert hazard > 0
    assert hero.hp_current == max(0, (1 if kind == 'downed' else 30) - damage - hazard)
    assert hero.class_resources['superiority_dice_remaining'] == 4 - (kind == 'evasive') - (kind not in {'decline', 'downed'})
    assert get_effective_derived(hero)['ac'] == base_ac and decision.await_count == 0


async def test_leaving_reach_does_not_rewind_position_or_roll_an_out_of_range_ready_attack(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    combat.entity_positions = {hero.id: {'x': 6, 'y': 5}, 'enemy': {'x': 5, 'y': 5}}
    ready = deepcopy(combat.turn_states['enemy']['ready_action'])
    ready['trigger_match'] = 'leaves_reach'
    combat.turn_states = {**combat.turn_states, hero.id: {**combat.turn_states[hero.id], 'disengaged': True},
        'enemy': {'ready_action': ready}}
    body.update(to_x=8, to_y=5)
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6])
    response = await client.post(f'/game/combat/{session.id}/move', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['pending_movement'] and result['x'] == 8
    assert not result['opportunity_attacks'] and not result['ready_action_results']
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.hp_current == 30 and combat.entity_positions[hero.id] == {'x': 8, 'y': 5}
    assert not combat.turn_states['enemy'].get('reaction_used')


@pytest.mark.parametrize('layout', ['two_ready', 'opportunity_then_ready'])
async def test_mixed_or_consecutive_hits_retain_one_paid_movement(client, db_session, incoming_battle, combat_server_dice, layout):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle, evasive=True)
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy.update(id='second', name='Second ready foe')
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], enemy]}
    second_ready = build_ready_attack_payload(actor_id='second', actor_name=enemy['name'], target_id=hero.id,
        target_name=hero.name, trigger_match='enters_reach')
    combat.turn_states = {**combat.turn_states, 'second': {'ready_action': second_ready}}
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 5, 'y': 4}}
    if layout == 'opportunity_then_ready':
        combat.entity_positions = {hero.id: {'x': 6, 'y': 5}, 'enemy': {'x': 5, 'y': 5}, 'second': {'x': 9, 'y': 5}}
        combat.turn_states = {**combat.turn_states, 'enemy': {}}
        body.update(to_x=8, to_y=5)
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[2, 6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    combat_server_dice(d20=[18], damage=[5])
    second = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt'], 'decline'))
    assert second.status_code == 200, second.text
    second = second.json()
    assert second['pending_movement'] and second['reaction_prompt']['attacker_id'] == 'second'
    combat_server_dice(d20=[1], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, second['reaction_prompt']))
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result['pending_movement']
    moved = result['movement_result']
    attacks = [*moved['opportunity_attacks'], *moved['ready_action_results']]
    assert len(attacks) == 2 and [item['attack_result']['d20'] for item in attacks] == [19, 18]
    assert attacks[0]['attack_result']['target_ac'] == attacks[1]['attack_result']['target_ac']
    assert moved['movement_used'] == (2 if layout == 'opportunity_then_ready' else 1)
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == moved
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    assert hero.hp_current == 30 - attacks[0]['damage'] - attacks[1]['damage']


@pytest.mark.parametrize('evasive', [False, True])
async def test_readied_ranged_hit_offers_shield_not_parry_and_spends_one_arrow(client, db_session, incoming_battle, combat_server_dice, evasive):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle, evasive=evasive)
    hero.known_spells, hero.spell_slots = ['Shield'], {'1st': 1}
    enemy = deepcopy(session.game_state['enemies'][0])
    enemy['actions'] = [{'name': 'Shortbow', 'type': 'ranged_attack', 'damage_dice': '1d6',
        'damage_type': 'piercing', 'attack_bonus': 5, 'ammo': 2}]
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': build_ready_attack_payload(
        actor_id='enemy', actor_name=enemy['name'], target_id=hero.id, target_name=hero.name, is_ranged=True)}}
    body.update(to_x=8, to_y=5)
    await db_session.commit()
    combat_server_dice(d20=[12], damage=[2, 6] if evasive else [6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    assert first['pending_movement']
    assert [option['type'] for option in first['reaction_prompt']['options']] == ['shield']
    expected_ac = get_effective_derived(hero)['ac'] + (2 if evasive else 0)
    assert first['reaction_prompt']['player_ac'] == expected_ac
    assert first['reaction_prompt']['available_reactions'][0]['resulting_ac'] == expected_ac + 5
    snapshot = (await client.get(url, headers=headers)).json()
    assert snapshot['turn_states'][hero.id]['pending_attack_reaction']['player_ac'] == expected_ac
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == 1
    reaction = choice(hero, combat, first['reaction_prompt'], 'shield')
    response = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert response.status_code == 200, response.text
    assert not response.json()['movement_result']['ready_action_results'][0]['attack_result']['hit']
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == response.json()
    await db_session.refresh(session)
    await db_session.refresh(hero)
    assert session.game_state['enemies'][0]['equipment']['weapons'][0]['ammo'] == 1
    assert hero.hp_current == 30 and hero.spell_slots['1st'] == 0


@pytest.mark.parametrize('stage', ['before_commit', 'after_commit'])
async def test_ready_reaction_commit_fault_never_repeats_movement_or_attack(client, db_session, incoming_battle, combat_server_dice, monkeypatch, stage):
    from services import state_revision_service
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle, evasive=True)
    combat_server_dice(d20=[19], damage=[2, 6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    reaction = choice(hero, combat, first['reaction_prompt'])
    original = state_revision_service.commit_revisioned
    async def fail(db, session, **kwargs):
        if stage == 'after_commit': await original(db, session, **kwargs)
        raise RuntimeError('ready reaction commit fault')
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', fail)
    combat_server_dice(d20=[20], damage=[3])
    with pytest.raises(RuntimeError, match='ready reaction commit fault'):
        await client.post(url + '/reaction', headers=headers, json=reaction)
    monkeypatch.setattr(state_revision_service, 'commit_revisioned', original)
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if stage == 'before_commit' else 2)
    assert combat.turn_states[hero.id]['movement_used'] == 1 and combat.entity_positions[hero.id]['x'] == 6
    response = await client.post(url + '/reaction', headers=headers, json=reaction)
    assert response.status_code == 200, response.text
    assert not response.json()['pending_movement'] and response.json()['turn_state']['movement_used'] == 1
    assert len(response.json()['movement_result']['ready_action_results']) == 1
    assert (await client.post(url + '/reaction', headers=headers, json=reaction)).json() == response.json()


@pytest.mark.parametrize('kind', ['concentration', 'retaliation'])
async def test_ready_damage_continuations_do_not_undo_completed_movement(client, db_session, incoming_battle, combat_server_dice, kind):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    if kind == 'concentration': hero.concentration = 'Bless'
    else:
        hero.class_resources = {**hero.class_resources, 'temporary_hp': 1,
            'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5}
        session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'hp_current': 1}]}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    combat_server_dice(d20=[1], damage=[1 if kind == 'concentration' else 10])
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt']))
    assert response.status_code == 200, response.text
    result = response.json()
    if kind == 'concentration':
        assert result['pending_save'] and result['pending_movement']
        assert result['movement_result']['ready_action_results'][0]['awaiting_damage'] is False
        combat_server_dice(d20=[20], damage=[1])
        response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, result['reaction_prompt'], 'indomitable'))
        assert response.status_code == 200, response.text
        result = response.json()
    assert not result['pending_movement']
    assert result['entity_positions'][hero.id] == {'x': 6, 'y': 5}
    assert result['movement_result']['movement_used'] == 1
    assert result['combat_over'] == (kind == 'retaliation')
    assert (await client.post(url + '/move', headers=headers, json=body)).json() == result['movement_result']


async def test_character_readied_attack_ignores_own_spent_attack_budget_and_does_not_increment_it(db_session, incoming_battle, combat_server_dice):
    from services.combat_ready_action_service import resolve_ready_actions_for_movement
    from services.combat_service import CombatService
    session, hero, combat, _, _ = incoming_battle
    await prepare_ready(db_session, incoming_battle)
    combat.current_turn_index = 0
    combat.entity_positions = {hero.id: {'x': 6, 'y': 5}, 'enemy': {'x': 5, 'y': 5}}
    combat.turn_states = {'enemy': {}, hero.id: {'action_used': True, 'attacks_made': 2,
        'attacks_max': 2, 'attacks_previous_actions': 2, 'additional_actions_remaining': 0,
        'ready_action': build_ready_attack_payload(actor_id=hero.id, actor_name=hero.name,
            target_id='enemy', target_name='Foe', trigger_match='enters_reach')}}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[3])
    result = await resolve_ready_actions_for_movement(db=db_session, session=session, combat=combat,
        moving_id='enemy', old_pos={'x': 4, 'y': 5}, new_pos={'x': 5, 'y': 5},
        combat_service=CombatService(), has_ally_adjacent_to=lambda *args: False)
    assert result and result[0]['applied'] and result[0]['attack_result']['hit']
    state = combat.turn_states[hero.id]
    assert state['reaction_used'] and 'ready_action' not in state
    assert state['attacks_made'] == 2 and state['attacks_previous_actions'] == 2 and state['action_used']


async def test_ready_attack_keeps_typed_sustained_damage_until_defensive_choice(client, db_session, incoming_battle, combat_server_dice):
    session, hero, combat, headers, _ = incoming_battle
    body = await prepare_ready(db_session, incoming_battle)
    hero.derived = {**hero.derived, 'resistances': ['slashing']}
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0], 'concentration': 'Divine Favor'}]}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[6, 4])
    url = f'/game/combat/{session.id}'
    first = (await client.post(url + '/move', headers=headers, json=body)).json()
    await db_session.refresh(combat)
    components = combat.turn_states[hero.id]['pending_attack_reaction']['events'][0]['damage_components']
    assert [entry['damage_type'] for entry in components] == ['slashing', 'radiant']
    assert components[1]['damage'] == 4
    combat_server_dice(d20=[20], damage=[3])
    response = await client.post(url + '/reaction', headers=headers, json=choice(hero, combat, first['reaction_prompt']))
    assert response.status_code == 200, response.text
    expected = max(0, components[0]['damage'] - 5) // 2 + components[1]['damage']
    assert response.json()['reaction_effect']['incoming_attack']['damage'] == expected
    await db_session.refresh(hero)
    assert hero.hp_current == 30 - expected


@pytest.mark.parametrize('target_kind', ['character', 'enemy'])
async def test_immediate_ready_path_groups_same_type_before_resistance(db_session, incoming_battle, combat_server_dice, target_kind):
    from services.combat_ready_action_service import resolve_ready_actions_for_movement
    from services.combat_service import CombatService
    session, hero, combat, _, _ = incoming_battle
    await prepare_ready(db_session, incoming_battle)
    attacker = deepcopy(session.game_state['enemies'][0])
    attacker.update(concentration="Hunter's Mark", actions=[{'name': 'Claw', 'natural': True,
        'type': 'melee_attack', 'attack_bonus': 5, 'damage_dice': '1d1', 'damage_type': 'slashing'}])
    defender_id = hero.id
    enemies = [attacker]
    hero.derived = {**hero.derived, 'resistances': ['slashing']}
    hero.conditions = []
    if target_kind == 'enemy':
        defender_id = 'other-enemy'
        enemies.append({'id': defender_id, 'name': 'Marked target', 'hp_current': 20,
            'derived': {'hp_max': 20, 'ac': 10}, 'conditions': [], 'resistances': ['slashing']})
    from services.combat_spell_effect_service import _apply_condition_to_character, _apply_condition_to_enemy
    apply = _apply_condition_to_enemy if target_kind == 'enemy' else _apply_condition_to_character
    apply(enemies[-1] if target_kind == 'enemy' else hero, 'hunters_marked', 600,
        caster_id=attacker['id'], spell_name="Hunter's Mark", is_concentration=True, spell_level=1)
    session.game_state = {**session.game_state, 'enemies': enemies}
    combat.entity_positions = {defender_id: {'x': 6, 'y': 5}, 'enemy': {'x': 5, 'y': 5}}
    combat.turn_states = {**combat.turn_states, 'enemy': {'ready_action': build_ready_attack_payload(
        actor_id='enemy', actor_name=attacker['name'], target_id=defender_id, target_name='Marked target', trigger_match='enters_reach')}}
    await db_session.commit()
    combat_server_dice(d20=[19], damage=[1])
    result = await resolve_ready_actions_for_movement(db=db_session, session=session, combat=combat,
        moving_id=defender_id, old_pos={'x': 7, 'y': 5}, new_pos={'x': 6, 'y': 5},
        combat_service=CombatService(), has_ally_adjacent_to=lambda *args: False)
    assert result and result[0]['damage'] == 1  # (1 claw + 1 mark) / 2, not 0 + 0.
    assert result[0]['target_new_hp'] == (29 if target_kind == 'character' else 19)
