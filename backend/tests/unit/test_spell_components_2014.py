from copy import deepcopy
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from scripts.build_spell_components_2014 import srd_components, absorb_components
from services.spell_component_service import component_definition, build_component_index
from services.spell_material_service import material_error, material_requirement, plan_spell_material


def manifest():
    return json.loads((Path(__file__).resolve().parents[2] / 'data/spell_components_2014.json').read_text(encoding='utf-8'))


def test_reviewed_roster_remains_separate_from_pending_and_execution():
    data = manifest()
    assert len(build_component_index(data)) == 124
    assert len(data['pending']) == 11
    assert 'Creative Commons Attribution 4.0' in data['attribution']
    for name in ['Shadow Blade', 'Toll the Dead', 'Blade Ward', 'Made Up Spell']:
        assert component_definition({'name_en': name}) is None
    assert component_definition({'name_en': 'Animate Dead', 'level': 5}) is None
    assert component_definition({'name_en': 'Shield', 'rules_version': '5e_2024'}) is None
    assert material_requirement({'name_en': 'Mage Armor', 'rules_version': '5e_2024'}) is None
    # The definition can be audited without its M provider/cost executor.
    assert component_definition({'name_en': 'Gentle Repose'})['material_text']
    assert material_requirement({'name_en': 'Gentle Repose'}) is None
    # Priced materials were connected in E00-4a batch 17, without an executor.
    assert material_requirement({'name_en': 'Identify'})['cost_gp'] == 100


@pytest.mark.parametrize('name,parts,material', [
    ('Shield', ['V', 'S'], None), ('Misty Step', ['V'], None),
    ('Counterspell', ['S'], None), ('Absorb Elements', ['S'], None),
    ('Magic Missile', ['V', 'S'], None), ('Gentle Repose', ['V', 'S', 'M'], 'a pinch of salt'),
    ("Nystul's Magic Aura", ['V', 'S', 'M'], 'a small square of silk'),
    ('Fireball', ['V', 'S', 'M'], 'a tiny ball of bat guano'),
    ('Stoneskin', ['V', 'S', 'M'], 'diamond dust worth 100 gp'),
])
def test_specific_2014_headers_and_aliases(name, parts, material):
    definition = component_definition({'name_en': name})
    assert definition['components'] == parts
    assert definition['material_text'] is None if material is None else material in definition['material_text']
    definition['components'].clear()
    assert component_definition({'name_en': name})['components'] == parts


@pytest.mark.parametrize('change', ['duplicate', 'overlap', 'version', 'material', 'parts', 'source'])
def test_manifest_rejects_ambiguous_or_unreviewed_facts(change):
    data = manifest()
    row = data['entries'][0]
    if change == 'duplicate': data['entries'].append(deepcopy(row))
    elif change == 'overlap': data['pending'].append({'spell_id': row['spell_id']})
    elif change == 'version': row['rules_version'] = '5e_2024'
    elif change == 'material': row['material_text'] = 'invented'
    elif change == 'parts': row['components'] = ['S', 'S']
    elif change == 'source': row['source_url'] = 'https://example.com/unreviewed'
    with pytest.raises(ValueError): build_component_index(data)


def test_pdf_parser_uses_exact_heading_level_and_page_continuations():
    raw = '''=== PDF PAGE 1 ===
See Invisibility
2nd-level divination
Casting Time: 1 action Range: Self Components: V, S, M (salt) Duration: 1 hour
Invisibility
2nd-level illusion
Casting Time: 1 action Range: Touch Components: V, S, M (eyelash)
=== PDF PAGE 2 ===
System Reference Document 5.1 2
Duration: 1 hour
Magic Missile
1st-level evocation
Casting Time: 1 action Range: 120 feet Components: V, S Duration: Instantaneous
Other Spell
1st-level evocation Casting Time: 1 action Range: Self Components: V, S, M (wood) Duration: Instantaneous
'''
    rows = srd_components(raw, [{'name_en': 'Invisibility', 'level': 2}, {'name_en': 'Magic Missile', 'level': 1}])
    assert rows['Invisibility']['material_text'] == 'eyelash'
    assert rows['Invisibility']['pdf_page'] == 1
    assert rows['Magic Missile']['material_text'] is None
    with pytest.raises(ValueError, match='header'):
        srd_components(raw, [{'name_en': 'Invisibility', 'level': 4}])


