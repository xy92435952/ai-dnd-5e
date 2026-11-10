"""Orb-specific gaps: chosen original damage and one reusable valued diamond."""
from copy import deepcopy
import re

import pytest
from fastapi import HTTPException


ORB = {'name': '繁彩球', 'name_en': 'Chromatic Orb', 'level': 1,
       'type': 'damage', 'range': 18, 'damage_dice': '3d8', 'upcast_dice': '1d8',
       'desc': 'Choose acid, cold, fire, lightning, poison or thunder.'}
ELEMENTS = ('acid', 'cold', 'fire', 'lightning', 'poison', 'thunder')


@pytest.mark.parametrize('model_name', ['SpellRequest', 'SpellRollRequest', 'ReadyActionRequest'])
def test_http_choice_is_preserved_and_illegal_type_rejected(model_name):
    from api.combat import schemas
    from pydantic import ValidationError
    model = getattr(schemas, model_name)
    fields = {'request_id': 'r', 'combat_id': 'c', 'expected_turn_token': '1:0:actor',
              'caster_id': 'actor', 'entity_id': 'actor', 'action_type': 'spell',
              'spell_name': '繁彩球', 'spell_level': 1}
    assert model(**fields, spell_damage_type='poison').model_dump()['spell_damage_type'] == 'poison'
    with pytest.raises(ValidationError):
        model(**fields, spell_damage_type='force')


def fixed_dice(calls):
    def roll(notation):
        calls.append(notation)
        count, sides = map(int, re.fullmatch(r'(\d+)d(\d+)', notation).groups())
        assert sides == 8
        return {'notation': notation, 'rolls': [3] * count, 'bonus': 0,
                'total': 3 * count}
    return roll


@pytest.mark.parametrize('element', ELEMENTS)
def test_selected_element_owns_raw_components_despite_catalog_alternatives(element):
    from services.combat_chromatic_orb_service import (
        prepare_chromatic_orb_plan, bind_chromatic_orb_plan, resolve_chromatic_orb_damage,
    )
    from services.combat_spell_damage_component_service import resolve_spell_damage_components
    catalog = {**deepcopy(ORB), 'damage_type': 'fire', 'damage_types': list(ELEMENTS),
               'damage_components': [{'damage_type': 'cold'}]}
    original = deepcopy(catalog)
    plan = prepare_chromatic_orb_plan(catalog, 1, element)
    bound = bind_chromatic_orb_plan(catalog, plan)
    calls = []
    total, detail = resolve_chromatic_orb_damage(plan, roll_dice_func=fixed_dice(calls))
    components = resolve_spell_damage_components('繁彩球', bound,
        dice_detail=detail, total_damage=total)
    assert total == 9 and calls == ['3d8']
    assert {item['damage_type'] for item in components} == {element}
    assert all(item['magical'] is True for item in components)
    assert sum(item['damage'] for item in components) == 9
    assert bound['damage_type'] == element and 'damage_types' not in bound
    assert 'damage_components' not in bound and catalog == original


@pytest.mark.parametrize('level,critical', [(1, False), (2, True), (4, False), (9, True)])
def test_original_level_plan_survives_catalog_mutation_and_critical(level, critical):
    from services.combat_chromatic_orb_service import (
        prepare_chromatic_orb_plan, bind_chromatic_orb_plan, resolve_chromatic_orb_damage,
    )
    from services.combat_spell_resolution_service import apply_spell_critical_damage
    from services.combat_spell_damage_component_service import resolve_spell_damage_components
    catalog = deepcopy(ORB)
    plan = prepare_chromatic_orb_plan(catalog, level, 'poison')
    saved = deepcopy(plan)
    catalog.update(damage_type='fire', damage_dice='99d20', upcast_dice='99d20')
    calls = []
    total, detail = resolve_chromatic_orb_damage(plan, roll_dice_func=fixed_dice(calls))
    total, detail = apply_spell_critical_damage(total, detail, is_crit=critical,
        roll_dice=fixed_dice(calls))
    components = resolve_spell_damage_components('繁彩球', bind_chromatic_orb_plan(catalog, plan),
        dice_detail=detail, total_damage=total)
    assert total == (level + 2) * 3 * (2 if critical else 1)
    assert calls == [f'{level + 2}d8'] * (2 if critical else 1)
    assert {item['damage_type'] for item in components} == {'poison'}
    assert sum(item['damage'] for item in components) == total and plan == saved


