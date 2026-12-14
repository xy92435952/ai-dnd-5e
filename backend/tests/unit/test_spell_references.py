from copy import deepcopy
from types import SimpleNamespace

import pytest

from services.spell_reference_service import (SpellReferenceIndex, RECORD_KEY,
    reference_identity, with_spell_identity_record, validate_saved_spell_identity)
from services.spell_service import SPELL_REGISTRY
from services.subclass_choice_service import preserve_learned_resources
from services.character_leveling_service import CharacterLevelingError
from services.character_starting_spell_service import CharacterStartingSpellError
from services.spell_reference_service import public_spell_identity
from tests.unit.test_third_caster_learning import create_choices, level_up


def sid(english):
    return reference_identity(english)['spell_id']


def test_public_catalog_preserves_frozen_localized_alias_without_mutating_source_manifest():
    from services.spell_identity_service import identity_for_id
    before = identity_for_id(sid('Shield'))
    projected = public_spell_identity('守护屏障', {**SPELL_REGISTRY['护盾'], 'name': '守护屏障'})
    assert projected['spell_id'] == sid('Shield') and '护盾' in projected['aliases']
    assert '睡眠' not in projected['aliases']
    assert identity_for_id(sid('Shield')) == before
    assert public_spell_identity('守护屏障', {**SPELL_REGISTRY['护盾'], 'rules_version': '5e_2024'}) is None


def test_catalog_index_tracks_renames_and_rules_editions_without_sharing_mutable_maps():
    catalog = {'custom': {'name_en': 'Shield'}}
    first = SpellReferenceIndex(catalog)
    first.names_by_id.clear()
    first.ids_by_name.clear()
    assert SpellReferenceIndex(catalog).canonical('Shield') == 'custom'
    catalog['custom']['name_en'] = 'Fireball'
    assert SpellReferenceIndex(catalog).canonical('Fireball') == 'custom'
    catalog['custom']['rules_version'] = '5e_2024'
    assert SpellReferenceIndex(catalog).identity_id('custom') is None


def test_exact_localized_english_canonical_and_id_references_share_identity():
    index = SpellReferenceIndex()
    assert index.choices(['护盾', 'Shield', '  shield ', sid('Shield')]) == ['护盾'] * 4
    assert index.canonical('Find Familiar') == 'Find Familiar'  # Missing implementation stays missing.
    assert index.canonical(sid('Find Familiar')) == sid('Find Familiar')
    assert reference_identity('Melf’s Acid Arrow') == reference_identity('Acid Arrow')
    assert reference_identity('ShieId') is None  # No fuzzy guesses.


def test_old_binding_survives_runtime_translation_change_without_rewriting_names():
    catalog = {'守护屏障': {**SPELL_REGISTRY['护盾'], 'name': '守护屏障'}}
    record = with_spell_identity_record({'third_caster_unrestricted_spells': ['护盾']}, ['护盾'], [])[RECORD_KEY]
    index = SpellReferenceIndex(catalog, record)
    assert index.canonical('护盾') == index.canonical(sid('Shield')) == '守护屏障'
    assert index.preserve_names(['护盾'], ['守护屏障']) == ['护盾']
    assert record['unrestricted_spell_ids'] == [sid('Shield')]


def test_saved_binding_cannot_be_rebound_to_other_or_2024_spell():
    record = {'version': 1, 'bindings': {'护盾': sid('Sleep')}}
    with pytest.raises(ValueError, match='冲突'):
        SpellReferenceIndex(record=record)
    record['bindings']['护盾'] = sid('Shield')
    with pytest.raises(ValueError, match='冲突'):
        SpellReferenceIndex({'护盾': {'name_en': 'Shield', 'rules_version': '5e_2024'}}, record)
    modern = SpellReferenceIndex({'护盾': {'name_en': 'Shield', 'rules_version': '5e_2024'}})
    assert modern.identity_id('护盾') is None
    assert modern.canonical(sid('Shield')) == sid('Shield')
    with pytest.raises(ValueError, match='复用'):
        SpellReferenceIndex({'护盾': {'name_en': 'Sleep'}})
    with pytest.raises(ValueError, match='重复法术身份'):
        SpellReferenceIndex({'护盾': {'name_en': 'Shield'}, '另一个护盾': {'name_en': 'Shield'}})


