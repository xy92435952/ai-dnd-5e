from copy import deepcopy
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from api.combat.schemas import ReactionRequest
from services.combat_active_aftermath_service import FRAME, waiting_flags
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.unit.test_combat_feather_fall_169 import battle


@pytest.fixture
def pushed():
    session, combat, caster, target, event = battle()
    combat.turn_order = [{'character_id': 'fighter'}, {'character_id': caster.id}, {'character_id': target.id}]
    event['turn_token'] = '1:0:fighter'
    combat.grid_data['_authored_fall_cells'] = {'2_1': {'fall_from_z_ft': 20,
        'label': event['label'], 'landing_z_ft': event['landing_z_ft']}}
    attack = {'pending_attack_id': 'weapon-171', 'target_id': target.id,
        'maneuver': {'name': 'pushing', 'source_id': 'fighter'}}
    progress = {'phase': 'hazard', 'cursor': 0, 'drop_entered': True, 'result': {'hazards': []},
        'position': deepcopy(event['position']), 'plan': {'path': [deepcopy(event['position'])]},
        'fall_wait': {'event_id': event['id'], 'reaction_id': 'choice-171', 'cursor': 0}}
    frame = {'combat_id': combat.id, 'turn_token': event['turn_token'], 'pending': attack,
        'pushing': progress, 'receipts': []}
    pending = {'trigger': 'fall_damage', 'combat_id': combat.id, 'pending_reaction_id': 'choice-171',
        'active_aftermath_owner_id': 'fighter', 'pending_attack_id': 'weapon-171', 'reactor_character_id': caster.id,
        'target_id': target.id, 'pending_pushing': True, '_combat_fall_event': {'event': event, 'declined': []}}
    save_turn_state(combat, 'fighter', {FRAME: frame})
    save_turn_state(combat, caster.id, {'pending_attack_reaction': pending})
    req = ReactionRequest(reaction_type='feather_fall', combat_id=combat.id, pending_reaction_id='choice-171',
        character_id=caster.id, target_id=target.id)
    return session, combat, caster, target, req, pending


@pytest.mark.parametrize('counter', [False, True])
def test_push_fall_wait_is_neither_retaliation_nor_saving_throw(counter):
    prompt = {'active_aftermath_owner_id': 'fighter', 'pending_attack_id': 'weapon-171', 'pending_pushing': True}
    if counter:
        prompt.update(trigger='spell_cast', instant_spell_id='paid-cast', pushing_feather_fall_counterspell=True)
    else:
        prompt['trigger'] = 'fall_damage'
    flags = waiting_flags([prompt])
    assert flags['pending_pushing'] is True and flags['pending_counterspell'] is counter
    assert flags['pending_save'] is False and flags['pending_retaliation'] is False


def test_push_fall_can_have_a_third_party_reactor_and_change_to_paid_wait(pushed):
    from services.combat_pushing_fall_service import require_pushing_fall, set_pushing_fall_wait

    _, combat, caster, target, req, pending = pushed
    assert len({'fighter', caster.id, target.id}) == 3
    event, frame = require_pushing_fall(combat, caster.id, req, pending)
    assert event['target_id'] == target.id and frame == get_turn_state(combat, 'fighter')[FRAME]
    set_pushing_fall_wait(combat, 'fighter', frame, 'paid-cast')
    save_turn_state(combat, caster.id, {'pending_defense_cast': {'counterspell_id': 'paid-cast'}})
    captured, continued = require_pushing_fall(combat, caster.id, req, pending, wait_id='paid-cast')
    assert captured == event and continued['pushing']['fall_wait']['reaction_id'] == 'paid-cast'
    with pytest.raises(HTTPException) as error:
        require_pushing_fall(combat, caster.id, req, pending)
    assert error.value.status_code == 409


@pytest.mark.parametrize('fault', ['position', 'cursor', 'reaction', 'target', 'owner', 'landing', 'event', 'path', 'turn'])
def test_push_fall_rejects_changed_root_or_reaction_without_touching_payments(pushed, fault):
    from services.combat_pushing_fall_service import require_pushing_fall

    session, combat, caster, target, req, pending = pushed
    frame = get_turn_state(combat, 'fighter')[FRAME]
    if fault == 'position':
        combat.entity_positions[target.id]['x'] += 1
    elif fault == 'cursor':
        frame['pushing']['cursor'] = 1
    elif fault == 'reaction':
        req.pending_reaction_id = 'other-choice'
    elif fault == 'target':
        req.target_id = caster.id
    elif fault == 'owner':
        pending['active_aftermath_owner_id'] = target.id
    elif fault == 'landing':
        combat.grid_data['_authored_fall_cells']['2_1']['landing_z_ft'] = 5
    elif fault == 'event':
        pending['_combat_fall_event']['event']['id'] = 'forged-event'
    elif fault == 'path':
        frame['pushing']['plan']['path'][0]['x'] += 1
    else:
        combat.round_number += 1
    original = deepcopy((combat.turn_states, combat.entity_positions, session.game_state, caster.spell_slots))
    with pytest.raises(HTTPException) as error:
        require_pushing_fall(combat, caster.id, req, pending)
    assert error.value.status_code == 409
    assert (combat.turn_states, combat.entity_positions, session.game_state, caster.spell_slots) == original


