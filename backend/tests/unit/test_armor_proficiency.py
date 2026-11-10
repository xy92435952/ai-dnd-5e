from copy import deepcopy
import pytest
from services.armor_proficiency_service import armor_proficiencies, armor_casting_block_reason
from services.dnd_rules import calc_derived, get_effective_derived


@pytest.mark.parametrize('cls,sub,level,expected', [
    ('战士', None, 1, ['light', 'medium', 'heavy', 'shield']),
    ('Wizard', None, 20, []), ('Cleric', 'Life', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '生命领域', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Cleric', 'War', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Cleric', 'War Domain', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '战争', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '战争领域', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Cleric', 'Light', 20, ['light', 'medium', 'shield']),
    ('Bard', 'Valor', 2, ['light']), ('Bard', 'College of Valor', 3, ['light', 'medium', 'shield']),
    ('Bard', 'Lore', 20, ['light']), ('Warlock', 'Hexblade', 1, ['light', 'medium', 'shield']),
    ('Wizard', 'Life', 20, []), ('Wizard/Fighter', None, 3, []),
    ('Bard', 'Not Valor', 3, ['light']),
    ('Wizard', 'War', 20, []), ('Cleric', 'Not War', 1, ['light', 'medium', 'shield']),
    ('Cleric', 'War', 0, []),
    ('Cleric', 'Tempest', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Cleric', 'Tempest Domain', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '风暴', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '风暴领域', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Wizard', 'Tempest', 20, []),
    ('Cleric', 'Not Tempest', 1, ['light', 'medium', 'shield']),
    ('Cleric', 'Tempest', 0, []),
    ('Cleric', 'Nature', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Cleric', 'Nature Domain', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '自然', 1, ['light', 'medium', 'heavy', 'shield']),
    ('牧师', '自然领域', 1, ['light', 'medium', 'heavy', 'shield']),
    ('Wizard', 'Nature', 20, []),
    ('Cleric', 'Not Nature', 1, ['light', 'medium', 'shield']),
    ('Cleric', 'Nature', 0, []),
    ('Bard', 'Swords', 3, ['light', 'medium']),
    ('Bard', 'College of Swords', 3, ['light', 'medium']),
    ('吟游诗人', '剑术', 3, ['light', 'medium']),
    ('吟游诗人', '剑术学院', 3, ['light', 'medium']),
    ('Bard', 'Swords', 2, ['light']),
    ('Bard', 'Swords', 0, []),
    ('Wizard', 'Swords', 20, []),
    ('Bard', 'Not Swords', 3, ['light']),
])
def test_actual_sources_drive_both_calculation_and_old_snapshot_without_writing(cls, sub, level, expected):
    char = {'char_class': cls, 'level': level, 'subclass': sub,
            'derived': {'armor_proficiencies': ['heavy'], 'hp_max': 42}}
    before = deepcopy(char)
    assert armor_proficiencies(char) == expected
    assert get_effective_derived(char)['armor_proficiencies'] == expected
    assert calc_derived(cls, level, {}, sub)['armor_proficiencies'] == expected
    assert char == before


@pytest.mark.parametrize('race,expected', [('Mountain Dwarf', ['light', 'medium']), ('山地矮人', ['light', 'medium']),
    ('Dwarf', []), ('矮人', []), ('Hill Dwarf', []), ('Mountain Dwarf impostor', [])])
def test_only_explicit_mountain_dwarf_training(race, expected):
    assert armor_proficiencies({'char_class': 'Wizard', 'level': 3, 'race': race}) == expected


@pytest.mark.parametrize('equipment,blocked', [
    ({'armor': [{'name': 'Leather', 'equipped': False}]}, False),
    ({'armor': [{'name': 'Leather'}]}, True), ({'armor': '全身板甲'}, True),
    ({'armor': {'name': 'Plate', 'type': 'light'}}, True),
    ({'armor': [{'name': 'Leather'}, {'name': 'Plate'}]}, True),
    ({'armor': [{'name': 'Custom', 'type': 'light'}]}, False),
    ({'armor': [{'name': 'Custom plate-like robe', 'ac': 18}]}, True),
    ({'shield': {'name': 'Shield', 'equipped': False}}, False),
    ({'shield': {'name': 'Shield'}}, True), ({'shield': 'Shield'}, True),
])
def test_worn_categories_not_name_fragments_or_first_armor_only(equipment, blocked):
    # Rogue knows light armor: light entries are legal, except legacy Leather
    # case specifically uses Wizard to check missing-equipped history.
    cls = 'Wizard' if equipment == {'armor': [{'name': 'Leather'}]} else 'Rogue'
    reason = armor_casting_block_reason({'char_class': cls, 'level': 3, 'equipment': equipment})
    assert bool(reason) is blocked


@pytest.mark.parametrize('extra,phrase', [
    ({'multiclass_info': {'char_class': 'Fighter', 'level': 2}}, '兼职业'),
    ({'feats': [{'name': 'Moderately Armored'}]}, '专长'),
    ({'char_class': 'Bard', 'subclass': 'Swords'}, '没有重甲熟练'),
    ({'derived': {'armor_proficiencies': ['heavy']}}, '没有重甲熟练'),
    ({'feats': [{'name': 'War Caster', 'effects': {'armor_proficiencies': ['heavy']}}]}, '没有重甲熟练'),
])
def test_unverified_grants_are_explicit_not_trusted_or_mislabeled(extra, phrase):
    assert phrase in armor_casting_block_reason({'char_class': 'Wizard', 'level': 3,
        'equipment': {'armor': [{'name': 'Plate'}]}, **extra})


def test_war_domain_plate_is_eligible_without_granting_other_sources():
    from services.armor_proficiency_service import armor_roll_disadvantage
    actor = {'char_class': 'Cleric', 'subclass': 'War', 'level': 1,
             'equipment': {'armor': [{'name': 'Plate'}]}}
    before = deepcopy(actor)
    assert armor_casting_block_reason(actor) is None
    assert not armor_roll_disadvantage(actor, 'str')
    assert not armor_roll_disadvantage(actor, 'dex')
    assert actor == before
    actor['subclass'] = 'Light'
    assert '没有重甲熟练' in armor_casting_block_reason(actor)
    assert armor_roll_disadvantage(actor, 'str')


@pytest.mark.parametrize('subclass', ['Tempest', 'Nature'])
def test_verified_domain_plate_eligibility_uses_actual_source_without_writing(subclass):
    from services.armor_proficiency_service import armor_roll_disadvantage
    actor = {'char_class': 'Cleric', 'subclass': subclass, 'level': 1,
             'derived': {'armor_proficiencies': []},
             'equipment': {'armor': [{'name': 'Plate'}]}}
    before = deepcopy(actor)
    assert armor_casting_block_reason(actor) is None
    assert not armor_roll_disadvantage(actor, 'str')
    assert not armor_roll_disadvantage(actor, 'dex')
    assert actor == before
    actor['subclass'] = 'Light'
    assert '没有重甲熟练' in armor_casting_block_reason(actor)
    assert armor_roll_disadvantage(actor, 'str')


@pytest.mark.parametrize('level,equipment,reason', [
    (3, {'armor': [{'name': 'Breastplate'}]}, None),
    (2, {'armor': [{'name': 'Breastplate'}]}, '没有中甲熟练'),
    (3, {'armor': [{'name': 'Breastplate'}], 'shield': {'name': 'Shield'}}, '没有盾牌熟练'),
    (3, {'armor': [{'name': 'Plate'}]}, '没有重甲熟练'),
])
def test_swords_medium_eligibility_does_not_grant_shields_or_heavy(level, equipment, reason):
    from services.armor_proficiency_service import armor_roll_disadvantage
    actor = {'char_class': 'Bard', 'subclass': 'Swords', 'level': level,
             'equipment': equipment, 'derived': {'armor_proficiencies': ['medium', 'heavy', 'shield']}}
    before = deepcopy(actor)
    blocked = armor_casting_block_reason(actor)
    if reason is None:
        assert blocked is None
    else:
        assert reason in blocked
    assert armor_roll_disadvantage(actor, 'str') is bool(reason)
    assert armor_roll_disadvantage(actor, 'dex') is bool(reason)
    assert not armor_roll_disadvantage(actor, 'wis')
    assert actor == before
