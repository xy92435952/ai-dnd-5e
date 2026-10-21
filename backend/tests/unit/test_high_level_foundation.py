from copy import deepcopy
from types import SimpleNamespace
import pytest

from services.dnd_rules import calc_derived, get_effective_derived, get_class_resource_defaults
from services.character_leveling_service import build_level_up_update
from services.character_rest_resources import restore_short_rest_class_resources
from services.subclass_choice_service import resolve_choices, SubclassChoiceError, preserve_learned_resources

SCORES = dict(str=14, dex=14, con=14, int=18, wis=14, cha=14)


def test_base_class_resources_do_not_require_a_subclass_selection():
    for level, die in [(1, 'd6'), (5, 'd8'), (10, 'd10'), (15, 'd12')]:
        derived = calc_derived('Bard', level, SCORES)
        assert derived['subclass_effects']['inspiration_die'] == die
    assert calc_derived('Monk', 2, SCORES)['subclass_effects']['ki_max'] == 2
    assert not calc_derived('Monk', 2, SCORES, 'Shadow')['subclass_effects'].get('shadow_step')


@pytest.mark.parametrize('cls,subclass', [('Fighter', 'Eldritch Knight'), ('Rogue', 'Arcane Trickster')])
@pytest.mark.parametrize('level,slots', [(2, {}), (3, {'1st': 2}), (4, {'1st': 3}),
    (7, {'1st': 4, '2nd': 2}), (13, {'1st': 4, '2nd': 3, '3rd': 2}),
    (19, {'1st': 4, '2nd': 3, '3rd': 3, '4th': 1}), (20, {'1st': 4, '2nd': 3, '3rd': 3, '4th': 1})])
def test_third_caster_slots_use_actual_class_table(cls, subclass, level, slots):
    derived = calc_derived(cls, level, SCORES, subclass)
    assert derived['spell_slots_max'] == slots
    if level >= 3:
        assert derived['spell_save_dc'] == 8 + derived['proficiency_bonus'] + 4
        assert derived['spell_ability'] == 'int'
        assert derived['caster_type'] == 'third'


def test_old_cached_flags_do_not_bypass_feature_level_and_do_not_rewrite_hp():
    char = SimpleNamespace(char_class='Paladin', subclass='Devotion', level=3,
        derived={'hp_max': 57, 'subclass_effects': {'aura_of_devotion': True}}, class_resources={})
    before = deepcopy(char.derived)
    assert not get_effective_derived(char)['subclass_effects'].get('aura_of_devotion')
    assert get_effective_derived(char)['hp_max'] == 57
    assert char.derived == before


def test_level_seventeen_grants_only_new_surge_charge_and_rest_restores_two():
    old = calc_derived('Fighter', 16, SCORES, 'Champion')
    result = build_level_up_update(char_class='Fighter', level=16, ability_scores=SCORES,
        derived=old, hp_current=old['hp_max'], spell_slots={}, use_average_hp=True,
        subclass='Champion', class_resources={'action_surge_used': True})
    assert result['class_resources']['action_surge_remaining'] == 1
    player = SimpleNamespace(char_class='Fighter', level=17, subclass='Champion',
        derived=result['derived'], spell_slots={})
    restore_short_rest_class_resources(player, result['class_resources'])
    assert result['class_resources']['action_surge_remaining'] == 2


def test_natural_recovery_cannot_recharge_on_every_short_rest():
    player = SimpleNamespace(char_class='Druid', level=6, subclass='Land',
        derived=calc_derived('Druid', 6, SCORES, 'Land'), spell_slots={'1st': 0, '2nd': 0, '3rd': 0}, class_resources={})
    resources = {}
    _, first = restore_short_rest_class_resources(player, resources)
    assert first == {'3rd': 1}
    player.spell_slots['3rd'] = 0
    _, second = restore_short_rest_class_resources(player, resources)
    assert second == {} and player.spell_slots['3rd'] == 0


def test_choices_cannot_unlock_early_cross_class_or_respec_through_leveling():
    existing = resolve_choices('Ranger', 'Hunter', 3, {'hunter_prey': 'horde_breaker'})
    assert existing == {'hunter_prey': 'horde_breaker'}
    for request in ({'hunter_defense': 'steel_will'}, {'spell_dc': '99'}):
        with pytest.raises(SubclassChoiceError):
            resolve_choices('Ranger', 'Hunter', 3, request)
    with pytest.raises(SubclassChoiceError):
        resolve_choices('Ranger', 'Hunter', 4, {'hunter_prey': 'colossus_slayer'}, existing=existing, old_level=3)
    with pytest.raises(SubclassChoiceError):
        resolve_choices('Fighter', 'Champion', 20, existing)


def test_long_rest_preserves_selections_without_preserving_expended_charges():
    player = SimpleNamespace(class_resources={'feature_choices': {'hunter_prey': 'horde_breaker'},
        'maneuvers_known': ['trip'], 'action_surge_remaining': 0, 'raging': True})
    recovered = preserve_learned_resources(player, get_class_resource_defaults('Fighter', 17))
    assert recovered['action_surge_remaining'] == 2
    assert recovered['maneuvers_known'] == ['trip']
    assert recovered['feature_choices'] == {'hunter_prey': 'horde_breaker'}
    recovered['maneuvers_known'].append('precision')
    assert player.class_resources['maneuvers_known'] == ['trip']
    assert 'raging' not in recovered
