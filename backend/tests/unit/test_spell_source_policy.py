from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from models import Session
from schemas.spell_sources import SpellSourcePolicy
from services.gameplay_domain import read_gameplay_state
from services.spell_source_policy_service import effective_spell_sources, learning_source_error, POLICY_KEY
from services.spell_service import SPELL_REGISTRY
from services.subclass_choice_service import preserve_learned_resources
from tests.unit.test_third_caster_learning import level_up
from services.character_leveling_service import CharacterLevelingError

PHB = {'allowed_books': ['PHB2014']}


def name(english):
    return next(key for key, spell in SPELL_REGISTRY.items() if spell.get('name_en') == english)


@pytest.mark.parametrize('value', [
    {'allowed_books': []}, {'allowed_books': ['XGE']}, {'allowed_books': ['PHB2014', 'PHB2014']},
    {'allowed_books': ['PHB2014', 'unknown']}, {'rules_version': '5e_2024'}, {'scope': 'all_spells'},
])
def test_invalid_or_overstated_policies_are_rejected(value):
    with pytest.raises(ValidationError):
        SpellSourcePolicy.model_validate(value)


def test_legacy_read_does_not_write_rules_or_character_resources():
    session = Session(game_state={'legacy': True})
    char = SimpleNamespace(class_resources={'third_caster_unrestricted_spells': [name('Absorb Elements')]})
    before = deepcopy((session.game_state, char.class_resources))
    assert effective_spell_sources(session, char).allowed_books == ['PHB2014', 'XGE']
    assert read_gameplay_state(session).rules.spell_sources.scope == 'wizard_0_4'
    assert (session.game_state, char.class_resources) == before
    assert learning_source_error([name('Absorb Elements'), name('Toll the Dead'), name('Shadow Blade')]) is None


def test_source_policy_uses_registered_identity_and_preserves_unreviewed_scope():
    assert learning_source_error([name('Absorb Elements')], PHB)
    assert learning_source_error(['Absorb Elements'], PHB)
    assert learning_source_error(['Fireball', "Melf’s Acid Arrow"], PHB) is None
    # Outside the audited Wizard list is not silently declared PHB-only.
    assert learning_source_error(['Unreviewed Source'], PHB) is None
    assert learning_source_error(['Mind Sliver'], PHB)


def test_long_rest_keeps_source_policy_and_original_learning_slot():
    saved = {POLICY_KEY: SpellSourcePolicy(**PHB).model_dump(), 'third_caster_unrestricted_spells': [name('Absorb Elements')]}
    restored = preserve_learned_resources(SimpleNamespace(class_resources=saved), {})
    assert restored == saved
    restored[POLICY_KEY]['allowed_books'].append('XGE')
    assert saved[POLICY_KEY]['allowed_books'] == ['PHB2014']


def test_disallowed_new_learning_is_rejected_before_level_up_dice():
    def unexpected_dice(_):
        pytest.fail('A rejected source choice must not roll level-up HP')
    with pytest.raises(CharacterLevelingError, match='未启用'):
        level_up(learned_spells=[name('Absorb Elements')], spell_sources=PHB,
                 use_average_hp=False, dice_roller=unexpected_dice)


def test_closed_source_does_not_invalidate_old_known_spells_or_free_slot():
    old = name('Absorb Elements')
    result = level_up(known_spells=['魔法飞弹', '护盾', old],
        class_resources={'third_caster_unrestricted_spells': [old], POLICY_KEY: PHB},
        spell_sources=PHB)
    assert old in result['known_spells']
    assert result['class_resources']['third_caster_unrestricted_spells'] == [old]
    assert result['spell_slots'] == {'1st': 1}  # New capacity only, no free rest.
    replaced = level_up(known_spells=['魔法飞弹', '护盾', old],
        class_resources={'third_caster_unrestricted_spells': [old]}, spell_sources=PHB,
        spell_replacements=[{'old_spell': old, 'new_spell': '睡眠'}])
    assert replaced['class_resources']['third_caster_unrestricted_spells'] == ['睡眠']


def test_malformed_saved_policy_is_visible_instead_of_resetting_to_default():
    with pytest.raises(HTTPException) as exc:
        effective_spell_sources(character=SimpleNamespace(class_resources={POLICY_KEY: []}))
    assert exc.value.status_code == 409
