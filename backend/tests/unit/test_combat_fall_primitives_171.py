from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from services import combat_fall_move_service as falls
from tests.unit.test_combat_feather_fall_169 import battle


def authored_battle():
    session, combat, caster, target, _ = battle()
    combat.grid_data = {'width': 20, '2_1': {'terrain': 'drop', 'label': 'Ledge'},
        '_authored_fall_cells': {'2_1': {'fall_from_z_ft': 20, 'landing_z_ft': 0, 'label': 'Ledge'}}}
    return session, combat, caster, target


def test_capture_records_the_real_authored_entry_and_keeps_its_own_position():
    _, combat, _, target = authored_battle()
    position = combat.entity_positions[target.id]
    event = falls.capture_fall(combat, target_id=target.id, position=position)

    assert event['target_id'] == target.id
    assert event['combat_id'] == combat.id and event['turn_token'] == '1:0:caster'
    assert event['landing_z_ft'] == 0 and event['label'] == 'Ledge'
    assert falls.authored_drop_at(combat, position) is not None
    position['z'] = 0
    assert event['position'] == {'x': 2, 'y': 1, 'z': 20}


@pytest.mark.parametrize('change', ('unentered', 'unregistered', 'legacy_xy', 'wrong_height'))
def test_capture_does_not_infer_a_drop_from_untrusted_or_outdated_coordinates(change):
    _, combat, _, target = authored_battle()
    expected = dict(combat.entity_positions[target.id])
    if change == 'unentered':
        combat.entity_positions[target.id]['x'] = 1
    elif change == 'unregistered':
        combat.grid_data.pop('_authored_fall_cells')
    elif change == 'legacy_xy':
        expected.pop('z')
        combat.entity_positions[target.id] = expected
    else:
        expected['z'] = 5
        combat.entity_positions[target.id] = expected
    assert falls.capture_fall(combat, target_id=target.id, position=expected) is None


async def test_offer_uses_the_forced_parent_and_keeps_the_event_private(monkeypatch):
    from services import character_control_service, spell_component_service
    from services.character_roster import CharacterRoster

    session, combat, caster, target = authored_battle()
    event = falls.capture_fall(combat, target_id=target.id, position=combat.entity_positions[target.id])
    monkeypatch.setattr(CharacterRoster, 'party', AsyncMock(return_value=[caster]))
    monkeypatch.setattr(character_control_service, 'character_operator', AsyncMock(return_value='owner'))
    monkeypatch.setattr(spell_component_service, 'session_component_others', AsyncMock(return_value=[]))
    db = SimpleNamespace(get=AsyncMock(return_value=target))
    parent = {'active_aftermath_owner_id': 'attacker', 'pending_attack_id': 'source-attack'}

    no_offer = await falls.offer_fall_reaction(db, session, combat, event, target, parent=parent, declined=[caster.id])
    assert no_offer is None and not combat.turn_states
    offer = await falls.offer_fall_reaction(db, session, combat, event, target, parent=parent)
    assert offer['active_aftermath_owner_id'] == 'attacker' and offer['pending_attack_id'] == 'source-attack'
    assert offer['reactor_character_id'] == caster.id and offer['target_id'] == target.id
    assert offer['options'][0]['type'] == 'feather_fall' and caster.spell_slots == {'1st': 2}
    assert falls.PRIVATE not in offer and 'movement_owner_id' not in offer
    saved = combat.turn_states[caster.id]['pending_attack_reaction']
    assert saved[falls.PRIVATE] == {'event': event, 'declined': []}
    assert saved[falls.PRIVATE]['event'] is not event
    assert await falls.project_fall_prompt(db, session, combat, caster, saved) == offer


async def test_land_passes_real_damage_and_final_height_to_the_original_push(monkeypatch):
    from services import combat_hazard_concentration_service, combat_hazard_service

    session, combat, _, target = authored_battle()
    event = falls.capture_fall(combat, target_id=target.id, position=combat.entity_positions[target.id])
    dice = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    check = AsyncMock(return_value=None)
    monkeypatch.setattr(combat_hazard_service, 'roll_dice', dice)
    monkeypatch.setattr(combat_hazard_concentration_service, 'do_concentration_check', check)
    parent = {'source': 'pushing', 'owner_id': 'attacker', 'pending_attack_id': 'source-attack',
        'cursor': 0, 'position': deepcopy(event['position'])}
    result, prompt = await falls.land_fall(None, session, combat, target, event, continuation=parent)

    assert prompt is None and result['trigger'] == 'fall_damage'
    assert result['final_damage'] == 7 and target.hp_current == 23 and 'prone' in target.conditions
    assert combat.entity_positions[target.id] == {'x': 2, 'y': 1, 'z': 0}
    assert parent['position']['z'] == 20
    dice.assert_called_once_with('2d6')
    assert check.await_args.args == (target, 7, session.id)
    saved = check.await_args.kwargs['continuation']
    assert {key: saved[key] for key in ('source', 'owner_id', 'pending_attack_id', 'cursor')} == {
        'source': 'pushing', 'owner_id': 'attacker', 'pending_attack_id': 'source-attack', 'cursor': 0}
    assert saved['position'] == combat.entity_positions[target.id]
    assert 'hazard_receipts' not in saved
