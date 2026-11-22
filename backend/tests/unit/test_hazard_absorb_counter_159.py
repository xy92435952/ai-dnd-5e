"""The hazard injury callback honors the paid counterspell service protocol."""
from copy import deepcopy
import sys
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import HTTPException

from tests.unit.test_hazard_absorb_156 import setup_contact, stage, request
from services.combat_hazard_absorb_service import resolve_hazard_absorption
from services.combat_hazard_concentration_service import apply_hazard_with_concentration, refresh_hazard_receipts
from services.combat_turn_state_service import get_turn_state, save_turn_state


def counter_bridge(monkeypatch, actor, combat, pending, *, outcome='resolved', waiting=False):
    module = ModuleType('services.hazard_absorb_counterspell_service')
    window = SimpleNamespace(pending_spell_id='paid-absorb', reactor_id='counterer' if waiting else None,
        outcome='pending' if waiting else outcome)
    calls = {'stage': 0, 'finish': 0, 'settle': 0}
    async def begin(db, *, session, combat, character, req, pending, slot, level):
        calls['stage'] += 1
        assert db is not None and slot == '3rd' and level == 3
        assert character.spell_slots['3rd'] == 0
        assert get_turn_state(combat, character.id)['reaction_used']
        assert not get_turn_state(combat, character.id).get('pending_attack_reaction')
        assert 'fire_resistance' not in character.conditions
        return window
    async def prompt(db, session, combat, window):
        return {'trigger': 'spell_cast', 'pending_spell_id': window.pending_spell_id,
            'reactor_character_id': window.reactor_id, 'spell_name': 'Absorb Elements'}
    def finish(db, session, combat, character, window):
        from services.combat_reaction_service import apply_absorb_elements_state
        calls['finish'] += 1
        effect = {'slot_used': '3rd', 'slot_level': 3, 'reaction_spent': True, 'outcome': window.outcome}
        if window.outcome == 'resolved':
            effect.update(apply_absorb_elements_state(character, 'fire', 3, combat=combat))
        return effect
    def settle(db, session, combat, character, req, continuation, save):
        calls['settle'] += 1
        expected = {**deepcopy(pending['hazard_absorb']['continuation']),
            'hazard_absorption_paid': window.pending_spell_id}
        if continuation != expected or save != pending['hazard_absorb']['save']:
            raise HTTPException(409, 'original paid hazard changed')
        continuation.pop('hazard_absorption_paid')
        continuation.update(hazard_absorption_resolved=True,
            hazard_absorption_effect=finish(db, session, combat, character, window))
    module.stage, module.counter_prompt, module.finish_payment, module.settle_paid = begin, prompt, finish, settle
    monkeypatch.setitem(sys.modules, module.__name__, module)
    async def components(*args):
        return ()
    async def no_operator(*args):
        return None
    monkeypatch.setattr('services.spell_component_service.session_component_others', components)
    monkeypatch.setattr('services.character_control_service.character_operator', no_operator)
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *args: pytest.fail('saved contact cannot reroll'))
    return window, calls


@pytest.mark.parametrize('outcome', ['pending', 'resolved', 'countered'])
async def test_paid_absorb_counter_result_controls_the_first_hazard_injury(monkeypatch, outcome):
    actor, combat, session, continuation, save = setup_contact(saved=True)
    stage(actor, combat, continuation, save)
    req = request(actor, combat)
    pending = deepcopy(get_turn_state(combat, actor.id)['pending_attack_reaction'])
    window, calls = counter_bridge(monkeypatch, actor, combat, pending,
        outcome=outcome, waiting=outcome == 'pending')
    async def canonical(db, **kwargs):
        assert actor.spell_slots['3rd'] == 1
        return await apply_hazard_with_concentration(db, **kwargs)
    monkeypatch.setattr('services.combat_hazard_decision_service.resume_hazard_save', canonical)
    result, prompt = await resolve_hazard_absorption(object(), session=session, combat=combat, character=actor, req=req)
    assert calls['stage'] == 1 and actor.spell_slots == {'1st': 2, '3rd': 0}
    assert not get_turn_state(combat, actor.id).get('pending_attack_reaction')
    if outcome == 'pending':
        assert actor.hp_current == 40 and result['pending_damage'] and result['pending_counterspell']
        assert result['final_damage'] == 0 and result['applied'] is False
        assert prompt['pending_spell_id'] == window.pending_spell_id
        assert result['absorb_elements']['outcome'] == 'pending' and result['absorb_elements']['slot_level'] == 3
        assert calls['finish'] == 0 and 'fire_resistance' not in actor.conditions
    else:
        assert prompt is None and calls['finish'] == 1
        assert result['final_damage'] == (3 if outcome == 'resolved' else 6)
        assert actor.hp_current == (37 if outcome == 'resolved' else 34)
        assert result['absorb_elements']['outcome'] == outcome
        assert ('fire_resistance' in actor.conditions) == (outcome == 'resolved')
    assert result['saving_throw'] == save and result['damage_roll']['rolls'] == [6, 6]


