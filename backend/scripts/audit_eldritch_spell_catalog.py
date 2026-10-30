"""Reproducible B07 starting inventory, NOT a completeness/acceptance claim.

No network/database writes. Output path is explicit; source/effort/behavior
reviews stay unresolved until the per-spell audit supplies actual evidence.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from services.spell_service import SPELL_REGISTRY  # noqa: E402
from services.rule_support_service import spell_support  # noqa: E402
from services.third_caster_learning_service import school_is_allowed  # noqa: E402

DEDICATED = {
    'Banishment': ('services/combat_banishment_cast_service.py', 'docs/banishment-c-acceptance.md'),
    'Dispel Magic': ('services/dispel_magic_service.py', 'docs/dispel-magic-b05.md'),
    'Mage Armor': ('services/mage_armor_service.py', None),
    'Sleep': ('services/combat_core_spell_service.py', None),
    'Misty Step': ('services/combat_core_spell_service.py', None),
    'Scorching Ray': ('services/combat_ray_spell_service.py', None),
}


def inventory():
    data = BACKEND / 'data/spells_srd.json'
    parsed = json.loads(re.sub(r'(?m)^\s*//[^\n]*', '', data.read_text(encoding='utf-8')))
    expected = {row['name']: {k: v for k, v in row.items() if k != 'name'} for row in parsed}
    assert len(parsed) == len(expected), 'Duplicate localized spell names in source'
    assert expected == SPELL_REGISTRY, 'Runtime catalog differs from source or silently fell back'
    rows = []
    for name, spell in sorted(SPELL_REGISTRY.items(), key=lambda item: (item[1]['level'], item[1].get('name_en', item[0]))):
        if 'Wizard' not in spell.get('classes', []) or not 0 <= spell['level'] <= 4:
            continue
        support = spell_support(name, spell)
        candidate, evidence = DEDICATED.get(spell.get('name_en'), (None, None))
        if candidate:
            assert (BACKEND / candidate).is_file(), candidate
        rows.append({'name': name, 'name_en': spell.get('name_en'), 'level': spell['level'],
            'school': spell.get('school'), 'classes': spell.get('classes'),
            'can_use_restricted_slot': spell['level'] > 0 and school_is_allowed('Fighter', spell),
            'runtime_support': support,
            'catalog_source_metadata': {k: v for k, v in spell.items() if any(s in k for s in ('source', 'version', 'book'))},
            'source_review': 'pending_official_2014_and_book_crosscheck',
            'executor_candidate': 'backend/' + candidate if candidate else None,
            'existing_acceptance_document': evidence,
            'behavior_review': {key: 'pending' for key in ('target_cost', 'duration_end', 'persistence_replay', 'multiplayer', 'ui')},
            'estimate_days': None})
    return {'audit_phase': 'inventory_only', 'goal_complete': False, 'rules_target': '5e_2014',
        'registry_count': len(SPELL_REGISTRY), 'wizard_0_to_4_count': len(rows),
        'level_counts': dict(sorted(Counter(row['level'] for row in rows).items())),
        'support_counts': dict(sorted(Counter(row['runtime_support']['status'] for row in rows).items())),
        'missing_source_metadata_count': sum(not row['catalog_source_metadata'] for row in rows),
        'restricted_candidate_counts': dict(sorted(Counter(row['level'] for row in rows if row['can_use_restricted_slot']).items())),
        'source_sha256': hashlib.sha256(data.read_bytes()).hexdigest(),
        'limits': ['Only existing entries; absence from this report does not imply absence from PHB.',
            'Support labels and candidate file names are discovery evidence, not executor acceptance.',
            'Full PHB roster plus Xanathar/Tasha attribution and implementation estimates remain pending.'],
        'rows': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    report = inventory()
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
