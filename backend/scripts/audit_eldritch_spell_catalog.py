"""Reproducible offline B07 source/code audit, NOT an acceptance claim.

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
from eldritch_spell_audit_reviews import ALIASES, SCHOOLS, REVIEWS, resolved_review  # noqa: E402

ROOT = BACKEND.parent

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


def canonical_name(name):
    name = name.replace('’', "'")
    return ALIASES.get(name, name)


def enrich_inventory(report):
    source_path = ROOT / 'docs/eldritch-spell-official-index.json'
    source = json.loads(source_path.read_text(encoding='utf-8'))
    assert source['rules_target'] == '5e_2014'
    roster = {}
    for book, data in source['books'].items():
        assert sum(page['count'] for page in data['pages']) == len(data['rows'])
        assert data['pages'][-1]['next_url'] is None, 'Incomplete pagination'
        for raw in data['rows']:
            name = canonical_name(raw['name_en'])
            row = roster.setdefault(name, {'name_en': name, 'level': raw['level'],
                'school_en': raw['school_en'], 'books': [], 'source_entries': []})
            assert (row['level'], row['school_en']) == (raw['level'], raw['school_en']), name
            if book not in row['books']:
                row['books'].append(book)
            row['source_entries'].append({'book': book, **raw})
    srd = json.loads((ROOT / 'docs/eldritch-spell-srd-crosscheck.json').read_text(encoding='utf-8'))
    for raw in srd['rows']:
        name = canonical_name(raw['name_en'])
        assert name in roster and 'PHB2014' in roster[name]['books'], f'SRD omitted: {name}'
        assert roster[name]['level'] == raw['level'], f'SRD level mismatch: {name}'
        roster[name]['srd_5_1'] = True
    existing = {canonical_name(row['name_en']): row for row in report['rows']}
    assert set(existing) <= set(REVIEWS), 'Existing rows changed: review new entries explicitly'
    assert not set(existing) - set(roster), 'Current Wizard spell absent from verified roster'
    current_all = {canonical_name(spell.get('name_en', name)): {'name': name, **spell}
                   for name, spell in SPELL_REGISTRY.items()}
    assert len(current_all) == len(SPELL_REGISTRY), 'Duplicate canonical spell identity'
    assert set(current_all) & set(roster) == set(REVIEWS), 'Review every matching catalog row, including wrong levels/classes'
    rows = []
    for name, official in sorted(roster.items(), key=lambda item: (item[1]['level'], item[0])):
        spell = current_all.get(name)
        row = {**official, 'school': SCHOOLS[official['school_en']],
            'catalog_state': 'wizard_entry' if name in existing else 'catalog_metadata_error' if spell else 'missing',
            'official_wizard_membership': 'verified_public_legacy_wizard_book_filter',
            'rule_text_review': 'official_SRD_5_1_available' if official.get('srd_5_1')
                                else 'index_verified_full_2014_text_pending',
            'official_restricted_candidate': official['level'] > 0 and official['school_en'] in {'abjuration', 'evocation'}}
        if spell:
            entry = existing.get(name) or {**spell, 'can_use_restricted_slot': spell['level'] > 0 and school_is_allowed('Fighter', spell),
                'runtime_support': spell_support(spell['name'], spell), 'catalog_source_metadata': {}}
            row.update(catalog={k: entry[k] for k in ('name', 'level', 'school', 'classes', 'can_use_restricted_slot')},
                runtime_support=entry['runtime_support'], catalog_source_metadata=entry['catalog_source_metadata'],
                metadata_mismatches=[key for key, actual in (('level', row['level']), ('school', row['school'])) if entry[key] != actual],
                **resolved_review(name))
        else:
            row.update(catalog=spell, runtime_support=None, catalog_source_metadata={}, metadata_mismatches=[],
                review_status='not_implemented', bounded_acceptance=None, executor=[], evidence=[],
                behavior_review={key: '未接入可学习并执行的法术流程；须实施后验证。' for key in
                                 ('target_cost', 'duration_end', 'persistence_replay', 'multiplayer', 'ui')},
                gaps=['缺法师目录条目；专属执行器、目标/成本/结束、恢复/多人及UI待逐机制拆批。'],
                estimate_days=None, estimate_status='pending_dependency_batch_sizing')
        for path in [*row['executor'], *row['evidence']]:
            assert (ROOT / path).is_file(), f'Invalid evidence locator: {path}'
        rows.append(row)
    books = {}
    for book in source['books']:
        book_rows = [row for row in rows if book in row['books']]
        books[book] = {'index_entries': len(source['books'][book]['rows']), 'unique_spells': len(book_rows),
            'level_counts': dict(sorted(Counter(row['level'] for row in book_rows).items())),
            'existing_wizard_entries': sum(row['catalog_state'] == 'wizard_entry' for row in book_rows),
            'catalog_metadata_errors': sum(row['catalog_state'] == 'catalog_metadata_error' for row in book_rows),
            'missing': sum(row['catalog_state'] == 'missing' for row in book_rows)}
    return {**report, 'audit_phase': 'source_roster_and_existing_code_review', 'rows': rows,
        'official_unique_count': len(rows), 'books': books, 'srd_crosscheck_count': len(srd['rows']),
        'metadata_mismatch_count': sum(bool(row['metadata_mismatches']) for row in rows),
        'review_counts': dict(sorted(Counter(row['review_status'] for row in rows).items())),
        'index_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest(),
        'limits': ['Public index verifies names/levels/schools/book membership, not full rule text or executable coverage.',
            'Only Wizard membership audited; other classes in current catalog may include erroneous subclass-expanded lists.',
            'Tasha optional additional class-list features are not included by this spell-source index; separate verification required.',
            'Non-SRD PHB and XGE/TCE full text/errata need accessible official 2014 evidence before detailed implementation.',
            'Evidence paths locate prior tests/reviews; not claims of new test execution or full acceptance.',
            'Per-spell effort/dependency batches, full learning audit and revised E/F/G schedule remain pending.']}


def markdown_table(report):
    lines = ['# B07 逐项目录与现有执行链审计', '',
        '由 `backend/scripts/audit_eldritch_spell_catalog.py` 生成；审查输入在 `eldritch_spell_audit_reviews.py`。', '',
        '这是来源/代码审计检查点，不是完整规则验收。估算仍待拆批，D未完成。完整五维审查、证据路径和别名见JSON。', '',
        '## 现有条目（45项及1项误标环级）', '', '| 环级/法术 | 来源 | 产品标签 | 实际差距/边界 |', '| --- | --- | --- | --- |']
    for row in report['rows']:
        if row['catalog_state'] != 'missing':
            lines.append(f"| {row['level']} · {row['catalog']['name']} / {row['name_en']} | {'/'.join(row['books'])} | {row['runtime_support']['status']} | {' '.join(row['gaps'])} |")
    for book in report['books']:
        lines += ['', f'## {book} 缺项', '', '| 环级 | 法术 | 学派 | 普通受限名额 | 官方目录 |', '| --- | --- | --- | --- | --- |']
        for row in report['rows']:
            if book not in row['books'] or row['catalog_state'] != 'missing':
                continue
            link = next(item['url'] for item in row['source_entries'] if item['book'] == book)
            restricted = '是' if row['official_restricted_candidate'] else '戏法不限学派' if row['level'] == 0 else '需不限学派名额'
            lines.append(f"| {row['level']} | {row['name_en']} | {row['school']} | {restricted} | [条目]({link}) |")
    lines += ['', '缺项不表示只有目录数据工作量；每项仍需执行、状态结束、持久化/重放、多人和玩家入口。', '']
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--table-output', type=Path)
    args = parser.parse_args()
    report = enrich_inventory(inventory())
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    if args.table_output:
        args.table_output.write_text(markdown_table(report), encoding='utf-8', newline='\n')
    print(json.dumps({k: v for k, v in report.items() if k != 'rows'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
