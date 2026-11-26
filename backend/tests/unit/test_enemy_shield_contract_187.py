from copy import deepcopy

import pytest
from fastapi import HTTPException

from models import CombatState, Session
from services.combat_condition_duration_service import tick_enemy_conditions
from services.enemy_shield_service import (
    apply_enemy_shield, enemy_shield_payment_choice, expire_enemy_shield_at_turn_start, pay_enemy_shield,
)
from services.game_combat_setup_service import build_enemy_from_module


HIT = {'d20': 10, 'attack_total': 17, 'target_ac': 15, 'hit': True}


@pytest.fixture
def battle():
    enemy = {'id': 'wizard', 'name': 'Wizard', 'char_class': 'Wizard', 'is_player': False,
        'hp_current': 30, 'equipment': {}, 'class_resources': {}, 'conditions': [],
        'known_spells': ['Shield'], 'prepared_spells': ['5e_2014:spell:shield'], 'spell_slots': {'1st': 1, '2nd': 1}}
    session = Session(id='s', combat_active=True, game_state={'enemies': [enemy], 'flag': 'keeper'})
    combat = CombatState(id='battle', session_id='s', current_turn_index=0, round_number=1,
        turn_order=[{'character_id': 'wizard', 'is_enemy': True}, {'character_id': 'hero'}], turn_states={})
    return session, combat, enemy


def test_apply_on_own_turn_preserves_shield_through_end_tick_until_next_own_start(battle):
    session, combat, enemy = battle
    choice = enemy_shield_payment_choice(session, combat, enemy, HIT)
    assert choice == ('1st', 1)
    assert pay_enemy_shield(session, combat, enemy, choice) == {'slot_used': '1st', 'slot_level': 1}
    assert combat.turn_states['wizard']['reaction_used']
    assert combat.turn_states['wizard']['own_turn_reaction_spell_cast']
    assert enemy['spell_slots'] == {'1st': 0, '2nd': 1} and enemy['conditions'] == []
    apply_enemy_shield(session, combat, enemy, 1)
    live = session.game_state['enemies'][0]
    assert live['condition_durations']['shield_spell'] == {
        'rounds': 1, 'expires_on': 'turn_start', 'applied_turn_token': '1:0:wizard', 'spell_level': 1}
    expire_enemy_shield_at_turn_start(session, combat, 'wizard')
    assert 'shield_spell' in session.game_state['enemies'][0]['conditions']
    assert tick_enemy_conditions(live) == [] and live['condition_durations']['shield_spell']['rounds'] == 1
    combat.current_turn_index = 1
    expire_enemy_shield_at_turn_start(session, combat, 'wizard')
    assert 'shield_spell' in session.game_state['enemies'][0]['conditions']
    combat.round_number, combat.current_turn_index = 2, 0
    expire_enemy_shield_at_turn_start(session, combat, 'wizard')
    live = session.game_state['enemies'][0]
    assert live['conditions'] == [] and live['condition_durations'] == {}
    assert live['spell_slots'] == {'1st': 0, '2nd': 1} and session.game_state['flag'] == 'keeper'


@pytest.mark.parametrize('updates', [
    {'prepared_spells': []}, {'conditions': ['silenced']},
    {'equipment': {'weapons': [{'name': 'Dagger', 'equipped': True}], 'shield': {'name': 'Shield'}}},
    {'conditions': ['shield_spell']}, {'hp_current': 0}, {'spell_slots': {'1st': True, '2nd': 0}},
])
def test_authoritative_row_controls_offer_and_payment_even_if_caller_has_old_copy(battle, updates):
    session, combat, enemy = battle
    old = deepcopy(enemy)
    enemy.update(updates)
    original = deepcopy(session.game_state)
    assert enemy_shield_payment_choice(session, combat, old, HIT) is None
    with pytest.raises(HTTPException) as denied:
        pay_enemy_shield(session, combat, old, ('1st', 1))
    assert denied.value.status_code == 409 and session.game_state == original and combat.turn_states == {}


@pytest.mark.parametrize('roll', [
    {**HIT, 'd20': 20, 'is_crit': True}, {**HIT, 'selected_d20': 20}, {**HIT, 'is_crit': True},
    {**HIT, 'attack_total': 20}, {**HIT, 'hit': False},
])
def test_forecast_preserves_unblockable_and_missed_attacks(battle, roll):
    session, combat, enemy = battle
    assert enemy_shield_payment_choice(session, combat, enemy, roll) is None
    assert enemy['spell_slots'] == {'1st': 1, '2nd': 1} and combat.turn_states == {}


def test_forced_crit_keeps_distinction_from_natural_and_own_bonus_spell_blocks_cast(battle):
    session, combat, enemy = battle
    roll = {**HIT, 'is_crit': True, 'forced_crit': 'paralyzed'}
    assert enemy_shield_payment_choice(session, combat, enemy, roll) == ('1st', 1)
    combat.turn_states = {'wizard': {'bonus_spell_cast': True}}
    assert enemy_shield_payment_choice(session, combat, enemy, roll) is None


def test_authored_preparation_and_generic_known_stat_blocks_keep_their_distinction(battle):
    session, combat, _ = battle
    common = {'name': 'Mage', 'known_spells': ['Shield'], 'spell_slots': {'2nd': 1}}
    prepared = build_enemy_from_module({**common, 'char_class': 'Wizard'}, authored_physical=True)
    legacy = build_enemy_from_module(common)
    session.game_state = {'enemies': [prepared, legacy]}
    combat.turn_order = [{'character_id': legacy['id']}, {'character_id': prepared['id']}]
    assert prepared['char_class'] == 'Wizard' and prepared['prepared_spells'] == []
    assert enemy_shield_payment_choice(session, combat, prepared, HIT) is None
    assert enemy_shield_payment_choice(session, combat, legacy, HIT) == ('2nd', 2)
