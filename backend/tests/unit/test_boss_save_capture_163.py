"""Boss save capture freezes one damage roll and every original target save."""
from copy import deepcopy
from types import SimpleNamespace

import pytest


class NoCharacters:
    async def get(self, *_):
        return None


@pytest.mark.asyncio
async def test_capture_freezes_shared_damage_and_all_saves_without_any_hp(monkeypatch):
    from api.combat import legendary_actions as api
    action = {'name': 'Flame Pulse', 'save': 'dex', 'save_dc': 13,
        'damage_dice': '2d6', 'damage_type': 'fire', 'half_on_save': True}
    targets = [{'id': name, 'name': name, 'hp_current': 30, 'derived': {'ac': 10}}
        for name in ('one', 'two')]
    rolls = []
    monkeypatch.setattr(api, 'roll_dice', lambda expr: rolls.append(expr) or
        {'notation': expr, 'rolls': [4, 5], 'total': 9})
    saves = []
    def save(target, ability, dc):
        assert [row['hp_current'] for row in targets] == [30, 30]
        saves.append(target['id'])
        return {'ability': ability, 'dc': dc, 'd20': 1 if len(saves) == 1 else 20,
            'total': 1 if len(saves) == 1 else 20, 'success': len(saves) == 2}
    monkeypatch.setattr(api, 'roll_saving_throw', save)
    frozen = await api.capture_boss_save_damage(NoCharacters(), session=SimpleNamespace(id='session'),
        combat=SimpleNamespace(), actor={'id': 'boss'}, enemies=targets, action=action,
        target_ids=['one', 'two', 'one'])
    assert rolls == ['2d6'] and saves == ['one', 'two']
    assert [row['damage'] for row in frozen['targets']] == [9, 4]
    assert [row['hp_current'] for row in targets] == [30, 30]
    before = deepcopy(frozen)
    action.update(save_dc=99, damage_dice='99d12')
    targets[0].update(hp_current=1, name='Changed')
    assert frozen == before


@pytest.mark.asyncio
@pytest.mark.parametrize('action', [
    {'attack_bonus': 5, 'damage_dice': '2d6', 'damage_type': 'fire'},
    {'save': 'con', 'save_dc': 15, 'damage_dice': '2d6', 'damage_type': 'poison'},
    {'save': 'wis', 'save_dc': 15, 'condition': 'frightened'},
])
async def test_capture_leaves_attack_non_elemental_and_utility_on_original_paths(action, monkeypatch):
    from api.combat import legendary_actions as api
    def never(*args, **kwargs):
        raise AssertionError('Unrelated original ability must not be rolled by the new adapter')
    monkeypatch.setattr(api, 'roll_dice', never)
    monkeypatch.setattr(api, 'roll_saving_throw', never)
    assert await api.capture_boss_save_damage(NoCharacters(), session=None, combat=None,
        actor={'id': 'boss'}, enemies=[], action=action, target_ids=[]) is None
