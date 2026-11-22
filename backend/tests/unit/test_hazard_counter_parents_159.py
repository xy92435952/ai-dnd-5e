"""Paid environmental casts retain their own return/turn/feature parents."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import pytest

from models import Session as GameSession
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_banishment_return_hazard_service import (
    begin_return_hazards, event_for, save_return_hazard, validate_return_choice,
)
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_hazard_decision_service import hazard_choice_response
from services.combat_turn_start_hazard_service import turn_start_wait_fields, _return_wait, _refresh_origin_receipts
from services.instant_counterspell_service import save as save_window
from tests.unit.test_return_hazard_absorb_158 import saved_return


def counter_prompt():
    return {'trigger': 'spell_cast', 'instant_spell_id': 'paid-absorb',
        'pending_reaction_id': 'counter-choice', 'reactor_character_id': 'counter-caster',
        'hazard_absorb_counterspell': True, 'options': [{'type': 'decline'}]}


def paid_return():
    actor, combat, event = saved_return()
    raw = deepcopy(combat.turn_states[actor.id]['pending_attack_reaction'])
    event['hazard_wait'] = 'paid-absorb'
    combat.turn_states[actor.id] = {'pending_defense_cast': {'counterspell_id': 'paid-absorb'}}
    session = GameSession(id='session', game_state={}, combat_active=True)
    window = InstantCounterWindow(engine='defense', combat_id='combat',
        turn_token=raw['hazard_absorb']['turn_token'], caster_id=actor.id,
        pending_spell_id='paid-absorb', pending_snapshot=raw,
        cast_state={'parent_kind': 'hazard_absorb'}, reactor_id='counter-caster',
        reaction_id='counter-choice', stack=[LongCounterFrame(id='root-frame',
            caster_id=actor.id, side='party', spell_name='吸收元素', spell_level=3)])
    save_window(session, window)
    return actor, combat, event, session, window


def test_counter_is_before_damage_not_a_concentration_save():
    actor, _, _ = saved_return()
    result = {'target_id': actor.id, 'damage': 0, 'applied': False}
    req = SimpleNamespace(reaction_type='absorb_elements', pending_reaction_id='saved-choice')
    response = hazard_choice_response(actor, req, result, None, '原环境伤害', prompt=counter_prompt())
    assert response['pending_damage'] and response['pending_defense'] and response['pending_counterspell']
    assert response['pending_save'] is False
    assert '尚未结算' in response['narration'] and '反制' in response['narration']
    assert '等待专注' not in response['narration']
    assert response['pending_reaction_id'] == 'saved-choice'
    wait = turn_start_wait_fields(counter_prompt())
    assert wait['pending_counterspell'] and wait['pending_damage'] and not wait['pending_save']


def test_return_wait_saves_spell_identity_instead_of_rotating_counter_choice():
    actor, combat, event = saved_return()
    save_return_hazard(Mock(), SimpleNamespace(id='session'), combat, event['id'], prompt=counter_prompt())
    assert event_for(combat, event['id'])['hazard_wait'] == 'paid-absorb'
    payload, prompt = _return_wait(combat, counter_prompt())
    assert payload['pending_reaction_id'] == 'paid-absorb'
    assert payload['pending_damage'] and payload['pending_counterspell'] and not payload['pending_save']
    assert prompt['pending_reaction_id'] == 'counter-choice'
    assert actor.hp_current == 60


@pytest.mark.parametrize('change', [None, 'caster', 'event', 'position', 'defense', 'engine'])
async def test_existing_return_counter_window_reprojects_only_its_original_parent(change, monkeypatch):
    actor, combat, event, session, window = paid_return()
    if change == 'caster':
        window.caster_id = 'another-ward'
    elif change == 'event':
        window.pending_snapshot['hazard_absorb']['continuation']['return_event_id'] = 'another-return'
    elif change == 'position':
        window.pending_snapshot['hazard_absorb']['continuation']['position'] = {'x': 4, 'y': 2}
    elif change == 'defense':
        combat.turn_states[actor.id]['pending_defense_cast']['counterspell_id'] = 'another-paid-cast'
    elif change == 'engine':
        window.cast_state['parent_kind'] = 'another-defense'
    save_window(session, window)
    project = AsyncMock(return_value=counter_prompt())
    monkeypatch.setattr('services.hazard_absorb_counterspell_service.counter_prompt', project)
    db = SimpleNamespace(get=AsyncMock(return_value=actor))
    before = deepcopy((combat.grid_data, combat.turn_states, session.game_state, actor.hp_current, actor.spell_slots))
    kwargs = dict(session=session, combat=combat, owner_id='caster', after={'kind': 'banishment_command'})
    if change:
        with pytest.raises(HTTPException) as failure:
            await begin_return_hazards(db, **kwargs)
        assert failure.value.status_code == 409
        project.assert_not_awaited()
    else:
        assert await begin_return_hazards(db, **kwargs) == counter_prompt()
        project.assert_awaited_once()
        assert project.await_args.args[-1].pending_spell_id == 'paid-absorb'
    assert (combat.grid_data, combat.turn_states, session.game_state, actor.hp_current, actor.spell_slots) == before


@pytest.mark.parametrize('identity', ['paid-absorb', 'another-paid-cast'])
def test_paid_return_uses_stable_identity_without_rewriting_original_request(identity):
    actor, combat, event, _, window = paid_return()
    continuation = {**deepcopy(window.pending_snapshot['hazard_absorb']['continuation']),
        'hazard_absorption_paid': identity}
    req = SimpleNamespace(pending_reaction_id='saved-choice')
    if identity == 'paid-absorb':
        assert validate_return_choice(combat, actor, req, continuation) == event
    else:
        with pytest.raises(HTTPException) as failure:
            validate_return_choice(combat, actor, req, continuation)
        assert failure.value.status_code == 409
    assert req.pending_reaction_id == 'saved-choice'


@pytest.mark.parametrize('counter', [False, True])
async def test_return_receipts_clear_counter_only_if_the_chain_reached_it(counter, monkeypatch):
    from services.combat_banishment_return_command_service import refresh_return_command_receipts
    _, combat, _ = saved_return()
    session = GameSession(id='session', game_state={})
    previous = {'banishment_return': {'command_id': 'original-end'}, 'reaction_prompt': counter_prompt() if counter else None}
    if counter:
        previous.update(pending_counterspell=True, pending_damage=True, pending_defense=True)
    remember_combat_response(session, key='move:original', combat_id='combat', actor_id='caster', payload={}, response=previous)
    monkeypatch.setattr('services.combat_banishment_return_command_service.refresh_linked_effects', AsyncMock())
    await refresh_return_command_receipts(SimpleNamespace(get=AsyncMock(return_value=None)), session, combat,
        'original-end', {'reaction_prompt': None, 'banishment_return': {'command_id': 'original-end'}})
    result = combat_receipt(session, 'move:original').response
    if counter:
        assert result['pending_counterspell'] is False
        assert not result['pending_damage'] and not result['pending_defense']
    else:
        assert not {'pending_counterspell', 'pending_damage', 'pending_defense'}.intersection(result)


def test_end_turn_receipt_completes_same_saved_counter_without_stale_flag():
    session = GameSession(id='session', game_state={})
    previous = {'turn_start_hazard': {'pending_reaction_id': 'paid-absorb'},
        'reaction_prompt': counter_prompt(), 'pending_counterspell': True, 'pending_damage': True}
    remember_combat_response(session, key='end:original', combat_id='combat', actor_id='caster', payload={}, response=previous)
    _refresh_origin_receipts(session, 'paid-absorb', {'reaction_prompt': None, 'pending_damage': False})
    response = combat_receipt(session, 'end:original').response
    assert response['pending_counterspell'] is False and not response['pending_damage']


@pytest.mark.parametrize('change', [None, 'prompt', 'actor', 'combat', 'fingerprint'])
async def test_arcane_paid_parent_is_validated_before_injury(change, monkeypatch):
    from services.arcane_charge_hazard_service import resume_arcane_charge_hazard
    actor, combat, _, session, window = paid_return()
    combat.turn_order = [{'character_id': actor.id}]
    combat.turn_states[actor.id]['arcane_charge_used'] = True
    command = {'request_id': 'original-feature', 'feature': 'action_surge'}
    continuation = {'source': 'arcane_charge', 'position': deepcopy(combat.entity_positions[actor.id]),
        'feature_request': command, 'hazard_absorption_paid': 'paid-absorb'}
    prompt = counter_prompt()
    if change == 'prompt':
        prompt['instant_spell_id'] = 'another-paid-cast'
    remember_combat_response(session, key='feature:original-feature',
        combat_id='another-combat' if change == 'combat' else combat.id,
        actor_id='another-actor' if change == 'actor' else actor.id,
        payload={'wrong': True} if change == 'fingerprint' else command, response={'reaction_prompt': prompt})
    class ReachedOriginalInjury(Exception):
        pass
    apply = AsyncMock(side_effect=ReachedOriginalInjury)
    monkeypatch.setattr('services.combat_hazard_concentration_service.apply_hazard_with_concentration', apply)
    req = SimpleNamespace(pending_reaction_id='saved-choice')
    if change:
        with pytest.raises(HTTPException) as failure:
            await resume_arcane_charge_hazard(None, session=session, combat=combat, character=actor,
                req=req, continuation=continuation, save=None)
        assert failure.value.status_code == 409
        apply.assert_not_awaited()
    else:
        with pytest.raises(ReachedOriginalInjury):
            await resume_arcane_charge_hazard(None, session=session, combat=combat, character=actor,
                req=req, continuation=continuation, save=None)
        apply.assert_awaited_once()
