from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api.combat.schemas import MoveRequest, ReactionRequest
from services import move_feather_fall_counterspell_service as fall_counter
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_evasive_service import move_command_payload
from services.combat_feather_fall_service import begin_combat_feather_fall, require_combat_feather_fall_payment
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.unit.test_combat_feather_fall_169 import battle, prepared


@pytest.fixture
async def paid_drop(monkeypatch):
    session, combat, caster, target, event = battle()
    owner = str(target.id)
    combat.grid_data = {**combat.grid_data, '_authored_fall_cells': {
        '2_1': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': event['label']}}}
    move = MoveRequest(request_id='move170', combat_id=combat.id,
        expected_turn_token=event['turn_token'], entity_id=owner, to_x=2, to_y=1)
    reaction = ReactionRequest(pending_reaction_id='fall170', combat_id=combat.id,
        character_id=caster.id, target_id=owner, reaction_type='feather_fall')
    pending = {'trigger': 'fall_damage', 'pending_reaction_id': reaction.pending_reaction_id,
        'combat_id': combat.id, 'reactor_character_id': caster.id, 'target_id': owner,
        'movement_owner_id': owner, '_combat_fall_event': {'event': event, 'declined': []}}
    save_turn_state(combat, caster.id, {**get_turn_state(combat, caster.id), 'pending_attack_reaction': pending})
    save_movement_frame(combat, owner, {'phase': 'hazard', 'request': move.model_dump(),
        'turn_token': event['turn_token'], 'origin': deepcopy(event['position']), 'hazard_targets': [owner],
        'hazard_results': {}, 'fall_wait': reaction.pending_reaction_id})
    snapshot = prepared(session, combat, event, target)
    payment = begin_combat_feather_fall(session, combat, caster, snapshot, [owner],
        cast_id=event['id'], target_entities=[target])

    async def awaiting(_db, _session, active_combat, window):
        assert fall_counter.parent_matches(active_combat, window)
        window.reactor_id = 'ally'
        window.reaction_id = 'first-counter'
        fall_counter.save(session, window)

    monkeypatch.setattr(fall_counter, 'advance', awaiting)
    window = await fall_counter.stage(AsyncMock(), session=session, combat=combat, caster=caster,
        req=reaction, pending=pending, payment=payment, snapshot=snapshot)
    waiting = {'pending_movement': True, 'pending_counterspell': True,
        'reaction_prompt': {'instant_spell_id': window.pending_spell_id, 'pending_reaction_id': window.reaction_id}}
    remember_combat_response(session, key=f'reaction:{reaction.pending_reaction_id}', combat_id=combat.id,
        actor_id=caster.id, payload=reaction_command_payload(reaction), response=waiting)
    remember_combat_response(session, key=f'move:{move.request_id}', combat_id=combat.id,
        actor_id=owner, payload=move_command_payload(move), response=waiting)
    return session, combat, caster, target, move, reaction, window


def test_stage_binds_paid_level_and_original_drop_and_both_receipts(paid_drop):
    session, combat, caster, target, _, reaction, window = paid_drop
    assert window.stack[0].spell_level == 1 and window.stack[0].caster_id == caster.id
    assert caster.spell_slots == {'1st': 1}
    state = get_turn_state(combat, caster.id)
    assert state['reaction_used'] and 'pending_attack_reaction' not in state
    assert state['pending_defense_cast']['counterspell_id'] == window.pending_spell_id
    assert movement_frame(combat, target.id)['fall_wait'] == window.pending_spell_id
    assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
    receipt = fall_counter.require_origin_receipt(session, window, combat=combat)
    assert receipt == combat_receipt(session, f'reaction:{reaction.pending_reaction_id}')


@pytest.mark.parametrize('fault', ['replaced_move', 'replaced_spell', 'altered_landing', 'altered_payment', 'altered_stack'])
def test_paid_counter_rejects_changed_original_before_child_payment(paid_drop, fault):
    session, combat, caster, target, move, reaction, window = paid_drop
    if fault == 'replaced_move':
        remember_combat_response(session, key=f'move:{move.request_id}', combat_id=combat.id,
            actor_id=target.id, payload=move_command_payload(move.model_copy(update={'to_x': 5})),
            response=combat_receipt(session, f'move:{move.request_id}').response)
    elif fault == 'replaced_spell':
        remember_combat_response(session, key=f'reaction:{reaction.pending_reaction_id}', combat_id=combat.id,
            actor_id=caster.id, payload=reaction_command_payload(reaction), response={
                'pending_movement': True, 'reaction_prompt': {'instant_spell_id': 'older-counter'}})
    elif fault == 'altered_landing':
        combat.grid_data['_authored_fall_cells']['2_1']['landing_z_ft'] = 5
    elif fault == 'altered_payment':
        window.cast_state['payment']['slot_level_number'] = 3
    else:
        window.stack[0].spell_level = 3
    before = deepcopy((session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots))
    with pytest.raises(HTTPException) as error:
        fall_counter.require_origin_receipt(session, window, combat=combat)
    assert error.value.status_code == 409
    assert (session.game_state, combat.turn_states, combat.entity_positions, caster.spell_slots) == before


async def test_close_paid_drop_releases_its_wait_and_never_spends_or_resolves_again(paid_drop):
    session, combat, caster, target, move, reaction, window = paid_drop
    window.cast_state['closing_combat'] = True
    window.reactor_id = window.reaction_id = None
    response, _ = await fall_counter.continue_cast(AsyncMock(), session, combat, window)
    assert response['cancelled'] and not response['pending_movement'] and not response['pending_counterspell']
    assert fall_counter.windows(session) == {} and not movement_frame(combat, target.id)
    assert 'pending_defense_cast' not in get_turn_state(combat, caster.id)
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['reaction_used']
    assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
    record = combat_receipt(session, f'move:{move.request_id}')
    assert not record.response['pending_movement'] and not record.response['reaction_prompt']
    assert combat_receipt(session, f'reaction:{reaction.pending_reaction_id}').response == response
    cast = window.cast_state
    paid = require_combat_feather_fall_payment(session, combat, cast['fall_snapshot']['event']['id'], caster.id,
        cast['fall_snapshot'], [target.id], cast['payment'])
    assert paid['outcome'] == 'cancelled'
