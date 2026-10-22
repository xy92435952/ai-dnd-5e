import asyncio
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Character
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
async def sweeping_battle(battle, db_session, sample_character):
    session, combat, headers, body, calls = battle
    hero = sample_character
    hero.level, hero.subclass = 5, 'Battle Master'
    hero.derived = calc_derived('Fighter', hero.level, hero.ability_scores, hero.subclass)
    hero.equipment = {'weapons': [{'name': 'Greatsword', 'equipped': True, 'damage': '2d6', 'damage_type': 'slashing'}]}
    hero.class_resources = {'superiority_dice_remaining': 3, 'maneuvers_known': ['sweeping', 'precision', 'rally']}
    second = {'id': 'second', 'name': 'Second', 'hp_current': 20, 'derived': {'hp_max': 20, 'ac': 12}}
    outside = {'id': 'outside', 'name': 'Outside', 'hp_current': 20, 'derived': {'hp_max': 20, 'ac': 12}}
    session.game_state = {**session.game_state, 'enemies': [*session.game_state['enemies'], second, outside]}
    combat.turn_order = [*combat.turn_order, {'character_id': 'second', 'is_enemy': True}, {'character_id': 'outside', 'is_enemy': True}]
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 6, 'y': 6}, 'outside': {'x': 7, 'y': 5}}
    combat.turn_states = {hero.id: {'reaction_used': True}}
    await db_session.commit()
    return session, combat, hero, headers, body, calls


@pytest.mark.parametrize('level,d20,ac,resist,choice,fault', [
    (5, 15, 12, False, 'sweeping_attack', None), (10, 15, 12, False, 'sweeping_attack', None),
    (18, 15, 12, True, 'sweeping_attack', None), (5, 15, 30, False, 'sweeping_attack', None),
    (5, 20, 100, False, 'sweeping_attack', None), (5, 15, 12, False, 'decline', None),
    (5, 15, 12, False, 'sweeping_attack', 'choice_before'), (5, 15, 12, False, 'sweeping_attack', 'choice_after'),
    (5, 15, 12, False, 'sweeping_attack', 'damage_before'), (5, 15, 12, False, 'sweeping_attack', 'damage_after'),
])
async def test_sweeping_choice_damage_and_fault_recovery(client, db_session, sweeping_battle, monkeypatch,
        level, d20, ac, resist, choice, fault):
    session, combat, hero, headers, body, calls = sweeping_battle
    hero.level = level
    hero.derived = calc_derived('Fighter', level, hero.ability_scores, hero.subclass)
    state = deepcopy(session.game_state)
    state['enemies'][1]['derived']['ac'] = ac
    state['enemies'][1]['resistances'] = ['slashing'] if resist else []
    session.game_state = state
    await db_session.commit()
    def roll(low, high):
        calls.append(high)
        return d20 if high == 20 else 3
    monkeypatch.setattr('services.dnd_dice.random.randint', roll)
    url = f'/game/combat/{session.id}'
    attack = await client.post(url + '/attack-roll', headers=headers, json=body)
    assert attack.status_code == 200 and attack.json()['hit'] and attack.json()['pending_maneuver'], attack.text
    prompt = attack.json()['reaction_prompt']
    assert [o['target_id'] for o in prompt['options']] == ['second']
    snapshot = await client.get(url, headers=headers)
    assert snapshot.json()['turn_states'][hero.id]['pending_attack']['maneuver_prompt'] == prompt
    damage_body = {'pending_attack_id': attack.json()['pending_attack_id']}
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).status_code == 409
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': choice,
        'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'target' if choice == 'decline' else 'second'}
    assert (await client.post(url + '/reaction', headers=headers, json={**answer, 'target_id': 'outside'})).status_code == 409
    assert calls == [20]
    async def inject(module, suffix, payload, stage):
        real_commit = module.commit_revisioned
        async def fail(db, session, **kwargs):
            if stage == 'after': await real_commit(db, session, **kwargs)
            raise RuntimeError('sweep commit fault')
        monkeypatch.setattr(module, 'commit_revisioned', fail)
        with pytest.raises(RuntimeError, match='sweep commit fault'):
            await client.post(url + suffix, headers=headers, json=payload)
        monkeypatch.setattr(module, 'commit_revisioned', real_commit)
    if fault and fault.startswith('choice'):
        from services import combat_precision_attack_service as decisions
        await inject(decisions, '/reaction', answer, fault.split('_')[1])
    results = await asyncio.gather(*(client.post(url + '/reaction', headers=headers, json=answer) for _ in range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json() == results[1].json()
    assert (await client.post(url + '/attack-roll', headers=headers, json=body)).json() == results[0].json()
    assert (await client.post(url + '/reaction', headers=headers, json={**answer, 'target_id': 'outside'})).status_code == 409
    assert calls == [20]  # Selection spends one die but damage is not rolled yet.
    await db_session.refresh(hero)
    await db_session.refresh(combat)
    assert hero.class_resources['superiority_dice_remaining'] == (3 if choice == 'decline' else 2)
    assert combat.turn_states[hero.id]['reaction_used'] and combat.turn_states[hero.id]['attacks_made'] == 1
    if fault and fault.startswith('damage'):
        from api.combat import attack_rolls
        await inject(attack_rolls, '/damage-roll', damage_body, fault.split('_')[1])
        await db_session.refresh(session)
        assert session.game_state['enemies'][1]['hp_current'] == (20 if fault == 'damage_before' else 17)
    damages = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers, json=damage_body) for _ in range(2)))
    assert all(r.status_code == 200 for r in damages), [r.text for r in damages]
    assert damages[0].json() == damages[1].json()
    result = damages[0].json()
    assert result['total_damage'] == (15 if d20 == 20 else 9)  # No sweep damage on the primary.
    expected = (1 if resist else 3) if choice != 'decline' and (d20 == 20 or ac < 30) else 0
    if choice != 'decline':
        sweep = result['sweeping_attack']
        assert sweep['damage_roll']['rolls'] == [3]  # Original critical never doubles splash.
        assert sweep['total_damage'] == expected
        faces = 8 if level < 10 else 10 if level < 18 else 12
        assert calls.count(faces) == (2 if fault == 'damage_before' else 1)
    else:
        assert result['sweeping_attack'] is None and calls.count(8) == 0
    await db_session.refresh(session)
    assert session.game_state['enemies'][1]['hp_current'] == 20 - expected
    assert session.game_state['enemies'][2]['hp_current'] == 20
    assert calls.count(20) == 1


