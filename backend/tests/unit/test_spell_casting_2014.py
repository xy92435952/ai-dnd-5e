from copy import deepcopy
import json
from pathlib import Path

import pytest

from scripts.build_spell_casting_2014 import casting_cadence, srd_casting
from services.spell_casting_time_service import build_casting_index, casting_definition


def manifest():
    return json.loads((Path(__file__).resolve().parents[2] / 'data/spell_casting_2014.json').read_text('utf-8'))


def test_reviewed_counts_do_not_grant_execution_or_ritual_rights():
    rows = build_casting_index(manifest())
    assert len(rows) == 123 and len(manifest()['pending']) == 12
    assert sum(row['kind'] == 'long' for row in rows.values()) == 16
    assert sum(row['ritual'] for row in rows.values()) == 13
    from services.spell_service import spell_service
    from services.rule_support_service import spell_admission_error
    assert spell_service.get('Mending') is None
    assert spell_admission_error('操控死者', spell_service.get('操控死者'))
    assert casting_definition({'name_en': 'Animate Dead', 'level': 5}) is None
    for name in ['Absorb Elements', 'Shadow Blade', 'Toll the Dead', 'Blade Ward', 'Invented']:
        assert casting_definition({'name_en': name}) is None
    assert casting_definition({'name_en': 'Mending', 'rules_version': '5e_2024'}) is None


@pytest.mark.parametrize('name,kind,rounds,ritual', [
    ('Mending', 'long', 10, False), ('Identify', 'long', 10, True),
    ('Find Familiar', 'long', 600, True), ('Clairvoyance', 'long', 100, False),
    ('Glyph of Warding', 'long', 600, False), ('Water Breathing', 'action', None, True),
    ('Feather Fall', 'reaction', None, False), ('Misty Step', 'bonus_action', None, False),
    ('Minor Illusion', 'action', None, False), ('See Invisibility', 'action', None, False),
])
def test_exact_cadence_and_mutation_isolation(name, kind, rounds, ritual):
    row = casting_definition({'name_en': name})
    assert (row['kind'], row['rounds'], row['ritual']) == (kind, rounds, ritual)
    row['rounds'] = 9999
    assert casting_definition({'name_en': name})['rounds'] == rounds


@pytest.mark.parametrize('change', ['duplicate', 'overlap', 'version', 'duration', 'kind', 'ritual', 'source'])
def test_corrupt_fact_rejected(change):
    data = manifest()
    row = data['entries'][0]
    if change == 'duplicate': data['entries'].append(deepcopy(row))
    elif change == 'overlap': data['pending'].append({'spell_id': row['spell_id']})
    elif change == 'version': row['rules_version'] = '5e_2024'
    elif change == 'duration': row['rounds'] = 1
    elif change == 'kind': row['kind'] = 'reaction'
    elif change == 'ritual': row['ritual'] = 1
    elif change == 'source': row['source_url'] = 'https://example.com'
    with pytest.raises(ValueError): build_casting_index(data)


@pytest.mark.parametrize('time', ['1 turn', '0 minutes', '0.1 hours', '1 action or 1 minute', '1 reaction'])
def test_unknown_cadence_not_inferred(time):
    with pytest.raises(ValueError): casting_cadence(time)


def test_exact_pdf_headings_and_page_boundaries():
    raw = '''=== PDF PAGE 1 ===
See Invisibility
2nd-level divination
Casting Time: 1 action Range: Self Components: V S Duration: 1 hour
Invisibility
2nd-level illusion
Casting Time: 1 action Range: Touch Components: V S Duration: 1 hour
Identify
1st-level divination (ritual)
Casting Time:
=== PDF PAGE 2 ===
System Reference Document 5.1 2
1 minute Range: Touch Components: V S Duration: Instantaneous
'''
    rows = srd_casting(raw, [{'name_en': 'Invisibility', 'level': 2}, {'name_en': 'Identify', 'level': 1}])
    assert rows['Identify']['rounds'] == 10 and rows['Identify']['pdf_page'] == 1
    assert rows['Invisibility']['kind'] == 'action'
    with pytest.raises(ValueError): srd_casting(raw, [{'name_en': 'Identify', 'level': 4}])
    with pytest.raises(ValueError): srd_casting(raw + raw, [{'name_en': 'Identify', 'level': 1}])