def test_source_parser_rejects_store_and_comment_only_pages():
    for document in ['<h1>Store</h1>Components S', '<h1>Absorb Elements</h1><p>Components S</p>']:
        with pytest.raises(ValueError): absorb_components(document)


@pytest.mark.parametrize('name,blocked', [('Magic Missile', True), ('Misty Step', True),
    ('Fireball', True), ('Counterspell', False), ('Absorb Elements', False)])
@pytest.mark.parametrize('condition', ['silenced', 'gagged'])
def test_verbal_check_does_not_silence_pure_somatic_spells(name, blocked, condition):
    caster = {'conditions': [condition], 'equipment': {}}
    before = deepcopy(caster)
    error = material_error(caster, {'name_en': name})
    assert bool(error) is blocked
    if blocked: assert '言语' in error
    assert caster == before


@pytest.mark.parametrize('equipment,feat,allowed', [
    ({}, False, True),
    ({'weapons': [{'name': 'Greatsword', 'equipped': True}]}, False, True),
    ({'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}, False, False),
    ({'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}, True, True),
    ({'gear': [{'name': 'Arcane Focus', 'held': True}, {'name': 'Torch', 'held': True}]}, True, False),
    ({'gear': [{'name': 'Arcane Focus', 'held': True}], 'weapons': [{'name': 'Sword', 'equipped': True}]}, False, False),
    ({'gear': [{'name': 'Arcane Focus', 'held': True}], 'weapons': [{'name': 'Sword', 'equipped': True}]}, True, True),
    ({'gear': [{'name': 'Torch', 'held': True}], 'shield': {'name': 'Shield'}}, True, True),
])
def test_no_material_somatic_needs_empty_or_war_caster_weapon_hand(equipment, feat, allowed):
    # Armor proficiency and War Caster's somatic exception are independent.
    caster = {'char_class': 'Fighter', 'subclass': 'Eldritch Knight', 'level': 3,
              'equipment': equipment, 'feats': ['战争施法者'] if feat else []}
    before = deepcopy(caster)
    error = material_error(caster, {'name_en': 'Magic Missile'})
    assert (error is None) is allowed
    if not allowed:
        assert '姿势成分需要一只空手' in error
    assert material_error(caster, {'name_en': 'Misty Step'}) is None
    assert caster == before


def test_grapple_hand_is_shared_with_material_check_and_never_removed_by_focus():
    caster = {'id': 'a', 'equipment': {'gear': [{'name': 'Arcane Focus', 'held': True}]}}
    target = {'id': 'b', 'conditions': ['grappled'], 'condition_durations': {'grappled': {'source_id': 'a'}}}
    spell = {'name_en': 'Counterspell'}
    assert '空手' in material_error(caster, spell, others=[target, target])
    target['conditions'] = []
    assert material_error(caster, spell, others=[target]) is None


@pytest.mark.parametrize('effect', [True, {'concentration_advantage': True}, {'somatic_weapon_shield': True}])
def test_war_caster_does_not_waive_material_and_legacy_derived_is_supported(effect):
    caster = {'char_class': 'Fighter', 'subclass': 'Eldritch Knight', 'level': 3,
              'derived': {'feat_effects': {'War Caster': effect}},
              'equipment': {'weapons': [{'name': 'Sword', 'equipped': True}], 'shield': {'name': 'Shield'}}}
    assert plan_spell_material(caster, {'name_en': 'Magic Missile'}) is None
    assert '缺少施法材料' in material_error(caster, {'name_en': 'Mage Armor'})
    caster['equipment']['gear'] = ['Component Pouch']
    assert '空手' in material_error(caster, {'name_en': 'Mage Armor'})
