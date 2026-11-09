"""Paid Agathys recipient decisions preserve or explicitly replace one HP pool."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from models import Character, CombatState
from services import combat_temporary_hp_choice_service as choices
from services.combat_temporary_hp_service import apply_armor_of_agathys_to_character


def fixture(before=5, *, generic=False):
    actor = Character(id='recipient', name='Recipient', hp_current=20,
        derived={'hp_max': 20}, death_saves=None, concentration=None,
        class_resources={'temporary_hp': before, 'temporary_hp_source': 'generic' if generic else 'armor_of_agathys',
            **({} if generic else {'armor_of_agathys_active': True, 'armor_of_agathys_damage': 15,
                                 'armor_of_agathys_spell_level': 3}), 'other_resource': 2},
        conditions=['poisoned'] if generic else ['poisoned', 'armor_of_agathys'],
        condition_durations={'poisoned': 4, **({} if generic else {'armor_of_agathys': {'remaining_rounds': 7}})})
    combat = CombatState(id='combat', round_number=3, current_turn_index=0,
        turn_order=[{'character_id': actor.id}], turn_states={actor.id: {
            'reaction_used': True, 'movement_used': 2,
            'pending_spell': {'paid': True, 'temporary_hp_resolution': {'parent': 'kept'}}}})
    return actor, combat


def snapshot(actor):
    return deepcopy((actor.class_resources, actor.conditions, actor.condition_durations, actor.hp_current))


def offer(actor, combat):
    grant = choices.armor_of_agathys_grant(spell_level=1, duration_rounds=600)
    prompt = choices.offer_temporary_hp_choice(combat, source_id=actor.id,
        source_name=actor.name, target=actor, grant=grant)
    origin = {'kind': 'spell_confirm', 'pending_spell_id': 'paid-spell',
        'payload': {'request_id': 'original-request'}, 'paid': True}
    choices.bind_temporary_hp_origin(combat, actor.id, origin)
    request = SimpleNamespace(character_id=actor.id, combat_id=combat.id,
        pending_reaction_id=prompt['pending_reaction_id'], target_id=actor.id,
        reaction_type=choices.REPLACE, pending_spell_id=None)
    return grant, prompt, origin, request


@pytest.mark.parametrize('before', [3, 5, 12])
@pytest.mark.parametrize('replace', [False, True])
def test_choice_keeps_or_replaces_any_old_agathys_pool(before, replace):
    actor, combat = fixture(before)
    old = snapshot(actor)
    _, _, _, request = offer(actor, combat)
    assert snapshot(actor) == old
    request.reaction_type = choices.REPLACE if replace else 'decline'
    state_before_accept = deepcopy(combat.turn_states)
    decision = choices.accept_temporary_hp_choice(combat, actor, request)
    assert snapshot(actor) == old and combat.turn_states == state_before_accept
    result = choices.apply_temporary_hp_choice(actor, decision)
    assert result['temporary_hp_rule'] == 'recipient_choice'
    assert result['temporary_hp_choice'] == ('replace' if replace else 'keep')
    assert result['temporary_hp_before'] == before
    assert result['temporary_hp_after'] == (5 if replace else before)
    if replace:
        assert actor.class_resources == {'temporary_hp': 5, 'temporary_hp_source': 'armor_of_agathys',
            'armor_of_agathys_active': True, 'armor_of_agathys_damage': 5,
            'armor_of_agathys_spell_level': 1, 'other_resource': 2}
        assert actor.condition_durations == {'poisoned': 4, 'armor_of_agathys': 600}
    else:
        assert snapshot(actor) == old
    assert choices.FRAME in combat.turn_states[actor.id]
    choices.complete_temporary_hp_choice(combat, actor.id, request.pending_reaction_id)
    assert combat.turn_states[actor.id] == {'reaction_used': True, 'movement_used': 2,
        'pending_spell': {'paid': True, 'temporary_hp_resolution': {'parent': 'kept'}}}
    assert actor.hp_current == 20 and actor.conditions == ['poisoned', 'armor_of_agathys']


def test_lower_agathys_can_replace_a_larger_generic_pool():
    actor, combat = fixture(20, generic=True)
    _, _, _, request = offer(actor, combat)
    result = choices.apply_temporary_hp_choice(actor, choices.accept_temporary_hp_choice(combat, actor, request))
    assert result['temporary_hp_after'] == 5
    assert actor.class_resources['temporary_hp_source'] == 'armor_of_agathys'
    assert actor.class_resources['armor_of_agathys_damage'] == 5
    assert actor.condition_durations == {'poisoned': 4, 'armor_of_agathys': 600}


@pytest.mark.parametrize('field', ['hp', 'source', 'active', 'damage', 'slot', 'duration', 'condition'])
def test_changed_old_pool_rejects_replace_but_allows_keep(field):
    actor, combat = fixture()
    _, _, _, request = offer(actor, combat)
    resources = dict(actor.class_resources)
    if field == 'hp': resources['temporary_hp'] = 4
    if field == 'source': resources['temporary_hp_source'] = 'new-source'
    if field == 'active': resources['armor_of_agathys_active'] = False
    if field == 'damage': resources['armor_of_agathys_damage'] = 20
    if field == 'slot': resources['armor_of_agathys_spell_level'] = 4
    if field == 'duration': actor.condition_durations = {'poisoned': 4, 'armor_of_agathys': 600}
    if field == 'condition': actor.conditions = ['poisoned']
    actor.class_resources = resources
    latest, pending = snapshot(actor), deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as raised:
        choices.accept_temporary_hp_choice(combat, actor, request)
    assert raised.value.status_code == 409
    assert snapshot(actor) == latest and combat.turn_states == pending
    request.reaction_type = 'decline'
    decision = choices.accept_temporary_hp_choice(combat, actor, request)
    result = choices.apply_temporary_hp_choice(actor, decision)
    assert result['temporary_hp_granted'] == 0 and snapshot(actor) == latest


@pytest.mark.parametrize('field,value', [('combat_id', 'foreign'), ('character_id', 'foreign'),
    ('pending_reaction_id', 'foreign'), ('target_id', 'foreign'),
    ('reaction_type', 'rally_replace'), ('pending_spell_id', 'foreign')])
def test_choice_identity_rejects_unrelated_request_without_mutation(field, value):
    actor, combat = fixture()
    _, _, _, request = offer(actor, combat)
    setattr(request, field, value)
    before, pending = snapshot(actor), deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as raised:
        choices.accept_temporary_hp_choice(combat, actor, request)
    assert raised.value.status_code == 409
    assert snapshot(actor) == before and combat.turn_states == pending


def test_changed_turn_rejects_original_prompt():
    actor, combat = fixture()
    _, _, _, request = offer(actor, combat)
    combat.round_number += 1
    with pytest.raises(HTTPException):
        choices.accept_temporary_hp_choice(combat, actor, request)


def test_offer_copies_all_private_facts_and_returns_only_public_source_description():
    actor, combat = fixture()
    grant, prompt, origin, request = offer(actor, combat)
    grant['amount'] = 100
    origin['payload']['request_id'] = 'changed'
    prompt['options'][0]['label'] = 'changed'
    frame = combat.turn_states[actor.id][choices.FRAME]
    assert frame['grant']['amount'] == 5
    assert frame['origin']['payload']['request_id'] == 'original-request'
    assert combat.turn_states[actor.id][choices.KEY]['options'][0]['label'] != 'changed'
    assert not {'grant', 'old_pool', 'origin', 'turn_token'}.intersection(prompt)
    assert '艾嘉西斯之铠' in prompt['context'] and '振奋' not in prompt['context']
    decision = choices.accept_temporary_hp_choice(combat, actor, request)
    decision['origin']['payload']['request_id'] = 'changed-again'
    assert frame['origin']['payload']['request_id'] == 'original-request'


@pytest.mark.parametrize('field,value', [('version', True), ('kind', 'rally'), ('amount', 20),
    ('retaliation_damage', 15), ('spell_level', 0), ('duration_rounds', '600')])
def test_malformed_saved_bundle_cannot_apply_or_clear_the_pending_choice(field, value):
    actor, combat = fixture()
    _, _, _, request = offer(actor, combat)
    combat.turn_states[actor.id][choices.FRAME]['grant'][field] = value
    before, pending = snapshot(actor), deepcopy(combat.turn_states)
    with pytest.raises(HTTPException):
        choices.accept_temporary_hp_choice(combat, actor, request)
    assert snapshot(actor) == before and combat.turn_states == pending


def test_choice_without_bound_paid_origin_cannot_be_accepted_or_overwritten():
    actor, combat = fixture()
    _, _, _, request = offer(actor, combat)
    combat.turn_states[actor.id][choices.FRAME].pop('origin')
    before, pending = snapshot(actor), deepcopy(combat.turn_states)
    with pytest.raises(HTTPException):
        choices.accept_temporary_hp_choice(combat, actor, request)
    with pytest.raises(HTTPException):
        choices.offer_temporary_hp_choice(combat, source_id='other', source_name='Other', target=actor,
            grant=choices.armor_of_agathys_grant(spell_level=1))
    assert snapshot(actor) == before and combat.turn_states == pending


def test_parent_application_rechecks_pool_and_completion_cannot_clear_a_different_choice():
    actor, combat = fixture()
    _, _, _, request = offer(actor, combat)
    decision = choices.accept_temporary_hp_choice(combat, actor, request)
    actor.class_resources = {**actor.class_resources, 'armor_of_agathys_damage': 20}
    with pytest.raises(HTTPException):
        choices.apply_temporary_hp_choice(actor, decision)
    with pytest.raises(HTTPException):
        choices.complete_temporary_hp_choice(combat, actor.id, 'other-choice')
    assert choices.KEY in combat.turn_states[actor.id] and choices.FRAME in combat.turn_states[actor.id]


@pytest.mark.parametrize('before', [3, 5, 12])
def test_existing_automatic_agathys_policy_is_unchanged(before):
    actor, _ = fixture(before)
    old = snapshot(actor)
    result = apply_armor_of_agathys_to_character(actor, spell_level=1)
    assert result['temporary_hp_after'] == max(5, before)
    if before > 5:
        assert snapshot(actor) == old
    else:
        assert actor.class_resources['armor_of_agathys_damage'] == 5
        assert actor.condition_durations['armor_of_agathys'] == 600
