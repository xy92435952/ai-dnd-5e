"""Native delegated multiattack boundaries for enemy Shield and paid hit effects."""
from copy import deepcopy

import pytest

from services.character_control_service import is_ai_controlled, set_character_control
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_service import enemy_shield_payment_choice
from services.spell_component_service import session_component_others
from tests.integration.test_ai_battle_master import battle, maneuver_battle, setup_ai, trip_battle  # noqa: F401
from tests.integration.test_weapon_shield_counterspell_186 import recorded_dice  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('second_d20', [12, 20], ids=['same-roll', 'natural-twenty'])
async def test_allied_shield_affects_remaining_attack_without_spending_hit_maneuver_early(
    client, db_session, maneuver_battle, recorded_dice, monkeypatch, second_d20,
):
    session, combat, hero, actor, host, _, _ = maneuver_battle
    url, intent, planner = await setup_ai(db_session, maneuver_battle, monkeypatch, 'trip', level=5)
    intent['combat_id'] = str(combat.id)
    set_character_control(session, actor, user_id=session.user_id)
    await db_session.commit()
    delegated = await client.post(f'/game/sessions/{session.id}/characters/{actor.id}/controller',
        headers=host, json={'kind': 'ai', 'policy': 'assist'})
    assert delegated.status_code == 200 and delegated.json()['controller']['kind'] == 'ai', delegated.text
    await db_session.refresh(session)
    assert is_ai_controlled(session, actor)

    hero.known_spells = hero.prepared_spells = []
    actor.known_spells = actor.prepared_spells = []
    actor.equipment = {'weapons': [{'name': 'Longsword', 'equipped': True}]}
    actor.fighting_style = 'Defense'
    enemies = deepcopy(session.game_state['enemies'])
    enemy, = enemies
    enemy.update(char_class='Wizard', level=5, known_spells=['Shield'], prepared_spells=['Shield'],
        spell_slots={'1st': 1}, equipment={}, conditions=['guiding_bolt'], class_resources={})
    enemy['derived']['ac'] = 15
    session.game_state = {**session.game_state, 'enemies': enemies}
    save_turn_state(combat, 'target', {**get_turn_state(combat, 'target'), 'reaction_used': False})
    await db_session.commit()

    others = await session_component_others(db_session, session)
    assert enemy_shield_payment_choice(session, combat, enemy,
        {'d20': 12, 'attack_total': 18, 'target_ac': 15, 'hit': True}, component_others=others) == ('1st', 1)
    assert enemy_shield_payment_choice(session, combat, enemy,
        {'d20': 20, 'attack_total': 26, 'target_ac': 15, 'hit': True}, component_others=others) is None

    dice, rolls = recorded_dice
    dice(d20=[12, 11, second_d20, 1], damage=[6])
    response = await client.post(url + '/ai-turn', headers=host, json=intent)
    assert response.status_code == 200, response.text
    result = response.json()
    for row in (session, combat, actor):
        await db_session.refresh(row)
    enemy, = session.game_state['enemies']
    first = result['attack_result']
    assert first['d20'] == 12 and first['attack_total'] == 18 and first['advantage']
    assert 'guiding_bolt' not in enemy['conditions']
    assert planner.await_count == 1 and not result.get('pending_counterspell')
    assert (first['target_ac'], first['hit'], enemy['spell_slots'], 'shield_spell' in enemy['conditions']) == (
        20, False, {'1st': 0}, True)
    assert get_turn_state(combat, 'target')['reaction_used']
    assert enemy['condition_durations']['shield_spell']['expires_on'] == 'turn_start'

    attack_rolls = [value for faces, value in rolls if faces == 20]
    assert attack_rolls[:3] == [12, 11, second_d20]
    if second_d20 == 20:
        maneuver, = result['maneuver_results']
        assert maneuver['name'] == 'trip' and maneuver['attack_index'] == 1
        assert actor.class_resources['superiority_dice_remaining'] == 2
        assert result['damage'] > 0 and enemy['hp_current'] == 100 - result['damage']
        assert attack_rolls[3:] == [1]
    else:
        assert result['damage'] == 0 and enemy['hp_current'] == 100
        assert not result['maneuver_results'] and actor.class_resources['superiority_dice_remaining'] == 3
        assert attack_rolls == [12, 11, 12]

    retry = await client.post(url + '/ai-turn', headers=host, json=intent)
    assert retry.status_code == 200 and retry.json() == result
