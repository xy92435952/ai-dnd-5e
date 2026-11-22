from copy import deepcopy
from unittest.mock import Mock

import pytest

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from tests.integration.test_arcane_charge_indomitable import charge_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401
from tests.integration.test_indomitable_hazards import choice

pytestmark = pytest.mark.integration


async def test_charge_absorption_needs_the_original_feature_receipt(
        client, db_session, charge_battle, combat_server_dice, monkeypatch):
    session, hero, combat, headers, url, command = charge_battle
    hero.known_spells, hero.spell_slots = ['Absorb Elements'], {'1st': 1, '3rd': 1}
    combat.grid_data = {'8_5': {'type': 'hazard', 'label': 'Fire jet',
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()
    combat_server_dice(d20=[], damage=[6])

    first = await client.post(url + '/class-feature', headers=headers, json=command)
    assert first.status_code == 200, first.text
    waiting = first.json()
    assert waiting['pending_damage'] and waiting['pending_defense'] and not waiting['pending_save']
    prompt = waiting['reaction_prompt']
    assert prompt['trigger'] == 'hazard_absorb'
    assert 'pending_attack_reaction' not in waiting['turn_state']
    assert 'pending_attack_reaction' not in waiting['special_action']['turn_state']
    await db_session.refresh(session)
    await db_session.refresh(combat)
    saved_turn = deepcopy(combat.turn_states)
    state = read_gameplay_state(session)
    record_key = f"feature:{command['request_id']}"
    record = state.adjudication.combat_commands.pop(record_key)
    write_gameplay_state(session, state)
    await db_session.commit()

    no_roll = Mock(side_effect=AssertionError('the saved contact must not reroll'))
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', no_roll)
    request = choice(hero, combat, prompt, 'absorb_elements', target_id=hero.id, spell_slot_level=3)
    rejected = await client.post(url + '/reaction', headers=headers, json=request)
    assert rejected.status_code == 409, rejected.text
    for item in (session, hero, combat):
        await db_session.refresh(item)
    assert hero.hp_current == 60 and hero.spell_slots == {'1st': 1, '3rd': 1}
    assert combat.turn_states == saved_turn
    state = read_gameplay_state(session)
    state.adjudication.combat_commands[record_key] = record
    write_gameplay_state(session, state)
    await db_session.commit()

    done = await client.post(url + '/reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    parent = (await client.post(url + '/class-feature', headers=headers, json=command)).json()
    assert not parent['pending_save'] and not parent['pending_damage'] and not parent['pending_defense']
    assert parent['special_action']['hazard_result']['final_damage'] == 3
    assert parent['turn_state']['movement_used'] == 3 and parent['hp_current'] == 57
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == done.json()
    no_roll.assert_not_called()