@pytest.mark.parametrize('choice', [None, 'force', 'fire,poison', True])
def test_fresh_orb_needs_one_valid_explicit_choice(choice):
    from services.combat_chromatic_orb_service import prepare_chromatic_orb_plan
    with pytest.raises(HTTPException) as error:
        prepare_chromatic_orb_plan(ORB, 1, choice)
    assert error.value.status_code == 400


def test_other_spells_cannot_claim_orb_choice_and_old_paid_plan_is_not_invented():
    from services.combat_chromatic_orb_service import prepare_chromatic_orb_plan, bind_chromatic_orb_plan
    other = {'name_en': 'Ray of Frost', 'level': 0}
    assert prepare_chromatic_orb_plan(other, 0, None) is None
    with pytest.raises(HTTPException):
        prepare_chromatic_orb_plan(other, 0, 'cold')
    with pytest.raises(HTTPException) as error:
        bind_chromatic_orb_plan(ORB, None)
    assert error.value.status_code == 409


@pytest.mark.parametrize('change', [{'version': 2}, {'damage_type': 'force'},
                                  {'damage_dice': '3d20'}, {'spell_level': True}])
def test_malformed_saved_plan_is_rejected_before_rolling(change):
    from services.combat_chromatic_orb_service import prepare_chromatic_orb_plan, resolve_chromatic_orb_damage
    plan = {**prepare_chromatic_orb_plan(ORB, 1, 'cold'), **change}
    calls = []
    with pytest.raises(HTTPException) as error:
        resolve_chromatic_orb_damage(plan, roll_dice_func=fixed_dice(calls))
    assert error.value.status_code == 409 and calls == []


@pytest.fixture
def reviewed_orb_header(monkeypatch):
    # Isolate material matching from root-owned source manifest changes. Formal
    # HTTP tests use the real manifest; this is not source verification evidence.
    from services import spell_component_service
    original = spell_component_service.component_definition
    def definition(spell):
        if spell.get('name_en') == 'Chromatic Orb':
            return {'spell_id': '5e_2014:spell:chromatic-orb', 'components': ['V', 'S', 'M'],
                    'material_text': 'a diamond worth at least 50 gp',
                    'source_url': 'user-provided:phb2014-chinese/page174'}
        return original(spell)
    monkeypatch.setattr(spell_component_service, 'component_definition', definition)


def diamond(value=5000, **fields):
    return {'name': 'Diamond', 'material_kind': 'diamond', 'material_value_cp': value,
            'quantity': 1, **fields}


@pytest.mark.parametrize('gear', [[], ['Component Pouch'], [{'name': 'Arcane Focus', 'held': True}],
    [diamond(4999)], [diamond(2500, quantity=2)],
    [{'name': 'Diamond Dust (100 gp)'}], [diamond(0, cost=5000)]])
def test_one_actual_valuable_diamond_cannot_be_replaced(gear, reviewed_orb_header):
    from services.spell_material_service import material_error
    actor = {'char_class': 'Wizard', 'equipment': {'gear': gear, 'gold': 9999}}
    original = deepcopy(actor)
    assert '材料' in (material_error(actor, ORB) or '')
    assert actor == original


@pytest.mark.parametrize('held', [False, True])
def test_diamond_is_reusable_but_full_hands_still_need_it_held(held, reviewed_orb_header):
    from services.spell_material_service import material_error, plan_spell_material, pay_spell_material, material_receipt
    gem = diamond(5000, held=held, instance_id='orb-gem')
    actor = {'char_class': 'Fighter', 'subclass': 'Eldritch Knight', 'level': 3,
             'equipment': {'gear': [gem], 'gold': 777,
                           'shield': {'name': 'Shield', 'equipped': True}}}
    if not held:
        actor['equipment']['weapons'] = [{'name': 'Longsword', 'equipped': True}]
        assert '空手' in (material_error(actor, ORB) or '')
        actor['equipment']['weapons'] = []
    original = deepcopy(actor)
    plan = plan_spell_material(actor, ORB)
    assert plan is not None and plan.hand_use == ('held' if held else 'accessible')
    receipt = material_receipt(plan)
    assert receipt['consumed'] is False
    pay_spell_material(actor, plan)
    assert actor == original
    assert plan_spell_material(actor, ORB) is not None
