from copy import deepcopy

import pytest

from tests.integration.test_arcane_charge_indomitable import charge_battle  # noqa: F401
from tests.integration.test_fighter_advanced_endpoints import fighter_battle  # noqa: F401


pytestmark = pytest.mark.integration


async def test_charge_to_a_regular_tile_keeps_the_current_layer(client, db_session, charge_battle):
    _, hero, combat, headers, url, command = charge_battle
    positions = deepcopy(combat.entity_positions)
    positions[hero.id]['z'] = 20
    combat.entity_positions = positions
    await db_session.commit()
    command['destination'] = '5_6'

    taken = await client.post(url + '/class-feature', headers=headers, json=command)
    assert taken.status_code == 200, taken.text
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.entity_positions[hero.id] == {'x': 5, 'y': 6, 'z': 20}
    assert taken.json()['special_action']['teleport']['to'] == combat.entity_positions[hero.id]
    assert hero.hp_current == 60 and combat.turn_states[hero.id]['movement_used'] == 3

    replay = await client.post(url + '/class-feature', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == taken.json()


async def test_charge_rejects_an_out_of_range_authored_layer(client, db_session, charge_battle):
    _, hero, combat, headers, url, command = charge_battle
    point = {'x': 5, 'y': 5, 'z': 20}
    combat.entity_positions = {**combat.entity_positions, hero.id: point}
    combat.grid_data = {
        '8_5': {'terrain': 'drop', 'label': 'Broken ledge'},
        '_authored_fall_cells': {'8_5': {'terrain': 'drop', 'label': 'Broken ledge',
            'fall_from_z_ft': 50.25, 'landing_z_ft': 30}},
    }
    await db_session.commit()
    states = deepcopy(combat.turn_states)
    resources = deepcopy(hero.class_resources)

    denied = await client.post(url + '/class-feature', headers=headers, json=command)
    assert denied.status_code == 400, denied.text
    assert '30 尺' in denied.json()['detail']
    await db_session.refresh(combat)
    await db_session.refresh(hero)
    assert combat.entity_positions[hero.id] == point
    assert combat.turn_states == states and hero.class_resources == resources
