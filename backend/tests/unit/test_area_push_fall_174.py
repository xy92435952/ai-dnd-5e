from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from api.combat.schemas import ReactionRequest
from models import Character
from services import combat_area_push_service
from services.combat_area_push_continuation_service import area_push_origin, save_area_push_frame
from services.combat_fall_move_service import capture_fall, PRIVATE
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from tests.unit.test_combat_fall_primitives_171 import authored_battle
from tests.unit.test_thunderwave_area_148 import plan


@pytest.fixture
def push():
    session, combat, caster, target = authored_battle()
    second = Character(id='second', session_id=session.id, name='Second', hp_current=30, conditions=[], class_resources={})
    combat.entity_positions = {caster.id: {'x': 0, 'y': 1, 'z': 20},
        target.id: {'x': 1, 'y': 1, 'z': 20}, second.id: {'x': 1, 'y': 2, 'z': 20}}
    roster = {actor.id: actor for actor in (caster, target, second)}
    db = SimpleNamespace(add=Mock(), get=AsyncMock(side_effect=lambda model, ident: roster.get(ident)))
    original_plan = plan(center=combat.entity_positions[caster.id], creature_ids=[target.id, second.id],
        push_origins={key: deepcopy(combat.entity_positions[key]) for key in (target.id, second.id)})
    original_save = {'success': False, 'rolls': [3]}
    open_checkpoints = {key: {'save_result': deepcopy(original_save),
        'application': {'target_state': {'damage': 9, 'hp_current': 30}}} for key in (target.id, second.id)}
    pending = {'area_plan': original_plan, 'area_sequence': {'event_id': 'paid-area', 'phase': 'displacements',
        'targets': [target.id, second.id], 'checkpoints': open_checkpoints, 'shared_damage': {'raw': 9}}}
    cast = {'origin': {'source': 'spell_confirm'}}
    return db, session, combat, caster, target, second, pending, cast


async def test_push_progress_uses_current_entry_for_fall_and_keeps_later_targets(push, monkeypatch):
    from services import combat_hazard_service, combat_hazard_concentration_service
    from services import combat_pushing_service, combat_ready_action_service
    from services import combat_banishment_return_hazard_service
    from services.combat_fall_move_service import PRIVATE
    from services.character_roster import CharacterRoster

    db, session, combat, caster, target, second, pending, cast = push
    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    monkeypatch.setattr(combat_hazard_concentration_service, 'do_concentration_check', AsyncMock(return_value=None))
    monkeypatch.setattr(CharacterRoster, 'party', AsyncMock(return_value=[]))
    monkeypatch.setattr(combat_pushing_service, '_entity', db_entity := AsyncMock(
        side_effect=lambda _db, _session, _enemies, ident: db.get.side_effect(None, ident)))
    monkeypatch.setattr(combat_pushing_service, '_release_separated_grapples', AsyncMock(return_value=[]))
    monkeypatch.setattr(combat_banishment_return_hazard_service, 'has_unfinished_returns', lambda _: False)
    ready = AsyncMock(return_value=[])
    monkeypatch.setattr(combat_ready_action_service, 'resolve_ready_actions_for_movement', ready)

    await combat_area_push_service.advance_area_pushes(db, session=session, combat=combat, caster=caster,
        pending=pending, cast_state=cast)

    seq = pending['area_sequence']
    checkpoint = seq['checkpoints'][target.id]
    forced = checkpoint['application']['target_state']['forced_movement']
    landing = {'x': 2, 'y': 1, 'z': 0}
    assert target.hp_current == 23 and 'prone' in target.conditions
    assert combat.entity_positions[target.id] == landing and forced['to'] == landing
    assert forced['path'] == [{'x': 2, 'y': 1, 'z': 20}]
    assert forced['blocked_by'] == 'fall' and forced['distance_ft'] == 5
    assert forced['hazards'][0]['trigger'] == 'fall_damage' and forced['hazards'][0]['final_damage'] == 7
    assert ready.await_args_list[0].kwargs['new_pos'] == landing
    assert second.hp_current == 30 and combat.entity_positions[second.id] == {'x': 3, 'y': 4, 'z': 20}
    assert not any(PRIVATE in row for row in seq['push_state']['progress'].values())
    assert seq['shared_damage']['raw'] == 9 and all(
        row['save_result'] == {'success': False, 'rolls': [3]} for row in seq['checkpoints'].values())
    assert seq['push_state']['index'] == 2 and seq['push_state']['complete']
    dice.assert_called_once_with('2d6')
    assert db_entity.await_count >= 4


