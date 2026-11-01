"""Offline rebuild/check of learning metadata from already reviewed sources.

No network, models, player databases, or executable spell definitions are used.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from services.spell_identity_service import identity_for_catalog_spell  # noqa: E402

SRD_TEXT_SHA256 = '56b1136ebcfd0e1b26d122259757ee1ca217de13b836ba41e2c37c1e315f7573'


def build(srd_path):
    raw = srd_path.read_bytes()
    if sha256(raw).hexdigest() != SRD_TEXT_SHA256:
        raise ValueError('Use the reviewed SRD 5.1 extraction; changed source requires a fresh audit.')
    text = raw.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
    start = text.index('Bard Spells')
    section = text[start:text.index('Cleric Spells', start)]
    section = re.sub(r'=== PDF PAGE \d+ ===\s*System\s+Reference\s+Document\s+5.1\s+\d+', '', section)
    parts = re.split(r'(Cantrips \(0 Level\)|[1-9](?:st|nd|rd|th) Level)', section)
    spells = {}
    for heading, body in zip(parts[1::2], parts[2::2]):
        level = 0 if heading.startswith('Cantrips') else int(heading[0])
        for item in re.split(r'\n[ \t]*\xa0[ \t]*\n', body):
            name = ' '.join(item.split())
            if not name:
                continue
            if name in spells:
                raise ValueError(f'Duplicate source spell: {name}')
            spells[name] = level
    if [list(spells.values()).count(n) for n in range(10)] != [9,20,19,15,8,16,7,10,5,3]:
        raise ValueError('Bard list extraction changed; review both columns and the page continuation.')
    bard = {
        'version':1, 'rules_version':'5e_2014',
        'scope':'SRD 5.1 Bard base list only; not all PHB or optional expanded lists; no casting implementation',
        'source_url':'https://media.dndbeyond.com/compendium-images/srd/5.1/SRD_CC_v5.1.pdf',
        'source_pages':[105,106], 'source_text_sha256':sha256(raw).hexdigest(),
        'attribution':'This work includes material from the System Reference Document 5.1 by Wizards of the Coast LLC, licensed under CC BY 4.0. Names and levels are extracted; formatting has changed.',
        'license_url':'https://creativecommons.org/licenses/by/4.0/', 'spells':spells,
    }
    index_path = ROOT / 'docs/eldritch-spell-official-index.json'
    official = json.loads(index_path.read_bytes())
    if official['rules_target'] != '5e_2014':
        raise ValueError('Expected the reviewed B07 2014 source index')
    levels = {}
    for book_name, book in official['books'].items():
        for entry in book['rows']:
            identity = identity_for_catalog_spell(entry['name_en'], {})
            if (not identity or book_name not in identity['books']
                    or book_name == 'PHB2014' and entry['legacy_badge'] is not True):
                raise ValueError(f'Unreviewed index entry: {entry["name_en"]}')
            spell_id = identity['spell_id']
            if spell_id in levels and levels[spell_id] != entry['level']:
                raise ValueError(f'Conflicting source levels: {spell_id}')
            levels[spell_id] = entry['level']
    if len(levels) != 192:
        raise ValueError('B07 scope changed; review the source index before rebuilding')
    extra_path = BACKEND / 'data/cantrip_identities_2014.json'
    for entry in json.loads(extra_path.read_bytes())['entries']:
        if entry['spell_id'] in levels or entry['verification'] != 'official_legacy_cantrip_source_only':
            raise ValueError('Cantrip supplement changed')
        levels[entry['spell_id']] = 0
    if len(levels) != 200:
        raise ValueError('Expected exactly eight reviewed cantrip supplements')
    ranks = {
        'version':1, 'rules_version':'5e_2014',
        'scope':'Reviewed learning levels only: B07 Wizard 0-4 index plus eight reviewed non-Wizard cantrips. Does not install missing spells.',
        'sources':[{'path':str(path.relative_to(ROOT)).replace('\\','/'), 'sha256':sha256(path.read_bytes()).hexdigest()}
                   for path in (index_path,extra_path)],
        'levels':dict(sorted(levels.items())),
    }
    return {'bard_srd_spell_list_2014.json':bard, 'magical_secrets_spell_levels_2014.json':ranks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--srd-text', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    outputs = {}
    for name, document in build(args.srd_text).items():
        content = (json.dumps(document, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        path = BACKEND / 'data' / name
        if args.check:
            if path.read_bytes() != content:
                raise ValueError(f'Generated metadata differs: {name}')
        else:
            path.write_bytes(content)
        outputs[name] = sha256(content).hexdigest()
    print(json.dumps({'mode':'check' if args.check else 'write', 'sha256':outputs}))


if __name__ == '__main__':
    main()
