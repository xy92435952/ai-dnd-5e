"""Sneak Attack through saved HTTP attacks and another player's command."""
import asyncio
from uuid import uuid4

import pytest

from services.combat_commanders_service import PROMPT
from services.combat_death_save_service import turn_token
from services.combat_sneak_attack_service import USAGE
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_commanders_strike import begin, cross_ready, incoming_battle  # noqa: F401
from tests.integration.test_movement_incoming_reactions import choice

pytestmark = pytest.mark.integration


def rogue(character, weapon='Dagger'):
    character.char_class, character.subclass, character.level = 'Rogue', 'Thief', 3
    character.derived = calc_derived('Rogue', 3, character.ability_scores, 'Thief')
    character.class_resources = {}
    character.equipment = {'weapons': [{'name': weapon, 'equipped': True, 'quantity': 1}]}
    character.concentration = None


@pytest.mark.parametrize('first_hit', [False, True])
async def test_offhand_can_sneak_after_miss_but_not_after_sneak_in_same_turn(
        client, db_session, battle, sample_character, combat_server_dice, first_hit):
    session, combat, headers, body, _ = battle
    hero = sample_character
    rogue(hero)
    hero.equipment = {'weapons': [{'name': 'Dagger', 'equipped': True}, {'name': 'Shortsword', 'equipped': True}]}
    session.game_state = {**session.game_state, 'enemies': [
        {**session.game_state['enemies'][0], 'conditions': ['restrained']}]}
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    combat_server_dice(d20=[15 if first_hit else 1], damage=[3])
    first = await client.post(url + '/action', headers=headers, json={**body, 'action_text': 'attack'})
    assert first.status_code == 200, first.text
    await db_session.refresh(hero)
    assert bool(hero.class_resources.get(USAGE)) is first_hit
    combat_server_dice(d20=[15], damage=[3])
    attack = await client.post(url + '/attack-roll', headers=headers,
        json={**body, 'request_id': str(uuid4()), 'is_offhand': True})
    assert attack.status_code == 200, attack.text
    pending = attack.json()['pending_attack_id']
    responses = await asyncio.gather(*(client.post(url + '/damage-roll', headers=headers,
        json={'pending_attack_id': pending}) for _ in range(2)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json()
    result = responses[0].json()
    assert result['sneak_attack'] is (not first_hit)
    assert (result['sneak_attack_damage'] or 0) == (0 if first_hit else 6)
    await db_session.refresh(hero)
    assert hero.class_resources[USAGE] == {'combat_id': combat.id, 'turn_token': turn_token(combat)}


@pytest.mark.parametrize('mode,weapon,expected', [
    ('hit', 'Dagger', 6), ('prior_self', 'Dagger', 6), ('same_turn', 'Dagger', 0),
    ('disadvantage', 'Dagger', 0), ('hit', 'Longsword', 0), ('ranged', 'Javelin', 0),
    ('crit', 'Dagger', 12), ('miss', 'Dagger', 0),
    ('before_commit', 'Dagger', 6), ('after_commit', 'Dagger', 6),
])
async def test_commanded_rogue_uses_battlefield_turn_weapon_and_actual_roll(
        client, db_session, cross_ready, combat_server_dice, monkeypatch, mode, weapon, expected):
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body = await begin(client, db_session, cross_ready, mode='ranged' if mode == 'ranged' else 'hit', declare=False)
    rogue(ally, weapon)
    combat.entity_positions = {**combat.entity_positions, hero.id: {'x': 9 if mode == 'ranged' else 6, 'y': 4}}
    if mode in {'same_turn', 'prior_self'}:
        ally.class_resources = {USAGE: {'combat_id': combat.id,
            'turn_token': turn_token(combat) if mode == 'same_turn' else f'1:0:{ally.id}'}}
    if mode == 'disadvantage': ally.conditions = ['poisoned']
    await db_session.commit()
    declaration = await client.post(url + '/maneuver', headers=host, json=body)
    assert declaration.status_code == 200, declaration.text
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][ally.id][PROMPT]
    decision = {**choice(ally, combat, prompt, 'commanders_ranged' if mode == 'ranged' else 'commanders_melee'), 'target_id': 'enemy'}
    combat_server_dice(d20=[20 if mode == 'crit' else 1 if mode == 'miss' else 15], damage=[3])
    if mode in {'before_commit', 'after_commit'}:
        from services import combat_commanders_service as service
        commit = service.commit_revisioned
        async def fault(db, current_session, **kwargs):
            if mode == 'after_commit': await commit(db, current_session, **kwargs)
            raise RuntimeError('sneak commit fault')
        monkeypatch.setattr(service, 'commit_revisioned', fault)
        with pytest.raises(RuntimeError, match='sneak commit fault'):
            await client.post(url + '/reaction', headers=guest, json=decision)
        monkeypatch.setattr(service, 'commit_revisioned', commit)
        await db_session.refresh(ally)
        assert (USAGE in ally.class_resources) is (mode == 'after_commit')
    first = await client.post(url + '/reaction', headers=guest, json=decision)
    assert first.status_code == 200, first.text
    result = first.json()
    assert result['reaction_effect']['sneak_attack_damage'] == expected, result['reaction_effect']
    assert (await client.post(url + '/reaction', headers=guest, json=decision)).json() == result
    await db_session.refresh(ally)
    await db_session.refresh(combat)
    await db_session.refresh(session)
    assert combat.turn_states[ally.id]['attacks_made'] == 2  # Its own old turn is irrelevant.
    if expected:
        assert ally.class_resources[USAGE] == {'combat_id': combat.id, 'turn_token': turn_token(combat)}
    elif mode != 'same_turn':
        assert USAGE not in ally.class_resources
    assert session.game_state['enemies'][0]['hp_current'] == 30 - result['reaction_effect']['damage']


@pytest.mark.parametrize('reaction', ['shield', 'decline'])
async def test_shield_cancels_pending_commanded_sneak_without_spending_it(
        client, db_session, cross_ready, combat_server_dice, reaction):
    session, hero, ally, combat, _, host, guest = cross_ready
    url, body = await begin(client, db_session, cross_ready, mode='shield', declare=False)
    rogue(ally)
    hero.equipment = {'armor': None, 'weapons': []}
    # An enemy of the target, not an ally of this attacker, enables Sneak Attack.
    combat.entity_positions = {hero.id: {'x': 4, 'y': 5}, ally.id: {'x': 5, 'y': 5}, 'enemy': {'x': 4, 'y': 4}}
    await db_session.commit()
    assert (await client.post(url + '/maneuver', headers=host, json=body)).status_code == 200
    prompt = (await client.get(url, headers=guest)).json()['turn_states'][ally.id][PROMPT]
    decision = {**choice(ally, combat, prompt, 'commanders_melee'), 'target_id': hero.id}
    from services.dnd_rules import get_effective_derived
    # Dagger may choose Dexterity; use the actual weapon profile's attack bonus.
    from services.combat_weapon_profile_service import character_attack_profile
    attack_bonus = character_attack_profile(ally, get_effective_derived(ally))['attack_bonus']
    roll = get_effective_derived(hero)['ac'] - attack_bonus
    assert 2 <= roll <= 19
    combat_server_dice(d20=[roll], damage=[3])
    first = await client.post(url + '/reaction', headers=guest, json=decision)
    assert first.status_code == 200 and first.json()['pending_save'], first.text
    assert first.json()['reaction_effect']['sneak_attack_damage'] == 6
    await db_session.refresh(ally)
    assert USAGE not in ally.class_resources
    prompt = (await client.get(url, headers=host)).json()['turn_states'][hero.id]['pending_attack_reaction']
    answer = choice(hero, combat, prompt, reaction)
    resolved = await client.post(url + '/reaction', headers=host, json=answer)
    assert resolved.status_code == 200, resolved.text
    assert (await client.post(url + '/reaction', headers=host, json=answer)).json() == resolved.json()
    await db_session.refresh(ally)
    assert (USAGE in ally.class_resources) is (reaction == 'decline')
    root = (await client.post(url + '/reaction', headers=guest, json=decision)).json()
    assert not root['pending_save']
    assert (root['reaction_effect']['damage'] == 0) is (reaction == 'shield')


@pytest.mark.parametrize('mode', ['prior_turn', 'same_turn', 'critical', 'incapacitated_friend'])
async def test_opportunity_sneak_uses_position_before_leaving_and_combines_resistance(
        db_session, cross_ready, combat_server_dice, mode):
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    from services.combat_weapon_profile_service import character_attack_profile
    from services.dnd_rules import get_effective_derived
    session, hero, ally, combat, _, _, _ = cross_ready
    rogue(hero)
    combat.current_turn_index = 0  # Moving enemy's turn, not the rogue's old turn.
    assert combat.turn_order[0]['character_id'] == 'enemy'
    stamp = {'combat_id': combat.id, 'turn_token': turn_token(combat)}
    hero.class_resources = {USAGE: stamp if mode == 'same_turn' else {**stamp, 'turn_token': 'previous-turn'}}
    combat.turn_states = {hero.id: {'attacks_made': 2}, ally.id: {}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 5, 'y': 5}, ally.id: {'x': 7, 'y': 5}, 'enemy': {'x': 8, 'y': 5}}
    if mode == 'incapacitated_friend': ally.conditions = ['paralyzed']
    session.game_state = {**session.game_state, 'enemies': [{**session.game_state['enemies'][0],
        'hp_current': 100, 'resistances': ['piercing'], 'derived': {'ac': 10, 'hp_max': 100}}]}
    await db_session.commit()
    combat_server_dice(d20=[20 if mode == 'critical' else 15], damage=[3])
    results = await resolve_opportunity_attacks(db_session, session, combat, 'enemy',
        {'x': 6, 'y': 5}, {'x': 8, 'y': 5}, combat.entity_positions, excluded_actor_ids=[ally.id])
    assert len(results) == 1
    notes = results[0]['extra_damage_notes']
    sneak = 0 if mode in {'same_turn', 'incapacitated_friend'} else 12 if mode == 'critical' else 6
    assert any(note.startswith('偷袭') for note in notes) is bool(sneak)
    modifier = character_attack_profile(hero, get_effective_derived(hero))['_weapon_profile']['modifier']
    expected = ((6 if mode == 'critical' else 3) + modifier + sneak) // 2
    assert results[0]['result']['damage'] == expected
    await db_session.commit()
    await db_session.refresh(hero)
    await db_session.refresh(session)
    assert session.game_state['enemies'][0]['hp_current'] == 100 - expected
    if sneak: assert hero.class_resources[USAGE] == stamp


