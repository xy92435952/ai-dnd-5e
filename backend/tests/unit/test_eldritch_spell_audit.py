"""Keep public-source filtering and audit omission detection fail-closed."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import audit_eldritch_spell_catalog as audit
from eldritch_spell_audit_plan import BATCHES, validate_dependencies
from collect_eldritch_spell_sources import parse_page, verify_document_filters, verify_url


def test_official_roster_deduplicates_named_aliases_without_losing_srd_spells():
    report = audit.enrich_inventory(audit.inventory())
    assert report['official_unique_count'] == 192
    assert report['books']['PHB2014']['unique_spells'] == 132
    assert report['books']['PHB2014']['level_counts'] == {0: 16, 1: 30, 2: 34, 3: 29, 4: 23}
    assert report['srd_crosscheck_count'] == 123
    assert len({row['name_en'] for row in report['rows']}) == 192
    assert len(next(row for row in report['rows'] if row['name_en'] == 'Acid Arrow')['source_entries']) == 2
    assert report['goal_complete'] is False
    assert all(0 < row['estimate_days'][0] <= row['estimate_days'][1] for row in report['rows'])


def test_first_spell_acceptance_has_evidence_and_keeps_historical_estimates():
    from eldritch_spell_audit_plan import implementation_plan
    report = audit.enrich_inventory(audit.inventory())
    complete = [row for row in report['rows'] if row['review_status'] == 'complete_acceptance']
    assert {row['name_en'] for row in complete} == {'Acid Splash', 'Poison Spray', 'Ray of Frost',
        'Magic Missile', 'Scorching Ray', 'Chill Touch', 'Shocking Grasp',
        'Chromatic Orb', 'Ray of Sickness', 'Fire Bolt', 'Shatter', 'Burning Hands', 'Thunderwave',
        'Fireball', 'Lightning Bolt', 'Blight', 'Ice Storm', 'Toll the Dead', 'Counterspell', 'Absorb Elements',
        'Confusion', 'Sleep', 'Color Spray'}
    core_e01 = [row for row in report['rows'] if row['implementation_plan']['phase'] == 'Goal3.1-E'
        and row['implementation_plan']['batch'] == 'E01']
    assert len(core_e01) == 18
    assert all(row['review_status'] == 'complete_acceptance' for row in core_e01)
    for row in complete:
        assert row['full_acceptance'] in row['evidence'] and not row['gaps']
        assert row['runtime_support']['status'] == 'complete'
        prior = {**row, 'runtime_support': {**row['runtime_support'], 'status': 'simplified'}}
        assert implementation_plan(prior)['estimate_days'] == row['estimate_days']
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-p1-142.md)') == 3
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-p2-143.md)') == 4
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-p3-144.md)') == 2
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-firebolt-145.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-shatter-146.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-burning-hands-147.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-thunderwave-148.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-fireball-149.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-lightning-bolt-150.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-blight-151.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-ice-storm-152.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e01-toll-153.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e02-counterspell-complete-316.md)') == 1
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e02-absorb-elements-317.md)') == 1
    sleep = next(row for row in complete if row['name_en'] == 'Sleep')
    assert sleep['rule_text_evidence']['srd_5_1_body_pages'] == [180]
    assert sleep['full_acceptance'] == 'docs/eldritch-e06-sleep-complete-409.md'
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e06-sleep-complete-409.md)') == 1
    spray = next(row for row in complete if row['name_en'] == 'Color Spray')
    assert spray['rule_text_evidence']['srd_5_1_body_pages'] == [125]
    assert spray['full_acceptance'] == 'docs/eldritch-e06-color-spray-complete-413.md'
    assert audit.markdown_table(report).count('[适用范围与五维证据](eldritch-e06-color-spray-complete-413.md)') == 1
    assert report['goal_complete'] is False


def test_misleveled_spells_are_reported_instead_of_silently_filtered_out(monkeypatch):
    # A live catalog mistake must stay visible even though the initial inventory
    # only selects 0-4. This caught the real Animate Dead level-5 entry.
    baseline = audit.inventory()
    name = next(name for name, spell in audit.SPELL_REGISTRY.items() if spell['name_en'] == 'Sleep')
    monkeypatch.setitem(audit.SPELL_REGISTRY, name, {**audit.SPELL_REGISTRY[name], 'level': 7})
    baseline['rows'] = [row for row in baseline['rows'] if row['name_en'] != 'Sleep']
    report = audit.enrich_inventory(baseline)
    sleep = next(row for row in report['rows'] if row['name_en'] == 'Sleep')
    assert sleep['catalog_state'] == 'catalog_metadata_error'
    assert sleep['level'] == 1 and sleep['catalog']['level'] == 7
    assert 'level' in sleep['metadata_mismatches']
    assert sleep['executor']  # Existing executor evidence was not discarded.


@pytest.mark.parametrize('change', ['filter-class=2190886', 'filter-source=145', 'filter-level=5'])
def test_modern_or_out_of_scope_query_cannot_be_accepted(change):
    url = 'https://www.dndbeyond.com/spells?filter-class=8&filter-source=2&filter-level=0&filter-level=1&filter-level=2&filter-level=3&filter-level=4'
    if change.startswith('filter-class'):
        url = url.replace('filter-class=8', change)
    elif change.startswith('filter-source'):
        url = url.replace('filter-source=2', change)
    else:
        url = url.replace('filter-level=4', change)
    with pytest.raises(AssertionError):
        verify_url(url, '2')


def test_server_ignoring_requested_legacy_filter_is_rejected():
    document = '<select id="filter-class"><option value="2190886" selected="selected">Wizard</option></select>'
    with pytest.raises(AssertionError, match='Filter not honored: filter-class'):
        verify_document_filters(document, '2')


def test_empty_or_access_challenge_page_is_not_treated_as_an_empty_book():
    with pytest.raises(AssertionError, match='Empty page or access challenge'):
        parse_page('<html><h1>Sign in</h1></html>')


def test_partial_spell_metadata_is_rejected_instead_of_claiming_completeness():
    with pytest.raises(AssertionError, match='layout changed'):
        parse_page('<div class="info" data-type="spells" data-slug="unknown"><div>Truncated</div>')


def test_scope_partition_and_estimates_do_not_double_count_shared_foundations():
    report = audit.enrich_inventory(audit.inventory())
    summary = report['implementation_summary']
    core = {row['name_en'] for row in report['rows'] if row['implementation_plan']['phase'] == 'Goal3.1-E'}
    assert core == {row['name_en'] for row in report['rows'] if 'PHB2014' in row['books']} | {
        'Absorb Elements', 'Toll the Dead', 'Shadow Blade'}
    assert summary['Goal3.1-E']['spell_count'] == 135 and summary['Goal12']['spell_count'] == 57
    for phase, data in summary.items():
        assert data['spell_count'] == sum(batch['spell_count'] for batch in data['batches'].values())
        for index in (0, 1):
            assert data['incremental_spell_days'][index] == sum(
                batch['incremental_spell_days'][index] for batch in data['batches'].values())
            assert data['total_engineer_days'][index] == data['incremental_spell_days'][index] + data['shared_days'][index]
    assert all(batch['shared_days'] == [0, 0] for batch in summary['Goal12']['batches'].values())



def test_2014_original_and_reprint_close_only_their_spell_text_gates():
    report = audit.enrich_inventory(audit.inventory())
    rows = {row['name_en']: row for row in report['rows']}
    blade = rows['Blade Ward']
    assert blade['rule_text_review'] == 'official_2014_rules_reprint_verified'
    assert blade['rule_text_evidence']['official_body_verified'] is True
    assert blade['rule_text_evidence']['official_reprint_printed_page'] == 40
    assert blade['rule_text_evidence']['official_reprint_url'].startswith('https://media.wizards.com/')
    assert blade['catalog_state'] == 'missing' and blade['runtime_support'] is None
    assert blade['review_status'] == 'not_implemented'
    assert blade['implementation_plan']['depends_on'] == ['E00', 'E02', 'E03-shared']

    feign = rows['Feign Death']
    assert feign['rule_text_review'] == 'third_party_hosted_phb_2014_body_verified'
    evidence = feign['rule_text_evidence']
    assert evidence['official_body_verified'] is True and evidence['official_hosted'] is False
    assert evidence['phb2014_printed_page'] == 240
    assert evidence['phb2014_errata_review'] == 'no_feign_death_entry'
    plan = feign['implementation_plan']
    assert plan['estimate_confidence'] == 'medium_dependency_sensitive'
    assert plan['depends_on'] == ['E00', 'E02', 'E03-shared']
    assert 'PHB2014原书第240页' in plan['source_gate']
    assert feign['catalog_state'] == 'missing' and feign['runtime_support'] is None
    assert feign['review_status'] == 'not_implemented'
    assert rows['Arcane Eye']['rule_text_review'] == 'official_SRD_5_1_available'
    assert {name for name, row in rows.items() if row.get('table_boundary')} == {'Feather Fall', 'Shield'}
    lines = audit.markdown_table(report).splitlines()
    assert '官方旧版重印正文及PHB2014勘误已核' in next(
        line for line in lines if line.startswith('| 0 · Blade Ward |'))
    assert 'PHB2014原书及勘误已核（第三方托管）' in next(
        line for line in lines if line.startswith('| 3 · Feign Death |'))


@pytest.mark.parametrize('name,review,book_page,hosted,gate,table_gate', [
    ('Elemental Bane', 'official_legacy_body_and_original_book_verified',
     ('xge_printed_page', 155), True, 'EEPC第17页、2017年XGE原书第155页',
     '官方旧版正文及XGE原书、勘误已核'),
    ('Intellect Fortress', 'third_party_hosted_tce_2020_body_verified',
     ('tce_printed_page', 107), False, 'TCE原书第107页',
     'TCE原书及勘误已核（第三方托管）'),
    ('Spirit Shroud', 'third_party_hosted_tce_2020_body_verified',
     ('tce_printed_page', 108), False, 'TCE原书第108页',
     'TCE原书及勘误已核（第三方托管）'),
])
def test_e03_expansion_sources_preserve_runtime_and_phase_gates(name, review, book_page, hosted, gate, table_gate):
    report = audit.enrich_inventory(audit.inventory())
    spell = next(row for row in report['rows'] if row['name_en'] == name)
    assert spell['rule_text_review'] == review
    evidence = spell['rule_text_evidence']
    assert evidence[book_page[0]] == book_page[1]
    assert evidence['official_body_verified'] is True and evidence['official_hosted'] is hosted
    assert spell['catalog_state'] == 'missing' and spell['runtime_support'] is None
    assert spell['review_status'] == 'not_implemented'
    plan = spell['implementation_plan']
    assert plan['phase'] == 'Goal12'
    assert plan['depends_on'] == ['E00', 'E02', 'E03-shared']
    assert plan['estimate_confidence'] == 'medium_dependency_sensitive'
    assert gate in plan['source_gate']
    assert table_gate in next(line for line in audit.markdown_table(report).splitlines()
                              if line.startswith(f"| {spell['level']} · {name} |"))


@pytest.mark.parametrize('name,page,batch', [
    ('Phantasmal Force', 264, 'E04'),
    ('Friends', 244, 'E06'),
    ('Crown of Madness', 229, 'E06'),
    ('Cloud of Daggers', 222, 'E07'),
    ('Witch Bolt', 289, 'E12'),
    ('Shadow Blade', 164, 'E12'),
], ids=['phantasmal-force', 'friends', 'crown-of-madness', 'cloud-of-daggers', 'witch-bolt', 'shadow-blade'])
def test_remaining_core_originals_preserve_implementation_gates(name, page, batch):
    report = audit.enrich_inventory(audit.inventory())
    spell = next(row for row in report['rows'] if row['name_en'] == name)
    evidence = spell['rule_text_evidence']
    assert evidence['official_body_verified'] is True and evidence['official_hosted'] is False
    plan = spell['implementation_plan']
    assert plan['phase'] == 'Goal3.1-E' and plan['batch'] == batch
    assert plan['depends_on'] == [*BATCHES[batch]['depends_on'], batch + '-shared']
    assert plan['estimate_confidence'] == 'medium_dependency_sensitive'
    if name == 'Shadow Blade':
        assert spell['rule_text_review'] == 'third_party_hosted_original_2014_book_verified'
        assert evidence['printed_page'] == page and f'XGE原书第{page}页' in plan['source_gate']
        assert spell['runtime_support']['status'] == 'simplified'
        assert spell['review_status'] == 'code_review_requires_work'
    else:
        assert spell['rule_text_review'] == 'third_party_hosted_phb_2014_body_verified'
        assert evidence['phb2014_printed_page'] == page and f'PHB2014原书第{page}页' in plan['source_gate']
        assert spell['catalog_state'] == 'missing' and spell['runtime_support'] is None
        assert spell['review_status'] == 'not_implemented'
    if name == 'Crown of Madness':
        assert evidence['phb2014_continuation_printed_page'] == 230
        assert '近战攻击' in plan['acceptance_focus']
    if name == 'Witch Bolt':
        assert evidence['phb2014_errata_review'] == 'warlock_p107_example_only'


def test_eepc_body_review_records_the_xge_reprint_without_promoting_expansion_runtime():
    report = audit.enrich_inventory(audit.inventory())
    verified = {row['name_en']: row for row in report['rows']
                if row['rule_text_review'] == 'official_eepc_body_and_xge_reprint_verified'}
    assert len(verified) == 27
    assert 'Absorb Elements' not in verified and 'Elemental Bane' not in verified
    for row in verified.values():
        assert row['books'] == ['XGE']
        source = row['rule_text_evidence']
        assert source['official_body_verified'] and source['official_hosted']
        assert source['official_body_url'].endswith(f"#page={source['eepc_printed_page']}")
        assert source['xge_hosted_by_publisher'] is False
        assert source['xge_original_page_url'].endswith(f"#page={source['xge_printed_page'] + 1}")
        assert source['xge_errata_review'] == 'no_spell_entry'
        assert row['catalog_state'] == 'missing' and row['runtime_support'] is None
        assert row['review_status'] == 'not_implemented'
        plan = row['implementation_plan']
        assert plan['phase'] == 'Goal12'
        assert plan['depends_on'] == [*BATCHES[plan['batch']]['depends_on'], plan['batch'] + '-shared']
        assert plan['estimate_confidence'] == 'medium_dependency_sensitive'
        assert '按XGE重印及勘误验收' in plan['source_gate']
    water = verified['Watery Sphere']
    assert water['rule_text_evidence']['eepc_printed_page'] == 23
    assert water['rule_text_evidence']['xge_printed_page'] == 170
    assert water['rule_text_evidence']['xge_continuation_printed_page'] == 171
    assert '半径5尺' in water['implementation_plan']['acceptance_focus']
    assert '非魔法火焰' in verified['Pyrotechnics']['implementation_plan']['acceptance_focus']
    assert '官方EEPC正文与XGE重印、勘误已核' in next(
        line for line in audit.markdown_table(report).splitlines() if line.startswith('| 4 · Watery Sphere |'))


def test_remaining_xge_rows_record_original_pages_and_rule_changing_errata():
    report = audit.enrich_inventory(audit.inventory())
    xge = [row for row in report['rows'] if row['books'] == ['XGE']]
    verified = {row['name_en']: row for row in xge if row.get('rule_text_evidence', {}).get('verification_report')
                == 'docs/eldritch-xge-original-sources-348.md'}
    assert len(verified) == 14
    assert not any(row['rule_text_review'].endswith('_pending') for row in xge)
    for row in verified.values():
        assert row['rule_text_review'] == 'third_party_hosted_original_2014_book_verified'
        evidence = row['rule_text_evidence']
        assert evidence['official_body_verified'] is True and evidence['official_hosted'] is False
        assert evidence['url'].endswith(f"#page={evidence['printed_page'] + 1}")
        assert row['catalog_state'] == 'missing' and row['runtime_support'] is None
        assert row['review_status'] == 'not_implemented'
        plan = row['implementation_plan']
        assert plan['phase'] == 'Goal12' and plan['estimate_confidence'] == 'medium_dependency_sensitive'
        assert f"XGE原书第{evidence['printed_page']}页" in plan['source_gate']
        assert plan['depends_on'] == [*BATCHES[plan['batch']]['depends_on'], plan['batch'] + '-shared']
    life = verified['Life Transference']
    mind = verified['Mind Spike']
    servant = verified['Tiny Servant']['rule_text_evidence']
    assert life['rule_text_evidence']['errata_review'] == 'caster_damage_cannot_be_reduced'
    assert '自伤不可减免' in life['implementation_plan']['acceptance_focus']
    assert mind['rule_text_evidence']['errata_review'] == 'upcast_increase_is_1d8_per_slot'
    assert '每环增1d8' in mind['implementation_plan']['acceptance_focus']
    assert (servant['printed_page'], servant['xge_continuation_printed_page'],
            servant['stat_block_printed_page']) == (168, 169, 169)


def test_remaining_tce_rows_record_reprints_and_summoned_spirit_stat_blocks():
    report = audit.enrich_inventory(audit.inventory())
    tce = [row for row in report['rows'] if row['books'] == ['TCE']]
    verified = {row['name_en']: row for row in tce if row.get('rule_text_evidence', {}).get('verification_report')
                == 'docs/eldritch-tce-original-sources-349.md'}
    assert len(tce) == 15 and len(verified) == 13
    assert not any(row['rule_text_review'].endswith('_pending') for row in report['rows'])
    for row in verified.values():
        assert row['rule_text_review'] == 'third_party_hosted_tce_2020_body_verified'
        source = row['rule_text_evidence']
        assert source['official_body_verified'] is True and source['official_hosted'] is False
        assert source['tce_page_url'].endswith(f"#page={source['tce_printed_page'] + 1}")
        assert row['runtime_support'] is None and row['review_status'] == 'not_implemented'
        plan = row['implementation_plan']
        assert plan['phase'] == 'Goal12' and plan['estimate_confidence'] == 'medium_dependency_sensitive'
        assert plan['depends_on'] == [*BATCHES[plan['batch']]['depends_on'], plan['batch'] + '-shared']
    reprints = {name for name, row in verified.items() if row['rule_text_evidence'].get('scag_errata_url')}
    assert reprints == {'Booming Blade', 'Green-Flame Blade', 'Lightning Lure', 'Sword Burst'}
    spirits = {name: row['rule_text_evidence']['stat_block_printed_page'] for name, row in verified.items()
               if 'stat_block_printed_page' in row['rule_text_evidence']}
    assert spirits == {'Summon Aberration': 109, 'Summon Construct': 111, 'Summon Elemental': 111,
                       'Summon Fey': 112, 'Summon Shadowspawn': 114, 'Summon Undead': 114}
    construct = verified['Summon Construct']
    assert construct['rule_text_evidence']['tce_errata_review'] == 'construct_spirit_hp_scaling_above_4th'
    assert '四环40HP' in construct['implementation_plan']['acceptance_focus']
    shadow = verified['Summon Shadowspawn']['rule_text_evidence']
    assert (shadow['tce_printed_page'], shadow['tce_continuation_printed_page']) == (113, 114)


def test_e03_srd_bodies_are_page_bound_without_changing_runtime_or_dependencies():
    report = audit.enrich_inventory(audit.inventory())
    rows = {row['name_en']: row for row in report['rows'] if row['implementation_plan']['batch'] == 'E03'}
    expected = {
        'True Strike': [189], 'False Life': [142], 'Mage Armor': [160],
        'Protection from Evil and Good': [173], 'Enlarge/Reduce': [140], 'Magic Weapon': [161, 162],
        'Protection from Energy': [173], 'Stoneskin': [183], 'Fire Shield': [144], 'Water Breathing': [191],
    }
    assert len(rows) == 15
    assert set(expected) == {name for name, row in rows.items()
                             if row['rule_text_review'] == 'official_SRD_5_1_body_verified'}
    for name, pages in expected.items():
        row = rows[name]
        source = row['rule_text_evidence']
        assert source['official_body_verified'] and source['srd_5_1_body_pages'] == pages
        assert source['srd_5_1_body_url'].endswith(f'#page={pages[0]}')
        assert source['srd_5_1_body_sha256'] == '2504d2a0abb0a4d491a939be4f17910a2dde0312570ab8d208080225ccf0a1f0'
        assert source['phb2014_errata_review'] == 'no_named_spell_amendment'
        assert row['implementation_plan']['depends_on'] == ['E00', 'E02', 'E03-shared']
    assert rows['Mage Armor']['runtime_support']['status'] == 'simplified'
    stone = rows['Stoneskin']
    assert stone['runtime_support']['status'] == 'unsupported'
    assert stone['review_status'] == 'code_review_requires_work'
    assert stone['catalog']['school'] == '防护' and not stone['metadata_mismatches']
    assert 'backend/tests/integration/test_stoneskin.py' in stone['evidence']
    assert all(row['review_status'] != 'complete_acceptance' for row in rows.values())
    assert '官方SRD5.1正文及PHB2014勘误已核' in audit.markdown_table(report)


def test_every_spell_has_work_source_gate_and_lifecycle_acceptance_without_promoting_support():
    report = audit.enrich_inventory(audit.inventory())
    for row in report['rows']:
        plan = row['implementation_plan']
        assert plan['acceptance_focus'] and plan['source_gate'] and plan['risk']
        assert len(plan['acceptance_required']) == 6
        assert plan['depends_on'] == [*BATCHES[plan['batch']]['depends_on'], plan['batch'] + '-shared']
        if row['rule_text_review'].endswith('_pending'):
            assert plan['estimate_confidence'] == 'low_source_text_pending'
        if row['catalog_state'] == 'missing':
            assert row['runtime_support'] is None and row['review_status'] == 'not_implemented'
    assert report['goal_complete'] is False


@pytest.mark.parametrize('broken', [
    {'E00': {'depends_on': ['E01']}, 'E01': {'depends_on': ['E00']}},
    {'E00': {'depends_on': ['missing']}},
])
def test_unexecutable_batch_dependencies_are_rejected(broken):
    with pytest.raises(AssertionError):
        validate_dependencies(broken)


def test_learning_audit_separates_primary_source_expectations_from_observed_code():
    review = audit.learning_audit()
    matched = [row for row in review['levels'] if row['review'] == 'source_code_match']
    assert [row['current_code']['level'] for row in matched] == list(range(3, 21))
    # Literal facts read from the official Essentials PDF table (printed p18),
    # not the implementation's threshold dict used by the old route test.
    assert [(row['current_code']['cantrips'], row['current_code']['known_spells'],
             row['current_code']['slots']) for row in matched[:4]] == [
        (2, 3, {'1st': 2}), (2, 4, {'1st': 3}), (2, 4, {'1st': 3}), (2, 4, {'1st': 3})]
    rogue = [row for row in review['arcane_trickster_levels'] if row['review'] == 'source_code_match']
    assert [row['current_code']['level'] for row in rogue] == list(range(3, 21))
    assert [(row['official_expected']['cantrips'], row['official_expected']['known_spells'],
             row['official_expected']['slots']) for row in rogue[16:]] == [
        (4, 12, {'1st': 4, '2nd': 3, '3rd': 3, '4th': 1}),
        (4, 13, {'1st': 4, '2nd': 3, '3rd': 3, '4th': 1})]
    assert review['eldritch_knight_essentials_crosscheck'] is True
    assert review['unrestricted_thresholds_match_errata'] is True
    assert review['casting_constraints_match_sources'] == {'Fighter': True, 'Rogue': True}
    for key in ('levels', 'arcane_trickster_levels'):
        assert all(row['official_expected'] is None for row in review[key][:2])
    assert {item['id'] for item in review['sources']['unresolved']} == {'S01', 'S02', 'S03', 'S04'}


def test_learning_source_mismatch_cannot_be_reported_as_verified(monkeypatch):
    monkeypatch.setattr(audit, 'third_caster_known', lambda level: 99)
    review = audit.learning_audit()
    for key in ('levels', 'arcane_trickster_levels'):
        assert [row['current_code']['level'] for row in review[key]
                if row['review'] == 'source_code_mismatch'] == list(range(3, 21))


def test_tce_optional_wizard_feature_audits_identity_overlap_without_expanding_the_base_index():
    report = audit.enrich_inventory(audit.inventory())
    learning = report['learning_audit']
    feature = learning['sources']['tce_additional_wizard_spells']
    optional = learning['tce_additional_wizard_comparison']
    assert len(report['rows']) == 192 and report['official_unique_count'] == 192
    assert feature['printed_page'] == 75 and feature['wizard_class_level'] == 1
    assert feature['requires_dm_consultation'] is True
    assert feature['third_caster_extension_confirmed'] is False
    assert feature['campaign_option_implemented'] is False
    assert optional['total_in_print'] == 23 and optional['level_0_4_count'] == 19
    assert len(optional['already_indexed_0_4']) == 15
    assert {name for name in optional['already_indexed_0_4']} == {
        row['name_en'] for row in report['rows'] if row['books'] == ['TCE']}
    outside = {item['name_en']: item for item in optional['outside_index_0_4']}
    assert set(outside) == {'Augury', 'Enhance Ability', 'Speak with Dead', 'Divination'}
    assert {name for name, item in outside.items() if item['already_in_game_catalog']} == {'Enhance Ability'}
    assert {item['name_en']: item['level'] for item in optional['above_level_4']} == {
        'Summon Fiend': 6, "Tasha's Otherworldly Guise": 6, 'Dream of the Blue Veil': 7,
        'Blade of Disaster': 9}
    undead = next(row for row in feature['spells'] if row['name_en'] == 'Summon Undead')
    assert undead['printed_list_school_en'] == 'conjuration' and undead['school_en'] == 'necromancy'


def test_restricted_learning_gaps_follow_ring_unlock_and_original_free_slots():
    source = audit.learning_audit()['sources']
    progression = source['phb_2014_spellcasting_tables']['Rogue']['progression']
    eligible = [{'name_en': name, 'level': level} for name, level in
                [('Sleep', 1), ('Mirror Image', 2), ('Invisibility', 2), ('Fear', 3), ('Confusion', 4)]]
    gaps = audit.restricted_learning_gaps(progression, (3, 8, 14, 20), eligible)
    levels = {row['level']: row for row in gaps['levels']}
    assert (levels[3]['eligible'], levels[4]['shortfall'], levels[7]['shortfall']) == (1, 2, 1)
    assert (levels[8]['required'], levels[14]['required'], levels[20]['required']) == (4, 7, 9)
    assert gaps['minimum_additions_by_spell_rank'] == {1: 2, 2: 3, 3: 4, 4: 4}
