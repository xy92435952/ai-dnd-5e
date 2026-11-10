"""2014 cover grades and saved-save safety, independent of spell damage dice."""
from copy import deepcopy

import pytest

from services.combat_tactical_service import get_cover_bonus
from services.combat_spell_effect_service import roll_spell_save


@pytest.mark.parametrize('grid,expected', [
    ({'1_0': 'half_cover'}, 2),
    ({'1_0': 'three_quarters_cover'}, 5),
    ({'1_0': 'half_cover', '2_0': 'half_cover'}, 2),
    ({'1_0': 'half_cover', '2_0': 'three_quarters_cover'}, 5),
])
def test_explicit_cover_uses_best_grade(grid, expected):
    assert get_cover_bonus(grid, {'x': 0, 'y': 0}, {'x': 4, 'y': 0}) == expected


@pytest.mark.asyncio
async def test_cover_does_not_override_paralyzed_automatic_dex_failure():
    enemy = {'id': 'target', 'conditions': ['paralyzed'], 'derived': {'saving_throws': {'dex': 0}}}
    save = await roll_spell_save(None, [enemy], 'target', save_ability='dex', spell_save_dc=15,
        d20_roller=lambda _: {'rolls': [20]}, save_cover_bonus=5)
    assert save['total'] == 25 and save['cover_bonus'] == 5
    assert save['auto_fail'] and not save['success']


@pytest.mark.asyncio
async def test_saved_result_never_acquires_new_cover_on_replay():
    saved = {'d20': 13, 'total': 13, 'success': False, 'dc': 15, 'ability': 'dex'}
    original = deepcopy(saved)
    replay = await roll_spell_save(None, [], 'target', save_ability='dex', spell_save_dc=15,
        resolved_saves={'target': saved}, save_cover_bonus=5)
    assert replay == original and saved == original and replay is not saved


@pytest.mark.asyncio
async def test_cover_never_changes_a_constitution_save():
    enemy = {'id': 'target', 'derived': {'saving_throws': {'con': 0}}}
    save = await roll_spell_save(None, [enemy], 'target', save_ability='con', spell_save_dc=15,
        d20_roller=lambda _: {'rolls': [13]}, save_cover_bonus=5)
    assert save['total'] == 13 and not save['success'] and 'cover_bonus' not in save
