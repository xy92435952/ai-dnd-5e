"""Named 2014 Frost growth expectations, independent of the catalog table."""
from copy import deepcopy

import pytest

from services.spell_service import spell_service


@pytest.mark.parametrize('level,count', [
    (1, 1), (4, 1), (5, 2), (10, 2), (11, 3), (16, 3), (17, 4), (20, 4),
])
def test_frost_growth_is_character_level_d8_without_spell_modifier(
        combat_server_dice, level, count):
    # SRD5.1 p174: 1d8, then +1d8 at character levels5/11/17.
    # A large slot/modifier must not turn a cantrip into an upcast spell.
    combat_server_dice(damage=[2])
    damage, dice = spell_service.resolve_damage('霜能射线', 9, 5, character_level=level)
    assert damage == 2 * count
    assert dice['base_roll']['notation'] == f'{count}d8'
    assert dice['base_roll']['rolls'] == [2] * count
    assert dice['extra_rolls'] == []


@pytest.mark.parametrize('grid,caster_senses,target_senses,expected', [
    ({'2_0': 'darkness'}, {}, {}, (False, True)),
    ({'0_0': 'darkness'}, {}, {}, (True, False)),
    ({'0_0': 'darkness', '2_0': 'darkness'}, {}, {}, (True, True)),
    ({'1_0': 'heavily_obscured'}, {}, {}, (True, True)),
    ({'2_0': 'darkness'}, {'darkvision': 10}, {}, (False, False)),
    ({'2_0': 'darkness'}, {'darkvision': 5}, {}, (False, True)),
    ({'1_0': 'magical_darkness'}, {'truesight': 10}, {}, (True, False)),
    ({'1_0': 'fog'}, {'blindsight': 10}, {}, (True, False)),
])
def test_frost_visibility_is_directional_and_respects_existing_sense_ranges(
        grid, caster_senses, target_senses, expected):
    from services.combat_spell_visibility_service import spell_visibility_modifiers
    caster = {'conditions': [], 'derived': {'senses': caster_senses}}
    target = {'conditions': [], 'senses': target_senses}
    before = deepcopy((caster, target, grid))
    assert spell_visibility_modifiers(caster, target, {'x': 0, 'y': 0},
        {'x': 2, 'y': 0}, grid) == expected
    assert (caster, target, grid) == before


@pytest.mark.parametrize('point', [None, {'x': '2', 'y': 0}])
def test_frost_unknown_position_does_not_invent_visibility_modifiers(point):
    from services.combat_spell_visibility_service import spell_visibility_modifiers
    assert spell_visibility_modifiers({}, {}, {'x': 0, 'y': 0}, point,
        {'0_0': 'magical_darkness'}) == (False, False)
