"""A saved enemy absorption applies only to its first actual next-turn melee hit."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.combat_absorb_elements_service import apply_absorb_elements_state, eligible_absorb_rider
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.integration.test_incoming_attack_timing import incoming_battle  # noqa: F401
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import capture, request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401


pytestmark = pytest.mark.integration


def enemy_row(session):
    return session.game_state['enemies'][0]


@pytest.mark.parametrize('case', ['two_hits', 'first_miss', 'first_shield', 'ranged'])
async def test_saved_enemy_rider_commits_only_on_confirmed_own_turn_melee(
        client, db_session, incoming_battle, recorded_dice, case):
    db = db_session
    session, hero, combat, headers, decision = incoming_battle
    hero.hp_current = 30
    hero.concentration = None
    hero.known_spells = hero.prepared_spells = ['Shield'] if case == 'first_shield' else []
    hero.spell_slots = {'1st': 1}
    hero.equipment = {}
    enemy = deepcopy(enemy_row(session))
    enemy['class_resources'] = {}
    enemy['spell_slots'] = {'1st': 0}
    enemy['multiattack'] = 1 if case == 'ranged' else 2
    enemy['actions'] = [{'name': 'Frost-trained guard strike',
        'type': 'ranged weapon attack' if case == 'ranged' else 'melee weapon attack',
        'attack_bonus': 5, 'damage_dice': '1d8', 'damage_type': 'slashing',
        'natural': True, 'range': 60 if case == 'ranged' else 5}]
    combat.current_turn_index = 1  # Save the effect off-turn, before real initiative advancement.
    if case == 'ranged':
        combat.entity_positions = {**combat.entity_positions, 'enemy': {'x': 8, 'y': 5}}
    apply_absorb_elements_state(enemy, 'fire', 1, combat=combat)
    save_turn_state(combat, 'enemy', {**get_turn_state(combat, 'enemy'), 'reaction_used': True})
    saved = deepcopy(enemy['class_resources']['absorb_elements'])
    session.game_state = {**session.game_state, 'enemies': [enemy]}
    await db.commit()
    assert 'fire_resistance' in enemy['conditions'] and saved['eligible_turn_token'] is None

    choose, rolls = recorded_dice
    d20, damage = {
        'two_hits': ([12, 12], [4, 3, 4]),
        'first_miss': ([1, 12], [4, 3]),
        'first_shield': ([12, 18], [4, 2, 4, 3]),
        'ranged': ([12], [4]),
    }[case]
    choose(d20=d20, damage=damage)
    url = f'/game/combat/{session.id}'
    end = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    entered = await request(client, f'{case}-end-turn', url+'/end-turn', headers, end)
    assert entered == await request(client, f'{case}-end-turn-replay', url+'/end-turn', headers, end)
    await db.refresh(combat)
    await db.refresh(session)
    live = enemy_row(session)
    assert combat.turn_order[combat.current_turn_index]['character_id'] == 'enemy'
    activated = eligible_absorb_rider(live, combat)
    assert activated and activated['cast_id'] == saved['cast_id'] and 'fire_resistance' not in live['conditions']
    assert activated['eligible_turn_token'] == turn_token(combat) and not rolls
    assert not get_turn_state(combat, 'enemy')['reaction_used']

    call = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
    attack = await request(client, f'{case}-ai-turn', url+'/ai-turn', headers, call)
    if case == 'first_shield':
        await db.refresh(combat)
        await db.refresh(hero)
        pending = get_turn_state(combat, hero.id)['pending_attack_reaction']
        assert pending['deferred_hit_effects']['absorb_elements'] == activated and hero.hp_current == 30
        prompt = attack['reaction_prompt']
        command = {'character_id': hero.id, 'combat_id': combat.id, 'reaction_type': 'shield',
            'pending_reaction_id': prompt['pending_reaction_id'], 'target_id': 'enemy', 'spell_slot_level': 1}
        chosen = await request(client, f'{case}-shield', url+'/reaction', headers, command)
        assert chosen == await request(client, f'{case}-shield-replay', url+'/reaction', headers, command)
        await db.refresh(session)
        await db.refresh(hero)
        assert chosen['reaction_effect']['incoming_attack']['hit_blocked'] and hero.hp_current == 30
        assert enemy_row(session)['class_resources']['absorb_elements'] == activated
        attack = await request(client, f'{case}-resumed-ai', url+'/ai-turn', headers, call)
    assert not attack.get('reaction_prompt')
    await db.refresh(session)
    await db.refresh(hero)
    await db.refresh(combat)
    resolved = enemy_row(session)
    capture(f'{case}-fact', {'hp': hero.hp_current, 'slots': hero.spell_slots, 'enemy': resolved,
        'damage': attack['damage'], 'dice': rolls, 'model_calls': decision.await_count})
    assert hero.hp_current == {'two_hits': 19, 'first_miss': 23, 'first_shield': 23, 'ranged': 26}[case]
    assert [value for faces, value in rolls if faces == 6] == {
        'two_hits': [3], 'first_miss': [3], 'first_shield': [2, 3], 'ranged': [],
    }[case]
    assert hero.spell_slots == {'1st': 0 if case == 'first_shield' else 1}
    assert resolved['spell_slots'] == {'1st': 0}
    assert 'absorb_elements' not in resolved['class_resources'] and 'fire_resistance' not in resolved['conditions']
    assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id
    assert decision.await_count == 1
