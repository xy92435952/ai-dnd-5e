from unittest.mock import Mock

import pytest

from tests.integration.test_indomitable_hazards import choice
from tests.integration.test_jump_landing_indomitable import landing_battle, land  # noqa: F401
from tests.integration.test_movement_incoming_reactions import incoming_battle  # noqa: F401

pytestmark = pytest.mark.integration


async def test_interrupted_jump_absorption_resumes_the_original_ground_contact(
        client, db_session, landing_battle, combat_server_dice, monkeypatch):
    _, hero, combat, headers, url, command = landing_battle
    hero.subclass = 'Eldritch Knight'
    hero.known_spells, hero.spell_slots = ['Shield', 'Absorb Elements'], {'1st': 1, '3rd': 1}
    hero.concentration = None
    combat.grid_data = {'6_5': {'type': 'hazard', 'label': 'Landing fire',
        'damage_dice': '1d6', 'damage_type': 'fire'}}
    await db_session.commit()

    defense, waiting = await land(client, landing_battle, combat_server_dice)
    prompt = waiting['reaction_prompt']
    assert waiting['pending_movement'] and not waiting['pending_save']
    assert prompt['trigger'] == 'hazard_absorb' and prompt['damage_without_reaction'] == 5
    await db_session.refresh(hero)
    hp_after_attack = hero.hp_current
    jump = waiting['movement_result']['movement']['jump']
    assert jump['interrupted'] and jump['actual_landing'] == {'x': 6, 'y': 5}
    assert hero.spell_slots == {'1st': 1, '3rd': 1}

    reroll = Mock(side_effect=AssertionError('original landing damage must not reroll'))
    monkeypatch.setattr('services.combat_hazard_service.roll_dice', reroll)
    request = {**choice(hero, combat, prompt, 'absorb_elements'), 'spell_slot_level': 3}
    resolved = await client.post(url + '/reaction', headers=headers, json=request)
    assert resolved.status_code == 200, resolved.text
    final = resolved.json()['movement_result']
    assert not final['pending_movement'] and not final['pending_save']
    assert final['movement']['jump'] == jump and final['movement_used'] == 5
    assert len(final['hazard_results']) == 1
    assert final['hazard_result']['rolled_damage'] == 5
    assert final['hazard_result']['final_damage'] == 2
    await db_session.refresh(hero)
    assert hero.hp_current == hp_after_attack - 2 and hero.spell_slots == {'1st': 1, '3rd': 0}
    assert (await client.post(url + '/reaction', headers=headers, json=request)).json() == resolved.json()
    assert (await client.post(url + '/reaction', headers=headers, json=defense)).json()['movement_result'] == final
    assert (await client.post(url + '/move', headers=headers, json=command)).json() == final
    reroll.assert_not_called()
