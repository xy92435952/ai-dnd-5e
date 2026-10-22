"""2014 rerolls replace one selected d20, even with advantage/disadvantage."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.combat.schemas import ReactionRequest
from services.combat_reaction_command_service import reaction_command_payload
from services.indomitable_service import build_indomitable_prompt, can_reroll_save, reroll_failed_save


@pytest.mark.parametrize('adv,used,other,choice,new,final,remaining', [
    (True, 8, 2, 'other', 1, 8, 1),
    (True, 8, 2, 'used', 1, 2, 1),
    (True, 8, 2, None, 19, 19, 8),
    (True, 8, 8, 'other', 8, 8, 8),
    (False, 2, 18, 'used', 19, 18, 19),
    (False, 2, 18, 'other', 1, 1, 2),
    (False, 2, 18, None, 20, 18, 20),
])
def test_exactly_one_die_replaced(adv, used, other, choice, new, final, remaining):
    hero = SimpleNamespace(char_class='Fighter', level=13, class_resources={})
    save = {'d20': used, 'other_roll': other, 'total': used + 5, 'dc': 16, 'success': False,
        'advantage': adv, 'disadvantage': not adv}
    roller = Mock(return_value={'total': new})
    result = reroll_failed_save(hero, save, reroll_die=choice, roller=roller)
    roller.assert_called_once_with('1d20')
    assert result['d20'] == final and result['other_roll'] == remaining
    assert result['total'] == final + 5 and result['success'] == (final + 5 >= 16)
    assert result['indomitable']['rolls'] == [new]
    assert result['indomitable']['rolled_result'] == new
    assert hero.class_resources['indomitable_remaining'] == 1
    assert save['d20'] == used and save['other_roll'] == other


@pytest.mark.parametrize('extra,choice', [({}, 'other'), ({}, 'invalid'),
    ({'advantage': True}, None), ({'advantage': True, 'other_roll': 21}, 'used')])
def test_missing_original_die_and_invalid_selection_cannot_roll_or_spend(extra, choice):
    hero = SimpleNamespace(char_class='Fighter', level=9, class_resources={})
    save = {'d20': 2, 'total': 7, 'dc': 16, 'success': False, **extra}
    roller = Mock()
    with pytest.raises(HTTPException):
        reroll_failed_save(hero, save, reroll_die=choice, roller=roller)
    roller.assert_not_called()
    assert hero.class_resources == {}


def test_prompt_identifies_both_original_dice_and_does_not_change_save():
    hero = SimpleNamespace(id='hero', name='Fighter', char_class='Fighter', level=9, class_resources={})
    save = {'d20': 8, 'other_roll': 2, 'total': 13, 'dc': 16, 'success': False, 'advantage': True}
    prompt = build_indomitable_prompt(hero, SimpleNamespace(id='combat'), save, context='专注豁免', continuation={})
    assert [o['indomitable_die'] for o in prompt['options']] == ['used', 'other']
    assert '建议' not in prompt['options'][0]['label'] and '建议' in prompt['options'][1]['label']
    assert '保留另一颗' in prompt['context'] and can_reroll_save(hero, save)


def test_absent_choice_preserves_legacy_receipt_fingerprint():
    req = ReactionRequest(character_id='hero', reaction_type='indomitable', combat_id='combat', pending_reaction_id='save')
    # Freeze the historical payload, independent of optional fields subsequently
    # added to ReactionRequest for maneuvers and spell slot selection.
    legacy = {'character_id': 'hero', 'reaction_type': 'indomitable', 'combat_id': 'combat',
        'pending_reaction_id': 'save', 'target_id': None, 'pending_spell_id': None}
    assert reaction_command_payload(req) == legacy
    assert reaction_command_payload(req, spell_save=True) == {k: v for k, v in legacy.items() if k not in {'pending_reaction_id', 'combat_id'}}
    explicit = req.model_copy(update={'indomitable_die': 'other'})
    assert reaction_command_payload(explicit) == {**legacy, 'indomitable_die': 'other'}


@pytest.mark.parametrize('reaction_type,die', [('shield', 'used'), ('decline', 'other'), ('indomitable', 'both')])
def test_other_reactions_cannot_submit_a_die_choice(reaction_type, die):
    with pytest.raises(ValidationError):
        ReactionRequest(character_id='hero', reaction_type=reaction_type, combat_id='combat',
            pending_reaction_id='save', indomitable_die=die)
