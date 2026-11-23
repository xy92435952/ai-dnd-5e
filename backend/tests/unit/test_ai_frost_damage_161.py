"""AI-only Frost facts feed the existing saved single-damage checkpoint."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from services import combat_single_spell_service as single


SPELL = {'name': '霜能射线', 'name_en': 'Ray of Frost', 'type': 'damage', 'level': 0,
    'damage_dice': '1d8', 'save': None, 'range': 12,
    'cantrip_scale': {'1': '1d8', '5': '2d8', '11': '3d8', '17': '4d8'}}


@pytest.mark.parametrize('level,count', [(1, 1), (4, 1), (5, 2), (10, 2),
    (11, 3), (16, 3), (17, 4), (20, 4)])
def test_original_total_level_controls_cold_dice_without_live_catalog(monkeypatch, level, count):
    from services import dnd_rules
    catalog = deepcopy(SPELL)
    saved = single.bind_ai_frost_damage(catalog, level)
    assert catalog == SPELL
    assert not single.is_single_spell(saved), 'This adapter must not enable ordinary or Ready Frost.'
    catalog.update(damage_dice='99d20', cantrip_scale={'1': '99d20'})
    calls = []
    def roll(notation):
        calls.append(notation)
        return {'notation': notation, 'rolls': [3] * count, 'bonus': 0, 'total': count * 3}
    monkeypatch.setattr(dnd_rules, 'roll_dice', roll)
    damage, detail = single.resolve_single_damage({'spell_level': 0, 'character_level': 99}, saved)
    assert damage == count * 3 and calls == [f'{count}d8']
    assert detail == {'base_roll': {'notation': f'{count}d8', 'rolls': [3] * count,
        'bonus': 0, 'total': damage}, 'extra_rolls': [], 'total': damage,
        'damage_components': [{'damage': damage, 'damage_type': 'cold', 'magical': True}]}
    facts = single.require_ai_frost_damage(saved)
    assert facts == {'version': 1, 'character_level': level,
        'damage_dice': f'{count}d8', 'damage_type': 'cold'}
    facts['character_level'] = 999
    assert saved['ray_of_frost_damage_snapshot']['character_level'] == level


@pytest.mark.parametrize('change', ['missing', 'version_bool', 'level_bool', 'level_zero',
    'saved_dice', 'outer_dice', 'saved_type', 'outer_type', 'edition'])
def test_saved_frost_facts_reject_conflicts_before_any_roll(monkeypatch, change):
    from services import dnd_rules
    spell = single.bind_ai_frost_damage(SPELL, 5)
    facts = spell['ray_of_frost_damage_snapshot']
    if change == 'missing':
        spell.pop('ray_of_frost_damage_snapshot')
    elif change == 'version_bool':
        facts['version'] = True
    elif change == 'level_bool':
        facts['character_level'] = True
    elif change == 'level_zero':
        facts['character_level'] = 0
    elif change == 'saved_dice':
        facts['damage_dice'] = '3d8'
    elif change == 'outer_dice':
        spell['damage_dice'] = '3d8'
    elif change == 'saved_type':
        facts['damage_type'] = 'fire'
    elif change == 'outer_type':
        spell['damage_type'] = 'fire'
    else:
        spell['rules_version'] = '5e_2024'
    monkeypatch.setattr(dnd_rules, 'roll_dice', lambda *_: pytest.fail('Corrupt original facts rolled dice.'))
    with pytest.raises(HTTPException) as error:
        single.resolve_single_damage({'spell_level': 0, 'character_level': 5}, spell)
    assert error.value.status_code == 409


@pytest.mark.parametrize('level', [None, True, '5', 0])
def test_capture_requires_original_numeric_caster_level(level):
    with pytest.raises(HTTPException) as error:
        single.bind_ai_frost_damage(SPELL, level)
    assert error.value.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize('critical', [False, True])
async def test_application_defense_checkpoint_reuses_typed_roll_and_critical_exactly_once(monkeypatch, critical):
    from services.combat_spell_application_service import apply_confirmed_spell_effects
    from services import dnd_dice
    class FakeDb:
        async def get(self, *_):
            return None
    class Waiting(Exception):
        pass
    saved = single.bind_ai_frost_damage(SPELL, 5)
    checkpoint, rolls = {}, []
    target = {'id': 'ward', 'name': 'Ward', 'hp_current': 100, 'derived': {'hp_max': 100}}
    def die(low, high):
        assert (low, high) == (1, 8)
        rolls.append(3)
        return 3
    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    async def pause(_):
        raise Waiting()
    async def aftermath(_checkpoint, _application):
        pass
    kwargs = dict(session_id='saved-ai', caster_id=None, enemies=[target], target_ids=['ward'],
        is_aoe=False, spell_type='damage', spell_name='霜能射线', spell_level=0, spell_mod=0,
        bonus_healing=False, spell=saved, damage_values=None, spell_save_dc=15,
        is_crit=critical, attack_hit=True, attack_roll={'hit': True, 'is_crit': critical},
        damage_checkpoint=checkpoint, before_damage=pause,
        after_damage=aftermath, defer_enemy_concentration=True,
        resolve_damage=lambda *_: single.resolve_single_damage({'spell_level': 0}, saved),
        resolve_heal=lambda *_: pytest.fail('Frost cannot heal.'))
    with pytest.raises(Waiting):
        await apply_confirmed_spell_effects(FakeDb(), **kwargs)
    count = 4 if critical else 2
    assert rolls == [3] * count and target['hp_current'] == 100
    assert checkpoint['raw_damage'] == 3 * count
    assert checkpoint['raw_components'] == [{'damage': 3 * count, 'damage_type': 'cold', 'magical': True}]
    kwargs.update(before_damage=None,
        resolve_damage=lambda *_: pytest.fail('Paid checkpoint rerolled damage.'))
    final = await apply_confirmed_spell_effects(FakeDb(), **kwargs)
    assert final.target_state['damage'] == 3 * count
    assert target['hp_current'] == 100 - 3 * count
    again = await apply_confirmed_spell_effects(FakeDb(), **kwargs)
    assert again == final and target['hp_current'] == 100 - 3 * count
    assert rolls == [3] * count
