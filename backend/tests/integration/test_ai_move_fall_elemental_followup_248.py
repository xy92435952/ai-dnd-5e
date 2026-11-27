"""An ordinary AI fall can precede a distinct hazard on the same paid drag step."""
from collections import deque
from copy import deepcopy

import pytest

from models import Module
from services.game_combat_setup_service import _authored_battlefield
from services.combat_movement_frame_service import movement_frame
from tests.integration.test_ai_move_feather_fall_248 import set_ai_carrier
from tests.integration.test_hazard_absorb_native_156 import absorb_choice
from tests.integration.test_hazard_absorb_return_158 import allow_absorb
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, upload_env  # noqa: F401
from tests.integration.test_reaction_move_group_feather_payment_245 import enable_counter_chain
from tests.integration.test_reaction_move_simultaneous_feather_fall_245 import fall_choice
from tests.integration.test_voluntary_drag_feather_fall_247 import native, prepare_voluntary_drag, read_fall


@pytest.mark.integration
@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_carrier_fall_then_passenger_fire_with_two_counterspell_observers(
        client, db_session, authored_reaction_drop, monkeypatch):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, _, queues, rolls = battle
    await prepare_voluntary_drag(db_session, battle, 'passenger')
    module = await db_session.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    cells = parsed['scenes'][0]['battlefield']['cells']
    edge = next(cell for cell in cells if (cell['x'], cell['y']) == (4, 7))
    edge.update(y=6, label='Carrier authored edge')
    cells.append({'x': 4, 'y': 7, 'terrain': 'hazard', 'label': 'Passenger authored fire',
        'damage_type': 'fire', 'damage_dice': '1d4'})
    module.parsed_content = parsed
    combat.grid_data = {**{k:v for k, v in combat.grid_data.items() if k not in {
        '_authored_fall_cells', '4_6', '4_7'}}, **_authored_battlefield(module, session.game_state)}
    assert set(combat.grid_data['_authored_fall_cells']) == {'4_6'}
    await allow_absorb(db_session, passenger)
    actor_id, request, plan = await set_ai_carrier(db_session, battle, monkeypatch, 'disengage')
    guard, helper = await enable_counter_chain(db_session, session, combat, hero, caster)
    caster.known_spells = caster.prepared_spells = ['Feather Fall', 'Counterspell']
    caster.spell_slots = {'1st': 2, '3rd': 1}
    combat.entity_positions = {**combat.entity_positions, guard: {'x': 8, 'y': 5, 'z': 20}}
    combat.turn_states = {**combat.turn_states, guard: {**combat.turn_states[guard], 'reaction_used': False}}
    await db_session.commit()
    queues[6].extend([3, 4])
    queues[4] = deque([2])
    before = list(rolls)
    path = f'/game/combat/{session.id}'
    initial = await native(client, path, '/ai-turn', host, request)
    assert initial['pending_movement']
    _, fall = await read_fall(client, path, host, caster, carrier)
    decline = {**fall_choice(caster, combat, fall), 'reaction_type': 'decline'}
    next_contact = await native(client, path, '/reaction', host, decline)
    assert next_contact['pending_movement']
    hazard = next_contact['reaction_prompt']
    assert hazard['trigger'] == 'hazard_absorb' and hazard['reactor_character_id'] == passenger.id
    assert rolls == before + [(6, 3), (6, 4), (4, 2)]

    paid = await native(client, path, '/reaction', host, absorb_choice(passenger, combat, hazard))
    current = paid['reaction_prompt']
    assert paid['pending_counterspell'] and current['caster_id'] == guard
    assert (await native(client, path, '/ai-turn', host, request))['reaction_prompt']['pending_reaction_id'] == current['pending_reaction_id']
    choice = {'character_id': current['reactor_character_id'], 'combat_id': combat.id,
        'target_id': current['caster_id'], 'pending_reaction_id': current['pending_reaction_id'],
        'reaction_type': 'decline'}
    declined = await native(client, path, '/reaction', host, choice)
    next_observer = declined['reaction_prompt']
    assert next_observer['reactor_character_id'] != current['reactor_character_id']
    assert {next_observer['reactor_character_id'], current['reactor_character_id']} == {helper.id, caster.id}
    assert (await native(client, path, '/ai-turn', host, request))['reaction_prompt']['pending_reaction_id'] == next_observer['pending_reaction_id']

    answer = {**choice, 'character_id': next_observer['reactor_character_id'],
        'pending_reaction_id': next_observer['pending_reaction_id']}
    settled = await native(client, path, '/reaction', host, answer)
    assert not settled['pending_movement'] and not settled['pending_counterspell']
    burn = settled['reaction_effect']['hazard']
    assert burn['rolled_damage'] == burn['final_damage'] == 2
    assert burn['absorb_elements']['counterspelled']
    assert await native(client, path, '/reaction', host, answer) == settled
    terminal = await native(client, path, '/ai-turn', host, request)
    assert terminal['movement_stop']['reason'] == 'fall' and not terminal['pending_movement']
    assert terminal['entity_positions'][actor_id] == {'x': 4, 'y': 6, 'z': 0}
    assert terminal['entity_positions'][passenger.id] == {'x': 4, 'y': 7, 'z': 20}
    assert await native(client, path, '/ai-turn', host, request) == terminal
    terminal_child = await native(client, path, '/reaction', host, answer)
    assert terminal_child['reaction_effect'] == settled['reaction_effect']
    assert await native(client, path, '/reaction', host, answer) == terminal_child
    for row in (combat, carrier, passenger, helper, session):
        await db_session.refresh(row)
    assert not movement_frame(combat, actor_id, 0)
    assert combat.turn_states[actor_id]['movement_used'] == 2
    assert carrier.hp_current == 23 and passenger.hp_current == 28
    assert passenger.spell_slots == {'1st': 2, '3rd': 0}
    assert helper.spell_slots == {'3rd': 1}
    assert session.game_state['enemies'][0]['spell_slots'] == {'3rd': 0}
    assert rolls == before + [(6, 3), (6, 4), (4, 2)] and not any(queues.values())
    plan.assert_awaited_once()
