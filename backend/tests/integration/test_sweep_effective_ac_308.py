"""The current AC of a shielded enemy controls the same-roll Sweeping Attack."""
from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state
from services.gameplay_domain import read_gameplay_state
from tests.integration.test_authoritative_combat_attacks import battle  # noqa: F401
from tests.integration.test_battle_master_sweeping import sweeping_battle  # noqa: F401
from tests.integration.test_enemy_shield_187 import snapshot
from tests.integration.test_ready_enemy_weapon_shield_counters_189 import request
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


def enemies_by_id(session):
    return {enemy['id']: enemy for enemy in session.game_state['enemies']}


def choose(actor, combat, response, kind, target):
    return {'character_id': actor.id, 'combat_id': str(combat.id), 'reaction_type': kind, 'target_id': target,
        'pending_reaction_id': response['reaction_prompt']['pending_reaction_id']}


@pytest.mark.parametrize('mode', ['empty-slot', 'shield-block', 'shield-edge', 'expired-shield', 'immune-zero'])
async def test_native_sweeping_uses_live_enemy_shield_ac(client, db_session, sweeping_battle, recorded_dice,
        combat_turn_intent, monkeypatch, mode):
    session, combat, hero, host, second_attack, _ = sweeping_battle
    url = f'/game/combat/{session.id}'
    hero.equipment = {'weapons': [{'name': 'Ember blade', 'type': 'melee',
        'equipped': True, 'damage': '1d8', 'damage_type': 'fire', 'magical': True}]}
    hero.fighting_style = 'Defense'
    immune = mode == 'immune-zero'
    shield_paid = mode in {'shield-block', 'shield-edge', 'expired-shield'}
    expired = mode == 'expired-shield'
    starts_with_shield = shield_paid or mode == 'empty-slot'
    game = deepcopy(session.game_state)
    enemy = next(row for row in game['enemies'] if row['id'] == 'second')
    spells = ['Absorb Elements'] if immune else ['Shield'] if expired else ['Shield', 'Absorb Elements']
    starting_slots = 1 if immune or expired else 2 if shield_paid else 0
    enemy.update(char_class='Wizard', level=5, known_spells=spells,
        prepared_spells=spells, spell_slots={'1st': starting_slots}, conditions=[], equipment={}, class_resources={})
    enemy['derived']['ac'] = 15
    if immune:
        enemy['immunities'] = ['fire']
    session.game_state = game
    await db_session.commit()

    second_d20 = 14 if mode == 'shield-edge' else 12
    dice, rolls = recorded_dice
    dice(d20=[12, second_d20] if starts_with_shield else [second_d20],
        damage=[6, 6, 5] if mode == 'empty-slot' else [6, 5])
    remaining_slots = starting_slots - int(shield_paid)
    if starts_with_shield:
        first_attack = {**second_attack, 'target_id': 'second', 'request_id': str(uuid4())}
        first = await request(client, 'sweep-shield-original-npc-shield', url + '/attack-roll', host, first_attack)
        assert first['attack_total'] == 18 and first['target_ac'] == (20 if shield_paid else 15)
        assert first['hit'] is not shield_paid and first['d20'] == 12
        if shield_paid:
            assert not first.get('pending_counterspell') and not first.get('reaction_prompt')
            assert await request(client, 'sweep-shield-original-cast-replay', url + '/attack-roll', host, first_attack) == first
            assert rolls == [(20, 12)]
        else:
            decline = choose(hero, combat, first, 'decline', 'second')
            await request(client, 'sweep-shield-no-slot-prior-decline', url + '/reaction', host, decline)
            prior = await request(client, 'sweep-shield-no-slot-prior-damage', url + '/damage-roll', host,
                {'pending_attack_id': first['pending_attack_id']})
            assert prior['total_damage'] == 9 and rolls == [(20, 12), (8, 6)]
        await snapshot(db_session, session, combat, hero)
        current = enemies_by_id(session)['second']
        assert current['hp_current'] == (20 if shield_paid else 11) and current['spell_slots'] == {'1st': remaining_slots}
        assert ('shield_spell' in current['conditions']) is shield_paid
        assert bool(get_turn_state(combat, 'second').get('reaction_used')) is shield_paid
        if shield_paid:
            assert current['condition_durations']['shield_spell']['expires_on'] == 'turn_start'
            assert current['condition_durations']['shield_spell']['applied_turn_token'] == turn_token(combat)

    if expired:
        idle = AsyncMock(return_value={'action_type': 'end_turn', 'reason': 'fixture no-op', '_planned': True})
        monkeypatch.setattr('services.ai_combat_agent.get_ai_decision', idle)
        await request(client, 'sweep-shield-end-player', url + '/end-turn', host, await combat_turn_intent(session.id))
        await snapshot(db_session, session, combat, hero)
        assert combat.turn_order[combat.current_turn_index]['character_id'] == 'target'
        assert 'shield_spell' in enemies_by_id(session)['second']['conditions']
        for current_actor in ('target', 'second', 'outside'):
            assert combat.turn_order[combat.current_turn_index]['character_id'] == current_actor
            await request(client, 'sweep-shield-end-enemy', url + '/ai-turn', host,
                {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)})
            await snapshot(db_session, session, combat, hero)
            assert 'shield_spell' not in enemies_by_id(session)['second']['conditions']
        assert combat.turn_order[combat.current_turn_index]['character_id'] == hero.id and idle.await_count == 3
        assert not get_turn_state(combat, 'second').get('reaction_used') and rolls == [(20, 12)]
        assert await request(client, 'sweep-shield-historical-cast-replay', url + '/attack-roll', host, first_attack) == first
        second_attack = {**second_attack, 'expected_turn_token': turn_token(combat)}

    opening = await request(client, 'sweep-shield-original-primary-attack', url + '/attack-roll', host, second_attack)
    assert opening['hit'] and opening['pending_maneuver'] and opening['attack_total'] == second_d20 + 6
    command = choose(hero, combat, opening, 'sweeping_attack', 'second')
    selected = await request(client, 'sweep-shield-select-secondary', url + '/reaction', host, command)
    assert await request(client, 'sweep-shield-replay-selection', url + '/reaction', host, command) == selected
    damage = {'pending_attack_id': opening['pending_attack_id']}
    final = await request(client, 'sweep-shield-original-damage', url + '/damage-roll', host, damage)
    end = await snapshot(db_session, session, combat, hero)
    assert final['total_damage'] == 9 and final['damage_rolls'] == [6]
    sweep = final['sweeping_attack']
    assert sweep['attack_total'] == opening['attack_total'] and sweep['damage_roll']['rolls'] == [5]
    current = enemies_by_id(session)
    assert current['target']['hp_current'] == 91 and current['outside']['hp_current'] == 20
    hp = 6 if mode == 'empty-slot' else 20 if mode in {'shield-block', 'immune-zero'} else 15
    effective_ac = 20 if shield_paid and not expired else 15
    damage_applied = 0 if mode in {'shield-block', 'immune-zero'} else 5
    assert (sweep['target_ac'], sweep['hit'], sweep['total_damage'], current['second']['hp_current']) == (
        effective_ac, mode != 'shield-block', damage_applied, hp), (
        'Sweeping Attack ignored the NPC Shield still active from the first attack.',
        mode, sweep['target_ac'], sweep['hit'], sweep['total_damage'], current['second']['hp_current'], rolls)
    assert sweep['damage_before_resistance'] == (0 if mode == 'shield-block' else 5)
    assert not read_gameplay_state(session).adjudication.instant_counter_windows
    assert not final.get('pending_counterspell') and not sweep.get('enemy_absorption')
    assert current['second']['spell_slots'] == {'1st': remaining_slots}
    assert bool(get_turn_state(combat, 'second').get('reaction_used')) is (shield_paid and not expired)
    assert ('shield_spell' in current['second']['conditions']) is (shield_paid and not expired)
    assert hero.class_resources['superiority_dice_remaining'] == 2
    expected_rolls = ([*( [(20, 12)] if starts_with_shield else []),
        *([(8, 6)] if mode == 'empty-slot' else []), (20, second_d20), (8, 6), (8, 5)])
    assert await request(client, 'sweep-shield-damage-exact-replay', url + '/damage-roll', host, damage) == final
    assert await request(client, 'sweep-shield-adjudicated-attack-replay', url + '/attack-roll', host, second_attack) == selected
    assert await snapshot(db_session, session, combat, hero) == end and rolls == expected_rolls
