"""Original Toll cast/HP facts only; no entrypoint or transaction claims."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import HTTPException
import pytest


def spell():
    return {'name': '亡者丧钟', 'name_en': 'Toll the Dead', 'rules_version': '5e_2014',
        'type': 'damage', 'level': 0, 'range': 12, 'save': 'wis',
        'half_on_save': False, 'damage_type': 'necrotic', 'damage_dice': '1d8',
        'cantrip_scale': {'1': '1d8', '5': '2d8', '11': '3d8', '17': '4d8'}}


def caster(level=5):
    return SimpleNamespace(id='caster', level=level, derived={
        'spell_ability': 'wis', 'spell_save_dc': 15, 'spell_attack_bonus': 7,
        'ability_modifiers': {'wis': 4}}, class_resources={}, condition_durations={})


def target(hp=30, **extra):
    return {'id': 'target', 'hp_current': hp, 'derived': {'hp_max': 30}, **extra}


def captured(level=5, hp=30):
    from services import combat_toll_the_dead_service as toll
    return toll.capture_toll_cast(caster(level), spell()), toll.capture_toll_target(target(hp), target_id='target')


@pytest.mark.parametrize('level,count', [(1,1), (5,2), (11,3), (17,4)])
@pytest.mark.parametrize('hp,faces', [(30,8), (29,12)])
def test_original_level_and_missing_hp_choose_the_real_dice(level, count, hp, faces, monkeypatch):
    from services import combat_toll_the_dead_service as toll, dnd_dice
    roll = Mock(return_value=3)
    monkeypatch.setattr(dnd_dice.random, 'randint', roll)
    cast, facts = captured(level, hp)
    before = deepcopy((cast, facts))
    raw, detail = toll.resolve_toll_damage(cast, facts)
    assert raw == count*3
    assert detail['base_roll'] == {'notation': f'{count}d{faces}', 'rolls': [3]*count,
        'bonus': 0, 'total': raw, 'is_crit': False, 'is_fumble': False}
    assert detail['damage_components'] == [{'damage': raw, 'damage_type': 'necrotic', 'magical': True}]
    assert roll.call_count == count and all(call.args == (1,faces) for call in roll.call_args_list)
    assert detail['damage_roll_available'] is True
    assert not {'hp_current','hp_max','hp_source','target_id','toll_target_facts'}.intersection(detail)
    assert (cast, facts) == before


def test_casting_source_identity_dc_and_total_level_are_original(monkeypatch):
    from services import combat_toll_the_dead_service as toll, dnd_dice
    actor, definition = caster(11), spell()
    definition['cantrip_casting'] = {'source': {'id': 'pact:tome:original', 'spellcasting_class': 'Warlock', 'ability': 'cha'},
        'spell_ability': 'cha', 'spell_save_dc': 18, 'spell_attack_bonus': 10, 'ability_modifiers': {'cha': 6}}
    saved = toll.capture_toll_cast(actor, definition)
    victim = target(29)
    facts = toll.capture_toll_target(victim, target_id='target')
    actor.level, actor.derived['spell_save_dc'] = 1, 99
    definition['damage_dice'] = '99d20'
    definition['cantrip_casting']['spell_save_dc'] = 99
    victim['hp_current'], victim['derived']['hp_max'] = 30, 60
    monkeypatch.setattr(dnd_dice.random, 'randint', Mock(return_value=2))
    raw, detail = toll.resolve_toll_damage(saved, facts)
    assert raw == 6 and detail['base_roll']['notation'] == '3d12'
    assert saved['caster_id'] == 'caster' and saved['character_level'] == 11
    assert saved['spell_context']['spell_save_dc'] == 18 and saved['spell_context']['spell_mod'] == 6
    assert saved['spell']['cantrip_casting']['source']['id'] == 'pact:tome:original'


def test_temporary_hp_does_not_repair_the_ordinary_missing_hp_fact():
    from services import combat_toll_the_dead_service as toll
    actor = target(29, class_resources={'temporary_hp': 100})
    original = deepcopy(actor)
    assert toll.capture_toll_target(actor, target_id='target')['missing_hp'] is True
    assert actor == original


@pytest.mark.parametrize('base_hp,form_hp,missing', [(1,11,False), (30,10,True)])
def test_actual_wild_shape_pool_overrides_opposite_body_health_and_survives_form_ending(base_hp, form_hp, missing):
    from services import combat_toll_the_dead_service as toll
    actor = target(base_hp, class_resources={'wild_shape_active': 'Wolf', 'wild_shape_hp': form_hp, 'temporary_hp': 99})
    facts = toll.capture_toll_target(actor, target_id='target')
    assert facts['hp_source'] == {'kind': 'wild_shape', 'form': 'Wolf'}
    assert facts['hp_current'] == form_hp and facts['hp_max'] == 11 and facts['missing_hp'] is missing
    actor['class_resources'] = {}
    assert toll.require_toll_target(facts, target_id='target') == facts


def test_explicit_maximum_uses_existing_exhaustion_reduction_without_guessing():
    from services import combat_toll_the_dead_service as toll
    facts = toll.capture_toll_target(target(15, condition_durations={'exhaustion_level': 4}), target_id='target')
    assert facts['base_hp_max'] == 30 and facts['hp_max'] == 15
    assert facts['hp_max_halved'] and not facts['missing_hp']
    enemy = {'id': 'enemy', 'hp_current': 9, 'hp_max': 10}
    facts = toll.capture_toll_target(enemy, target_id='enemy')
    assert facts['hp_max'] == 10 and facts['missing_hp']


@pytest.mark.parametrize('bad', [
    {'id':'target','hp_current':5},
    target(5, derived={'hp_max':True}),
    target(5, class_resources={'wild_shape_active':'Wolf'}),
    target(5, class_resources={'wild_shape_active':'Unknown','wild_shape_hp':11}),
])
def test_unknown_or_malformed_actual_hp_facts_do_not_fall_back_to_guesses(bad):
    from services import combat_toll_the_dead_service as toll
    with pytest.raises(HTTPException) as caught:
        toll.capture_toll_target(bad, target_id='target')
    assert caught.value.status_code == 409


@pytest.mark.parametrize('change', [
    lambda row: row.update(version=True),
    lambda row: row.update(character_level=0),
    lambda row: row.update(caster_id=''),
    lambda row: row['spell'].update(half_on_save=True),
    lambda row: row['spell_context'].update(spell_save_dc=99),
])
def test_corrupt_original_cast_refuses_without_repair(change):
    from services import combat_toll_the_dead_service as toll
    saved, _ = captured()
    change(saved)
    with pytest.raises(HTTPException) as caught:
        toll.require_toll_cast(saved)
    assert caught.value.status_code == 409


@pytest.mark.parametrize('change', [
    lambda row: row.update(target_id='another'),
    lambda row: row.update(hp_current=True),
    lambda row: row.update(hp_max=0),
    lambda row: row.update(missing_hp=True),
    lambda row: row.update(hp_source={'kind':'unknown'}),
])
def test_corrupt_original_target_refuses_without_live_hp(change):
    from services import combat_toll_the_dead_service as toll
    _, facts = captured()
    change(facts)
    with pytest.raises(HTTPException) as caught:
        toll.require_toll_target(facts, target_id='target')
    assert caught.value.status_code == 409


def test_saved_roll_reuses_exact_original_dice_and_is_independent_copy(monkeypatch):
    from services import combat_toll_the_dead_service as toll, dnd_rules, dnd_dice
    cast, facts = captured(5,29)
    monkeypatch.setattr(dnd_dice.random, 'randint', Mock(return_value=7))
    raw, dice = toll.resolve_toll_damage(cast, facts)
    saved = {'raw': raw, 'dice': deepcopy(dice)}
    monkeypatch.setattr(dnd_rules, 'roll_dice', Mock(side_effect=AssertionError('paid dice must not reroll')))
    restored = toll.resolve_toll_damage(cast, facts, saved_damage=saved)
    assert restored == (raw,dice)
    restored[1]['base_roll']['rolls'][0] = 1
    assert saved['dice']['base_roll']['rolls'] == [7,7]


@pytest.mark.parametrize('change', [
    lambda row: row['dice']['base_roll'].update(notation='2d8'),
    lambda row: row['dice']['base_roll'].update(rolls=[True,7]),
    lambda row: row.update(raw=13),
    lambda row: row['dice']['damage_components'][0].update(damage_type='poison'),
])
def test_corrupt_saved_roll_refuses_without_new_randomness(monkeypatch, change):
    from services import combat_toll_the_dead_service as toll, dnd_rules, dnd_dice
    cast, facts = captured(5,29)
    monkeypatch.setattr(dnd_dice.random, 'randint', Mock(return_value=7))
    raw, dice = toll.resolve_toll_damage(cast, facts)
    saved = {'raw':raw, 'dice':dice}
    change(saved)
    monkeypatch.setattr(dnd_rules, 'roll_dice', Mock(side_effect=AssertionError('must not roll')))
    with pytest.raises(HTTPException) as caught:
        toll.resolve_toll_damage(cast, facts, saved_damage=saved)
    assert caught.value.status_code == 409


def test_successful_wisdom_save_has_zero_typed_damage():
    from services import combat_toll_the_dead_service as toll
    from services.combat_spell_damage_component_service import apply_save_to_damage_components
    saved, _ = captured()
    assert saved['spell']['save'] == 'wis' and not saved['spell']['half_on_save']
    reduced = apply_save_to_damage_components([{'damage':24,'damage_type':'necrotic','magical':True}],
        save_result={'success':True}, save_ability='wis', half_on_save=False, target=target())
    assert sum(row['damage'] for row in reduced) == 0