@pytest.mark.parametrize('record', [[], {'version': 2, 'bindings': {}}, {'version': 1, 'bindings': []},
    {'version': 1, 'bindings': {'护盾': '5e_2014:spell:unknown'}}, {'version': 1, 'bindings': {'护盾': []}}])
def test_malformed_identity_records_fail_visibly(record):
    with pytest.raises(ValueError):
        SpellReferenceIndex(record=record)


def test_new_learning_normalizes_ids_then_rejects_duplicate_aliases():
    result = create_choices(known_spells=[sid('Magic Missile'), 'Shield', 'Burning Hands'],
        cantrips=[sid('Fire Bolt'), 'Mage Hand'], unrestricted_spells=[sid('Shield')])
    assert result == {'known_spells': ['魔法飞弹', '护盾', '灼热之手'],
        'cantrips': ['火焰射线', '法师之手'], 'unrestricted_spells': ['护盾']}


def test_new_ids_do_not_install_missing_entries_or_bypass_source_policy():
    with pytest.raises(CharacterStartingSpellError, match='not a'):
        create_choices(known_spells=['魔法飞弹', '护盾', sid('Find Familiar')])
    with pytest.raises(CharacterStartingSpellError, match='Duplicate'):
        create_choices(known_spells=['护盾', sid('Shield'), '睡眠'])
    with pytest.raises(CharacterStartingSpellError, match='未启用'):
        create_choices(known_spells=['魔法飞弹', '护盾', sid('Absorb Elements')],
            spell_sources={'allowed_books': ['PHB2014']})


def test_whitespace_around_id_cannot_bypass_source_policy_before_learning_normalization():
    with pytest.raises(CharacterLevelingError, match='未启用'):
        level_up(learned_spells=['  ' + sid('Absorb Elements') + '  '],
            spell_sources={'allowed_books': ['PHB2014']}, use_average_hp=False,
            dice_roller=lambda _: pytest.fail('Source validation must run before HP dice'))


def test_upgrade_preserves_english_old_names_and_original_free_slot():
    old = ['Magic Missile', 'Shield', 'Burning Hands']
    resources = {'third_caster_unrestricted_spells': ['Shield'], 'second_wind_used': True}
    original = deepcopy(resources)
    result = level_up(known_spells=old, class_resources=resources, learned_spells=[sid('Mage Armor')])
    assert result['known_spells'] == [*old, '魔法护甲']
    assert result['class_resources']['third_caster_unrestricted_spells'] == ['Shield']
    assert result['class_resources'][RECORD_KEY]['unrestricted_spell_ids'] == [sid('Shield')]
    assert result['class_resources'][RECORD_KEY]['unrestricted_origin'] == 'saved_names'
    assert result['class_resources']['second_wind_used'] is True
    assert result['spell_slots'] == {'1st': 1}
    assert resources == original
    replaced = level_up(known_spells=old, class_resources=resources, learned_spells=[sid('Mage Armor')],
        spell_replacements=[{'old_spell': sid('Shield'), 'new_spell': sid('Sleep')}])
    assert replaced['known_spells'] == ['Magic Missile', '睡眠', 'Burning Hands', '魔法护甲']
    assert replaced['class_resources'][RECORD_KEY]['unrestricted_spell_ids'] == [sid('Sleep')]
    with pytest.raises(CharacterLevelingError, match='受限学派'):
        level_up(known_spells=old, class_resources=resources, learned_spells=[sid('Mage Armor')],
            spell_replacements=[{'old_spell': sid('Magic Missile'), 'new_spell': sid('Sleep')}])


def test_missing_old_metadata_records_inference_once_and_long_rest_preserves_it():
    result = level_up(class_resources={})
    record = result['class_resources'][RECORD_KEY]
    assert record['unrestricted_origin'] == 'legacy_inferred'
    assert record['unrestricted_spell_ids'] == [sid('Sleep')]
    recovered = preserve_learned_resources(SimpleNamespace(class_resources=result['class_resources']), {})
    assert recovered[RECORD_KEY] == record
    recovered[RECORD_KEY]['bindings'].clear()
    assert record['bindings']


