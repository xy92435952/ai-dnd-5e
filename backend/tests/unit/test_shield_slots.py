from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.combat.schemas import ReactionRequest
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_reaction_service import SLOT_LEVELS, available_shield_slots, apply_shield_spell


@pytest.mark.parametrize('key,level', SLOT_LEVELS.items())
def test_shield_uses_selected_slot_without_scaling_ac(key, level):
    actor = SimpleNamespace(id='hero', known_spells=['护盾术'], prepared_spells=[], spell_slots={'1st': 3, key: 2},
        conditions=[], condition_durations={})
    combat = SimpleNamespace(id='combat', round_number=2, current_turn_index=0, turn_order=[{'character_id': 'enemy'}])
    slots = deepcopy(actor.spell_slots)
    result = apply_shield_spell(actor, combat, slot_level=level)
    slots[key] -= 1
    assert actor.spell_slots == slots
    assert result == {'slot_used': key, 'slot_level': level}
    assert actor.conditions == ['shield_spell']
    assert actor.condition_durations['shield_spell'] == {
        'rounds': 1, 'expires_on': 'turn_start', 'applied_turn_token': '2:0:enemy', 'spell_level': level}


def test_unavailable_explicit_slot_does_not_fall_back_or_apply_effect():
    actor = SimpleNamespace(known_spells=['Shield'], prepared_spells=[], spell_slots={'1st': 3, '4th': 0},
        conditions=[], condition_durations={})
    before = deepcopy(actor.__dict__)
    with pytest.raises(HTTPException) as exc:
        apply_shield_spell(actor, None, slot_level=4)
    assert exc.value.status_code == 409
    assert actor.__dict__ == before
    actor.known_spells = []
    assert available_shield_slots(actor) == []


@pytest.mark.parametrize('value', [0, 10, -1, True, '2', 2.5])
def test_slot_selection_requires_real_integer_in_range(value):
    with pytest.raises(ValidationError):
        ReactionRequest(character_id='hero', combat_id='combat', pending_reaction_id='event',
            reaction_type='shield', spell_slot_level=value)


def test_other_reactions_cannot_silently_ignore_slot_and_legacy_receipts_are_stable():
    values = {'character_id': 'hero', 'combat_id': 'combat', 'pending_reaction_id': 'event'}
    with pytest.raises(ValidationError):
        ReactionRequest(**values, reaction_type='decline', spell_slot_level=2)
    legacy = reaction_command_payload(ReactionRequest(**values, reaction_type='shield'))
    chosen = reaction_command_payload(ReactionRequest(**values, reaction_type='shield', spell_slot_level=2))
    assert 'spell_slot_level' not in legacy
    assert chosen == {**legacy, 'spell_slot_level': 2}


@pytest.mark.parametrize('knows_shield', [False, True])
def test_shield_choices_do_not_change_hellish_rebuke_cost_or_payload(knows_shield):
    from services.combat_reaction_prompt_service import build_reaction_prompt
    actor = SimpleNamespace(id='hero', char_class='Wizard', level=7, hp_current=30, conditions=[],
        condition_durations={}, class_resources={}, derived={'ac': 15}, prepared_spells=[],
        known_spells=['Hellish Rebuke', *(['Shield'] if knows_shield else [])],
        spell_slots={'1st': 2, '4th': 1})
    result = SimpleNamespace(attack_roll={'hit': True, 'attack_total': 17, 'target_ac': 15})
    _, _, prompt = build_reaction_prompt(actor, {}, 'hero', 'Enemy', 'enemy', 5, result)
    rebuke = next(item for item in prompt['available_reactions'] if item['type'] == 'hellish_rebuke')
    assert rebuke['slot_level'] == '1st' and rebuke['slots_remaining'] == 2
    assert rebuke['cost'] == '1st-level spell slot' and 'spell_slot_level' not in rebuke
    option = next(item for item in prompt['options'] if item['type'] == 'hellish_rebuke')
    assert 'spell_slot_level' not in option
