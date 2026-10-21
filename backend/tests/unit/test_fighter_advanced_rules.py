from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.dnd_rules import calc_derived, get_effective_derived, roll_skill_check
from services.dnd_subclass_effects import refresh_subclass_derived
from services.combat_death_save_service import record_turn_start
from services.combat_attack_roll_service import consume_attack_turn_state, validate_attack_turn_state
from services.combat_turn_state_service import get_turn_state, save_turn_state, reset_turn_state
from services.subclass_choice_service import resolve_choices, SubclassChoiceError

SCORES = dict(str=16, dex=14, con=14, int=12, wis=10, cha=10)


@pytest.fixture(autouse=True)
def json_tracking(monkeypatch):
    monkeypatch.setattr('services.combat_turn_state_service.flag_modified', lambda *_: None)


def fighter(level=18, **overrides):
    return SimpleNamespace(**{'id': 'fighter', 'char_class': 'Fighter', 'subclass': 'Champion',
        'level': level, 'derived': calc_derived('Fighter', level, SCORES, 'Champion'),
        'fighting_style': None, 'class_resources': {}, 'conditions': [], 'condition_durations': {},
        'hp_current': 30, 'death_saves': {}, 'equipment': {}, **overrides})


@pytest.mark.parametrize('level,bonus', [(6, 0), (7, 2), (9, 2), (13, 3), (17, 3)])
def test_athlete_is_rounded_half_proficiency_not_a_minimum_roll(level, bonus):
    char = vars(fighter(level))
    check = roll_skill_check(char, 'str', 10, d20_roller=lambda _: {'rolls': [1], 'total': 1})
    assert check['modifier'] == 3 + bonus
    assert check['total'] == 4 + bonus < 10
    assert char['derived']['initiative'] == 2 + bonus
    char['proficient_skills'] = ['Athletics']
    check = roll_skill_check(char, 'Athletics', 10, d20_roller=lambda _: {'rolls': [1], 'total': 1})
    assert check['remarkable_athlete_bonus'] == 0
    assert check['modifier'] == 3 + char['derived']['proficiency_bonus']
    check = roll_skill_check(char, 'int', 10, d20_roller=lambda _: {'rolls': [1], 'total': 1})
    assert check['modifier'] == 1


def test_cached_initiative_refresh_never_accumulates_bonus_or_changes_hp():
    char = fighter(7, derived={'hp_max': 73, 'initiative': 7, 'ability_modifiers': {'dex': 2}, 'proficiency_bonus': 3})
    first = get_effective_derived(char)
    assert first['initiative'] == 9 and first['hp_max'] == 73
    char.derived = first
    assert get_effective_derived(char)['initiative'] == 9
    char.level = 6
    assert get_effective_derived(char)['initiative'] == 7


def test_second_style_is_distinct_and_combines_both_effects():
    with pytest.raises(SubclassChoiceError, match='相同'):
        resolve_choices('Fighter', 'Champion', 10, {'additional_fighting_style': 'Archery'}, fighting_style='Archery')
    with pytest.raises(SubclassChoiceError, match='尚未解锁'):
        resolve_choices('Fighter', 'Champion', 9, {'additional_fighting_style': 'Defense'})
    choices = resolve_choices('Fighter', 'Champion', 10, fighting_style='Archery')
    assert choices['additional_fighting_style'] == 'Defense'
    equipment = {'armor': [{'name': 'Chain Mail'}]}
    derived = calc_derived('Fighter', 10, SCORES, 'Champion', fighting_style='Archery', equipment=equipment, feature_choices=choices)
    assert derived['ac'] == 17
    assert derived['ranged_attack_bonus'] == 8  # DEX 2 + proficiency 4 + Archery 2
    char = fighter(10, fighting_style='Archery', derived=derived, equipment=equipment, class_resources={'feature_choices': choices})
    assert get_effective_derived(char)['ac'] == 17
    assert get_effective_derived(char)['ranged_attack_bonus'] == 8
    unarmored = calc_derived('Fighter', 10, SCORES, 'Champion', fighting_style='Archery', feature_choices=choices)
    base = calc_derived('Fighter', 10, SCORES, 'Battle Master', fighting_style='Archery')
    assert unarmored['ac'] == base['ac']


