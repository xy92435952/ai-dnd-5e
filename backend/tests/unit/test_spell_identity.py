from copy import deepcopy
import json
from pathlib import Path

import pytest

from services.spell_identity_service import build_identity_index, identity_for_catalog_spell
from services.spell_service import SPELL_REGISTRY, spell_service


def test_source_aliases_and_display_translation_have_one_stable_identity():
    a = identity_for_catalog_spell('酸箭', {'name_en': 'Acid Arrow'})
    b = identity_for_catalog_spell('另一个译名', {'name_en': '  Melf’s   Acid Arrow '})
    assert a == b
    assert a['spell_id'] == '5e_2014:spell:acid-arrow'
    assert a['books'] == ['PHB2014']
    assert a['verification'] == 'official_legacy_wizard_index_only'


def test_modern_and_unreviewed_spells_do_not_gain_legacy_source_claims():
    assert identity_for_catalog_spell('陌生法术', {'name_en': 'Unreviewed Spell'}) is None
    assert identity_for_catalog_spell('火球术', {'name_en': 'Fireball', 'rules_version': '5e_2024'}) is None


def test_returned_metadata_and_supplied_annotations_cannot_mutate_source_identity():
    original = identity_for_catalog_spell('火球术', {'name_en': 'Fireball'})
    changed = identity_for_catalog_spell('火球术', {'name_en': 'Fireball', 'identity': {'books': ['TCE']}})
    changed['books'].append('TCE')
    changed['aliases'].clear()
    assert identity_for_catalog_spell('火球术', {'name_en': 'Fireball'}) == original


def test_metadata_does_not_install_missing_spells_change_rules_or_mutate_registry():
    before = deepcopy(SPELL_REGISTRY)
    catalog = spell_service.get_all()
    assert len(catalog) == len(before) == 109
    animal_speech = next(row for row in catalog if row['name_en'] == 'Speak with Animals')
    assert 'Ranger' in animal_speech['classes'] and animal_speech['level'] == 1
    assert animal_speech['support']['combat_mode'] == 'unavailable'
    assert {row['name'] for row in catalog} == set(before)
    assert sum(row['identity'] is not None for row in catalog) == 62
    assert next(row['identity']['spell_id'] for row in catalog if row['name_en'] == 'Cure Wounds') == '5e_2014:spell:cure-wounds'
    assert not any(row['name_en'] == 'Find Familiar' for row in catalog)
    assert SPELL_REGISTRY == before
    for row in catalog:
        assert {key: row[key] for key in before[row['name']]} == before[row['name']]
    assert next(row for row in catalog if row['name_en'] == 'Mage Hand')['support']['status'] == 'narrative'
    assert next(row for row in catalog if row['name_en'] == 'Animate Dead')['level'] == 5  # Still a tracked E defect.


@pytest.mark.parametrize('corruption', ['alias_collision', 'duplicate_id', 'modern', 'unreviewed_book', 'support_claim'])
def test_invalid_identity_manifests_fail_visibly(corruption):
    a = identity_for_catalog_spell('Fireball', {})
    b = identity_for_catalog_spell('Shield', {})
    if corruption == 'alias_collision':
        b['aliases'].append('Fireball')
    elif corruption == 'duplicate_id':
        b['spell_id'] = a['spell_id']
    elif corruption == 'modern':
        b['rules_version'] = '5e_2024'
    elif corruption == 'unreviewed_book':
        b['books'] = ['Homebrew']
    else:
        b['verification'] = 'complete'
    with pytest.raises(ValueError):
        build_identity_index({'manifest_version': 1, 'entries': [a, b]})


def test_manifest_matches_frozen_b07_official_roster_without_extra_optional_list_claims():
    root = Path(__file__).resolve().parents[3]
    manifest = json.loads((root / 'backend/data/spell_identities_2014.json').read_text(encoding='utf-8'))
    roster = json.loads((root / 'docs/eldritch-spell-inventory.json').read_text(encoding='utf-8'))
    assert len(manifest['entries']) == 192
    assert manifest['source_index_sha256'] == roster['index_sha256']
    assert {row['canonical_name'] for row in manifest['entries']} == {row['name_en'] for row in roster['rows']}
    assert len({row['spell_id'] for row in manifest['entries']}) == 192
