"""Saved mixed damage only; no cylinder, terrain, CW-allocation or HTTP claim."""
from copy import deepcopy
from unittest.mock import Mock

import pytest
from fastapi import HTTPException


def spell():
    return {'name': '冰风暴', 'name_en': 'Ice Storm', 'rules_version': '5e_2014',
        'type': 'damage', 'level': 4, 'range': 60, 'aoe': True, 'save': 'dex',
        'half_on_save': True, 'damage_dice': '2d8+4d6', 'upcast_dice': '1d8'}


def derived():
    return {'spell_ability': 'int', 'spell_save_dc': 16, 'spell_attack_bonus': 8,
        'ability_modifiers': {'int': 4}, 'bonus_healing': False}


def capture(level=4):
    from services.combat_ice_storm_cast_service import capture_ice_storm_cast
    return capture_ice_storm_cast(None, spell(), level, derived=derived())


def dice(monkeypatch, upcasts=0):
    from services import dnd_dice
    rng = Mock(side_effect=[4, 5, 3, 3, 3, 4] + [3] * upcasts)
    monkeypatch.setattr(dnd_dice.random, 'randint', rng)
    return rng


@pytest.mark.parametrize('level', [4, 5, 9])
def test_original_mixed_roll_and_only_bludgeoning_upcast_are_shared(monkeypatch, level):
    from services import combat_ice_storm_cast_service as service
    saved = capture(level)
    rng = dice(monkeypatch, level - 4)
    raw, detail = service.resolve_ice_storm_damage(saved)
    assert raw == 22 + 3 * (level - 4)
    assert detail['base_roll']['parts'] == [
        {'notation': '2d8', 'rolls': [4, 5], 'total': 9},
        {'notation': '4d6', 'rolls': [3, 3, 3, 4], 'total': 13}]
    components = detail['damage_components']
    assert [(row['damage'], row['damage_type']) for row in components] == [
        (9, 'bludgeoning'), (13, 'cold')] + [(3, 'bludgeoning')] * (level - 4)
    assert all(row['magical'] is True for row in components)
    assert all(row['source'] == 'upcast' for row in components[2:])
    assert [row['notation'] for row in detail['extra_rolls']] == ['1d8'] * (level - 4)
    assert [call.args for call in rng.call_args_list] == [(1, 8)] * 2 + [(1, 6)] * 4 + [(1, 8)] * (level - 4)
    assert detail['damage_roll_available'] is True


def test_area_capture_and_resolution_delegate_without_enabling_runtime(monkeypatch):
    from services import combat_area_cast_service as area
    from services import combat_ice_storm_rules
    # Captured facts remain valid even when a process explicitly disables new
    # casts; the approved production defaults are exercised by native tests.
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_CUTTING_WORDS_ORDER', None)
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_POST_COMBAT_POLICY', None)
    original, numbers = spell(), derived()
    original['cantrip_casting'] = {'source': {'id': 'magical_secrets:ice-storm'},
        'spell_ability': 'cha', 'spell_save_dc': 19, 'ability_modifiers': {'cha': 6}}
    saved = area.capture_area_cast(None, original, 5, derived=numbers)
    original.update(damage_dice='99d20', range=1)
    original['cantrip_casting']['spell_save_dc'] = 99
    numbers['spell_save_dc'] = 99
    assert saved['damage_schema'] == 'ice_storm_mixed_v1'
    assert saved['spell_context']['spell_save_dc'] == 19
    assert saved['spell_context']['spell_mod'] == 6
    assert not area.is_supported_area_spell(spell())
    dice(monkeypatch, 1)
    raw, detail = area.resolve_area_damage(area.require_area_cast(saved))
    assert raw == 25 and detail['damage_components'][2]['damage_type'] == 'bludgeoning'


