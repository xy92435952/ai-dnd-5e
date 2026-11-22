"""Source provenance changes only Toll, never execution acceptance."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import audit_eldritch_spell_catalog as audit


def test_original_xge_page_is_not_srd_or_official_host_and_does_not_promote_acceptance():
    accepted = {name for name,row in audit.REVIEWS.items() if row.get('full_acceptance')}
    report = audit.enrich_inventory(audit.inventory())
    toll = next(row for row in report['rows'] if row['name_en'] == 'Toll the Dead')
    assert toll['rule_text_review'] == 'third_party_hosted_original_2014_book_verified'
    evidence = toll['rule_text_evidence']
    assert evidence['provenance'] == 'third_party_hosted_original_book'
    assert evidence['printed_page'] == 169 and evidence['online_page'] == 170
    assert evidence['official_body_verified'] is True and evidence['official_hosted'] is False
    assert evidence['complete_pdf_hash_available'] is False
    assert 'sha256' not in evidence and 'document_sha256' not in evidence
    assert evidence['verification_report_sha256'] == 'f470ea22f6210840a803aa7e09a46b3adfe844048a41897c0ae3f35e039f7dc9'
    assert '第三方托管' in toll['implementation_plan']['source_gate']
    line = next(line for line in audit.markdown_table(report).splitlines() if line.startswith('| 0 · Toll the Dead |'))
    assert '第三方托管' in line and 'SRD5.1可读' not in line and '全文待取得' not in line
    for row in report['rows']:
        if row['name_en'] in {'Toll the Dead', 'Chromatic Orb', 'Ray of Sickness', 'Absorb Elements'}:
            continue
        assert row['rule_text_review'] == ('official_SRD_5_1_available' if row.get('srd_5_1')
            else 'index_verified_full_2014_text_pending')
        assert 'rule_text_evidence' not in row
    assert {row['name_en'] for row in report['rows'] if row['review_status']=='complete_acceptance'} == accepted
    assert not report['goal_complete'] and report['implementation_summary']['Goal3.1-E']['spell_count'] == 135