@pytest.mark.parametrize('outcome', ['resolved', 'countered'])
async def test_paid_resume_uses_registered_original_without_paying_or_offering_again(monkeypatch, outcome):
    actor, combat, session, continuation, save = setup_contact(saved=True)
    stage(actor, combat, continuation, save)
    req = request(actor, combat)
    pending = deepcopy(get_turn_state(combat, actor.id)['pending_attack_reaction'])
    window, calls = counter_bridge(monkeypatch, actor, combat, pending, outcome=outcome)
    actor.spell_slots = {'1st': 2, '3rd': 0}
    state = get_turn_state(combat, actor.id)
    state.pop('pending_attack_reaction')
    state['reaction_used'] = True
    save_turn_state(combat, actor.id, state)
    paid = {**deepcopy(continuation), 'hazard_absorption_paid': window.pending_spell_id}
    result, prompt = await apply_hazard_with_concentration(object(), session=session, combat=combat,
        character=actor, continuation=paid, save=save, req=req)
    assert calls == {'stage': 0, 'finish': 1, 'settle': 1} and prompt is None
    assert result['final_damage'] == (3 if outcome == 'resolved' else 6)
    assert actor.spell_slots == {'1st': 2, '3rd': 0} and 'hazard_absorption_paid' not in paid
    assert paid['hazard_absorption_resolved']


async def test_changed_paid_original_rejects_before_damage(monkeypatch):
    actor, combat, session, continuation, save = setup_contact(saved=True)
    stage(actor, combat, continuation, save)
    req = request(actor, combat)
    pending = deepcopy(get_turn_state(combat, actor.id)['pending_attack_reaction'])
    window, calls = counter_bridge(monkeypatch, actor, combat, pending)
    paid = {**deepcopy(continuation), 'hazard_absorption_paid': window.pending_spell_id}
    paid['hazard']['rolled_damage'] = 999
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as exc:
        await apply_hazard_with_concentration(object(), session=session, combat=combat,
            character=actor, continuation=paid, save=save, req=req)
    assert exc.value.status_code == 409 and actor.hp_current == 40
    assert combat.turn_states == before and calls['finish'] == 0


def test_prior_hazard_receipt_clears_consumed_counterspell_flag(monkeypatch):
    actor, combat, session, continuation, _ = setup_contact()
    continuation['hazard_receipts'] = [{'key': 'reaction:original', 'actor_id': actor.id, 'payload': {}}]
    record = SimpleNamespace(response={'pending_counterspell': True, 'pending_damage': True})
    monkeypatch.setattr('services.combat_command_service.combat_receipt', lambda *args: record)
    saved = []
    monkeypatch.setattr('services.combat_command_service.remember_combat_response', lambda *args, **kwargs: saved.append(kwargs))
    refresh_hazard_receipts(session, combat, continuation, {'pending_counterspell': False, 'pending_damage': False,
        'reaction_effect': {'hazard': {'final_damage': 3}}})
    assert saved[0]['response']['pending_counterspell'] is False
    assert saved[0]['response']['pending_damage'] is False


async def test_waiting_counter_preserves_original_reaction_payload_before_parent_rewrites(monkeypatch):
    actor, combat, session, continuation, save = setup_contact(saved=True)
    stage(actor, combat, continuation, save)
    req = request(actor, combat)
    from services.combat_reaction_command_service import reaction_command_payload
    original = reaction_command_payload(req)
    async def canonical(db, **kwargs):
        kwargs['req'].target_id = actor.id
        return {'pending_counterspell': True, 'pending_damage': True}
    monkeypatch.setattr('services.combat_hazard_decision_service.resume_hazard_save', canonical)
    monkeypatch.setattr('services.combat_command_service.combat_receipt', lambda *args: None)
    saved = []
    monkeypatch.setattr('services.combat_command_service.remember_combat_response', lambda *args, **kw: saved.append(kw))
    response = await resolve_hazard_absorption(object(), session=session, combat=combat, character=actor, req=req)
    assert response['pending_counterspell']
    assert len(saved) == 1 and saved[0]['payload'] == original
    assert saved[0]['key'] == 'reaction:' + req.pending_reaction_id