@pytest.mark.parametrize('field,value', [
    ('version', True), ('damage_schema', None), ('spell_level', 3), ('spell_level', 10),
    ('spell_level', True), ('spell.damage_dice', '8d6'), ('spell.upcast_dice', '1d6'),
    ('spell.save', 'con'), ('spell.half_on_save', False), ('spell.rules_version', '5e_2024'),
    ('spell.range', 30), ('spell.damage_types', ['cold', 'bludgeoning']),
    ('spell_context.spell_save_dc', 99), ('derived.spell_save_dc', True),
])
def test_new_snapshot_refuses_missing_or_conflicting_original_facts(field, value):
    from services.combat_area_cast_service import require_area_cast
    saved = capture()
    owner = saved
    parts = field.split('.')
    for part in parts[:-1]:
        owner = owner[part]
    owner[parts[-1]] = value
    with pytest.raises(HTTPException) as error:
        require_area_cast(saved)
    assert error.value.status_code == 409


def test_saved_shared_damage_reuses_original_dice_without_live_catalog_or_rng(monkeypatch):
    from services import combat_ice_storm_cast_service as service, dnd_rules
    saved = capture(5)
    dice(monkeypatch, 1)
    raw, detail = service.resolve_ice_storm_damage(saved)
    shared = {'raw': raw, 'dice': deepcopy(detail)}
    original = deepcopy(shared)
    forbidden = Mock(side_effect=AssertionError('saved shared roll must not be rolled again'))
    monkeypatch.setattr(dnd_rules, 'roll_dice', forbidden)
    first = service.resolve_ice_storm_damage(saved, saved_damage=shared)
    second = service.resolve_ice_storm_damage(deepcopy(saved), saved_damage=deepcopy(shared))
    assert first == second == (raw, detail)
    first[1]['damage_components'][0]['damage'] = 0
    assert shared == original and second[1] == detail
    forbidden.assert_not_called()


@pytest.mark.parametrize('corruption', ['raw', 'type', 'die', 'upcast', 'missing_parts'])
def test_saved_roll_mismatch_is_rejected_without_repair_or_new_dice(monkeypatch, corruption):
    from services import combat_ice_storm_cast_service as service, dnd_rules
    saved = capture(5)
    dice(monkeypatch, 1)
    raw, detail = service.resolve_ice_storm_damage(saved)
    shared = {'raw': raw, 'dice': detail}
    if corruption == 'raw':
        shared['raw'] -= 1
    elif corruption == 'type':
        detail['damage_components'][0]['damage_type'] = 'cold'
    elif corruption == 'die':
        detail['base_roll']['parts'][0]['rolls'][0] = 9
    elif corruption == 'upcast':
        detail['extra_rolls'] = []
    else:
        detail['base_roll'].pop('parts')
    frozen = deepcopy(shared)
    forbidden = Mock(side_effect=AssertionError('corrupt saved facts cannot create a new roll'))
    monkeypatch.setattr(dnd_rules, 'roll_dice', forbidden)
    with pytest.raises(HTTPException) as error:
        service.resolve_ice_storm_damage(saved, saved_damage=shared)
    assert error.value.status_code == 409 and shared == frozen
    forbidden.assert_not_called()


@pytest.mark.parametrize('success,evasion,expected', [(False, False, 18),
    (True, False, 9), (False, True, 9), (True, True, 0)])
def test_existing_per_type_save_then_resistance_groups_upcast_once(monkeypatch, success, evasion, expected):
    from services.combat_ice_storm_cast_service import resolve_ice_storm_damage
    from services.combat_spell_damage_component_service import apply_save_to_damage_components
    from services.combat_resistance_service import resolve_typed_damage_resistance
    saved = capture(5)
    dice(monkeypatch, 1)
    _, detail = resolve_ice_storm_damage(saved)
    target = {'id': 'victim', 'char_class': 'Rogue' if evasion else 'Fighter',
        'level': 7, 'resistances': ['cold']}
    original = deepcopy(detail)
    components = apply_save_to_damage_components(detail['damage_components'],
        save_result={'success': success}, save_ability='dex', half_on_save=True, target=target)
    result = resolve_typed_damage_resistance(target, components)
    assert result['damage'] == expected and detail == original
    if success and not evasion:
        assert [(row['damage_type'], row['damage_before_resistance']) for row in result['components']] == [
            ('bludgeoning', 6), ('cold', 6)]
