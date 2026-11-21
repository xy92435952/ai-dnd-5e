"""Build audited component metadata offline; never infer missing book text.

Inputs are the official SRD 5.1 PDF, its page-delimited text extraction, and
the public legacy Absorb Elements page. The existing identity manifest defines
scope. This does not add spells to the registry or implement material costs.
"""
import argparse
from bisect import bisect_right
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
ABSORB_URL = 'https://www.dndbeyond.com/spells/2368-absorb-elements'


def normalize(value):
    value = unicodedata.normalize('NFKC', value).replace('\xad', '')
    for char in ('‐', '‑'):
        value = value.replace(char, '-')
    return ' '.join(re.sub('-{2,}', '-', value).replace('’', "'").split())


def srd_components(raw, rows):
    chunks = re.split(r'=== PDF PAGE (\d+) ===', raw)
    if len(chunks) < 3:
        raise ValueError('Missing PDF page delimiters')
    text, starts, pages = '', [], []
    names = {normalize(row['name_en']) for row in rows}
    for number, body in zip(chunks[1::2], chunks[2::2]):
        starts.append(len(text))
        pages.append(int(number))
        # Preserve exact heading boundaries before collapsing PDF whitespace:
        # Invisibility and See Invisibility have the same level, as do several
        # other suffix names. A word boundary alone is not sufficient.
        body = '\n'.join('SPELL_HEADER ' + normalize(line) if normalize(line) in names else line
                         for line in body.splitlines())
        text += normalize(re.sub(r'System Reference Document 5\.1 \d+', '', normalize(body))) + ' '
    result = {}
    for row in rows:
        name = normalize(row['name_en'])
        level = r'\w+ cantrip' if row['level'] == 0 else str(row['level']) + r'(?:st|nd|rd|th)-level \w+'
        pattern = 'SPELL_HEADER ' + re.escape(name) + ' ' + level + r'(?: \(ritual\))? Casting Time:'
        matches = list(re.finditer(pattern, text, re.I))
        if len(matches) != 1:
            raise ValueError(f'Ambiguous or absent spell header: {name}')
        start = matches[0].start()
        end = text.find('Duration:', start, start + 1100)
        header = text[start:end + len('Duration:')] if end >= 0 else ''
        component = re.search(r'Components: ([VSM](?:,\s*[VSM])*)\s*(\([^)]*\))?\s*Duration:', header)
        if component is None:
            raise ValueError(f'Malformed component header: {name}')
        parts = component[1].replace(' ', '').split(',')
        material = (component[2] or '').strip('()') or None
        if ('M' in parts) != bool(material):
            raise ValueError(f'Material/header mismatch: {name}')
        result[name] = {'level': row['level'], 'components': parts, 'material_text': material,
                        'pdf_page': pages[bisect_right(starts, start) - 1]}
    return result


def absorb_components(document):
    def plain(value):
        return normalize(unescape(re.sub(r'<[^>]+>', '', value)))
    headings = re.findall(r'<h1\b[^>]*>(.*?)</h1>', document, re.S)
    if not any(plain(value) == 'Absorb Elements' for value in headings):
        raise ValueError('Not the public Absorb Elements page (possibly an access gate)')
    match = re.search(r'<div class="ddb-statblock-item ddb-statblock-item-components">(.*?)'
                      r'(?=<div class="ddb-statblock-item )', document, re.S)
    if not match or plain(match[1]) != 'Components S':
        raise ValueError('Unexpected Absorb Elements components; review the source')
    return {'level': 1, 'components': ['S'], 'material_text': None}


def build(srd_pdf, srd_text, absorb_html):
    audit = json.loads((ROOT / 'docs/eldritch-spell-srd-crosscheck.json').read_text(encoding='utf-8'))
    if sha256(srd_pdf).hexdigest() != audit['sha256']:
        raise ValueError('SRD PDF differs from the reviewed 5.1 source')
    identities = json.loads((ROOT / 'backend/data/spell_identities_2014.json').read_text(encoding='utf-8'))['entries']
    aliases = {normalize(name): entry for entry in identities for name in [entry['canonical_name'], *entry['aliases']]}
    rows = srd_components(srd_text.decode('utf-8'), audit['rows'])
    entries = []
    for name, row in rows.items():
        page = row.pop('pdf_page')
        entries.append({'spell_id': aliases[name]['spell_id'], 'rules_version': '5e_2014', **row,
            'source_url': audit['source_url'] + f'#page={page}', 'source_key': 'srd51',
            'verification': 'official_component_header_only'})
    entries.append({'spell_id': aliases['Absorb Elements']['spell_id'], 'rules_version': '5e_2014',
        **absorb_components(absorb_html.decode('utf-8')), 'source_url': ABSORB_URL,
        'source_key': 'absorb_elements', 'verification': 'official_component_header_only'})
    covered = {entry['spell_id'] for entry in entries}
    scope = [entry for entry in identities if 'PHB2014' in entry['books']
             or entry['canonical_name'] in {'Absorb Elements', 'Shadow Blade', 'Toll the Dead'}]
    if len(entries) != 124 or len(scope) != 135 or len(covered) != len(entries):
        raise ValueError('Reviewed E roster changed; audit the scope before regenerating')
    from scripts.spell_reviewed_header_supplements import add_reviewed_headers
    document = {'manifest_version': 1, 'rules_version': '5e_2014', 'attribution': audit['attribution'],
        'scope': 'E: PHB2014 Wizard 0-4 and the three existing XGE spells; components only',
        'sources': {'srd51': {'url': audit['source_url'], 'sha256': audit['sha256'],
                            'extracted_text_sha256': sha256(srd_text).hexdigest()},
                    'absorb_elements': {'url': ABSORB_URL, 'sha256': sha256(absorb_html).hexdigest()}},
        'entries': sorted(entries, key=lambda entry: entry['spell_id']),
        'pending': [{'spell_id': entry['spell_id'], 'reason': 'official_component_text_not_reviewed'}
                    for entry in sorted(scope, key=lambda entry: entry['spell_id']) if entry['spell_id'] not in covered]}
    return add_reviewed_headers(document, kind='component')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ('srd-pdf', 'srd-text', 'absorb-html', 'output'):
        parser.add_argument('--' + argument, type=Path, required=True)
    args = parser.parse_args()
    document = build(args.srd_pdf.read_bytes(), args.srd_text.read_bytes(), args.absorb_html.read_bytes())
    args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Audited components: {len(document['entries'])}; pending: {len(document['pending'])}")


if __name__ == '__main__':
    main()
