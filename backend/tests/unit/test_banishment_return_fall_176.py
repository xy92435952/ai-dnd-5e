"""The original arrival event owns its one recorded battlefield fall."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import HTTPException
import pytest

from models import Character, CombatState, Session
from services.combat_banishment_return_event_service import capture_return_events
from services.combat_banishment_return_hazard_service import begin_return_hazards, event_for, return_hazard_results
from services.combat_banishment_service import LEDGER_KEY


def returned(z=20, *, actual_z=None):
    target = Character(id='ward', session_id='session', name='Ward', race='Human', char_class='Fighter',
        level=7, hp_current=33, derived={'hp_max': 33}, conditions=[], condition_durations={}, class_resources={})
    point = {'x': 3, 'y': 2, 'z': z}
    session = Session(id='session', game_state={}, combat_active=True)
    combat = CombatState(id='combat', session_id='session', round_number=2, current_turn_index=0,
        turn_order=[{'character_id': 'caster'}, {'character_id': 'ward'}], turn_states={},
        entity_positions={'caster': {'x': 2, 'y': 2}, 'ward': {**point, 'z': z if actual_z is None else actual_z}},
        grid_data={'3_2': {'terrain': 'drop', 'label': 'Ledge'}, '_authored_fall_cells': {
            '3_2': {'terrain': 'drop', 'label': 'Ledge', 'fall_from_z_ft': 20, 'landing_z_ft': 0}}})
    record = {'status': 'returned', 'returned_position': point}
    ledger = {'casts': {'spell': {'targets': {'ward': record}}}}
    capture_return_events(combat, session=session, ledger=ledger, actors={'ward': target},
        returned=[('spell', 'ward')])
    combat.grid_data = {**combat.grid_data, LEDGER_KEY: ledger}
    db = SimpleNamespace(get=AsyncMock(return_value=target), add=Mock())
    return db, session, combat, target, record['return_event']


@pytest.mark.parametrize(('z', 'actual_z', 'captured'), [(20, None, True), (30, None, False), (20, 0, False)])
def test_return_capture_requires_live_authored_entry_height(z, actual_z, captured):
    _, _, combat, _, event = returned(z, actual_z=actual_z)
    assert bool(event.get('fall')) is captured
    assert event['status'] == ('queued' if captured else 'complete')
    if captured:
        assert event['fall']['position'] == combat.entity_positions['ward']
        assert event['fall']['landing_z_ft'] == 0
        assert event['fall']['turn_token'] == '2:0:caster'
        assert event['hazard'] is None


@pytest.mark.asyncio
async def test_return_lands_once_and_preserves_original_placement(monkeypatch):
    db, session, combat, target, event = returned()
    assert event.get('fall'), 'must queue the original authored arrival'
    offer = AsyncMock(return_value=None)
    damage = Mock(return_value={'total': 7, 'rolls': [3, 4]})
    monkeypatch.setattr('services.combat_banishment_return_fall_service.offer_fall_reaction', offer)
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', damage)
    kwargs = dict(session=session, combat=combat, owner_id='caster',
        after={'kind': 'banishment_command', 'command_id': 'original-end'})

    assert await begin_return_hazards(db, **kwargs) is None
    assert target.hp_current == 26 and 'prone' in target.conditions
    assert combat.entity_positions['ward'] == {'x': 3, 'y': 2, 'z': 0}
    saved = event_for(combat, event['id'])
    assert saved['position'] == {'x': 3, 'y': 2, 'z': 20}
    assert saved['status'] == 'complete'
    summary, = return_hazard_results(combat)
    assert summary['trigger'] == 'fall_damage' and summary['final_damage'] == 7
    assert summary['fall_distance_ft'] == 20 and summary['position'] == combat.entity_positions['ward']
    before = deepcopy(combat.grid_data)
    assert await begin_return_hazards(db, **kwargs) is None
    assert combat.grid_data == before
    damage.assert_called_once_with('2d6')
    offer.assert_awaited_once()
    db.add.assert_called_once()


@pytest.mark.asyncio
async def test_return_claim_changes_execution_turn_without_refreshing_fall_geometry(monkeypatch):
    db, session, combat, _, event = returned()
    assert event.get('fall'), 'must queue the original authored arrival'
    combat.current_turn_index = 1
    from services.combat_banishment_return_command_service import claim_unstarted_returns
    claim_unstarted_returns(combat)
    offer = AsyncMock(return_value=None)
    monkeypatch.setattr('services.combat_banishment_return_fall_service.offer_fall_reaction', offer)
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', Mock(return_value={'total': 5, 'rolls': [2, 3]}))
    assert await begin_return_hazards(db, session=session, combat=combat, owner_id='ward',
        after={'kind': 'banishment_command', 'command_id': 'recovered-end'}) is None
    saved = event_for(combat, event['id'])
    assert saved['at_turn'] == event['at_turn']
    assert saved['fall'] == {**event['fall'], 'turn_token': '2:1:ward'}
    assert return_hazard_results(combat)[0]['final_damage'] == 5


def test_return_fall_choice_rejects_a_changed_board_before_payment():
    _, _, combat, _, event = returned()
    assert event.get('fall'), 'must queue the original authored arrival'
    from services.combat_banishment_return_fall_service import validate_return_fall
    event.update(fall_wait='choice', fall_after={'kind': 'banishment_command'})
    req = SimpleNamespace(combat_id='combat', character_id='caster', target_id='ward',
        pending_reaction_id='choice', reaction_type='feather_fall', pending_spell_id=None)
    pending = {'trigger': 'fall_damage', 'reactor_character_id': 'caster', 'return_fall_event_id': event['id'],
        'pending_reaction_id': 'choice', '_combat_fall_event': {'event': deepcopy(event['fall']), 'declined': []}}
    assert validate_return_fall(combat, req, pending) == (event['fall'], event)

    combat.entity_positions = {**combat.entity_positions, 'ward': {'x': 3, 'y': 2, 'z': 15}}
    with pytest.raises(HTTPException) as failure:
        validate_return_fall(combat, req, pending)
    assert failure.value.status_code == 409


@pytest.mark.asyncio
async def test_cancelled_payment_retires_only_its_original_waiting_return():
    db, session, combat, target, event = returned()
    assert event.get('fall'), 'must queue the original authored arrival'
    from services.combat_banishment_return_fall_service import cancel_waiting_return_fall
    event['fall_wait'] = 'original-paid-spell'
    kwargs = {'return_event_id': event['id'], 'fall': deepcopy(event['fall'])}
    before = deepcopy(combat.grid_data)
    cancelled = await cancel_waiting_return_fall(db, session, combat, wait_id='unrelated-paid-spell', **kwargs)
    assert cancelled is None and combat.grid_data == before

    cancelled = await cancel_waiting_return_fall(db, session, combat, wait_id='original-paid-spell', **kwargs)
    saved = event_for(combat, event['id'])
    assert cancelled['cancelled'] and cancelled['final_damage'] == 0
    assert saved['status'] == 'complete' and 'fall_wait' not in saved
    assert target.hp_current == 33 and combat.entity_positions['ward'] == event['position']
    db.add.assert_called_once()