async def test_sweeping_can_explicitly_choose_companion_and_uses_its_damage_defenses(client, db_session, sweeping_battle):
    session, combat, hero, headers, body, _ = sweeping_battle
    ally = Character(id=str(uuid4()), session_id=session.id, is_player=False, name='Ally', race='Human',
        char_class='Wizard', level=3, hp_current=10, ability_scores=dict(hero.ability_scores),
        derived={'ac': 10, 'hp_max': 10, 'resistances': ['slashing']},
        class_resources={'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys', 'armor_of_agathys_damage': 5})
    db_session.add(ally)
    session.game_state = {**session.game_state, 'companion_ids': [ally.id]}
    combat.turn_order = [*combat.turn_order, {'character_id': ally.id, 'is_companion': True}]
    combat.entity_positions = {**combat.entity_positions, ally.id: {'x': 5, 'y': 6}}
    await db_session.commit()
    before_hp = hero.hp_current
    url = f'/game/combat/{session.id}'
    attack = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    option = next(o for o in attack['reaction_prompt']['options'] if o['target_id'] == ally.id)
    assert '友方' in option['label']
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'sweeping_attack',
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id'], 'target_id': ally.id}
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 200
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    assert damage.json()['target_results'][0]['temporary_hp'] == 4
    await db_session.refresh(ally)
    await db_session.refresh(hero)
    assert ally.hp_current == 10 and hero.hp_current == before_hp - 5
    assert damage.json()['sweeping_attack']['target_state']['retaliation']['damage'] == 5
    assert ally.class_resources['temporary_hp'] == 4


