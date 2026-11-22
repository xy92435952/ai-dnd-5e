"""Protection pays only after the existing movement parent accepts its child."""
from copy import deepcopy

from fastapi import HTTPException
import pytest

from tests.unit.test_hazard_absorb_156 import setup_contact, stage, request, no_counterspell_candidates
from services.combat_hazard_absorb_service import resolve_hazard_absorption
from services.combat_hazard_concentration_service import apply_hazard_with_concentration
from services.combat_turn_state_service import get_turn_state


def contact(family):
    actor, combat, session, continuation, save = setup_contact(saved=True)
    if family == 'turn_start':
        return setup_contact(source=family, saved=True)
    if family == 'ordinary_move':
        return actor, combat, session, continuation, save
    continuation.pop('movement_owner_id')
    continuation['source'] = 'pushing' if family in {'active_push', 'linked_push'} else family
    if family in {'active_push', 'linked_push'}:
        continuation.update(owner_id='source', pending_attack_id='original-hit', cursor=1)
    if family != 'active_push':
        continuation.update(movement_owner_id='hero', movement_depth=2)
    if family == 'reaction_move':
        continuation['participant_index'] = 0
    if family == 'area_push':
        continuation.update(event_id='original-area', cursor=1, family='area')
    return actor, combat, session, continuation, save


@pytest.mark.parametrize('family', ['active_push', 'linked_push', 'area_push', 'reaction_move'])
def test_new_parent_contact_retains_original_owner_and_depth_without_fake_attack(family):
    actor, combat, _, continuation, save = contact(family)
    result, prompt = stage(actor, combat, continuation, save)
    assert result is not None and prompt is not None
    assert result['final_damage'] == 0 and actor.hp_current == 40
    pending = get_turn_state(combat, actor.id)['pending_attack_reaction']
    assert pending['hazard_absorb']['continuation'] == continuation
    assert pending['hazard_absorb']['save'] == save
    assert prompt['is_attack'] is False and 'attacker_id' not in prompt
    if family == 'active_push':
        assert 'movement_owner_id' not in pending and 'movement_owner_id' not in prompt
        assert 'movement_depth' not in pending and 'movement_depth' not in prompt
    else:
        for key in ('movement_owner_id', 'movement_depth'):
            assert pending[key] == continuation[key]
        assert prompt['movement_owner_id'] == continuation['movement_owner_id']
        assert 'movement_depth' not in prompt


@pytest.mark.parametrize('family', ['ordinary_move', 'turn_start', 'active_push', 'linked_push', 'area_push', 'reaction_move'])
async def test_parent_is_validated_before_payment_and_original_damage_is_applied_once(monkeypatch, family):
    actor, combat, session, continuation, save = contact(family)
    _, prompt = stage(actor, combat, continuation, save)
    assert prompt
    req = request(actor, combat, slot=3)
    seen = []
    async def accepted_parent(db, **kwargs):
        # This callback is the boundary after each canonical validator. Native
        # integration tests separately exercise those parents end to end.
        assert actor.spell_slots == {'1st': 2, '3rd': 1}
        assert not get_turn_state(combat, actor.id).get('reaction_used')
        assert get_turn_state(combat, actor.id)['pending_attack_reaction']['pending_reaction_id'] == req.pending_reaction_id
        assert kwargs['save'] == save
        result, next_prompt = await apply_hazard_with_concentration(db, **kwargs)
        seen.append(deepcopy(kwargs['continuation']))
        assert next_prompt is None
        return result
    monkeypatch.setattr('services.combat_hazard_decision_service.resume_hazard_save', accepted_parent)
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *args: pytest.fail('original hazard must not roll'))
    result = await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert result['final_damage'] == 3 and actor.hp_current == 37
    assert actor.spell_slots == {'1st': 2, '3rd': 0}
    assert get_turn_state(combat, actor.id)['reaction_used']
    assert seen[0]['hazard_absorption_resolved'] and 'hazard_absorption_choice' not in seen[0]
    assert result['absorb_elements']['slot_level'] == 3 and result['saving_throw'] == save
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException):
        await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert combat.turn_states == before and actor.hp_current == 37 and actor.spell_slots['3rd'] == 0


@pytest.mark.parametrize('family', ['active_push', 'linked_push', 'area_push', 'reaction_move'])
async def test_real_canonical_missing_parent_rejects_without_clearing_window_or_paying(family):
    actor, combat, session, continuation, save = contact(family)
    _, prompt = stage(actor, combat, continuation, save)
    assert prompt
    req = request(actor, combat)
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as exc:
        await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert exc.value.status_code == 409
    assert combat.turn_states == before and actor.spell_slots == {'1st': 2, '3rd': 1}
    assert actor.hp_current == 40 and not actor.conditions


@pytest.mark.parametrize('altered', ['hazard', 'save'])
async def test_canonical_handoff_cannot_replace_original_hazard_or_save_before_payment(monkeypatch, altered):
    actor, combat, session, continuation, save = contact('ordinary_move')
    stage(actor, combat, continuation, save)
    req = request(actor, combat)
    before = deepcopy(combat.turn_states)
    async def incorrect_parent(db, **kwargs):
        if altered == 'hazard':
            kwargs['continuation']['hazard']['rolled_damage'] = 99
        else:
            kwargs['save']['success'] = False
        return await apply_hazard_with_concentration(db, **kwargs)
    monkeypatch.setattr('services.combat_hazard_decision_service.resume_hazard_save', incorrect_parent)
    with pytest.raises(HTTPException) as exc:
        await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert exc.value.status_code == 409
    assert combat.turn_states == before and actor.hp_current == 40
    assert actor.spell_slots == {'1st': 2, '3rd': 1}


@pytest.mark.parametrize('source', ['arcane_charge', 'banishment_return'])
def test_new_parent_without_original_facts_refuses_before_window(source):
    actor, combat, _, continuation, save = setup_contact(source=source)
    with pytest.raises(HTTPException) as exc:
        stage(actor, combat, continuation, save)
    assert exc.value.status_code == 409
    assert not get_turn_state(combat, actor.id).get('pending_attack_reaction')
