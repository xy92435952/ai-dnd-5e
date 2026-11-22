"""Environmental protection saves the original contact before HP or concentration."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from models import Character, CombatState, Session
from services.combat_hazard_absorb_service import (
    stage_hazard_absorption, project_hazard_absorption, resolve_hazard_absorption,
)
from services.combat_hazard_concentration_service import apply_hazard_with_concentration
from services.combat_turn_state_service import get_turn_state, save_turn_state


@pytest.fixture(autouse=True)
def no_counterspell_candidates(monkeypatch):
    """These earlier component tests isolate injury, not the counter stack."""
    from services import hazard_absorb_counterspell_service as counters
    async def no_window(db, *, session, combat, character, req, pending, slot, level):
        return SimpleNamespace(reactor_id=None, outcome='resolved', pending=pending, slot=slot, level=level)
    def finish(db, session, combat, character, window):
        from services.combat_reaction_service import apply_absorb_elements_state
        return {**apply_absorb_elements_state(character, window.pending['events'][0]['damage_type'],
            window.level, combat=combat), 'slot_used': window.slot, 'reaction_spent': True, 'outcome': 'resolved'}
    monkeypatch.setattr(counters, 'stage', no_window)
    monkeypatch.setattr(counters, 'finish_payment', finish)


def setup_contact(*, source='ordinary_move', damage=12, saved=False, conditions=None, immune=False):
    actor = Character(id='hero', session_id='session', name='Hero', char_class='Wizard', level=5,
        hp_current=40, known_spells=['Absorb Elements'], prepared_spells=['Absorb Elements'],
        spell_slots={'1st': 2, '3rd': 1}, class_resources={}, equipment={}, conditions=conditions or [],
        condition_durations={}, derived={'ac': 12, 'hp_max': 40, 'immunities': ['fire'] if immune else []})
    combat = CombatState(id='combat', session_id='session', round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'hero', 'name': 'Hero'}], entity_positions={'hero': {'x': 3, 'y': 3}},
        turn_states={}, grid_data={})
    session = Session(id='session', game_state={})
    hazard = {'cell': '3_3', 'position': {'x': 3, 'y': 3}, 'label': '原火焰',
        'damage_type': 'fire', 'magical': False, 'damage_dice': '2d6',
        'damage_roll': {'notation': '2d6', 'rolls': [6, 6], 'total': damage},
        'rolled_damage': damage, 'damage': damage, 'final_damage': damage,
        'save_ability': 'dex', 'save_dc': 15, 'half_on_save': True}
    save = {'ability': 'dex', 'd20': 18 if saved else 1, 'total': 18 if saved else 1,
            'dc': 15, 'success': saved}
    continuation = {'source': source, 'position': {'x': 3, 'y': 3}, 'hazard': hazard}
    if source == 'ordinary_move':
        continuation['movement_owner_id'] = 'hero'
        save_turn_state(combat, 'hero', {'pending_movement_continuation': {
            'phase': 'hazard', 'depth': 0, 'turn_token': '1:0:hero',
            'origin': {'x': 3, 'y': 3}, 'request': {'entity_id': 'hero'},
            'hazard_targets': ['hero'], 'hazard_results': {}}})
    else:
        continuation['after'] = {'turn_order': deepcopy(combat.turn_order), 'current_index': 0}
    return actor, combat, session, continuation, save


def stage(actor, combat, continuation, save):
    return stage_hazard_absorption(character=actor, combat=combat,
        continuation=continuation, save=save)


@pytest.mark.parametrize('source', ['ordinary_move', 'turn_start'])
def test_saved_contact_waits_before_hp_and_public_prompt_has_only_absorb(source):
    actor, combat, _, continuation, save = setup_contact(source=source, saved=True)
    result, prompt = stage(actor, combat, continuation, save)
    assert actor.hp_current == 40 and actor.spell_slots == {'1st': 2, '3rd': 1}
    assert result['pending_damage'] and result['applied'] is False and result['final_damage'] == 0
    assert result['damage_after_save'] == 6 and result['saving_throw'] == save
    assert prompt['trigger'] == 'hazard_absorb' and prompt['resolution_stage'] == 'before_damage'
    assert '原火焰' in prompt['context'] and '豁免已结算' in prompt['context'] and '尚未扣除生命值' in prompt['context']
    assert prompt['target_id'] == prompt['reactor_character_id'] == actor.id
    assert [x['spell_slot_level'] for x in prompt['options']] == [1, 3]
    assert all(x['type'] == 'absorb_elements' for x in prompt['options'])
    assert 'hazard_absorb' not in prompt and 'continuation' not in prompt
    pending = get_turn_state(combat, actor.id)['pending_attack_reaction']
    assert pending['hazard_absorb']['save'] == save
    assert pending['hazard_absorb']['continuation']['hazard'] == continuation['hazard']
    assert pending['hazard_absorb']['turn_token'] == '1:0:hero'
    state = deepcopy(combat.turn_states)
    assert project_hazard_absorption(actor, combat, pending) == prompt
    assert combat.turn_states == state


@pytest.mark.parametrize('cause', ['zero', 'immune', 'no_damage_on_save', 'other_source', 'return_event', 'used', 'hands'])
def test_no_new_window_for_zero_damage_immune_unsupported_parent_or_ineligible_reactor(cause):
    actor, combat, _, continuation, save = setup_contact(damage=0 if cause == 'zero' else 12,
        immune=cause == 'immune', saved=cause == 'no_damage_on_save')
    if cause == 'no_damage_on_save':
        continuation['hazard']['no_damage_on_save'] = True
    if cause == 'other_source':
        continuation['source'] = 'unsupported_parent'
    if cause == 'return_event':
        continuation.update(source='turn_start', return_event_id='original-return')
    if cause == 'used':
        save_turn_state(combat, actor.id, {**get_turn_state(combat, actor.id), 'reaction_used': True})
    if cause == 'hands':
        actor.equipment = {'gear': [{'name': 'Torch', 'held': True}, {'name': 'Rope', 'held': True}]}
    state, slots = deepcopy(combat.turn_states), deepcopy(actor.spell_slots)
    if cause == 'return_event':
        with pytest.raises(HTTPException) as exc:
            stage(actor, combat, continuation, save)
        assert exc.value.status_code == 409
    else:
        assert stage(actor, combat, continuation, save) == (None, None)
    assert combat.turn_states == state and actor.spell_slots == slots and actor.hp_current == 40


def test_existing_resistance_still_offers_absorb_when_actual_damage_remains():
    actor, combat, _, continuation, save = setup_contact(conditions=['fire_resistance'])
    _, prompt = stage(actor, combat, continuation, save)
    assert prompt['damage_without_reaction'] == 6
    assert all(option['damage_after_reaction'] == 6 for option in prompt['available_reactions'])


def request(actor, combat, *, reaction='absorb_elements', slot=3):
    from api.combat.schemas import ReactionRequest
    return ReactionRequest(character_id=actor.id, combat_id=combat.id,
        reaction_type=reaction, spell_slot_level=slot,
        pending_reaction_id=get_turn_state(combat, actor.id)['pending_attack_reaction']['pending_reaction_id'])


@pytest.mark.parametrize('reaction,expected_damage,slots', [
    ('absorb_elements', 3, {'1st': 2, '3rd': 0}), ('decline', 6, {'1st': 2, '3rd': 1}),
])
async def test_choice_uses_original_save_then_resumes_canonical_parent_once(monkeypatch, reaction, expected_damage, slots):
    actor, combat, session, continuation, save = setup_contact(saved=True)
    stage(actor, combat, continuation, save)
    req = request(actor, combat, reaction=reaction, slot=3 if reaction == 'absorb_elements' else None)
    calls = []
    async def resume(db, **kwargs):
        assert kwargs['save'] == save
        result, prompt = await apply_hazard_with_concentration(db, **{
            key: kwargs[key] for key in ('session', 'combat', 'character', 'continuation', 'save', 'req')})
        assert prompt is None
        calls.append(deepcopy(kwargs['continuation']))
        return {'reaction_effect': {'hazard': result}, 'dice_result': {'hazard': result}}
    monkeypatch.setattr('services.combat_hazard_decision_service.resume_hazard_save', resume)
    monkeypatch.setattr('services.dnd_dice.random.randint', lambda *args: pytest.fail('saved hazard must not roll'))
    combat.grid_data = {'3_3': {'damage_dice': '99d100', 'damage_type': 'cold'}}
    response = await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert actor.hp_current == 40-expected_damage and actor.spell_slots == slots
    assert len(calls) == 1 and calls[0]['hazard_absorption_resolved']
    assert 'pending_attack_reaction' not in get_turn_state(combat, actor.id)
    assert get_turn_state(combat, actor.id).get('reaction_used', False) == (reaction == 'absorb_elements')
    assert response['reaction_effect']['hazard']['final_damage'] == expected_damage
    assert calls[0]['hazard']['damage_roll']['rolls'] == [6, 6]


@pytest.mark.parametrize('invalid', ['turn', 'position'])
def test_stale_contact_projects_read_only_empty_options_instead_of_breaking_get(invalid):
    actor, combat, _, continuation, save = setup_contact()
    stage(actor, combat, continuation, save)
    if invalid == 'turn':
        combat.round_number = 2
    else:
        combat.entity_positions = {'hero': {'x': 4, 'y': 3}}
    before = deepcopy(combat.turn_states)
    pending = get_turn_state(combat, actor.id)['pending_attack_reaction']
    prompt = project_hazard_absorption(actor, combat, pending)
    assert prompt['options'] == [] and prompt['available_reactions'] == []
    assert '原位置或回合已改变' in prompt['context']
    assert combat.turn_states == before and actor.hp_current == 40


@pytest.mark.parametrize('cause', ['unlearned', 'non_elemental', 'reaction_used'])
def test_ineligible_contact_does_not_block_or_overwrite_another_saved_reaction(cause):
    actor, combat, _, continuation, save = setup_contact()
    if cause == 'unlearned':
        actor.known_spells = actor.prepared_spells = []
    if cause == 'non_elemental':
        continuation['hazard']['damage_type'] = 'bludgeoning'
    state = {**get_turn_state(combat, actor.id), 'pending_attack_reaction': {'original': 'other-event'},
        'reaction_used': cause == 'reaction_used'}
    save_turn_state(combat, actor.id, state)
    before = deepcopy(combat.turn_states)
    assert stage(actor, combat, continuation, save) == (None, None)
    assert combat.turn_states == before


async def test_no_current_operator_does_not_create_an_unanswerable_hazard_window(monkeypatch):
    actor, combat, session, continuation, save = setup_contact()
    async def no_operator(*args):
        return None
    async def no_component_lookup(*args):
        pytest.fail('no operator should not stage a reaction')
    monkeypatch.setattr('services.character_control_service.character_operator', no_operator)
    monkeypatch.setattr('services.spell_component_service.session_component_others', no_component_lookup)
    result, prompt = await apply_hazard_with_concentration(None, session=session, combat=combat,
        character=actor, continuation=continuation, save=save)
    assert prompt is None and result['final_damage'] == 12 and actor.hp_current == 28
    assert not get_turn_state(combat, actor.id).get('pending_attack_reaction')


def test_hazard_log_names_only_the_saved_absorption_slot():
    from services.combat_hazard_service import hazard_result_to_log_text
    result = {'label': '原火焰', 'target_name': 'Hero', 'final_damage': 6, 'damage_type': 'fire',
        'hp_before': 40, 'hp_after': 34, 'absorb_elements': {'slot_level': 3, 'reaction_spent': True}}
    text = hazard_result_to_log_text(result)
    assert '吸收元素 · 3环' in text and '6 fire' in text and '40->34' in text
    result.pop('absorb_elements')
    assert '吸收元素' not in hazard_result_to_log_text(result)


def test_no_save_hazard_context_does_not_claim_a_saving_throw():
    actor, combat, _, continuation, _ = setup_contact()
    _, prompt = stage(actor, combat, continuation, None)
    assert '伤害已确定' in prompt['context'] and '豁免' not in prompt['context']


@pytest.mark.parametrize('invalid', ['turn', 'position', 'phase', 'target', 'hazard'])
async def test_invalid_parent_or_changed_original_facts_reject_before_payment(invalid):
    actor, combat, session, continuation, save = setup_contact()
    stage(actor, combat, continuation, save)
    req = request(actor, combat)
    if invalid == 'turn':
        combat.round_number = 2
    elif invalid == 'position':
        combat.entity_positions = {'hero': {'x': 4, 'y': 3}}
    elif invalid == 'phase':
        combat.turn_states['hero']['pending_movement_continuation']['phase'] = 'ready'
    elif invalid == 'target':
        req.target_id = 'other'
    else:
        combat.turn_states['hero']['pending_attack_reaction']['hazard_absorb']['continuation']['hazard']['rolled_damage'] = 99
    before = deepcopy(combat.turn_states)
    with pytest.raises(HTTPException) as exc:
        await resolve_hazard_absorption(None, session=session, combat=combat, character=actor, req=req)
    assert exc.value.status_code == 409
    assert actor.hp_current == 40 and actor.spell_slots == {'1st': 2, '3rd': 1}
    assert combat.turn_states == before
