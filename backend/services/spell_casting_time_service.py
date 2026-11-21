"""Audited casting cadence, independent of learning, ritual rights and admission."""
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
import re

from services.spell_identity_service import identity_for_catalog_spell, identity_for_id


def casting_cadence(text):
    if text in {'1 action', '1 bonus action'}:
        return {'kind': 'action' if text == '1 action' else 'bonus_action', 'rounds': None}
    if text.startswith('1 reaction, '):
        return {'kind': 'reaction', 'rounds': None}
    match = re.fullmatch(r'([1-9][0-9]*) (minute|hour)s?', text)
    if match:
        return {'kind': 'long', 'rounds': int(match[1]) * (10 if match[2] == 'minute' else 600)}
    raise ValueError(f'Unreviewed casting time: {text}')


def build_casting_index(document):
    if document.get('manifest_version') != 1 or document.get('rules_version') != '5e_2014':
        raise ValueError('Unknown casting manifest version')
    index = {}
    for row in document['entries']:
        from services.spell_source_evidence_service import reviewed_translation_header, reviewed_original_book_header
        source = (document.get('additional_sources') or {}).get(row.get('source_key'), {})
        verified = (row['verification'] == 'official_casting_header_only'
            and row['source_url'].split('#')[0] == document['source']['url']) or reviewed_translation_header(
                row, source, kind='casting') or reviewed_original_book_header(row, source, kind='casting')
        if (not identity_for_id(row['spell_id']) or row['spell_id'] in index
                or row['rules_version'] != '5e_2014' or type(row['level']) is not int
                or not 0 <= row['level'] <= 4 or type(row['ritual']) is not bool
                or not verified
                or {key: row[key] for key in ('kind', 'rounds')} != casting_cadence(row['casting_time'])):
            raise ValueError(f'Invalid casting fact: {row["spell_id"]}')
        index[row['spell_id']] = deepcopy(row)
    pending = [row['spell_id'] for row in document['pending']]
    if len(pending) != len(set(pending)) or set(pending) & set(index):
        raise ValueError('Ambiguous reviewed/pending casting facts')
    return index


@lru_cache(maxsize=1)
def _casting_index():
    path = Path(__file__).resolve().parents[1] / 'data/spell_casting_2014.json'
    return build_casting_index(json.loads(path.read_text(encoding='utf-8')))


def casting_definition(spell):
    identity = identity_for_catalog_spell(spell.get('name'), spell)
    row = _casting_index().get(identity['spell_id']) if identity else None
    if row is None or ('level' in spell and (type(spell['level']) is not int or spell['level'] != row['level'])):
        return None
    return deepcopy(row)