@pytest.mark.parametrize('reason', ['ranged', 'unlearned', 'no_dice', 'declared_maneuver', 'hidden', 'invisible', 'far_from_primary'])
async def test_sweeping_not_offered_without_a_legal_unused_melee_hit(client, db_session, sweeping_battle, reason):
    session, combat, hero, headers, body, calls = sweeping_battle
    hero.class_resources = {**hero.class_resources, 'maneuvers_known': ['sweeping', 'lunging']}
    if reason == 'no_dice': hero.class_resources['superiority_dice_remaining'] = 0
    if reason == 'unlearned': hero.class_resources['maneuvers_known'] = ['rally']
    if reason == 'declared_maneuver': body = {**body, 'maneuver': 'lunging'}
    if reason == 'ranged':
        hero.equipment = {'weapons': [{'name': 'Longbow', 'equipped': True, 'ammo': 3}]}
        body = {**body, 'action_type': 'ranged'}
    if reason in {'hidden', 'invisible'}:
        state = deepcopy(session.game_state)
        state['enemies'][1]['conditions'] = [reason]
        session.game_state = state
    if reason == 'far_from_primary':
        combat.entity_positions = {**combat.entity_positions, 'second': {'x': 4, 'y': 4}}
    await db_session.commit()
    response = await client.post(f'/game/combat/{session.id}/attack-roll', headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert not response.json()['pending_maneuver']
    await db_session.refresh(hero)
    assert hero.class_resources['superiority_dice_remaining'] == (0 if reason == 'no_dice' else 2 if reason == 'declared_maneuver' else 3)


async def test_sweep_uses_selected_reach_weapon_and_never_borrows_a_forced_crit(client, db_session, sweeping_battle):
    session, combat, hero, headers, body, _ = sweeping_battle
    hero.equipment = {'weapons': [*[{**w, 'equipped': False} for w in hero.equipment['weapons']],
        {'name': 'Glaive', 'equipped': True, 'damage': '1d10', 'damage_type': 'slashing'}]}
    # Forced critical from a paralyzed primary cannot guarantee damage to a second, healthy target.
    state = deepcopy(session.game_state)
    state['enemies'][0]['conditions'] = ['paralyzed']
    state['enemies'][1]['derived']['ac'] = 50
    session.game_state = state
    combat.entity_positions = {**combat.entity_positions, 'second': {'x': 7, 'y': 6}}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    attack = await client.post(url + '/attack-roll', headers=headers, json={**body, 'weapon_name': 'Glaive'})
    assert attack.status_code == 200 and attack.json()['is_crit'], attack.text
    assert 'second' in [o['target_id'] for o in attack.json()['reaction_prompt']['options']]
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'sweeping_attack',
        'pending_reaction_id': attack.json()['reaction_prompt']['pending_reaction_id'], 'target_id': 'second'}
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 200
    damage = await client.post(url + '/damage-roll', headers=headers, json={'pending_attack_id': attack.json()['pending_attack_id']})
    assert damage.status_code == 200, damage.text
    assert not damage.json()['sweeping_attack']['hit'] and damage.json()['sweeping_attack']['total_damage'] == 0


async def test_sweep_finishes_both_targets_once_and_private_receipts_require_current_control(client, db_session, sweeping_battle):
    from services.character_control_service import set_character_control
    session, combat, hero, headers, body, calls = sweeping_battle
    state = deepcopy(session.game_state)
    state['enemies'][0]['hp_current'] = 3
    state['enemies'][1]['hp_current'] = 2
    state['enemies'][2]['hp_current'] = 0
    session.game_state = state
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    attack = (await client.post(url + '/attack-roll', headers=headers, json=body)).json()
    answer = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'sweeping_attack',
        'pending_reaction_id': attack['reaction_prompt']['pending_reaction_id'], 'target_id': 'second'}
    decision = await client.post(url + '/reaction', headers=headers, json=answer)
    damage_body = {'pending_attack_id': attack['pending_attack_id']}
    damage = await client.post(url + '/damage-roll', headers=headers, json=damage_body)
    assert damage.status_code == 200 and damage.json()['combat_over'], damage.text
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).json() == damage.json()
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).json() == decision.json()
    assert calls == [20, 6, 6, 8]
    await db_session.refresh(session)
    assert not session.combat_active
    set_character_control(session, hero, user_id='new-controller')
    await db_session.commit()
    assert (await client.post(url + '/reaction', headers=headers, json=answer)).status_code == 403
    assert (await client.post(url + '/damage-roll', headers=headers, json=damage_body)).status_code == 403
