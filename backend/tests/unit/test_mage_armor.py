from types import SimpleNamespace

import pytest

from services.dnd_rules import calc_derived, get_effective_derived
from services.mage_armor_service import apply_mage_armor, end_mage_armor_on_equipment_change
from services.character_rest_service import advance_character_time


def character(cls='Fighter', *, con=14, wis=14, shield=False, subclass=None):
    scores = dict(str=12, dex=16, con=con, wis=wis, int=14, cha=12)
    equipment = {'armor': [{'name': 'Chain Mail', 'equipped': False}],
                 'shield': {'name': 'Shield', 'equipped': shield}}
    return SimpleNamespace(id='hero', name='Hero', char_class=cls, level=5, subclass=subclass,
        fighting_style=None, ability_scores=scores, equipment=equipment,
        derived=calc_derived(cls, 5, scores, subclass, equipment=equipment),
        hp_current=25, class_resources={}, conditions=[], condition_durations={})


@pytest.mark.parametrize('cls,con,wis,shield,expected', [
    ('Fighter', 14, 14, False, 16), ('Fighter', 14, 14, True, 18),
    ('Barbarian', 20, 14, False, 18), ('Barbarian', 20, 14, True, 20),
    ('Monk', 14, 20, False, 18), ('Monk', 14, 20, True, 18),
    ('Barbarian', 12, 14, False, 16), ('Monk', 14, 12, False, 16)])
def test_alternative_base_ac_does_not_stack_with_unarmored_defense(cls, con, wis, shield, expected):
    hero = character(cls, con=con, wis=wis, shield=shield)
    baseline = dict(hero.derived)
    apply_mage_armor(hero, 'caster')
    assert get_effective_derived(hero)['ac'] == expected
    assert get_effective_derived(hero)['ac'] == expected
    assert hero.derived == baseline


def test_dex_changes_and_recorded_ac_additions_apply_to_both_formulas():
    hero = character()
    hero.derived = {**hero.derived, 'ac': hero.derived['ac'] + 1}
    apply_mage_armor(hero, 'caster')
    assert get_effective_derived(hero)['ac'] == 17
    hero.derived = {**hero.derived, 'ability_modifiers': {**hero.derived['ability_modifiers'], 'dex': 4}}
    assert get_effective_derived(hero)['ac'] == 18


def test_recast_replaces_source_and_duration_without_stacking_and_time_expires():
    hero = character()
    apply_mage_armor(hero, 'caster')
    advance_character_time(hero, 60)
    assert hero.condition_durations['mage_armor']['duration_rounds'] == 4200
    apply_mage_armor(hero, 'second')
    assert hero.conditions.count('mage_armor') == 1
    assert hero.condition_durations['mage_armor']['source_id'] == 'second'
    assert get_effective_derived(hero)['ac'] == 16
    advance_character_time(hero, 479)
    assert get_effective_derived(hero)['ac'] == 16
    advance_character_time(hero, 1)
    assert 'mage_armor' not in hero.conditions
    assert 'mage_armor' not in hero.condition_durations
    assert get_effective_derived(hero)['ac'] == 13


def test_donning_armor_ends_effect_permanently_but_shield_does_not():
    hero = character(shield=True)
    apply_mage_armor(hero, 'caster')
    assert not end_mage_armor_on_equipment_change(hero)
    hero.equipment['armor'][0]['equipped'] = True
    assert end_mage_armor_on_equipment_change(hero)
    hero.equipment['armor'][0]['equipped'] = False
    assert get_effective_derived(hero)['ac'] == 15


def test_draconic_resilience_ignores_carried_armor_and_does_not_stack():
    hero = character('Sorcerer', subclass='Draconic Bloodline')
    apply_mage_armor(hero, 'caster')
    assert get_effective_derived(hero)['ac'] == 16


def test_wild_shape_uses_beast_dex_and_no_merged_shield_bonus():
    hero = character('Druid', shield=True)
    apply_mage_armor(hero, 'caster')
    hero.class_resources = {'wild_shape_active': 'Black Bear', 'wild_shape_hp': 19, 'wild_shape_rounds': 10}
    assert get_effective_derived(hero)['ac'] == 13


def test_returning_to_armor_ends_effect_and_cannot_revive_by_undressing():
    from services.wild_shape_service import end_form
    hero = character('Druid')
    hero.equipment['armor'][0]['equipped'] = True
    hero.class_resources = {'wild_shape_active': 'Black Bear', 'wild_shape_hp': 19}
    apply_mage_armor(hero, 'caster')
    assert get_effective_derived(hero)['ac'] == 13
    end_form(hero)
    hero.equipment['armor'][0]['equipped'] = False
    assert 'mage_armor' not in hero.conditions


@pytest.mark.parametrize('blocked', [None, 'armor', 'active', 'far', 'plane', 'enemy', 'materials'])
def test_ai_only_offers_useful_legal_party_buff(blocked):
    from copy import deepcopy
    from services.combat_ai_options import build_decision_options
    hero = vars(character('Wizard'))
    hero['equipment']['gear'] = ['Component Pouch']
    if blocked == 'materials':
        hero['equipment']['gear'] = []
    hero.update(known_spells=['魔法护甲'], prepared_spells=['魔法护甲'], spell_slots={'1st': 2})
    if blocked == 'armor':
        hero['equipment']['armor'][0]['equipped'] = True
    if blocked == 'active':
        apply_mage_armor(hero, 'hero')
    ally = deepcopy(hero)
    ally['id'] = 'ally'
    if blocked == 'plane':
        ally['class_resources'] = {'current_plane': 'ethereal'}
    before = deepcopy(hero)
    options = build_decision_options(actor=hero, actor_is_enemy=blocked == 'enemy',
        all_characters=[ally], all_enemies=[], positions={'hero': {'x': 1, 'y': 1},
        'ally': {'x': 5 if blocked == 'far' else 2, 'y': 1}})
    assert any(o.get('action_name') == '魔法护甲' for o in options) is (blocked is None)
    assert hero == before


def test_equipped_armor_selection_and_defense_use_actual_item():
    hero = character()
    hero.equipment['armor'].append({'name': 'Leather', 'equipped': True})
    stats = calc_derived('Fighter', 5, hero.ability_scores, fighting_style='Defense', equipment=hero.equipment)
    assert stats['ac'] == 15
    hero.equipment['armor'][1]['equipped'] = False
    stats = calc_derived('Fighter', 5, hero.ability_scores, fighting_style='Defense', equipment=hero.equipment)
    assert stats['ac'] == 13


def test_mage_armor_changes_hits_and_stacks_with_shield_spell_once():
    from services.dnd_rules import roll_attack
    hero = character(shield=True)
    def attack():
        return roll_attack({'derived': {'attack_bonus': 0}},
            {'derived': get_effective_derived(hero), 'conditions': hero.conditions},
            d20_roller=lambda _: {'rolls': [17], 'total': 17})
    assert attack()['hit']
    apply_mage_armor(hero, 'caster')
    assert not attack()['hit']
    hero.conditions = [*hero.conditions, 'shield_spell']
    assert attack()['target_ac'] == 23