def test_unknown_or_duplicate_legacy_spells_are_never_guessed_or_silently_merged():
    with pytest.raises(CharacterLevelingError, match='无法匹配'):
        level_up(known_spells=['魔法飞弹', '护盾', '未知旧法术'], class_resources={})
    with pytest.raises(CharacterLevelingError, match='重复记录'):
        level_up(known_spells=['魔法飞弹', 'Shield', '护盾'], class_resources={})
    record = with_spell_identity_record({}, ['未知旧法术'], [])[RECORD_KEY]
    assert record['unresolved'] == ['未知旧法术'] and record['bindings'] == {}


def test_sidecar_free_identity_conflict_rejects_before_any_hp_roll():
    resources = with_spell_identity_record({'third_caster_unrestricted_spells': ['护盾']},
        ['魔法飞弹', '护盾', '灼热之手'], [])
    resources[RECORD_KEY]['unrestricted_spell_ids'] = [sid('Magic Missile')]
    with pytest.raises(ValueError, match='原名额不一致'):
        validate_saved_spell_identity(resources, ['魔法飞弹', '护盾', '灼热之手'], [])
    with pytest.raises(CharacterLevelingError, match='原名额不一致'):
        level_up(class_resources=resources, use_average_hp=False,
            dice_roller=lambda _: pytest.fail('Invalid identities cannot reroll HP'))


def test_magic_initiate_id_choices_cannot_select_the_same_cantrip_through_aliases():
    from services.character_feat_service import canonical_feat_entry, magic_initiate_spell_options, CharacterFeatError
    from services.spell_service import spell_service
    options = magic_initiate_spell_options(spell_service)
    feat = {'name': 'Magic Initiate', 'spellcasting_class': 'Wizard',
            'cantrips': [sid('Fire Bolt'), 'Mage Hand'], 'spell': sid('Shield')}
    normalized = canonical_feat_entry(feat, magic_initiate_spell_options=options, require_magic_initiate_choices=True)
    assert normalized['cantrips'] == ['火焰射线', '法师之手'] and normalized['spell'] == '护盾'
    record = with_spell_identity_record({}, [], [], feats=[normalized])[RECORD_KEY]
    assert record['bindings']['护盾'] == sid('Shield')
    with pytest.raises(CharacterFeatError, match='different'):
        canonical_feat_entry({**feat, 'cantrips': [sid('Fire Bolt'), '火焰射线']},
            magic_initiate_spell_options=options, require_magic_initiate_choices=True)


def test_ai_choices_normalize_ids_and_whole_batch_guard_rejects_alias_duplicates():
    from fastapi import HTTPException
    from services.character_companion_service import build_companion_character
    from services.spell_source_policy_service import validate_generated_party_sources
    payload = {'class': 'Wizard', 'known_spells': [sid('Magic Missile')], 'cantrips': ['Fire Bolt']}
    companion = build_companion_character(payload, fallback_level=1)
    assert companion.known_spells == ['魔法飞弹'] and companion.cantrips == ['火焰射线']
    assert companion.class_resources[RECORD_KEY]['bindings']['魔法飞弹'] == sid('Magic Missile')
    with pytest.raises(HTTPException) as exc:
        validate_generated_party_sources([payload, {**payload, 'cantrips': ['火焰射线', sid('Fire Bolt')]}], None)
    assert exc.value.status_code == 422


def test_inferred_ordinary_school_slot_stays_locked_after_order_changes():
    first = level_up(known_spells=['魔法飞弹', '护盾', '灼热之手'], class_resources={}, learned_spells=['魔法护甲'])
    resources = first['class_resources']
    assert resources['third_caster_unrestricted_spells'] == ['魔法飞弹']
    second = level_up(level=4, known_spells=list(reversed(first['known_spells'])), class_resources=resources,
        learned_spells=[], spell_replacements=[{'old_spell': sid('Magic Missile'), 'new_spell': sid('Sleep')}])
    assert second['class_resources']['third_caster_unrestricted_spells'] == ['睡眠']
    assert second['class_resources'][RECORD_KEY]['unrestricted_origin'] == 'legacy_inferred'
    assert second['class_resources'][RECORD_KEY]['unrestricted_spell_ids'] == [sid('Sleep')]
