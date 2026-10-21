from types import SimpleNamespace

import pytest

from services.spell_service import spell_service
from services.character_starting_spell_service import validate_starting_spell_choices, CharacterStartingSpellError
from services.character_leveling_service import build_level_up_update, CharacterLevelingError
from services.character_spell_service import build_prepared_spells_update, CharacterSpellError
from services.dnd_rules import calc_derived, get_effective_derived
from services.third_caster_service import third_caster_known, third_caster_cantrips, third_caster_slots
from services.third_caster_learning_service import school_is_allowed
from services.subclass_choice_service import preserve_learned_resources

SCORES = dict(str=14, dex=14, con=14, int=16, wis=10, cha=10)
CANTRIPS = ['火焰射线', '法师之手']
SPELLS = ['魔法飞弹', '护盾', '睡眠']
DETAILS = spell_service.get_for_class('Wizard')


def create_choices(**kwargs):
    return validate_starting_spell_choices(**{'spell_service': spell_service, 'char_class': 'Fighter',
        'subclass': 'Eldritch Knight', 'level': 3, 'derived': calc_derived('Fighter', 3, SCORES, 'Eldritch Knight'),
        'cantrips': CANTRIPS, 'known_spells': SPELLS, **kwargs})


def level_up(**kwargs):
    return build_level_up_update(**{'char_class': 'Fighter', 'level': 3, 'subclass': 'Eldritch Knight',
        'ability_scores': SCORES, 'derived': calc_derived('Fighter', 3, SCORES, 'Eldritch Knight'),
        'hp_current': 20, 'spell_slots': {'1st': 0}, 'use_average_hp': True,
        'known_spells': SPELLS, 'cantrips': CANTRIPS, 'learned_spells': ['灼热之手'],
        'available_class_spells': DETAILS,
        'available_class_cantrips': [s['name'] for s in spell_service.get_cantrips_for_class('Wizard')],
        'class_resources': {'third_caster_unrestricted_spells': ['睡眠']}, **kwargs})


def test_starting_knight_gets_two_cantrips_three_spells_and_one_school_exception():
    result = create_choices()
    assert result['unrestricted_spells'] == ['睡眠']
    with pytest.raises(CharacterStartingSpellError, match='最多有 1'):
        create_choices(known_spells=['魔法飞弹', '侦测魔法', '睡眠'])
    with pytest.raises(CharacterStartingSpellError, match='max allowed'):
        create_choices(known_spells=['魔法飞弹', '护盾', '火球术'])
    with pytest.raises(CharacterStartingSpellError, match='requires 2 starting cantrips'):
        create_choices(cantrips=[])


def test_school_restricted_spell_can_hold_an_explicit_free_slot():
    result = create_choices(known_spells=['魔法飞弹', '护盾', '魔法护甲'], unrestricted_spells=['护盾'])
    assert result['unrestricted_spells'] == ['护盾']
    result = level_up(known_spells=['魔法飞弹', '护盾', '魔法护甲'],
        class_resources={'third_caster_unrestricted_spells': ['护盾']},
        spell_replacements=[{'old_spell': '护盾', 'new_spell': '侦测魔法'}])
    assert result['class_resources']['third_caster_unrestricted_spells'] == ['侦测魔法']
    assert result['spell_slots']['1st'] == 1  # Only the newly gained slot, not a free rest.
    with pytest.raises(CharacterLevelingError, match='受限学派'):
        level_up(spell_replacements=[{'old_spell': '护盾', 'new_spell': '侦测魔法'}])
    with pytest.raises(CharacterLevelingError, match='不能改写'):
        level_up(unrestricted_spells=['护盾'])


def test_old_save_infers_exception_without_changing_known_spells_or_rest_metadata():
    result = level_up(class_resources={})
    assert result['class_resources']['third_caster_unrestricted_spells'] == ['睡眠']
    char = SimpleNamespace(class_resources=result['class_resources'])
    assert preserve_learned_resources(char, {})['third_caster_unrestricted_spells'] == ['睡眠']


def test_knights_do_not_prepare_a_daily_subset():
    with pytest.raises(CharacterSpellError, match='do not prepare'):
        build_prepared_spells_update(char_class='Fighter', subclass='Eldritch Knight', level=3,
            known_spells=SPELLS, requested_spells=SPELLS[:1], derived={})


def test_old_derived_recovers_intelligence_casting_without_refilling_slots_or_hp():
    char = SimpleNamespace(char_class='Fighter', subclass='Eldritch Knight', level=7,
        derived={'hp_max': 73, 'spell_save_dc': 0, 'ability_modifiers': {'int': 3}, 'proficiency_bonus': 3},
        class_resources={}, spell_slots={'1st': 0, '2nd': 0})
    derived = get_effective_derived(char)
    assert derived['hp_max'] == 73 and derived['spell_save_dc'] == 14
    assert derived['spell_slots_max'] == {'1st': 4, '2nd': 2}
    assert char.spell_slots == {'1st': 0, '2nd': 0}


def test_knight_learning_and_slots_through_level_twenty():
    known, cantrips, resources = [], [], {}
    derived = calc_derived('Fighter', 2, SCORES)
    slots = {}
    for old in range(2, 20):
        new = old + 1
        maximum = len(third_caster_slots(new))
        needed = third_caster_known(new) - len(known)
        available = [s['name'] for s in DETAILS if 0 < s['level'] <= maximum and school_is_allowed('Fighter', s) and s['name'] not in known]
        outside = [s['name'] for s in DETAILS if 0 < s['level'] <= maximum and not school_is_allowed('Fighter', s) and s['name'] not in known]
        free_gained = int(new in (3, 8, 14, 20))
        learned = available[:needed - free_gained] + outside[:free_gained]
        assert len(learned) == needed, (new, available)
        new_cantrips = [s['name'] for s in DETAILS if s['level'] == 0 and s['name'] not in cantrips][:third_caster_cantrips('Fighter', new) - len(cantrips)]
        result = level_up(level=old, subclass='Eldritch Knight' if old >= 3 else None,
            subclass_choice='Eldritch Knight' if old == 2 else None, derived=derived,
            known_spells=known, cantrips=cantrips, learned_spells=learned, learned_cantrips=new_cantrips,
            spell_slots=slots, class_resources=resources)
        assert result['preparation_type'] == 'known'
        known, cantrips, resources = result['known_spells'], result['cantrips'], result['class_resources']
        derived, slots = result['derived'], result['spell_slots']
        assert len(known) == third_caster_known(new)
        assert len(cantrips) == third_caster_cantrips('Fighter', new)
        assert len(resources['third_caster_unrestricted_spells']) == sum(new >= lv for lv in (3, 8, 14, 20))
    assert slots == {'1st': 4, '2nd': 3, '3rd': 3, '4th': 1}


def test_low_spell_metadata_matches_school_restrictions():
    spells = {s['name_en']: s for s in DETAILS}
    assert spells['Thunderwave']['level'] == 1 and spells['Thunderwave']['damage_dice'] == '2d8'
    assert spells['Magic Missile']['school'] == '塑能'
    assert spells['Sleep']['school'] == '惑控'
    assert spells['Counterspell']['school'] == '防护'
