"""A return ledger may re-project only its own original hazard decision."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
import pytest

from models import Character, CombatState
from services.combat_banishment_service import LEDGER_KEY
from services.combat_banishment_return_hazard_service import begin_return_hazards, public_return_hazard
from services.combat_death_save_service import turn_token
from services.combat_hazard_absorb_service import _fingerprint
from services.dnd_rules import calc_derived


def saved_return(*, kind='absorb', change=None):
    scores = dict(str=10, dex=10, con=14, int=14, wis=10, cha=10)
    actor = Character(id='ward', session_id='session', name='Returned ward', race='Human',
        char_class='Fighter', subclass='Eldritch Knight', level=13, hp_current=60,
        ability_scores=scores, derived=calc_derived('Fighter', 13, scores, 'Eldritch Knight'),
        known_spells=['Absorb Elements'], spell_slots={'3rd': 1}, equipment={},
        conditions=[], condition_durations={}, class_resources={})
    position = {'x': 2, 'y': 2}
    event = {'id': 'original-return-event', 'sequence': 1, 'target_id': actor.id,
        'status': 'queued', 'position': position, 'at_turn': {'round': 1, 'index': 0, 'actor_id': 'caster'},
        'hazard': {'label': 'Original fire', 'damage_type': 'fire', 'damage_dice': '1d6'},
        'hazard_wait': 'saved-choice'}
    combat = CombatState(id='combat', session_id='session', round_number=1, current_turn_index=0,
        turn_order=[{'character_id': 'caster'}, {'character_id': actor.id}],
        entity_positions={'caster': {'x': 5, 'y': 5}, actor.id: position}, turn_states={})
    continuation = {'source': 'banishment_return', 'return_event_id': event['id'],
        'turn_start_owner_id': 'caster', 'after': {'kind': 'banishment_command', 'command_id': 'original-end'},
        'hazard': deepcopy(event['hazard']), 'position': deepcopy(position)}
    if change == 'event':
        continuation['return_event_id'] = 'another-return'
    elif change == 'target':
        event['target_id'] = 'another-target'
    elif change == 'position':
        continuation['position'] = {'x': 3, 'y': 2}
    frame = {'version': 1, 'combat_id': combat.id, 'target_id': actor.id,
        'turn_token': turn_token(combat), 'continuation': continuation, 'save': None}
    frame['fingerprint'] = _fingerprint(frame)
    pending = {'trigger': 'hazard_absorb', 'pending_reaction_id': 'saved-choice',
        'resolution_stage': 'before_damage', 'reactor_character_id': actor.id,
        'target_id': actor.id, 'incoming_damage': 6, 'damage_basis': 'raw_v1',
        'target_hp_before_damage': 60, 'events': [{'hit': True, 'damage': 6, 'damage_type': 'fire'}],
        'hazard_absorb': frame}
    if change == 'prompt':
        pending['pending_reaction_id'] = 'different-choice'
    if kind == 'indomitable':
        pending = {'trigger': 'failed_saving_throw', 'pending_reaction_id': 'saved-choice',
            'reactor_character_id': actor.id, 'continuation': {**continuation, 'kind': 'hazard_save'},
            'save': {'ability': 'dex', 'dc': 15, 'd20': 2, 'success': False}, 'can_react': True}
    combat.turn_states = {event['target_id']: {
        'pending_indomitable' if kind == 'indomitable' else 'pending_attack_reaction': pending}}
    combat.grid_data = {LEDGER_KEY: {'casts': {'original-cast': {'targets': {
        actor.id: {'return_event': event}}}}}}
    return actor, combat, event


@pytest.mark.parametrize('kind', ['absorb', 'indomitable'])
async def test_off_turn_original_wait_is_reprojected_without_new_damage(kind, monkeypatch):
    actor, combat, event = saved_return(kind=kind)
    db = SimpleNamespace(get=AsyncMock(return_value=actor))
    monkeypatch.setattr('services.spell_component_service.session_component_others', AsyncMock(return_value=()))
    before = deepcopy((combat.grid_data, combat.turn_states, actor.hp_current, actor.spell_slots))
    result = await begin_return_hazards(db, session=SimpleNamespace(id='session', game_state={}),
        combat=combat, owner_id='caster', after={'kind': 'banishment_command', 'command_id': 'original-end'})
    assert result['pending_reaction_id'] == event['hazard_wait']
    assert result['reactor_character_id'] == actor.id
    assert result['trigger'] == ('hazard_absorb' if kind == 'absorb' else 'failed_saving_throw')
    if kind == 'absorb':
        assert [row['spell_slot_level'] for row in result['options']] == [3]
    assert 'hazard_absorb' not in result and 'continuation' not in result and 'return_event_id' not in str(result)
    assert (combat.grid_data, combat.turn_states, actor.hp_current, actor.spell_slots) == before


@pytest.mark.parametrize('change', ['event', 'target', 'position', 'prompt'])
async def test_wait_does_not_attach_another_event_target_position_or_prompt(change, monkeypatch):
    actor, combat, _ = saved_return(change=change)
    db = SimpleNamespace(get=AsyncMock(return_value=actor))
    monkeypatch.setattr('services.spell_component_service.session_component_others', AsyncMock(return_value=()))
    before = deepcopy((combat.grid_data, combat.turn_states, actor.hp_current, actor.spell_slots))
    with pytest.raises(HTTPException) as failure:
        await begin_return_hazards(db, session=SimpleNamespace(id='session', game_state={}),
            combat=combat, owner_id='caster', after={'kind': 'banishment_command', 'command_id': 'original-end'})
    assert failure.value.status_code == 409
    assert (combat.grid_data, combat.turn_states, actor.hp_current, actor.spell_slots) == before


def test_completed_return_retains_original_absorb_cost_without_private_source():
    visible = {'slot_level': 3, 'slot_used': '3rd', 'damage_dice': '3d6',
        'damage_type': 'fire', 'resistance_condition': 'fire_resistance', 'reaction_spent': True}
    source = {'trigger': 'banishment_return', 'target_id': 'ward', 'final_damage': 6,
        'absorb_elements': {**visible, 'cast_id': 'private-cast', 'return_event_id': 'private-return',
                            'class_resources': {'private': 1}}}
    before = deepcopy(source)
    public = public_return_hazard(source)
    assert public['absorb_elements'] == visible
    assert source == before
    assert public_return_hazard({'target_id': 'ward', 'final_damage': 6}) == {
        'target_id': 'ward', 'final_damage': 6}