@pytest.fixture
def waiting(push):
    _, _, combat, caster, target, _, pending, cast = push
    origin = deepcopy(combat.entity_positions[target.id])
    route = combat_area_push_service.plan_area_push(combat,
        source_position=combat.entity_positions[caster.id], target_id=target.id, target_origin=origin)
    point = deepcopy(route['path'][0])
    combat.entity_positions[target.id] = point
    event = capture_fall(combat, target_id=target.id, position=point)
    prompt = {'trigger': 'fall_damage', 'combat_id': combat.id, 'pending_reaction_id': 'fall-reaction',
        'reactor_character_id': caster.id, 'target_id': target.id, 'movement_owner_id': target.id,
        'movement_depth': 0, 'area_push_fall': True, 'area_push_pending': True}
    private = {**prompt, PRIVATE: {'event': deepcopy(event), 'declined': []}}
    progress = {'route': route, 'cursor': 0, 'phase': 'hazard', 'position': point, 'old_position': origin,
        'fall_stops_route': True, 'fall_wait': 'fall-reaction', 'fall_event': event, 'waiting_prompt': prompt,
        'result': {'distance_ft': 5, 'to': point, 'path': [point], 'hazards': [],
            'target_results': [], 'ready_action_results': []}}
    seq = pending['area_sequence']
    seq['push_state'] = {'family': 'area', 'caster_id': caster.id, 'targets': seq['targets'], 'index': 0,
        'progress': {target.id: progress}}
    save_area_push_frame(combat, pending, cast, prompt)
    save_turn_state(combat, caster.id, {'pending_spell': deepcopy(pending), 'pending_attack_reaction': private})
    return push, event, private


@pytest.mark.parametrize('family', ['area', 'area_ai', 'area_ready', 'area_ready_ai'])
def test_paid_wait_updates_only_original_area_sequence_and_actual_next_prompt(waiting, family):
    from services.combat_area_push_fall_service import require_area_push_fall, set_area_push_fall_wait

    push, event, pending = waiting
    _, _, combat, caster, target, _, _, _ = push
    frame = movement_frame(combat, target.id)
    if family != 'area':
        frame['source']['family'] = family
        frame['pending']['area_sequence']['push_state']['family'] = family
        saved = deepcopy(frame['pending'])
        branches = {'area_ai': {'ai_spell_continuation': {'hit_resolution': saved}},
            'area_ready': {'pending_ready_spell_hit': {'context': {'pending': saved}}},
            'area_ready_ai': {'pending_ready_spell_hit': {'context': saved}}}
        state = get_turn_state(combat, caster.id)
        state.pop('pending_spell')
        state.update(branches[family])
        save_turn_state(combat, caster.id, state)
        save_movement_frame(combat, target.id, frame)
    else:
        saved = get_turn_state(combat, caster.id)['pending_spell']
    original = deepcopy(saved['area_sequence'])
    assert require_area_push_fall(combat, pending)[0] == event

    set_area_push_fall_wait(combat, target.id, frame, 'paid-feather')
    with pytest.raises(HTTPException, match='409'):
        require_area_push_fall(combat, pending)
    event_after, paid = require_area_push_fall(combat, pending, wait_id='paid-feather')
    assert event_after == event and paid['prompt']['pending_reaction_id'] == 'fall-reaction'

    counter = {'trigger': 'spell_cast', 'pending_reaction_id': 'reactor-choice', 'instant_spell_id': 'paid-feather'}
    set_area_push_fall_wait(combat, target.id, paid, 'paid-feather', prompt=counter)
    _, sealed = require_area_push_fall(combat, pending, wait_id='paid-feather')
    seq = sealed['pending']['area_sequence']
    assert seq['shared_damage'] == original['shared_damage'] and seq['checkpoints'] == original['checkpoints']
    assert seq['push_state']['progress'][target.id]['waiting_prompt'] == sealed['prompt'] == counter


@pytest.mark.parametrize('stale', ['cursor', 'changed_target', 'wrong_cell', 'forged_depth', 'forged_event'])
def test_fall_refuses_changed_area_step(waiting, stale):
    from services.combat_area_push_fall_service import require_area_push_fall

    push, _, pending = waiting
    _, _, combat, _, target, second, _, _ = push
    if stale == 'changed_target':
        combat.entity_positions[target.id]['z'] = 0
    elif stale == 'wrong_cell':
        combat.grid_data['_authored_fall_cells']['2_1']['label'] = 'Altered'
    elif stale == 'forged_depth':
        pending['movement_depth'] += 1
    elif stale == 'forged_event':
        pending[PRIVATE]['event']['id'] = 'forged'
    else:
        frame = movement_frame(combat, target.id)
        frame['pending']['area_sequence']['push_state']['progress'][target.id]['cursor'] = 1
        save_movement_frame(combat, target.id, frame)
    with pytest.raises(HTTPException, match='409'):
        require_area_push_fall(combat, pending)


