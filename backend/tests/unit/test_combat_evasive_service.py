import asyncio
from types import SimpleNamespace

import pytest

from api.combat.schemas import MoveRequest, ReactionRequest
from services.combat_evasive_service import _windows, evasive_ac_bonus, movement_scope, move_command_payload
from services.combat_reaction_command_service import reaction_command_payload


def test_omitted_evasive_option_keeps_legacy_receipt_payload():
    move = MoveRequest(entity_id='hero', to_x=2, to_y=3)
    assert move_command_payload(move) == {'request_id': None, 'combat_id': None, 'entity_id': 'hero',
        'to_x': 2, 'to_y': 3, 'expected_turn_token': None}
    reaction = ReactionRequest(character_id='hero', reaction_type='decline', combat_id='battle', pending_reaction_id='event')
    assert 'evasive_footwork' not in reaction_command_payload(reaction)


@pytest.mark.asyncio
async def test_ac_windows_are_task_local_and_clear_on_exception():
    actor = SimpleNamespace(id='same-id')
    barrier = asyncio.Event()
    count = 0
    @movement_scope
    async def run(value):
        nonlocal count
        _windows.set({actor.id: value})
        count += 1
        if count == 2: barrier.set()
        await barrier.wait()
        await asyncio.sleep(0)
        assert evasive_ac_bonus(actor) == value
        raise RuntimeError('movement interrupted')
    results = await asyncio.gather(run(3), run(7), return_exceptions=True)
    assert all(isinstance(result, RuntimeError) for result in results)
    assert evasive_ac_bonus(actor) == 0
