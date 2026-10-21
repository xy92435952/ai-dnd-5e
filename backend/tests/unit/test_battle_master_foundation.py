from types import SimpleNamespace

import pytest

from services.battle_master_service import ARTISAN_TOOLS, effective_tool_proficiencies, recover_relentless_at_initiative
from services.dnd_rules import calc_derived
from services.exploration_rules_service import _has_tool_proficiency
from services.subclass_choice_service import resolve_choices, SubclassChoiceError, preserve_learned_resources

SCORES = dict(str=14, dex=14, con=14, int=14, wis=14, cha=14)


@pytest.mark.parametrize('level,count,die', [(3, 4, 'd8'), (6, 4, 'd8'), (7, 5, 'd8'),
    (10, 5, 'd10'), (14, 5, 'd10'), (15, 6, 'd10'), (18, 6, 'd12'), (20, 6, 'd12')])
def test_actual_battle_master_level_grants_capacity_die_and_relentless(level, count, die):
    effects = calc_derived('Fighter', level, SCORES, 'Battle Master')['subclass_effects']
    assert effects['superiority_dice_max'] == count and effects['superiority_die'] == die
    assert effects.get('relentless', False) == (level >= 15)
    assert effects['student_of_war']


@pytest.mark.parametrize('level,cls,subclass,remaining,expected', [
    (14, 'Fighter', 'Battle Master', 0, 0), (15, 'Fighter', 'Battle Master', 0, 1),
    (20, 'Fighter', 'Battle Master', 0, 1), (20, 'Fighter', 'Battle Master', 2, 2),
    (20, 'Fighter', 'Champion', 0, 0), (20, 'Wizard', 'Battle Master', 0, 0),
    (15, '战士', '战争大师', 0, 1), (15, 'Fighter', 'Battle Master', None, None),
])
def test_relentless_only_when_no_dice_remain_and_no_cached_flag_bypass(level, cls, subclass, remaining, expected):
    actor = {'char_class': cls, 'subclass': subclass, 'level': level,
        'derived': {'subclass_effects': {'relentless': True}},
        'class_resources': {} if remaining is None else {'superiority_dice_remaining': remaining}}
    result = recover_relentless_at_initiative(actor)
    assert actor['class_resources'].get('superiority_dice_remaining') == expected
    assert bool(result) == (remaining == 0 and expected == 1)
    assert recover_relentless_at_initiative(actor) is None


@pytest.mark.parametrize('key,names', ARTISAN_TOOLS.items())
def test_tool_choice_is_a_real_proficiency_with_localized_aliases(key, names):
    choices = resolve_choices('Fighter', 'Battle Master', 3, {'student_of_war_tool': key})
    actor = SimpleNamespace(char_class='Fighter', subclass='Battle Master', level=3,
        class_resources={'feature_choices': choices}, tool_proficiencies=['盗贼工具'])
    assert effective_tool_proficiencies(actor) == ['盗贼工具', names[1]]
    assert _has_tool_proficiency(actor, names[0]) and _has_tool_proficiency(actor, names[1])
    assert not _has_tool_proficiency(actor, 'musical instrument')
    assert preserve_learned_resources(actor, {})['feature_choices'] == choices
    actor.tool_proficiencies = [names[0]]
    assert effective_tool_proficiencies(actor) == [names[0]]
    with pytest.raises(SubclassChoiceError):
        resolve_choices('Fighter', 'Battle Master', 4,
            {'student_of_war_tool': 'smith' if key != 'smith' else 'weaver'}, existing=choices, old_level=3)


def test_tool_choice_does_not_unlock_early_or_for_another_class():
    for cls, sub, level in [('Fighter', 'Battle Master', 2), ('Fighter', 'Champion', 3), ('Wizard', 'Battle Master', 20)]:
        with pytest.raises(SubclassChoiceError):
            resolve_choices(cls, sub, level, {'student_of_war_tool': 'weaver'})
        assert not effective_tool_proficiencies({'char_class': cls, 'subclass': sub, 'level': level,
            'class_resources': {'feature_choices': {'student_of_war_tool': 'weaver'}}})
