"""Keep the two authorized PHB translation checks distinct from official SRD."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import audit_eldritch_spell_catalog as audit
from eldritch_spell_audit_reviews import review


def test_authorized_translation_rows_do_not_claim_srd_or_promote_other_sources(monkeypatch):
    # Catalog admission precedes final review annotations in this batch. A
    # temporary non-acceptance review lets the real generator inspect sources
    # without granting either spell complete acceptance or changing REVIEWS.
    accepted_before = {name for name, row in audit.REVIEWS.items() if row.get('full_acceptance')}
    for name in ('Chromatic Orb', 'Ray of Sickness'):
        if name not in audit.REVIEWS:
            monkeypatch.setitem(audit.REVIEWS, name, review('damage', ['临时来源验证；完整验收未授权。']))
    report = audit.enrich_inventory(audit.inventory())
    table = audit.markdown_table(report)
    pages = {'Chromatic Orb': (175, 174), 'Ray of Sickness': (218, 217)}
    translated = {row['name_en'] for row in report['rows']
        if row['rule_text_review'] == 'user_authorized_phb_2014_translation_verified'
        or (row.get('rule_text_evidence') or {}).get('provenance') == 'user_provided_community_translation'}
    assert translated == pages.keys()
    for row in report['rows']:
        name = row['name_en']
        if name == 'Absorb Elements':
            assert row['rule_text_review'] == 'official_legacy_body_and_original_book_verified'
            evidence = row['rule_text_evidence']
            assert evidence['official_body_verified'] is True
            assert evidence['eepc_printed_page'] == 15 and evidence['xge_printed_page'] == 150
            assert evidence['xge_hosted_by_publisher'] is False
            assert evidence['verification_report'].endswith('ai-dnd-e02-154/c-rules-audit.json')
            continue
        if name == 'Toll the Dead':
            assert row['rule_text_review'] == 'third_party_hosted_original_2014_book_verified'
            assert row['rule_text_evidence']['provenance'] == 'third_party_hosted_original_book'
            continue
        if name == 'Blade Ward':
            assert row['rule_text_review'] == 'official_2014_rules_reprint_verified'
            evidence = row['rule_text_evidence']
            assert evidence['official_body_verified'] is True
            assert evidence['official_reprint_printed_page'] == 40
        if name == 'Hideous Laughter':
            assert row['rule_text_review'] == 'official_SRD_5_1_body_verified'
            assert row['rule_text_evidence']['srd_5_1_body_pages'] == [154]
        if name not in pages:
            if evidence := row.get('rule_text_evidence'):
                assert evidence['official_body_verified'] is True
                assert '社区中译' not in row['implementation_plan']['source_gate']
            else:
                expected = ('official_SRD_5_1_available' if row.get('srd_5_1')
                            else 'index_verified_full_2014_text_pending')
                assert row['rule_text_review'] == expected
                if expected.endswith('_pending'):
                    assert row['implementation_plan']['source_gate'] == '取得/核对官方2014正文与勘误后才实现本行；公开索引不够。'
            continue
        assert row['rule_text_review'] == 'user_authorized_phb_2014_translation_verified'
        evidence = row['rule_text_evidence']
        assert (evidence['physical_page'], evidence['printed_page']) == pages[name]
        assert evidence['document_sha256'] == '049eb209b7b72d2a74e93ca39623e8f815a3b13753fa64eb44561146365a722f'
        assert evidence['provenance'] == 'user_provided_community_translation'
        assert evidence['official_body_verified'] is False
        assert evidence['verification_report'].endswith('ai-dnd-p3-144/c-rules.json')
        assert '用户授权' in row['implementation_plan']['source_gate']
        assert '社区中译' in row['implementation_plan']['source_gate']
        assert '官方SRD' not in row['implementation_plan']['source_gate']
        rendered = next(line for line in table.splitlines()
                        if line.startswith(f'| 1 · {name} |'))
        assert '用户授权PHB社区中译已核' in rendered
        assert 'SRD5.1可读' not in rendered and '全文待取得' not in rendered
    assert {row['name_en'] for row in report['rows']
            if row['review_status'] == 'complete_acceptance'} == accepted_before
    assert report['goal_complete'] is False
    assert report['implementation_summary']['Goal3.1-E']['spell_count'] == 135