async def test_decline_lands_once_then_original_concentration_finishes_same_step(waiting, monkeypatch):
    from services import combat_area_push_fall_service as falls, combat_hazard_concentration_service
    from services import combat_hazard_service, combat_pushing_service

    push, event, pending = waiting
    db, session, combat, caster, target, _, _, _ = push
    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    monkeypatch.setattr(falls, '_target', AsyncMock(return_value=target))
    monkeypatch.setattr(falls, 'offer_fall_reaction', AsyncMock(return_value=None))
    monkeypatch.setattr(combat_pushing_service, '_release_separated_grapples', AsyncMock(return_value=[]))

    async def concentration(character, damage, session_id, *, continuation, **_):
        prompt = {'trigger': 'failed_saving_throw', 'pending_reaction_id': 'fall-con', 'can_react': True,
            'reactor_character_id': target.id, 'target_id': target.id,
            'continuation': {**continuation, 'kind': 'concentration', 'turn_token': event['turn_token']}}
        assert character is target and damage == 7 and session_id == session.id
        assert continuation['position']['z'] == 0 and continuation['fall_event_id'] == event['id']
        save_turn_state(combat, target.id, {'pending_indomitable': prompt})

    monkeypatch.setattr(combat_hazard_concentration_service, 'do_concentration_check', concentration)
    decline = ReactionRequest(character_id=caster.id, reaction_type='decline', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='fall-reaction')
    initial = await falls.resolve_area_push_fall(db, session=session, combat=combat, caster=caster, req=decline, pending=pending)
    assert initial['pending_save'] and initial['reaction_prompt']['movement_owner_id'] == target.id
    saved = get_turn_state(combat, target.id)['pending_indomitable']['continuation']
    frame = falls.require_area_push_fall_hazard(combat, saved)
    assert frame['origin'] == combat.entity_positions[target.id] == {'x': 2, 'y': 1, 'z': 0}
    assert target.hp_current == 23 and caster.spell_slots == {'1st': 2}
    req = ReactionRequest(character_id=target.id, reaction_type='indomitable', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='fall-con')
    final = await falls.resume_area_push_fall_hazard(db, session=session, combat=combat, character=target,
        req=req, continuation=saved, save={'success': True})
    assert not final['pending_save'] and final['reaction_effect']['hazard']['final_damage'] == 7
    progress = movement_frame(combat, target.id)['pending']['area_sequence']['push_state']['progress'][target.id]
    assert progress['phase'] == 'ready' and 'waiting_prompt' not in progress and 'fall_wait' not in progress
    assert progress['result']['path'] == [event['position']] and len(progress['result']['hazards']) == 1
    dice.assert_called_once_with('2d6')




@pytest.mark.parametrize('outcome, hp, z', [('resolved', 30, 20), ('countered', 23, 0)])
async def test_paid_fall_finishes_same_area_through_counter_window(waiting, monkeypatch, outcome, hp, z):
    from services import area_push_feather_fall_counterspell_service as counter, combat_area_push_fall_service as falls
    from services import combat_hazard_concentration_service, combat_hazard_service, combat_pushing_service, spell_component_service
    from services.instant_counterspell_service import windows

    push, event, pending = waiting
    db, session, combat, caster, target, _, _, _ = push
    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    monkeypatch.setattr(combat_hazard_concentration_service, 'do_concentration_check', AsyncMock(return_value=None))
    monkeypatch.setattr(falls, '_target', AsyncMock(return_value=target))
    monkeypatch.setattr(falls, 'offer_fall_reaction', AsyncMock(return_value=None))
    monkeypatch.setattr(combat_pushing_service, '_release_separated_grapples', AsyncMock(return_value=[]))
    monkeypatch.setattr(spell_component_service, 'session_component_others', AsyncMock(return_value=[]))

    async def settle(_db, _session, _combat, window):
        assert window.cast_state['fall_snapshot']['event'] == event
        assert counter.parent_matches(combat, window)
        assert get_turn_state(combat, caster.id)['pending_spell']['area_sequence'] == (
            movement_frame(combat, target.id)['pending']['area_sequence'])
        assert target.hp_current == 30 and combat.entity_positions[target.id]['z'] == 20
        assert caster.spell_slots == {'1st': 1}
        window.outcome = outcome

    monkeypatch.setattr(counter, 'advance', settle)
    req = ReactionRequest(character_id=caster.id, reaction_type='feather_fall', combat_id=combat.id,
        target_id=target.id, pending_reaction_id='fall-reaction')
    response = await falls.resolve_area_push_fall(db, session=session, combat=combat, caster=caster, req=req, pending=pending)

    assert response['target_id'] == target.id and not response['pending_movement'] and not windows(session)
    assert target.hp_current == hp and combat.entity_positions[target.id]['z'] == z
    assert caster.spell_slots == {'1st': 1} and get_turn_state(combat, caster.id)['reaction_used']
    current = movement_frame(combat, target.id)['pending']['area_sequence']
    progress = current['push_state']['progress'][target.id]
    assert progress['position']['z'] == z and progress['phase'] == 'ready'
    assert 'waiting_prompt' not in progress and progress['result']['distance_ft'] == 5
    assert current['checkpoints'][target.id]['save_result'] == {'success': False, 'rolls': [3]}
    assert current['shared_damage']['raw'] == 9
    if outcome == 'resolved':
        dice.assert_not_called()
        assert response['reaction_effect']['protected'] and not progress['result']['hazards']
    else:
        dice.assert_called_once_with('2d6')
        assert response['reaction_effect']['counterspelled'] and 'prone' in target.conditions
        assert progress['result']['hazards'][0]['final_damage'] == 7
    with pytest.raises(HTTPException, match='409'):
        await falls.resolve_area_push_fall(db, session=session, combat=combat, caster=caster, req=req, pending=pending)
    assert caster.spell_slots == {'1st': 1}
