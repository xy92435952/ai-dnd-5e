"""Bounded source unlock: one XGE original-book entry, not a catalog promotion."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from services.spell_component_service import build_component_index, component_definition
from services.spell_casting_time_service import build_casting_index, casting_definition
from services.spell_service import SPELL_REGISTRY, spell_service
from services.character_options_service import build_character_options
from services.pact_tome_service import grant
from services.spell_material_service import plan_spell_material

DATA = Path(__file__).resolve().parents[2] / 'data'
SID = '5e_2014:spell:toll-the-dead'

def document(kind):
    return json.loads((DATA / ('spell_components_2014.json' if kind == 'component' else 'spell_casting_2014.json')).read_text('utf-8'))

@pytest.mark.parametrize('kind,builder', [('component', build_component_index), ('casting', build_casting_index)])
def test_original_book_header_is_reviewed_without_claiming_srd_or_translation(kind, builder):
    rows = builder(document(kind))
    assert SID in rows
    row = rows[SID]
    assert row['verification'] == f'third_party_hosted_original_book_{kind}_header'
    assert row['source_key'] == 'xge_original_book_153'
    assert row['level'] == 0
    if kind == 'component':
        assert row['components'] == ['V', 'S'] and row['material_text'] is None
    else:
        assert row['casting_time'] == '1 action' and not row['ritual']
        assert row['kind'] == 'action' and row['rounds'] is None
    assert '5e_2014:spell:shadow-blade' not in rows
    for spell in ['chromatic-orb', 'ray-of-sickness']:
        assert rows['5e_2014:spell:'+spell]['verification'] == f'user_provided_translation_{kind}_header'

@pytest.mark.parametrize('kind,builder', [('component', build_component_index), ('casting', build_casting_index)])
@pytest.mark.parametrize('tamper', ['official_label', 'identity', 'page', 'provenance', 'errata', 'header'])
def test_unreviewed_book_entries_and_forged_headers_remain_rejected(kind, builder, tamper):
    data = document(kind)
    row = next((r for r in data['entries'] if r['spell_id'] == SID), None)
    assert row is not None, 'Toll header is still pending'
    source = (data['sources'] if kind == 'component' else data['additional_sources'])[row['source_key']]
    if tamper == 'official_label': row['verification'] = f'official_{kind}_header_only'
    elif tamper == 'identity': row['spell_id'] = '5e_2014:spell:shadow-blade'
    elif tamper == 'page': source['printed_page'] = 170
    elif tamper == 'provenance': source['provenance'] = 'official_hosted_pdf'
    elif tamper == 'errata': source['errata_url'] = 'https://example.com/unknown.pdf'
    elif kind == 'component': row['components'] = ['S']
    else: row['ritual'] = True
    with pytest.raises(ValueError): builder(data)

@pytest.mark.parametrize('kind', ['component', 'casting'])
def test_generator_supplement_preserves_all_other_rows_and_is_idempotent(kind):
    from scripts.spell_reviewed_header_supplements import add_reviewed_headers
    current = document(kind)
    old = deepcopy(current)
    old['entries'] = [r for r in old['entries'] if r['spell_id'] not in {
        SID, '5e_2014:spell:chromatic-orb', '5e_2014:spell:ray-of-sickness'}]
    old['pending'] = [r for r in current['pending'] if r['spell_id'] != SID] + [
        {'spell_id': s, 'reason': f'official_{kind}_text_not_reviewed'} for s in
        [SID, '5e_2014:spell:chromatic-orb', '5e_2014:spell:ray-of-sickness']]
    source_key = 'sources' if kind == 'component' else 'additional_sources'
    old[source_key] = {k:v for k,v in old.get(source_key, {}).items()
        if k not in {'phb_translation_144', 'xge_original_book_153'}}
    baseline = deepcopy(old)
    rebuilt = add_reviewed_headers(old, kind=kind)
    assert old == baseline
    assert rebuilt['entries'] == current['entries']
    assert rebuilt['pending'] == current['pending']
    assert rebuilt[source_key] == current[source_key]
    assert add_reviewed_headers(rebuilt, kind=kind) == rebuilt


def test_real_catalog_and_tome_preview_unlock_only_toll_components():
    name, spell = next((name,s) for name,s in SPELL_REGISTRY.items() if s['name_en']=='Toll the Dead')
    assert name == '法力打击'
    assert spell['save'] == 'wis' and spell.get('sight_required') is True
    assert spell.get('damage_type') == 'necrotic' and spell.get('half_on_save') is False
    assert component_definition(spell)['components'] == ['V', 'S']
    assert casting_definition(spell)['kind'] == 'action'
    rules = build_character_options(spell_service)['pact_tome_rules']
    pending = {s['name_en'] for n,s in SPELL_REGISTRY.items() if n in rules['unavailable']}
    assert pending == {'Thorn Whip'}
    caster = SimpleNamespace(id='tome-owner', char_class='Warlock', level=3, equipment={},
        class_resources={}, conditions=[], cantrips=[], feats=[])
    grant(caster, ['Toll the Dead', 'Sacred Flame', 'Mending'])
    assert plan_spell_material(caster, spell) is None
