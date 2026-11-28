from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import audit_eldritch_spell_catalog as audit


def test_absorb_elements_acceptance_binds_original_rules_and_execution():
    report = audit.enrich_inventory(audit.inventory())
    absorb = next(row for row in report['rows'] if row['name_en'] == 'Absorb Elements')
    evidence = absorb['rule_text_evidence']
    assert absorb['rule_text_review'] == 'official_legacy_body_and_original_book_verified'
    assert evidence['official_body_verified'] is True
    assert evidence['official_body_url'].endswith('/2368-absorb-elements')
    assert evidence['eepc_printed_page'] == 15
    assert evidence['xge_printed_page'] == 150 and evidence['xge_online_page'] == 151
    assert evidence['xge_hosted_by_publisher'] is False
    assert '官方旧版正文' in absorb['implementation_plan']['source_gate']
    assert absorb['review_status'] == 'complete_acceptance'
    assert absorb['full_acceptance'] == 'docs/eldritch-e02-absorb-elements-317.md'
    assert absorb['runtime_support']['combat_mode'] == 'reaction'
    assert sum(row['review_status'] == 'complete_acceptance' for row in report['rows']) == 20
    line = next(line for line in audit.markdown_table(report).splitlines()
                if line.startswith('| 1 · Absorb Elements |'))
    assert '官方旧版正文' in line and 'SRD5.1' not in line


def test_counterspell_description_uses_the_casting_ability_and_selected_slot():
    spell = audit.SPELL_REGISTRY['反制法术']
    assert '看见60尺内' in spell['desc']
    assert '本次反制所用环位' in spell['desc']
    assert '施法属性作检定' in spell['desc']
    assert 'DC为10＋目标法术环级' in spell['desc']
    assert '法术攻击' not in spell['desc'] and '豁免' not in spell['desc']
    support = audit.spell_support('反制法术', spell)
    assert support['status'] == 'complete' and support['combat_mode'] == 'reaction'
