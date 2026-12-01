"""Read-only, versioned source identity; separate from execution/admission.

The B07 manifest identifies official legacy Wizard 0-4 source entries. A separate
reviewed supplement identifies existing non-Wizard cantrips for cross-list grants.
Unreviewed spells remain unidentified, rather than guessed to be SRD/PHB.
This module neither rewrites saved spell names nor expands the live registry.
"""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path


def _key(name):
    return ' '.join(str(name or '').replace('’', "'").split()).casefold()


def build_identity_index(document):
    if document.get('manifest_version') != 1:
        raise ValueError('Unknown spell identity manifest version')
    index, ids = {}, set()
    for entry in document['entries']:
        spell_id = entry['spell_id']
        if spell_id in ids or not spell_id.startswith('5e_2014:spell:') or entry['rules_version'] != '5e_2014':
            raise ValueError(f'Invalid or duplicate spell identity: {spell_id}')
        if not entry['books'] or not set(entry['books']) <= {'PHB2014', 'XGE', 'TCE'}:
            raise ValueError(f'Unreviewed source book: {spell_id}')
        if entry['verification'] not in {'official_legacy_wizard_index_only', 'official_legacy_cantrip_source_only',
                'official_legacy_spell_source_only'}:
            raise ValueError(f'Source metadata cannot claim rule implementation: {spell_id}')
        ids.add(spell_id)
        for name in [entry['canonical_name'], *entry['aliases']]:
            key = _key(name)
            if not key or key in index and index[key]['spell_id'] != spell_id:
                raise ValueError(f'Ambiguous spell alias: {name}')
            index[key] = deepcopy(entry)
    return index


@lru_cache(maxsize=1)
def _identity_index():
    root = Path(__file__).resolve().parents[1] / 'data'
    base = json.loads((root/'spell_identities_2014.json').read_text(encoding='utf-8'))
    supplement = json.loads((root/'cantrip_identities_2014.json').read_text(encoding='utf-8'))
    reviewed = json.loads((root/'reviewed_spell_identities_2014.json').read_text(encoding='utf-8'))
    if supplement.get('manifest_version') != 1 or reviewed.get('manifest_version') != 1:
        raise ValueError('Unknown identity supplement version')
    return build_identity_index({**base, 'entries': [*base['entries'], *supplement['entries'], *reviewed['entries']]})


def identity_for_catalog_spell(name, spell):
    # A future explicitly different rules entry must never acquire a legacy ID
    # merely because its English name happens to be unchanged.
    if spell.get('rules_version', '5e_2014') != '5e_2014':
        return None
    identity = _identity_index().get(_key(spell.get('name_en') or name))
    return deepcopy(identity) if identity else None


@lru_cache(maxsize=1)
def _identities_by_id():
    return {row['spell_id']: row for row in _identity_index().values()}


def identity_for_id(spell_id):
    identity = _identities_by_id().get(spell_id) if isinstance(spell_id, str) else None
    return deepcopy(identity) if identity else None