@pytest.mark.parametrize('already_used,critical', [(False, False), (True, False), (False, True)])
async def test_ai_rogue_uses_shared_turn_marker_and_critical_dice(
        client, db_session, cross_ready, combat_server_dice, monkeypatch, already_used, critical):
    from unittest.mock import AsyncMock
    from api.combat import ai_turn_attack as attack
    from services.dnd_rules import get_effective_derived
    from services.combat_weapon_profile_service import character_attack_profile
    session, hero, ally, combat, _, _, _ = cross_ready
    await begin(client, db_session, cross_ready, declare=False)
    rogue(ally)
    combat.current_turn_index = 2
    assert combat.turn_order[2]['character_id'] == ally.id
    combat.turn_states = {hero.id: {}, ally.id: {}, 'enemy': {}}
    combat.entity_positions = {hero.id: {'x': 6, 'y': 4}, ally.id: {'x': 5, 'y': 5}, 'enemy': {'x': 6, 'y': 5}}
    stamp = {'combat_id': combat.id, 'turn_token': turn_token(combat)}
    if already_used: ally.class_resources = {USAGE: stamp}
    await db_session.commit()
    monkeypatch.setattr(attack, 'advance_ai_turn', AsyncMock(return_value={}))
    monkeypatch.setattr(attack, 'narrate_batch', AsyncMock(return_value=['']))
    combat_server_dice(d20=[20 if critical else 15], damage=[3])
    enemies = session.game_state['enemies']
    result = await attack.handle_ai_attack_action(session_id=session.id, db=db_session, session=session,
        combat=combat, turn_order=combat.turn_order, next_index=0, actor_id=ally.id, actor_name=ally.name,
        is_enemy=False, e=None, achar=ally, actor_derived=get_effective_derived(ally), player=hero,
        companions_alive=[], enemies=enemies, enemies_alive=enemies,
        all_characters=[{'id': hero.id, 'hp_current': hero.hp_current}], positions=dict(combat.entity_positions),
        decided_target_id='enemy', decided_reason='local rules test', decision={'action_type': 'attack'})
    modifier = character_attack_profile(ally, get_effective_derived(ally))['_weapon_profile']['modifier']
    expected = (6 if critical else 3) + modifier + (0 if already_used else 12 if critical else 6)
    assert result['damage'] == expected
    await db_session.refresh(ally)
    await db_session.refresh(session)
    assert ally.class_resources[USAGE] == stamp
    assert session.game_state['enemies'][0]['hp_current'] == 30 - expected