def test_second_style_refresh_adds_only_missing_style_contribution():
    char = fighter(10, fighting_style='Dueling', equipment={'armor': [{'name': 'Chain Mail'}]},
        derived={'hp_max': 73, 'ac': 18, 'ranged_attack_bonus': 6, 'style_effects': {'melee_damage_bonus': 2}},
        class_resources={'feature_choices': {'additional_fighting_style': 'Defense'}})
    first = refresh_subclass_derived(char, char.derived)
    assert first['ac'] == 19 and first['melee_damage_bonus'] == 2 and first['hp_max'] == 73
    assert refresh_subclass_derived(char, first)['ac'] == 19


@pytest.mark.parametrize('level,hp,expected', [(17, 30, 30), (18, 50, 57), (18, 51, 51), (18, 0, 0), (18, 1, 8)])
def test_survivor_threshold_and_turn_identity(level, hp, expected):
    char = fighter(level, hp_current=hp, derived={'hp_max': 100, 'ability_modifiers': {'con': 2}})
    combat = SimpleNamespace(round_number=1, current_turn_index=0, turn_order=[{'character_id': char.id}], turn_states={})
    record_turn_start(combat, char)
    assert char.hp_current == expected
    record_turn_start(combat, char)
    assert char.hp_current == expected  # GET/continuation/reconnect cannot heal twice.
    reset_turn_state(combat, char.id)
    record_turn_start(combat, char)
    assert char.hp_current == expected  # Same token is retained through reset.


def test_survivor_uses_effective_half_hp_and_heals_again_on_new_turn():
    char = fighter(hp_current=25, derived={'hp_max': 100, 'ability_modifiers': {'con': 2}},
                   conditions=['exhaustion'], condition_durations={'exhaustion_level': 4})
    combat = SimpleNamespace(round_number=1, current_turn_index=0, turn_order=[{'character_id': char.id}], turn_states={})
    record_turn_start(combat, char)
    assert char.hp_current == 32
    char.hp_current = 10
    combat.round_number = 2
    reset_turn_state(combat, char.id)
    record_turn_start(combat, char)
    assert char.hp_current == 17


def test_queued_surge_waits_for_last_attack_damage_then_grants_one_whole_action():
    combat = SimpleNamespace(turn_states={})
    state = {'attacks_made': 1, 'attacks_max': 2, 'additional_actions_remaining': 1, 'action_used': False}
    consume_attack_turn_state(state, max_attacks=2, is_offhand=False, pending_attack={'hit': True})
    save_turn_state(combat, 'fighter', state)
    assert state['action_used'] and state['additional_actions_remaining'] == 1
    assert state['attacks_made'] == 2
    restored = get_turn_state(combat, 'fighter')
    restored.pop('pending_attack')
    save_turn_state(combat, 'fighter', restored)
    assert not restored['action_used'] and restored['additional_actions_remaining'] == 0
    assert restored['attacks_made'] == 0 and restored['attacks_previous_actions'] == 2
    validate_attack_turn_state(restored, max_attacks=2, is_offhand=True)
    save_turn_state(combat, 'fighter', restored)
    assert restored['attacks_previous_actions'] == 2
    for _ in range(2):
        consume_attack_turn_state(restored, max_attacks=2, is_offhand=False, pending_attack={'hit': False})
        save_turn_state(combat, 'fighter', restored)
    assert restored['action_used'] and restored['attacks_made'] == 2
    reset_turn_state(combat, 'fighter', attacks_max=2)
    assert get_turn_state(combat, 'fighter')['attacks_previous_actions'] == 0


@pytest.mark.parametrize('pending', ['pending_spell', 'pending_smite'])
def test_queued_action_cannot_bypass_unfinished_choices(pending):
    combat = SimpleNamespace(turn_states={})
    state = {'action_used': True, 'additional_actions_remaining': 1, pending: {'id': 'choice'}}
    save_turn_state(combat, 'fighter', state)
    assert state['action_used'] and state['additional_actions_remaining'] == 1
    saved = deepcopy(combat.turn_states)
    state.pop(pending)
    assert combat.turn_states == saved  # Editing a local state cannot silently mutate JSON.
    save_turn_state(combat, 'fighter', state)
    assert not state['action_used'] and state['additional_actions_remaining'] == 0
