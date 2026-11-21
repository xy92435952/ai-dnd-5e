"""Build casting-time facts from the already reviewed official SRD 5.1 archive.

This manifest does not grant ritual casting or implement a spell's effect.
The other books' missing text remains pending; no catalog fallback is used.
"""
import argparse
from bisect import bisect_right
from hashlib import sha256
import json
from pathlib import Path
import re

from scripts.build_spell_components_2014 import ROOT, normalize
from services.spell_casting_time_service import casting_cadence


def srd_casting(raw, rows):
    chunks = re.split(r'=== PDF PAGE (\d+) ===', raw)
    if len(chunks) < 3:
        raise ValueError('Missing PDF page delimiters')
    text, starts, pages = '', [], []
    names = {normalize(row['name_en']) for row in rows}
    for number, body in zip(chunks[1::2], chunks[2::2]):
        starts.append(len(text))
        pages.append(int(number))
        body = '\n'.join('SPELL_HEADER ' + normalize(line) if normalize(line) in names else line
                         for line in body.splitlines())
        text += normalize(re.sub(r'System Reference Document 5\.1 \d+', '', normalize(body))) + ' '
    result = {}
    for row in rows:
        name = normalize(row['name_en'])
        level = r'\w+ cantrip' if row['level'] == 0 else str(row['level']) + r'(?:st|nd|rd|th)-level \w+'
        matches = list(re.finditer('SPELL_HEADER ' + re.escape(name) + ' ' + level
            + r'( \(ritual\))? Casting Time: (.*?) Range:', text, re.I))
        if len(matches) != 1 or 'SPELL_HEADER' in matches[0][2] or len(matches[0][2]) > 600:
            raise ValueError(f'Ambiguous or absent casting header: {name}')
        match = matches[0]
        result[name] = {'level': row['level'], 'casting_time': match[2], 'ritual': bool(match[1]),
            **casting_cadence(match[2]), 'pdf_page': pages[bisect_right(starts, match.start()) - 1]}
    return result


def build(srd_text):
    audit = json.loads((ROOT / 'docs/eldritch-spell-srd-crosscheck.json').read_text(encoding='utf-8'))
    components = json.loads((ROOT / 'backend/data/spell_components_2014.json').read_text(encoding='utf-8'))
    expected = components['sources']['srd51']['extracted_text_sha256']
    if sha256(srd_text).hexdigest() != expected:
        raise ValueError('SRD text differs from the reviewed 5.1 archive')
    identities = json.loads((ROOT / 'backend/data/spell_identities_2014.json').read_text(encoding='utf-8'))['entries']
    aliases = {normalize(name): entry for entry in identities for name in [entry['canonical_name'], *entry['aliases']]}
    rows = srd_casting(srd_text.decode('utf-8'), audit['rows'])
    entries = []
    for name, row in rows.items():
        page = row.pop('pdf_page')
        entries.append({'spell_id': aliases[name]['spell_id'], 'rules_version': '5e_2014', **row,
            'source_url': audit['source_url'] + f'#page={page}', 'verification': 'official_casting_header_only'})
    scope = [row for row in identities if 'PHB2014' in row['books']
             or row['canonical_name'] in {'Absorb Elements', 'Shadow Blade', 'Toll the Dead'}]
    covered = {row['spell_id'] for row in entries}
    if len(entries) != 123 or len(scope) != 135 or len(covered) != 123:
        raise ValueError('Reviewed E roster changed; review before rebuilding')
    from scripts.spell_reviewed_header_supplements import add_reviewed_headers
    document = {'manifest_version': 1, 'rules_version': '5e_2014', 'attribution': audit['attribution'],
        'scope': 'E casting-time headers only; ritual eligibility and spell execution are separate',
        'source': {'url': audit['source_url'], 'pdf_sha256': audit['sha256'], 'text_sha256': expected},
        'entries': sorted(entries, key=lambda row: row['spell_id']),
        'pending': [{'spell_id': row['spell_id'], 'reason': 'official_casting_text_not_reviewed'}
                    for row in sorted(scope, key=lambda row: row['spell_id']) if row['spell_id'] not in covered]}
    return add_reviewed_headers(document, kind='casting')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--srd-text', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = build(args.srd_text.read_bytes())
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(f"Casting headers: {len(result['entries'])}; pending: {len(result['pending'])}")
