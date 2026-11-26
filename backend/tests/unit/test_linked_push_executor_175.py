"""A linked weapon push admits the actual at-height entry before continuing."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services import combat_pushing_service as pushing
from services.combat_fall_move_service import PRIVATE
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state
from tests.unit.test_combat_fall_primitives_171 import authored_battle


@pytest.fixture
def linked_push(monkeypatch):
    from services import character_control_service, combat_banishment_return_push_service
    from services import combat_hazard_concentration_service, combat_hazard_service, combat_ready_action_service
    from services import spell_component_service
    from services.character_roster import CharacterRoster

    session, combat, caster, target = authored_battle()
    combat.entity_positions = {caster.id: {'x': 0, 'y': 1, 'z': 20}, target.id: {'x': 1, 'y': 1, 'z': 20}}
    roster = {actor.id: actor for actor in (caster, target)}
    db = SimpleNamespace(add=Mock(), get=AsyncMock(side_effect=lambda model, identity: roster.get(identity)))
    monkeypatch.setattr(pushing, '_entity', AsyncMock(
        side_effect=lambda _db, _session, _enemies, identity: roster.get(identity)))
    monkeypatch.setattr(combat_hazard_concentration_service, 'do_concentration_check', AsyncMock(return_value=None))
    monkeypatch.setattr(combat_banishment_return_push_service, 'active_push_return_due', lambda combat, pending: False)
    monkeypatch.setattr(spell_component_service, 'session_component_others', AsyncMock(return_value=[]))
    monkeypatch.setattr(character_control_service, 'character_operator', AsyncMock(return_value='controller'))
    party = AsyncMock(return_value=[])
    monkeypatch.setattr(CharacterRoster, 'party', party)
    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    ready = AsyncMock(return_value=[])
    monkeypatch.setattr(combat_ready_action_service, 'resolve_ready_actions_for_movement', ready)
    save = {'success': False, 'rolls': [3]}
    pending = {'pending_attack_id': 'paid-attack', 'target_id': target.id,
        'maneuver': {'name': 'pushing', 'source_id': caster.id, 'distance_ft': 15, 'save_result': save},
        'attack_origin': {'kind': 'movement_attack', 'movement_owner_id': target.id, 'movement_depth': 0}}
    parent = {'kind': 'normal', 'depth': 0, 'phase': 'ready', 'turn_token': '1:0:caster',
        'origin': deepcopy(combat.entity_positions[target.id]), 'ready_triggers': [
            {'target_id': target.id, 'from': {'x': 1, 'y': 0, 'z': 20}, 'to': deepcopy(combat.entity_positions[target.id])}]}
    save_movement_frame(combat, target.id, parent)
    return db, session, combat, caster, target, pending, party, dice, ready


async def test_reactive_push_lands_once_and_uses_landing_for_remaining_ready(linked_push):
    db, session, combat, _, target, pending, _, dice, ready = linked_push
    effect = await pushing.apply_pushing(db, session=session, combat=combat, pending=pending,
        enemies=[], target_state={'target_id': target.id})

    landing = {'x': 2, 'y': 1, 'z': 0}
    parent = movement_frame(combat, target.id, 0)
    assert target.hp_current == 23 and 'prone' in target.conditions
    assert combat.entity_positions[target.id] == landing and effect['to'] == landing
    assert effect['path'] == [{'x': 2, 'y': 1, 'z': 20}]
    assert effect['distance_ft'] == 5 and effect['requested_distance_ft'] == 15
    assert effect['save'] == {'success': False, 'rolls': [3]}
    assert len(effect['hazards']) == 1 and effect['hazards'][0]['trigger'] == 'fall_damage'
    assert ready.await_args.kwargs['new_pos'] == landing and ready.await_count == 1
    assert parent['origin'] == landing and parent['ready_triggers'][0]['displaced_to'] == landing
    assert movement_frame(combat, target.id, 1) is None
    dice.assert_called_once_with('2d6')


async def test_reactive_push_binds_its_fall_offer_to_the_exact_movement_depth(linked_push):
    db, session, combat, caster, target, pending, party, dice, ready = linked_push
    party.return_value = [caster]
    effect = await pushing.apply_pushing(db, session=session, combat=combat, pending=pending,
        enemies=[], target_state={'target_id': target.id})

    assert effect['pending_movement'] and effect['distance_ft'] == 5
    assert target.hp_current == 30 and caster.spell_slots == {'1st': 2}
    assert combat.entity_positions[target.id] == {'x': 2, 'y': 1, 'z': 20}
    frame = movement_frame(combat, target.id, 1)
    assert frame['source'] == {'kind': 'movement_hit', 'parent_owner_id': target.id,
        'parent_depth': 0, 'owner_id': caster.id, 'pending_attack_id': 'paid-attack'}
    raw = get_turn_state(combat, caster.id)['pending_attack_reaction']
    prompt = frame['prompt']
    assert PRIVATE not in prompt and raw[PRIVATE]['event'] == frame['progress']['fall_event']
    assert frame['progress']['fall_wait'] == raw['pending_reaction_id'] == prompt['pending_reaction_id']
    assert raw['movement_owner_id'] == target.id and raw['movement_depth'] == 1
    assert frame['pending']['maneuver']['save_result'] == pending['maneuver']['save_result']
    assert not dice.called and not ready.called
