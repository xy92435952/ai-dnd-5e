"""Explicit Absorb Elements choices preserve the selected slot and typed preview."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from services.combat_reaction_service import choose_absorb_elements_slot
from services.combat_reaction_prompt_service import build_reaction_prompt


@pytest.mark.parametrize('level,key', [(1, '1st'), (3, '3rd'), (9, '9th')])
def test_explicit_absorb_slot_is_used_even_with_lower_slots_available(level, key):
    slots = {'1st': 2, '3rd': 1, '9th': 1}
    before = deepcopy(slots)
    assert choose_absorb_elements_slot(slots, slot_level=level) == (key, level)
    assert slots == before


@pytest.mark.parametrize('level', [True, False, 3.0, '3', 0, -1, 10])
def test_invalid_explicit_absorb_slot_never_coerces_or_falls_back(level):
    slots = {'1st': 2, '3rd': 1, '9th': 1}
    assert choose_absorb_elements_slot(slots, slot_level=level) is None
    assert slots == {'1st': 2, '3rd': 1, '9th': 1}


def test_unavailable_explicit_absorb_slot_does_not_use_another_level():
    slots = {'1st': 2, '3rd': 0, '4th': 1}
    assert choose_absorb_elements_slot(slots, slot_level=3) is None
    assert choose_absorb_elements_slot(slots, slot_level=2) is None
    assert slots == {'1st': 2, '3rd': 0, '4th': 1}


def test_omitted_absorb_slot_preserves_legacy_lowest_available():
    slots = {'1st': 0, '3rd': 1, '9th': 1}
    assert choose_absorb_elements_slot(slots) == ('3rd', 3)
    assert choose_absorb_elements_slot(slots, slot_level=None) == ('3rd', 3)
    assert choose_absorb_elements_slot({'1st': 0}) is None


def actor_and_pending(slots):
    actor = SimpleNamespace(id='ward', name='Ward', char_class='Wizard', level=17,
        derived={'ac': 12}, hp_current=30, conditions=[], condition_durations={},
        equipment={}, feats=[], class_resources={}, known_spells=['Absorb Elements'],
        prepared_spells=['Absorb Elements'], spell_slots=slots)
    pending = {'trigger': 'incoming_attack', 'pending_reaction_id': 'original-hit',
        'resolution_stage': 'before_damage', 'damage_basis': 'raw_v1',
        'hit_confirmed': True, 'is_attack': False, 'damage_rolled': True,
        'target_hp_before_damage': 30, 'target_conditions_before_damage': [],
        'incoming_damage': 13, 'area_plan': {'private_sentinel': 'DO_NOT_PUBLISH'},
        'events': [{'hit': True, 'damage': 13, 'damage_type': 'cold',
            'damage_components': [{'damage_type': 'bludgeoning', 'damage': 5},
                                  {'damage_type': 'cold', 'damage': 8}]}]}
    return actor, {'pending_attack_reaction': pending}


@pytest.mark.parametrize('slots,levels', [({'1st': 1}, [1]),
    ({'1st': 2, '2nd': 0, '3rd': 1, '9th': 1}, [1, 3, 9])])
def test_public_absorb_choices_expose_each_slot_cost_rider_and_same_typed_prevention(slots, levels):
    actor, turn = actor_and_pending(slots)
    original = deepcopy((vars(actor), turn))
    can_react, offered, prompt = build_reaction_prompt(actor, turn, actor.id, 'Mage', 'mage',
        13, SimpleNamespace(attack_roll={}))
    assert can_react and offered
    choices = [x for x in prompt['available_reactions'] if x['type'] == 'absorb_elements']
    assert [x.get('spell_slot_level') for x in choices] == levels
    for choice, level in zip(choices, levels):
        assert choice['slot_level_number'] == level
        assert choice['extra_damage_dice'] == f'{level}d6'
        assert choice['slots_remaining'] == slots[choice['slot_level']]
        assert str(level) in choice['cost'] and f'{level}d6' in choice['effect']
        assert choice['damage_type'] == 'cold'
        assert choice['damage_prevented'] == 4 and choice['damage_after_reaction'] == 9
    assert [x.get('spell_slot_level') for x in prompt['options']] == levels
    assert all(option['label'] == choice['name'] and option['absorb_elements_damage_type'] == 'cold'
        for option, choice in zip(prompt['options'], choices))
    assert prompt['pending_reaction_id'] == 'original-hit'
    assert 'DO_NOT_PUBLISH' not in json.dumps(prompt)
    assert (vars(actor), turn) == original


@pytest.mark.parametrize('blocked', ['reaction_used', 'occupied_hands'])
def test_more_slot_choices_do_not_bypass_original_reaction_or_component_gate(blocked):
    actor, turn = actor_and_pending({'1st': 1, '3rd': 1})
    if blocked == 'reaction_used':
        turn['reaction_used'] = True
    else:
        actor.equipment = {'gear': [{'name': 'Torch', 'held': True},
                                    {'name': 'Rope', 'held': True}]}
    _, offered, prompt = build_reaction_prompt(actor, turn, actor.id, 'Mage', 'mage',
        13, SimpleNamespace(attack_roll={}))
    assert offered is False and prompt is None
    assert actor.spell_slots == {'1st': 1, '3rd': 1}


@pytest.mark.parametrize('raw_v1', [False, True])
def test_absorb_control_label_distinguishes_resistance_expiry_from_next_turn_melee(raw_v1):
    actor, turn = actor_and_pending({'3rd': 1})
    if not raw_v1:
        turn['pending_attack_reaction'].pop('damage_basis')
    _, offered, prompt = build_reaction_prompt(actor, turn, actor.id, 'Mage', 'mage',
        13, SimpleNamespace(attack_roll={}))
    assert offered
    choice = prompt['available_reactions'][0]
    assert choice['name'] == '吸收元素 · 3环'
    assert '寒冷抗性持续到你的下回合开始' in choice['effect']
    assert '下回合首次近战命中附加 3d6 寒冷伤害' in choice['effect']
    assert ('本次伤害合计 13 → 9' if raw_v1 else '本次寒冷伤害 13 → 6') in choice['effect']
    assert 'next melee hit' not in choice['effect']
    assert prompt['options'][0]['label'] == choice['name']
    assert prompt['options'][0]['absorb_elements_damage_type'] == 'cold'
    assert prompt['options'][0]['spell_slot_level'] == 3
