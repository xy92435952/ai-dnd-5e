"""Unpaid elemental hazard windows stay distinct from paid concentration saves."""
from types import SimpleNamespace

import pytest

from models import Character
from services.combat_hazard_decision_service import public_hazard_choices, hazard_choice_response
from services.combat_turn_start_hazard_service import turn_start_wait_fields


def test_hazard_continuation_is_not_public_even_nested_in_a_saved_response():
    payload = {'narration': 'hazard_absorb is an ordinary string value', 'results': [{
        'trigger': 'hazard_absorb', 'hazard_absorb': {'continuation': {'hazard': {'private': 12}}},
        'hazard_absorption_choice': {'pending_reaction_id': 'private-handoff'},
        'label': 'Flames', 'target_id': 'ward', 'options': []}]}
    public = public_hazard_choices(payload)
    assert public == {'narration': payload['narration'], 'results': [{
        'trigger': 'hazard_absorb', 'label': 'Flames', 'target_id': 'ward', 'options': []}]}
    assert 'hazard_absorb' in payload['results'][0]
    assert 'hazard_absorption_choice' in payload['results'][0]
    from services.combat_move_continuation_service import public_move_state
    assert public_move_state({'pending_attack_reaction': payload['results'][0]}) == {}
    ready = {'pending_attack_reaction': public['results'][0]}
    assert public_move_state(ready) == ready


@pytest.mark.parametrize('trigger,unpaid', [('hazard_absorb', True), ('failed_saving_throw', False)])
def test_hazard_choice_explains_before_hp_and_after_hp_waits_differently(trigger, unpaid):
    actor = Character(id='ward', name='Ward', char_class='Fighter', race='Human', level=9,
        hp_current=30 if unpaid else 24, derived={'hp_max': 30}, class_resources={},
        conditions=[], condition_durations={})
    request = SimpleNamespace(reaction_type='decline', pending_reaction_id='original-save')
    result = {'applied': not unpaid, 'pending_damage': unpaid, 'final_damage': 0 if unpaid else 6}
    prompt = {'trigger': trigger, 'pending_reaction_id': 'next', 'can_react': True}
    response = hazard_choice_response(actor, request, result, None, '环境豁免已保存。', prompt=prompt)
    assert response['pending_save'] is (not unpaid)
    assert response['pending_damage'] is unpaid
    assert response['pending_defense'] is unpaid
    assert response['target_state']['hp_current'] == actor.hp_current
    if unpaid:
        assert '尚未结算' in response['narration'] and '等待专注' not in response['narration']
    else:
        assert '伤害已结算' in response['narration'] and '等待专注' in response['narration']


@pytest.mark.parametrize('prompt,waiting', [({'trigger': 'hazard_absorb', 'can_react': True}, True), (None, False)])
def test_turn_start_defense_wait_fields_clear_when_the_hazard_completes(prompt, waiting):
    fields = turn_start_wait_fields(prompt)
    assert fields['pending_save'] is False
    assert fields['pending_damage'] is waiting
    assert fields['pending_defense'] is waiting
    assert fields['player_can_react'] is waiting
