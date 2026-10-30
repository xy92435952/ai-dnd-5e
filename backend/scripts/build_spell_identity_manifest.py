"""Build/check the initial B07 identity seed from the reviewed source snapshot.

This is metadata only: it must never install executable spells. Once published,
IDs in the checked-in manifest are persistent identifiers; renaming a canonical
source name requires an explicit compatibility migration, not blind regeneration.
"""
import argparse
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]


def build_manifest():
    audit = json.loads((ROOT / 'docs/eldritch-spell-inventory.json').read_text(encoding='utf-8'))
    entries = []
    for row in sorted(audit['rows'], key=lambda item: item['name_en']):
        slug = re.sub(r'[^a-z0-9]+', '-', row['name_en'].lower()).strip('-')
        entries.append({'spell_id': '5e_2014:spell:' + slug,
            'canonical_name': row['name_en'], 'rules_version': '5e_2014', 'books': row['books'],
            'aliases': sorted({row['name_en'], *(entry['name_en'] for entry in row['source_entries'])}),
            'source_urls': sorted({entry['url'] for entry in row['source_entries']}),
            'verification': 'official_legacy_wizard_index_only'})
    return {'manifest_version': 1, 'scope': 'B07 Wizard 0-4 source identities; not executable spell definitions',
        'source_index_sha256': audit['index_sha256'], 'entries': entries}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    path = ROOT / 'backend/data/spell_identities_2014.json'
    document = json.dumps(build_manifest(), ensure_ascii=False, indent=2) + '\n'
    if args.check:
        assert path.read_text(encoding='utf-8') == document, 'Identity seed drift: inspect aliases and preserve published IDs'
    else:
        if path.exists() and path.read_text(encoding='utf-8') != document:
            raise SystemExit('Refusing to replace existing identity manifest; review a compatibility migration explicitly')
        path.write_text(document, encoding='utf-8', newline='\n')
    print(f'Identity seed: {len(build_manifest()["entries"])} entries; no spells enabled')
