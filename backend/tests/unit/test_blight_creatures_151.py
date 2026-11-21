"""Original Blight creature facts; no entrypoint or HP-transaction claims."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException


def spell():
    return {'name': '枯萎', 'name_en': 'Blight', 'rules_version': '5e_2014',
        'level': 4, 'type': 'damage', 'range': 6, 'save': 'con',
        'half_on_save': True, 'damage_type': 'necrotic', 'damage_dice': '8d8', 'upcast_dice': '1d8'}


def derived():
    return {'spell_ability': 'int', 'spell_save_dc': 16, 'spell_attack_bonus': 8,
        'ability_modifiers': {'int': 4}, 'bonus_healing': False}


def capture(kind='humanoid', level=4):
    from services import combat_blight_service as service
    snapshot = service.capture_blight_cast(None, spell(), level, derived=derived())
    facts = service.capture_blight_target({'id': 'victim', 'type': kind}, target_id='victim')
    return snapshot, facts


def test_original_normal_damage_is_necrotic_and_uses_saved_upcast(monkeypatch):
    from services import combat_blight_service as service, dnd_rules
    original, numbers = spell(), derived()
    saved = service.capture_blight_cast(None, original, 6, derived=numbers)
    facts = service.capture_blight_target({'id': 'victim', 'race': 'Human'}, target_id='victim')
    original.update(damage_dice='99d8', damage_type='fire')
    numbers['spell_save_dc'] = 99
    def roll(notation):
        return {'notation': notation, 'total': 24 if notation == '8d8' else 3,
            'rolls': [3] * (8 if notation == '8d8' else 1)}
    roller = Mock(side_effect=roll)
    monkeypatch.setattr(dnd_rules, 'roll_dice', roller)
    amount, dice = service.resolve_blight_damage(saved, facts)
    assert amount == 30 and saved['spell_context']['spell_save_dc'] == 16
    assert [call.args[0] for call in roller.call_args_list] == ['8d8', '1d8', '1d8']
    assert dice['damage_components'] == [{'damage': 30, 'damage_type': 'necrotic', 'magical': True}]
    assert dice['damage_roll_available'] is True
    assert service.blight_save_options(facts) == {'requires_save': True, 'disadvantage': False}


def test_bound_casting_source_is_preserved_over_default_class_numbers():
    from services import combat_blight_service as service
    original = spell()
    original['cantrip_casting'] = {
        'source': {'id': 'magical_secrets:test', 'spellcasting_class': 'Bard', 'ability': 'cha'},
        'spell_ability': 'cha', 'ability_modifiers': {'cha': 6},
        'spell_save_dc': 19, 'spell_attack_bonus': 11}
    saved = service.capture_blight_cast(None, original, 4, derived=derived())
    original['cantrip_casting']['spell_save_dc'] = 99
    assert saved['spell_context']['spell_save_dc'] == 19
    assert saved['spell_context']['spell_mod'] == 6
    assert saved['spell']['cantrip_casting']['spell_save_dc'] == 19


@pytest.mark.parametrize('level,amount', [(4,64), (9,104)])
def test_plant_has_con_disadvantage_and_fixed_maximum_without_a_damage_roll(monkeypatch, level, amount):
    from services import combat_blight_service as service, dnd_rules
    saved, facts = capture('plant', level)
    monkeypatch.setattr(dnd_rules, 'roll_dice', Mock(side_effect=AssertionError('plant damage must not roll')))
    assert service.blight_save_options(facts) == {'requires_save': True, 'disadvantage': True}
    total, dice = service.resolve_blight_damage(saved, facts)
    assert total == amount and dice['maximum_damage'] == amount
    assert dice['fixed_damage'] is True
    assert dice['damage_roll_available'] is False and 'base_roll' not in dice
    assert dice['damage_components'] == [{'damage': amount, 'damage_type': 'necrotic', 'magical': True}]


@pytest.mark.parametrize('kind', ['undead', '构装体'])
def test_unaffected_creature_has_no_save_or_damage_event(monkeypatch, kind):
    from services import combat_blight_service as service, dnd_rules
    saved, facts = capture(kind)
    monkeypatch.setattr(dnd_rules, 'roll_dice', Mock(side_effect=AssertionError('no effect must not roll')))
    assert facts['branch'] == 'unaffected'
    assert service.blight_save_options(facts) == {'requires_save': False, 'disadvantage': False}
    total, dice = service.resolve_blight_damage(saved, facts)
    assert total == 0 and dice['no_effect'] is True and dice['damage_roll_available'] is False
    assert dice['damage_components'] == [] and 'base_roll' not in dice


@pytest.mark.parametrize('original_kind,form', [('undead','Wolf'), ('construct','Bear'), ('plant','Dire Wolf')])
def test_known_active_wild_shape_overrides_original_kind_and_facts_survive_form_ending(original_kind, form):
    from services import combat_blight_service as service
    actor = {'id': 'victim', 'type': original_kind, 'class_resources': {'wild_shape_active': form}}
    facts = service.capture_blight_target(actor, target_id='victim')
    actor['class_resources'] = {}
    actor['type'] = 'plant'
    assert facts['creature_type'] == 'beast' and facts['branch'] == 'normal'
    assert facts['type_source'] == {'field': 'wild_shape_active', 'value': form}
    assert service.require_blight_target(facts, target_id='victim') == facts


@pytest.mark.parametrize('actor,expected', [
    ({'id':'victim','creature_type':'construct','type':'plant'}, 'unaffected'),
    ({'id':'victim','monsterType':'Large plant'}, 'plant'),
    (SimpleNamespace(id='victim',race='植物',class_resources={}), 'plant'),
    ({'id':'victim','name':'Undead Plant Construct','race':'Human'}, 'normal'),
    ({'id':'victim','race':'Plantain','class_resources':{'wild_shape_active':'Unknown Form'}}, 'normal'),
])
def test_types_use_explicit_fields_and_real_forms_not_names(actor, expected):
    from services import combat_blight_service as service
    assert service.capture_blight_target(actor, target_id='victim')['branch'] == expected


@pytest.mark.parametrize('change', [
    {'spell_level':3}, {'spell_level':True}, {'spell':{**spell(),'damage_type':'fire'}},
    {'spell':{**spell(),'save':'dex'}}, {'spell':{**spell(),'damage_dice':'9d8'}},
    {'spell_context':{'spell_save_dc':99,'spell_mod':4,'bonus_healing':False}},
])
def test_corrupt_saved_cast_is_rejected_without_live_repair(change):
    from services import combat_blight_service as service
    saved, _ = capture()
    with pytest.raises(HTTPException) as error:
        service.require_blight_cast({**saved, **change})
    assert error.value.status_code == 409


@pytest.mark.parametrize('change', [
    {'target_id':'other'}, {'branch':'normal'}, {'save_disadvantage':False},
    {'type_source':{'field':'name','value':'plant'}}, {'version':True},
])
def test_corrupt_target_facts_are_rejected_before_resume(change):
    from services import combat_blight_service as service
    _, facts = capture('plant')
    with pytest.raises(HTTPException) as error:
        service.require_blight_target({**facts, **change}, target_id='victim')
    assert error.value.status_code == 409


def test_saved_con_choice_uses_original_disadvantage_one_new_die_and_half_damage(monkeypatch):
    from services import combat_blight_service as service
    from services.indomitable_service import reroll_failed_save
    from services.combat_evasion_service import resolve_save_damage
    from services.combat_spell_save_phase_service import accept_spell_save_choice
    _, facts = capture('plant')
    actor = SimpleNamespace(class_resources={'indomitable_remaining':1}, level=9, char_class='Fighter')
    save = {'ability':'con','dc':16,'d20':1,'other_roll':18,'total':3,
        'success':False,'advantage':False,'disadvantage':True}
    roller = Mock(return_value={'total':20,'rolls':[20]})
    chosen = reroll_failed_save(actor, deepcopy(save), roller=roller, reroll_die='used')
    assert roller.call_count == 1 and chosen['d20'] == 18 and chosen['other_roll'] == 20
    assert chosen['success'] and chosen['disadvantage']
    phase = {'results':{'victim':save},'remaining':[],'blight_target_facts':deepcopy(facts)}
    resumed = accept_spell_save_choice({'target_id':'victim','phase':phase}, chosen)
    assert resumed['blight_target_facts'] == facts and resumed['results']['victim'] == chosen
    assert resolve_save_damage(64, save_result=chosen, save_ability='con', half_on_save=True)['damage'] == 32