def test_push_fall_requires_original_weapon_damage_receipt(pushed):
    from services.combat_pushing_fall_service import pushing_fall_receipt

    session, combat, _, _, _, _ = pushed
    key = 'damage:weapon-171'
    for actor, payload in [('other', {'pending_attack_id': 'weapon-171'}), ('fighter', {'pending_attack_id': 'foreign'})]:
        remember_combat_response(session, key=key, combat_id=combat.id, actor_id=actor, payload=payload,
            response={'pending_pushing': True})
        with pytest.raises(HTTPException) as error:
            pushing_fall_receipt(session, combat, 'fighter', 'weapon-171')
        assert error.value.status_code == 409
    remember_combat_response(session, key=key, combat_id=combat.id, actor_id='fighter',
        payload={'pending_attack_id': 'weapon-171'}, response={'pending_pushing': True})
    assert pushing_fall_receipt(session, combat, 'fighter', 'weapon-171') == combat_receipt(session, key)


async def test_push_fall_binds_the_landing_concentration_to_the_displaced_target(pushed, monkeypatch):
    from services import combat_fall_move_service, combat_pushing_fall_service

    session, combat, _, target, _, pending = pushed
    event = pending['_combat_fall_event']['event']
    frame = deepcopy(get_turn_state(combat, 'fighter')[FRAME])
    progress = frame['pushing']
    progress.pop('fall_wait')
    progress.pop('drop_entered')
    offer = AsyncMock(return_value=None)
    monkeypatch.setattr(combat_fall_move_service, 'offer_fall_reaction', offer)
    result, prompt = {'trigger': 'fall_damage', 'target_id': target.id, 'final_damage': 7}, {'trigger': 'failed_saving_throw'}

    async def land(_db, _session, active_combat, injury_target, captured, *, continuation):
        assert injury_target is target
        assert continuation == {'source': 'pushing', 'owner_id': 'fighter', 'pending_attack_id': 'weapon-171', 'cursor': 0}
        active_combat.entity_positions[target.id]['z'] = captured['landing_z_ft']
        return result, prompt

    monkeypatch.setattr(combat_fall_move_service, 'land_fall', land)
    assert await combat_pushing_fall_service.start_pushing_fall(AsyncMock(), session, combat, frame['pending'],
        progress, target) == (True, result, prompt)
    assert progress['drop_entered'] and progress['position'] == {**event['position'], 'z': 0}
    assert progress['phase'] == 'hazard' and progress['result']['hazards'] == []
    assert offer.await_args.kwargs['parent'] == {'active_aftermath_owner_id': 'fighter',
        'pending_attack_id': 'weapon-171', 'pending_pushing': True}


@pytest.mark.parametrize('replacement', [False, True])
async def test_close_paid_push_keeps_payment_and_changes_only_the_matching_attack(pushed, monkeypatch, replacement):
    from services.combat_feather_fall_service import begin_combat_feather_fall, require_combat_feather_fall_payment
    from services.move_feather_fall_counterspell_service import windows
    from services import pushing_feather_fall_counterspell_service as counter
    from services.combat_reaction_command_service import reaction_command_payload
    from tests.unit.test_combat_feather_fall_169 import prepared

    session, combat, caster, target, req, pending = pushed
    event = pending['_combat_fall_event']['event']
    snapshot = prepared(session, combat, event, target)
    payment = begin_combat_feather_fall(session, combat, caster, snapshot, [target.id],
        cast_id=event['id'], target_entities=[target])
    monkeypatch.setattr(counter, 'advance', AsyncMock())
    db = AsyncMock()
    db.get.return_value = caster
    window = await counter.stage_pushing_fall_counter(db, session=session, combat=combat, caster=caster,
        req=req, pending=pending, payment=payment, snapshot=snapshot)
    waiting = {'pending_pushing': True, 'pending_movement': True, 'pending_counterspell': True,
        'reaction_prompt': {'instant_spell_id': window.pending_spell_id}, 'total_damage': 12}
    root = deepcopy(waiting)
    owner_state = get_turn_state(combat, 'fighter')
    owner_state['pending_attack'] = {'pending_attack_id': pending['pending_attack_id']}
    if replacement:
        owner_state[FRAME]['pushing']['fall_wait']['reaction_id'] = 'newer-window'
        owner_state['pending_attack'] = {'pending_attack_id': 'newer-attack'}
        root['reaction_prompt']['instant_spell_id'] = 'newer-window'
    save_turn_state(combat, 'fighter', owner_state)
    attack_key = f"damage:{pending['pending_attack_id']}"
    child_key = f'reaction:{req.pending_reaction_id}'
    remember_combat_response(session, key=attack_key, combat_id=combat.id, actor_id='fighter',
        payload={'pending_attack_id': pending['pending_attack_id']}, response=root)
    remember_combat_response(session, key=child_key, combat_id=combat.id, actor_id=caster.id,
        payload=reaction_command_payload(req), response=waiting)
    window.cast_state['closing_combat'] = True
    original_owner = deepcopy(owner_state)

    reaction, _ = await counter.continue_cast(db, session, combat, window)

    assert reaction['cancelled'] and reaction['reaction_prompt'] is None and not reaction['pending_pushing']
    assert not windows(session) and not get_turn_state(combat, caster.id).get('pending_defense_cast')
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['reaction_used']
    assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
    assert require_combat_feather_fall_payment(session, combat, event['id'], caster.id,
        snapshot, [target.id], payment)['outcome'] == 'cancelled'
    assert combat_receipt(session, child_key).response == reaction
    current_root = combat_receipt(session, attack_key).response
    if replacement:
        assert current_root == root and get_turn_state(combat, 'fighter') == original_owner
    else:
        assert current_root['total_damage'] == 12 and current_root['reaction_prompt'] is None
        assert not current_root['pending_pushing'] and not current_root['pending_movement']
        current_owner = get_turn_state(combat, 'fighter')
        assert FRAME not in current_owner and 'pending_attack' not in current_owner
