"""Reproducible offline B07 source/code/effort audit, NOT gameplay acceptance.

No network/database writes. Output path is explicit; unavailable rule text and
unverified gameplay remain visible even when the dependency audit is complete.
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
from services.spell_service import SPELL_REGISTRY, spell_service  # noqa: E402
from services.rule_support_service import spell_support  # noqa: E402
from services.spell_source_policy_service import learning_source_error, source_policy  # noqa: E402
from services.third_caster_learning_service import school_is_allowed  # noqa: E402
from services.third_caster_service import (third_caster_catalog, third_caster_cantrips, third_caster_known,
    third_caster_slots, third_caster_unrestricted_count, UNRESTRICTED_LEVELS)  # noqa: E402
from eldritch_spell_audit_reviews import ALIASES, SCHOOLS, REVIEWS, resolved_review  # noqa: E402
from eldritch_spell_audit_plan import implementation_plan, summarize_plan  # noqa: E402

ROOT = BACKEND.parent

DEDICATED = {
    'Banishment': ('services/combat_banishment_cast_service.py', 'docs/banishment-c-acceptance.md'),
    'Dispel Magic': ('services/dispel_magic_service.py', 'docs/dispel-magic-b05.md'),
    'Mage Armor': ('services/mage_armor_service.py', None),
    'Sleep': ('services/combat_core_spell_service.py', None),
    'Misty Step': ('services/combat_core_spell_service.py', None),
    'Scorching Ray': ('services/combat_ray_spell_service.py', None),
}


# Official EEPC printed page and XGE first printing's start and end pages.
EEPC_XGE_PAGES = {
    "Aganazzar's Scorcher": (15, 150, 150),
    "Catapult": (15, 150, 150),
    "Control Flames": (16, 152, 152),
    "Create Bonfire": (17, 152, 152),
    "Dust Devil": (17, 154, 154),
    "Earth Tremor": (17, 155, 155),
    "Earthbind": (17, 154, 155),
    "Erupting Earth": (17, 155, 155),
    "Flame Arrows": (18, 156, 156),
    "Frostbite": (18, 156, 157),
    "Gust": (19, 157, 157),
    "Ice Knife": (19, 157, 157),
    "Maximilian's Earthen Grasp": (20, 161, 161),
    "Melf's Minute Meteors": (20, 161, 161),
    "Mold Earth": (21, 162, 163),
    "Pyrotechnics": (21, 163, 164),
    "Shape Water": (21, 164, 164),
    "Skywrite": (22, 165, 165),
    "Snilloc's Snowball Swarm": (22, 165, 165),
    "Storm Sphere": (22, 166, 166),
    "Thunderclap": (22, 168, 168),
    "Tidal Wave": (22, 168, 168),
    "Vitriolic Sphere": (23, 170, 170),
    "Wall of Sand": (23, 170, 170),
    "Wall of Water": (23, 170, 170),
    "Warding Wind": (23, 170, 170),
    "Watery Sphere": (23, 170, 171),
}

# Printed pagination in the XGE first printing.
XGE_ORIGINAL_PAGES = {
    "Catnap": (151, 151),
    "Cause Fear": (151, 151),
    "Charm Monster": (151, 152),
    "Dragon's Breath": (154, 154),
    "Enemies Abound": (155, 155),
    "Infestation": (158, 158),
    "Life Transference": (160, 160),
    "Mind Spike": (162, 162),
    "Sickening Radiance": (164, 165),
    "Snare": (165, 165),
    "Summon Greater Demon": (166, 167),
    "Summon Lesser Demons": (167, 167),
    "Thunder Step": (168, 168),
    "Tiny Servant": (168, 169),
}
XGE_SPELL_ERRATA = {
    'Life Transference': 'caster_damage_cannot_be_reduced',
    'Mind Spike': 'upcast_increase_is_1d8_per_slot',
}

# TCE printed start, end and stat block pages (when applicable).
TCE_ORIGINAL_PAGES = {
    "Booming Blade": (106, 106, None),
    "Green-Flame Blade": (107, 107, None),
    "Lightning Lure": (107, 107, None),
    "Mind Sliver": (108, 108, None),
    "Summon Aberration": (109, 109, 109),
    "Summon Construct": (111, 111, 111),
    "Summon Elemental": (111, 112, 111),
    "Summon Fey": (112, 112, 112),
    "Summon Shadowspawn": (113, 114, 114),
    "Summon Undead": (114, 114, 114),
    "Sword Burst": (115, 115, None),
    "Tasha's Caustic Brew": (115, 115, None),
    "Tasha's Mind Whip": (115, 115, None),
}
TCE_SCAG_REPRINTS = {'Booming Blade', 'Green-Flame Blade', 'Lightning Lure', 'Sword Burst'}


# Official SRD 5.1 pages of the individually reviewed spell descriptions.
OFFICIAL_SRD_BODY_PAGES = {
    'Confusion': (127,),
    'Sleep': (180,),
    'Color Spray': (125,),
    'Hideous Laughter': (154,),
    'Slow': (180, 181),
    'Enlarge/Reduce': (140,),
    'False Life': (142,),
    'Fire Shield': (144,),
    'Mage Armor': (160,),
    'Magic Weapon': (161, 162),
    'Protection from Energy': (173,),
    'Protection from Evil and Good': (173,),
    'Stoneskin': (183,),
    'True Strike': (189,),
    'Water Breathing': (191,),
}


def rule_text_source(name, official):
    if official.get('srd_5_1') and name in OFFICIAL_SRD_BODY_PAGES:
        pages = OFFICIAL_SRD_BODY_PAGES[name]
        return {
            'rule_text_review': 'official_SRD_5_1_body_verified',
            'rule_text_evidence': {
                'official_body_verified': True,
                'srd_5_1_body_pages': list(pages),
                'srd_5_1_body_url': f'https://media.wizards.com/2023/downloads/dnd/SRD_CC_v5.1.pdf#page={pages[0]}',
                'srd_5_1_body_sha256': '2504d2a0abb0a4d491a939be4f17910a2dde0312570ab8d208080225ccf0a1f0',
                'phb2014_errata_url': 'https://www.dndbeyond.com/sources/dnd/sae/players-handbook-2014',
                'phb2014_errata_review': ('expires_at_end_of_original_casters_next_turn'
                    if name == 'Color Spray' else 'no_named_spell_amendment'),
            },
        }
    if name == 'Blade Ward':
        return {
            'rule_text_review': 'official_2014_rules_reprint_verified',
            'rule_text_evidence': {
                'official_body_verified': True,
                'official_reprint_title': 'Princes of the Apocalypse Adventure Supplement',
                'official_reprint_url': 'https://media.wizards.com/2015/downloads/dnd/PrincesApocalypse_AdvSupplementv1.0_PrinterFriendly.pdf',
                'official_reprint_printed_page': 40,
                'phb2014_errata_url': 'https://www.dndbeyond.com/sources/dnd/sae/players-handbook-2014',
                'phb2014_errata_review': 'no_blade_ward_entry',
            },
        }
    phb_printed_page = {
        'Cloud of Daggers': 222,
        'Crown of Madness': 229,
        'Feign Death': 240,
        'Friends': 244,
        'Phantasmal Force': 264,
        'Witch Bolt': 289,
    }.get(name)
    if phb_printed_page:
        evidence = {
            'official_body_verified': True,
            'official_hosted': False,
            'official_body_access': 'legacy_spell_url_redirected_to_storefront',
            'phb2014_page_url': f'https://fliphtml5.com/vmzaj/knhj/{phb_printed_page + 2}/',
            'phb2014_printed_page': phb_printed_page,
            'phb2014_errata_url': 'https://www.dndbeyond.com/sources/dnd/sae/players-handbook-2014',
            'phb2014_errata_review': ('warlock_p107_example_only' if name == 'Witch Bolt'
                                     else f"no_{name.lower().replace(' ', '_')}_entry"),
            'complete_pdf_hash_available': False,
        }
        if name == 'Feign Death':
            evidence.update({
                'official_ritual_index_url': 'https://media.wizards.com/2015/downloads/dnd/DnD_SpellLists_1.01.pdf',
                'official_ritual_index_printed_page': 6,
                'verification_report': 'docs/eldritch-e03-feign-death-source-344.md',
            })
        else:
            evidence['verification_report'] = 'docs/eldritch-core-original-sources-346.md'
        if name == 'Crown of Madness':
            evidence['phb2014_continuation_page_url'] = 'https://fliphtml5.com/vmzaj/knhj/232/'
            evidence['phb2014_continuation_printed_page'] = 230
        return {
            'rule_text_review': 'third_party_hosted_phb_2014_body_verified',
            'rule_text_evidence': evidence,
        }
    if name == 'Absorb Elements':
        return {
            'rule_text_review': 'official_legacy_body_and_original_book_verified',
            'rule_text_evidence': {
                'official_body_verified': True,
                'official_body_url': 'https://www.dndbeyond.com/spells/2368-absorb-elements',
                'eepc_url': 'https://media.wizards.com/2016/downloads/DND/EE-Players-Companion.pdf',
                'eepc_printed_page': 15,
                'xge_original_page_url': 'https://fliphtml5.com/fqnlh/lnee/D%26amp%3BD_5E_-_Xanathar%26%2339%3Bs_Guide_to_Everything/151/',
                'xge_printed_page': 150,
                'xge_online_page': 151,
                'xge_hosted_by_publisher': False,
                'xge_classes': ['Druid', 'Ranger', 'Sorcerer', 'Wizard'],
                'xge_errata_url': 'https://media.wizards.com/2020/dnd/downloads/XGtE-Errata.pdf',
                'xge_errata_review': 'no_absorb_elements_entry',
                'verification_report': 'chat:outputs/ai-dnd-e02-154/c-rules-audit.json',
                'verification_report_sha256': 'ce782926426da5487b6346df85c614bd038dba721ecf69c33378a7f8b84ab049',
            },
        }
    if name == 'Elemental Bane':
        return {
            'rule_text_review': 'official_legacy_body_and_original_book_verified',
            'rule_text_evidence': {
                'official_body_verified': True,
                'official_hosted': True,
                'official_body_url': 'https://www.dndbeyond.com/spells/2379-elemental-bane',
                'eepc_url': 'https://media.wizards.com/2016/downloads/DND/EE-Players-Companion.pdf',
                'eepc_printed_page': 17,
                'xge_original_page_url': 'https://fliphtml5.com/fqnlh/lnee/D%26amp%3BD_5E_-_Xanathar%26%2339%3Bs_Guide_to_Everything/156/',
                'xge_printed_page': 155,
                'xge_online_page': 156,
                'xge_hosted_by_publisher': False,
                'xge_errata_url': 'https://media.wizards.com/2020/dnd/downloads/XGtE-Errata.pdf',
                'xge_errata_review': 'no_elemental_bane_entry',
                'verification_report': 'docs/eldritch-e03-expansion-sources-345.md',
            },
        }
    if name in EEPC_XGE_PAGES:
        eepc_page, xge_page, xge_last_page = EEPC_XGE_PAGES[name]
        companion = 'https://media.wizards.com/2016/downloads/DND/EE-Players-Companion.pdf'
        original = 'https://www.gallifreyanfarm.com/wp-content/uploads/2025/08/Xanthars-Guide-to-Everything.pdf'
        evidence = {
            'official_body_verified': True,
            'official_hosted': True,
            'official_body_url': f'{companion}#page={eepc_page}',
            'eepc_url': companion,
            'eepc_printed_page': eepc_page,
            'xge_original_page_url': f'{original}#page={xge_page + 1}',
            'xge_printed_page': xge_page,
            'xge_hosted_by_publisher': False,
            'xge_errata_url': 'https://media.wizards.com/2020/dnd/downloads/XGtE-Errata.pdf',
            'xge_errata_review': 'no_spell_entry',
            'verification_report': 'docs/eldritch-eepc-xge-original-sources-347.md',
        }
        if xge_last_page != xge_page:
            evidence['xge_continuation_printed_page'] = xge_last_page
        return {
            'rule_text_review': 'official_eepc_body_and_xge_reprint_verified',
            'rule_text_evidence': evidence,
        }
    if name in XGE_ORIGINAL_PAGES:
        page, last_page = XGE_ORIGINAL_PAGES[name]
        original = 'https://www.gallifreyanfarm.com/wp-content/uploads/2025/08/Xanthars-Guide-to-Everything.pdf'
        evidence = {
            'official_body_verified': True,
            'official_hosted': False,
            'book': "Xanathar's Guide to Everything",
            'printing': 'First Printing, November 2017',
            'printed_page': page,
            'url': f'{original}#page={page + 1}',
            'errata_url': 'https://www.dndbeyond.com/sources/dnd/sae/xanathars-guide-to-everything',
            'errata_review': XGE_SPELL_ERRATA.get(name, 'no_spell_entry'),
            'verification_report': 'docs/eldritch-xge-original-sources-348.md',
        }
        if last_page != page:
            evidence['xge_continuation_printed_page'] = last_page
        if name == 'Tiny Servant':
            evidence['stat_block_printed_page'] = last_page
        return {
            'rule_text_review': 'third_party_hosted_original_2014_book_verified',
            'rule_text_evidence': evidence,
        }
    tce_original = {
        'Intellect Fortress': (107, '718549-intellect-fortress'),
        'Spirit Shroud': (108, '718581-spirit-shroud'),
    }.get(name)
    if tce_original:
        printed_page, slug = tce_original
        return {
            'rule_text_review': 'third_party_hosted_tce_2020_body_verified',
            'rule_text_evidence': {
                'official_body_verified': True,
                'official_hosted': False,
                'official_index_url': f'https://www.dndbeyond.com/spells/{slug}',
                'official_body_access': 'spell_url_redirected_to_storefront',
                'tce_page_url': f'https://fliphtml5.com/uliml/idtc/Tasha%E2%80%99s_Cauldron_of_Everything/{printed_page + 1}/',
                'tce_printed_page': printed_page,
                'tce_errata_url': 'https://www.dndbeyond.com/sources/dnd/sae/tashas-cauldron-of-everything',
                'tce_errata_review': 'no_spell_entry',
                'verification_report': 'docs/eldritch-e03-expansion-sources-345.md',
            },
        }
    if name in TCE_ORIGINAL_PAGES:
        page, last_page, stat_page = TCE_ORIGINAL_PAGES[name]
        original = 'https://jamnoran.se/dnd/Books/D%26D%20Player_s%20Handbooks/Tasha%E2%80%99s%20Cauldron%20of%20Everything.pdf'
        evidence = {
            'official_body_verified': True,
            'official_hosted': False,
            'tce_page_url': f'{original}#page={page + 1}',
            'tce_printed_page': page,
            'tce_errata_url': 'https://www.dndbeyond.com/sources/dnd/sae/tashas-cauldron-of-everything',
            'tce_errata_review': ('construct_spirit_hp_scaling_above_4th'
                                 if name == 'Summon Construct' else 'no_spell_entry'),
            'verification_report': 'docs/eldritch-tce-original-sources-349.md',
        }
        if last_page != page:
            evidence['tce_continuation_printed_page'] = last_page
        if stat_page is not None:
            evidence['stat_block_printed_page'] = stat_page
        if name in TCE_SCAG_REPRINTS:
            evidence['scag_errata_url'] = 'https://www.dndbeyond.com/sources/dnd/sae/sword-coast-adventurers-guide'
            evidence['scag_errata_review'] = 'revised_text_matches_tce'
        return {
            'rule_text_review': 'third_party_hosted_tce_2020_body_verified',
            'rule_text_evidence': evidence,
        }
    if name == 'Toll the Dead':
        from services.spell_source_evidence_service import XGE_ORIGINAL_BOOK_153
        return {'rule_text_review': 'third_party_hosted_original_2014_book_verified',
            'rule_text_evidence': {**XGE_ORIGINAL_BOOK_153, 'official_body_verified': True,
                'official_hosted': False, 'complete_pdf_hash_available': False}}
    if name == 'Shadow Blade':
        return {
            'rule_text_review': 'third_party_hosted_original_2014_book_verified',
            'rule_text_evidence': {
                'official_body_verified': True,
                'official_hosted': False,
                'official_body_access': 'spell_url_redirected_to_storefront',
                'book': "Xanathar's Guide to Everything",
                'printing': 'First Printing, November 2017',
                'printed_page': 164,
                'url': 'https://fliphtml5.com/fqnlh/lnee/D%26amp%3BD_5E_-_Xanathar%26%2339%3Bs_Guide_to_Everything/',
                'corroborating_url': 'https://www.scribd.com/document/509289488/Core-Book-4-Xanathar-s-Guide-to-Everything',
                'errata_url': 'https://media.wizards.com/2020/dnd/downloads/XGtE-Errata.pdf',
                'errata_review': 'no_shadow_blade_entry',
                'complete_pdf_hash_available': False,
                'verification_report': 'docs/eldritch-core-original-sources-346.md',
            },
        }
    # Batch144's explicit authorization is limited to these two verified pages.
    # A user-supplied translation is neither official English text nor the SRD.
    pages = {'Chromatic Orb': (175, 174), 'Ray of Sickness': (218, 217)}
    if name in pages:
        physical, printed = pages[name]
        return {
            'rule_text_review': 'user_authorized_phb_2014_translation_verified',
            'rule_text_evidence': {
                'provenance': 'user_provided_community_translation',
                'document': '5eDnD_玩家手册PHB_中译v1.6版_20201016183759.pdf',
                'document_sha256': '049eb209b7b72d2a74e93ca39623e8f815a3b13753fa64eb44561146365a722f',
                'physical_page': physical, 'printed_page': printed,
                'official_body_verified': False,
                'official_body_access': 'legacy_spell_url_redirected_to_storefront',
                'authorization': '用户持续补齐所提供PHB规则的授权，本批明确适用于Chromatic Orb和Ray of Sickness；不放宽其他条目门禁。',
                'verification_report': 'chat:outputs/ai-dnd-p3-144/c-rules.json',
                'verification_report_sha256': 'c32ac65f1bae7419f1c45b6d64771e97f2d5ec76ef55c345566e04a6d49a1260',
            },
        }
    return {'rule_text_review': 'official_SRD_5_1_available' if official.get('srd_5_1')
            else 'index_verified_full_2014_text_pending'}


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


def restricted_learning_gaps(progression, unrestricted_levels, eligible_spells):
    levels = []
    for row in progression:
        level, max_rank = row['level'], len(row['slots'])
        required = row['known_spells'] - sum(origin <= level for origin in unrestricted_levels)
        eligible = len({canonical_name(spell['name_en']) for spell in eligible_spells if 0 < spell['level'] <= max_rank})
        levels.append({'level': level, 'max_spell_rank': max_rank, 'required': required, 'eligible': eligible,
                       'shortfall': max(0, required - eligible)})
    additions = {rank: max(row['shortfall'] for row in levels if row['max_spell_rank'] <= rank)
                 for rank in sorted({row['max_spell_rank'] for row in levels})}
    return {'levels': levels, 'minimum_additions_by_spell_rank': additions}


def learning_audit():
    source = json.loads((ROOT / 'docs/eldritch-spell-learning-sources.json').read_text(encoding='utf-8'))
    published = source['phb_2014_spellcasting_tables']
    errata = source['phb_2014_errata']
    thresholds = {'Fighter': errata['original_unrestricted_levels'],
                  'Rogue': errata['rogue_original_unrestricted_levels']}
    catalog = third_caster_catalog()
    wizard_spells = {row['name']: row for row in spell_service.get_for_class('Wizard')}
    source_profiles = {'default': source_policy(),
                       'phb_only': source_policy({'allowed_books': ['PHB2014']})}
    levels, constraints, starting, gaps = {}, {}, {}, {}
    for cls in ('Fighter', 'Rogue'):
        printed = published[cls]
        expected = {row['level']: row for row in printed['progression']}
        assert len(printed['progression']) == 18 and set(expected) == set(range(3, 21)), cls
        levels[cls] = []
        for level in range(1, 21):
            observed = {'level': level, 'cantrips': third_caster_cantrips(cls, level),
                        'known_spells': third_caster_known(level), 'slots': third_caster_slots(level)}
            levels[cls].append({'current_code': observed, 'unrestricted_count': third_caster_unrestricted_count(level),
                                'official_expected': expected.get(level),
                                'review': ('source_code_match' if observed == expected[level] else 'source_code_mismatch')
                                if level in expected else 'not_in_subclass_spellcasting_table'})
        rule = catalog[cls]
        cantrip_name = rule['required_cantrip']
        required = wizard_spells.get(cantrip_name, {}).get('name_en') if cantrip_name else None
        constraints[cls] = (
            rule['subclass'] == printed['subclass'] and rule['spell_list_class'] == printed['spell_list_class']
            and rule['ability'] == printed['ability'] and rule['schools'] == [SCHOOLS[s] for s in printed['school_en']]
            and required == printed['required_cantrip'])
        minimum = expected[3]['known_spells'] - sum(level <= 3 for level in thresholds[cls])
        restricted_spells = [row for row in wizard_spells.values() if row['level'] > 0 and school_is_allowed(cls, row)]
        legal_pools = {key: [row for row in restricted_spells
                            if not learning_source_error([row['name']], policy, catalog=wizard_spells)]
                       for key, policy in source_profiles.items()}
        eligible = sorted({canonical_name(row['name_en']) for row in legal_pools['default'] if row['level'] == 1})
        starting[cls] = {'minimum_restricted_spells': minimum, 'eligible_restricted_spells': eligible,
                         'shortfall': max(0, minimum - len(eligible))}
        gaps[cls] = {key: restricted_learning_gaps(printed['progression'], thresholds[cls], pool)
                     for key, pool in legal_pools.items()}
    return {'sources': source, 'levels': levels['Fighter'], 'arcane_trickster_levels': levels['Rogue'],
            'eldritch_knight_essentials_crosscheck': published['Fighter']['progression'][:4] == source['essentials']['progression'],
            'unrestricted_thresholds_match_errata': all(list(UNRESTRICTED_LEVELS) == values for values in thresholds.values()),
            'casting_constraints_match_sources': constraints, 'starting_restricted_spell_pool': starting,
            'restricted_learning_gaps': gaps,
            'limits': ['Restricted-spell availability is a necessary check by level and book policy.',
                       'The table comparison does not by itself verify create, upgrade, restore or browser behavior.']}


def additional_wizard_spell_comparison(spells, roster, registered):
    indexed, outside, high = [], [], []
    seen = set()
    for spell in spells:
        name = canonical_name(spell['name_en'])
        assert name not in seen, f'Duplicate TCE optional wizard spell: {name}'
        seen.add(name)
        level = spell['level']
        indexed_spell = roster.get(name)
        if indexed_spell:
            assert (level, spell['school_en']) == (indexed_spell['level'], indexed_spell['school_en']), name
            assert spell['book'] in indexed_spell['books'], name
            indexed.append(name)
        elif level > 4:
            high.append({'name_en': name, 'level': level})
        else:
            assert spell['book'] == 'PHB2014' and spell.get('srd_5_1_pdf_page'), name
            outside.append({'name_en': name, 'level': level, 'already_in_game_catalog': name in registered})
    return {'total_in_print': len(seen), 'level_0_4_count': len(indexed) + len(outside),
            'already_indexed_0_4': indexed, 'outside_index_0_4': outside, 'above_level_4': high}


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
            **rule_text_source(name, official),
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
        row['implementation_plan'] = implementation_plan(row)
        row['estimate_days'] = row['implementation_plan']['estimate_days']
        row['estimate_status'] = row['implementation_plan']['estimate_status']
        rows.append(row)
    books = {}
    for book in source['books']:
        book_rows = [row for row in rows if book in row['books']]
        books[book] = {'index_entries': len(source['books'][book]['rows']), 'unique_spells': len(book_rows),
            'level_counts': dict(sorted(Counter(row['level'] for row in book_rows).items())),
            'existing_wizard_entries': sum(row['catalog_state'] == 'wizard_entry' for row in book_rows),
            'catalog_metadata_errors': sum(row['catalog_state'] == 'catalog_metadata_error' for row in book_rows),
            'missing': sum(row['catalog_state'] == 'missing' for row in book_rows)}
    learning = learning_audit()
    feature = learning['sources']['tce_additional_wizard_spells']
    learning['tce_additional_wizard_comparison'] = additional_wizard_spell_comparison(
        feature['spells'], roster, current_all)
    return {**report, 'audit_phase': 'source_code_dependency_and_effort_audit', 'rows': rows,
        'implementation_summary': summarize_plan(rows),
        'estimate_unit': '8-hour engineer-day; judgment range, not measured AI elapsed time or delivery promise',
        'audit_acceptance_document': 'docs/eldritch-spell-b07-audit.md',
        'learning_review_document': 'docs/eldritch-spell-learning-audit.md',
        'learning_audit': learning,
        'official_unique_count': len(rows), 'books': books, 'srd_crosscheck_count': len(srd['rows']),
        'metadata_mismatch_count': sum(bool(row['metadata_mismatches']) for row in rows),
        'review_counts': dict(sorted(Counter(row['review_status'] for row in rows).items())),
        'index_sha256': hashlib.sha256(source_path.read_bytes()).hexdigest(),
        'audit_inputs_sha256': {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in (
            'backend/scripts/audit_eldritch_spell_catalog.py',
            'backend/scripts/eldritch_spell_audit_reviews.py', 'backend/scripts/eldritch_spell_audit_plan.py',
            'docs/eldritch-spell-srd-crosscheck.json', 'docs/eldritch-spell-learning-sources.json')},
        'limits': ['Public index verifies names/levels/schools/book membership, not full rule text or executable coverage.',
            'Only Wizard membership audited; other classes in current catalog may include erroneous subclass-expanded lists.',
            'The TCE optional Wizard roster has a separate source comparison. That feature still requires an opt-in policy and acceptance.',
            'Spell rows record accessible sources or individually authorized translations. Detailed implementation and gameplay acceptance require separate review.',
            'Evidence paths locate prior tests/reviews; not claims of new test execution or full acceptance.',
            'Estimates separate incremental spell work and shared foundations; source gaps block implementation acceptance, not their explicit audit.',
            'goal_complete is deliberately false: generation cannot sign off the Goal; use the human acceptance audit and Goal tool.']}


def markdown_table(report):
    lines = ['# B07 逐项目录与现有执行链审计', '',
        '由 `backend/scripts/audit_eldritch_spell_catalog.py` 生成；审查输入在 `eldritch_spell_audit_reviews.py`。', '',
        '这是来源/代码/依赖审计，不是完整规则验收。完整五维审查、证据路径和别名见JSON；D签收见专项报告。', '',
        '## 现有条目（45项及1项误标环级）', '', '| 环级/法术 | 来源 | 产品标签 | 实际差距/边界 |', '| --- | --- | --- | --- |']
    for row in report['rows']:
        if row['catalog_state'] != 'missing':
            boundary = row.get('table_boundary') or ' '.join(row['gaps'])
            if row.get('full_acceptance'):
                boundary = f"逐项签收；[适用范围与五维证据]({Path(row['full_acceptance']).name})"
            lines.append(f"| {row['level']} · {row['catalog']['name']} / {row['name_en']} | {'/'.join(row['books'])} | {row['runtime_support']['status']} | {boundary} |")
    for book in report['books']:
        lines += ['', f'## {book} 缺项', '', '| 环级 | 法术 | 学派 | 普通受限名额 | 官方目录 |', '| --- | --- | --- | --- | --- |']
        for row in report['rows']:
            if book not in row['books'] or row['catalog_state'] != 'missing':
                continue
            link = next(item['url'] for item in row['source_entries'] if item['book'] == book)
            restricted = '是' if row['official_restricted_candidate'] else '戏法不限学派' if row['level'] == 0 else '需不限学派名额'
            lines.append(f"| {row['level']} | {row['name_en']} | {row['school']} | {restricted} | [条目]({link}) |")
    lines += ['', '缺项不表示只有目录数据工作量；每项仍需执行、状态结束、持久化/重放、多人和玩家入口。', '',
        '## 实现批次与预算', '',
        '单位为8小时工程人日，是判断区间，不是AI运行耗时或日历承诺。逐法术增量不含共用基础；实现前须核对官方2014正文，Chromatic Orb与Ray of Sickness本批按用户明确授权核对所供PHB社区中译。', '',
        '| 阶段 | 法术数 | 逐项增量 | 共用/适配 | 合计 |', '| --- | ---: | --- | --- | --- |']
    def span(values):
        return '–'.join(f'{value:g}' for value in values)
    for phase, summary in report['implementation_summary'].items():
        lines.append(f"| {phase} | {summary['spell_count']} | {span(summary['incremental_spell_days'])} | {span(summary['shared_days'])} | {span(summary['total_engineer_days'])} |")
    lines += ['', 'E范围为PHB132项与已存在的3个XGE条目修复；其余57项保留在Goal9来源核实后的Goal10–12序列，主账列Goal12，相关子职依赖可提前。Tasha可选新增职业列表须另核实，不包含在192中。', '',
        '| 批次 | 交付 | 前置批次 | E共用基础人日 | 风险 |', '| --- | --- | --- | --- | --- |']
    for batch, data in report['implementation_summary']['Goal3.1-E']['batches'].items():
        lines.append(f"| {batch} | {data['title']} | {', '.join(data['depends_on']) or '无'} | {span(data['shared_days'])} | {data['risk']} |")
    lines += ['', '## 全部192项的增量工作', '',
        '每行还必须通过目标/成本、结束、保存重载/提交故障/原请求重放、多人权限和桌面/窄屏检查；具体适用分支及缺口见JSON，不以自动生成的表代表这些测试已通过。', '',
        '| 法术 | 阶段/批次 | 人日 | 专属实现与验收重点 | 正文门禁 |', '| --- | --- | --- | --- | --- |']
    for row in report['rows']:
        plan = row['implementation_plan']
        gate = ('用户授权PHB社区中译已核；非官方英文原页' if
                row['rule_text_review'] == 'user_authorized_phb_2014_translation_verified' else
                '原书2014正文及勘误已核（第三方托管）' if
                row['rule_text_review'] == 'third_party_hosted_original_2014_book_verified' else
                'PHB2014原书及勘误已核（第三方托管）' if
                row['rule_text_review'] == 'third_party_hosted_phb_2014_body_verified' else
                'TCE原书及勘误已核（第三方托管）' if
                row['rule_text_review'] == 'third_party_hosted_tce_2020_body_verified' else
                '官方旧版正文及XGE原书、勘误已核' if
                row['rule_text_review'] == 'official_legacy_body_and_original_book_verified' else
                '官方EEPC正文与XGE重印、勘误已核' if
                row['rule_text_review'] == 'official_eepc_body_and_xge_reprint_verified' else
                '官方旧版重印正文及PHB2014勘误已核' if
                row['rule_text_review'] == 'official_2014_rules_reprint_verified' else
                f"官方SRD5.1正文及PHB2014勘误已核，[正文]({row['rule_text_evidence']['srd_5_1_body_url']})" if
                row['rule_text_review'] == 'official_SRD_5_1_body_verified' else
                '官方2014全文待取得/核实' if row['rule_text_review'].endswith('_pending') else
                'SRD5.1可读，实施前逐项复核')
        lines.append(f"| {row['level']} · {row['name_en']} | {plan['phase']}/{plan['batch']} | {span(row['estimate_days'])} | {plan['acceptance_focus']} | {gate} |")
    lines += ['', '具体依赖由前置批次和共用基础构成。估算按原192项计算。TCE可选名单另见[名单核验](eldritch-tce-additional-wizard-spells-350.md)。', '']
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
