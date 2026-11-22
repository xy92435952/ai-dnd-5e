"""Arcane Charge and return contacts retain their real saved parent identity."""
from copy import deepcopy

from fastapi import HTTPException
import pytest

from tests.unit.test_hazard_absorb_156 import setup_contact, stage, request, no_counterspell_candidates
from services.combat_hazard_absorb_service import resolve_hazard_absorption
from services.combat_hazard_concentration_service import apply_hazard_with_concentration
from services.combat_turn_state_service import get_turn_state


def contact(source):
    actor, combat, session, continuation, save = setup_contact(source=source, saved=True)
    if source == 'arcane_charge':
        continuation.update(feature_request={'character_id': actor.id, 'feature': 'arcane_charge',
            'request_id': 'original-feature'}, feature_narration='原动作如潮瞬移已完成。')
    else:
        combat.turn_order = [{'character_id': 'other', 'name': 'Other'}]
        continuation.update(return_event_id='original-return', turn_start_owner_id='other',
            after={'kind': 'banishment_command', 'command_id': 'original-command'} if source == 'banishment_return'
            else {'turn_order': deepcopy(combat.turn_order), 'current_index': 0})
    return actor, combat, session, continuation, save


def bind_event(combat, actor, pending_id):
    current = {'round': 1, 'index': 0, 'actor_id': 'other'}
    event = {'id': 'original-return', 'sequence': 1, 'target_id': actor.id,
        'position': {'x': 3, 'y': 3}, 'at_turn': current, 'status': 'pending', 'hazard_wait': pending_id}
    combat.grid_data = {'_banishment_lifecycle': {'casts': {'original-cast': {'targets': {
        actor.id: {'return_event': event}}}}}, '_banishment_return_command': {
        'id': 'original-command', 'turn': current, 'kind': 'test'}}


@pytest.mark.parametrize('source', ['arcane_charge', 'banishment_return', 'turn_start'])
def test_new_contact_keeps_feature_or_return_identity_private(source):
    actor, combat, _, continuation, save = contact(source)
    result, prompt = stage(actor, combat, continuation, save)
    assert prompt and result['pending_damage'] and actor.hp_current == 40
    pending = get_turn_state(combat, actor.id)['pending_attack_reaction']
    assert pending['hazard_absorb']['continuation'] == continuation
    assert pending['hazard_absorb']['save'] == save
    assert all(key not in prompt for key in ('return_event_id', 'turn_start_owner_id',
        'feature_request', 'feature_narration', 'after', 'hazard_absorb', 'movement_depth'))


@pytest.mark.parametrize('source', ['banishment_return', 'turn_start'])
async def test_returning_actor_can_differ_from_current_turn_after_original_event_validation(monkeypatch, source):
    actor, combat, session, continuation, save = contact(source)
    _, prompt = stage(actor, combat, continuation, save)
    assert prompt
    req = request(actor, combat)
    bind_event(combat, actor, req.pending_reaction_id)
    checked = []
    async def canonical_parent(db, **kwargs):
        from services.combat_banishment_return_hazard_service import validate_return_choice
        event = validate_return_choice(combat, actor, req, kwargs['continuation'])
        checked.append(event['id'])
        assert actor.spell_slots == {'1st': 2, '3rd': 1}
        return await apply_hazard_with_concentration(db, **kwargs)
    monkeypatch.setattr('services.combat_hazard_decision_service.resume_hazard_save', canonical_parent)
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *a: pytest.fail('original dice must remain saved'))
    result, following = await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert checked == ['original-return'] and following is None
    assert result['trigger'] == 'banishment_return' and result['final_damage'] == 3
    assert actor.hp_current == 37 and actor.spell_slots == {'1st': 2, '3rd': 0}
    assert result['saving_throw'] == save and get_turn_state(combat, actor.id)['reaction_used']


@pytest.mark.parametrize('source', ['banishment_return', 'turn_start'])
async def test_real_canonical_rejects_replaced_return_event_before_payment(source):
    actor, combat, session, continuation, save = contact(source)
    _, prompt = stage(actor, combat, continuation, save)
    assert prompt
    req = request(actor, combat)
    bind_event(combat, actor, req.pending_reaction_id)
    combat.grid_data['_banishment_lifecycle']['casts']['original-cast']['targets'][actor.id]['return_event']['id'] = 'different-return'
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as exc:
        await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert exc.value.status_code == 409 and '返场危险的原事件' in exc.value.detail
    assert combat.turn_states == before and actor.hp_current == 40
    assert actor.spell_slots == {'1st': 2, '3rd': 1}


async def test_real_arcane_parent_rejects_missing_original_teleport_before_payment():
    actor, combat, session, continuation, save = contact('arcane_charge')
    _, prompt = stage(actor, combat, continuation, save)
    assert prompt
    req = request(actor, combat)
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as exc:
        await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert exc.value.status_code == 409
    assert combat.turn_states == before and actor.spell_slots == {'1st': 2, '3rd': 1}


@pytest.mark.parametrize('source,field,value', [
    ('arcane_charge', 'feature_request', None), ('arcane_charge', 'feature_narration', None),
    ('banishment_return', 'return_event_id', None), ('banishment_return', 'return_event_id', ''),
    ('banishment_return', 'after', None), ('banishment_return', 'turn_start_owner_id', ''),
    ('turn_start', 'return_event_id', ''),
])
def test_new_contact_missing_saved_facts_refuses_before_staging(source, field, value):
    actor, combat, _, continuation, save = contact(source)
    continuation[field] = value
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as exc:
        stage(actor, combat, continuation, save)
    assert exc.value.status_code == 409 and combat.turn_states == before
    assert actor.hp_current == 40 and actor.spell_slots == {'1st': 2, '3rd': 1}


def test_other_parent_cannot_adopt_return_event_marker():
    actor, combat, _, continuation, save = setup_contact()
    continuation['return_event_id'] = 'unrelated-return'
    with pytest.raises(HTTPException) as exc:
        stage(actor, combat, continuation, save)
    assert exc.value.status_code == 409
