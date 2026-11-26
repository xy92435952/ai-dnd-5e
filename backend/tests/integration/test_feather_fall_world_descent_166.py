"""A real Mending action advances saved Feather Fall heights exactly six seconds."""
from copy import deepcopy

import pytest

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_feather_fall_group_166 import authored_group, public_only  # noqa: F401
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration


async def test_world_action_lands_short_fall_and_advances_long_fall_without_replay_motion(
        client, db_session, authored_group):
    session, caster, short, long, headers, url, root, queues, rolls, dm = authored_group
    equip(caster)
    caster.equipment = {**caster.equipment, 'gear': [*caster.equipment['gear'], 'Small Feather']}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    state = read_gameplay_state(session)
    state.world.physical_scene.positions[caster.id].z = 75.0
    state.world.physical_scene.positions[short.id].z = 20.0
    state.world.physical_scene.positions[long.id].z = 130.0
    write_gameplay_state(session, state)
    await db_session.commit()
    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    prompt = started.json()['exploration_reaction_prompt']
    choice = {'prompt_id': prompt['id'], 'character_id': caster.id,
        'reaction_type': 'feather_fall', 'target_ids': [short.id, long.id]}
    paid = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert paid.status_code == 200, paid.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    before_tick, slots, before_rolls = world_tick(session), deepcopy(caster.spell_slots), list(rolls)
    state = read_gameplay_state(session)
    assert state.world.physical_scene.positions[short.id].z == 20
    assert state.world.physical_scene.positions[long.id].z == 130
    initial = await client.get(url, headers=headers)
    assert initial.status_code == 200, initial.text
    public_only(initial.json())
    views = {row['character_id']: row for row in initial.json()['game_state']['feather_fall_descents']}
    assert views[short.id]['remaining_feet'] == 20 and views[long.id]['remaining_feet'] == 130
    request, progressed = await start_mending(client, session, caster, headers)
    assert progressed['credited_rounds'] == 1
    await db_session.refresh(session)
    assert world_tick(session) == before_tick + 1
    state = read_gameplay_state(session)
    assert state.world.physical_scene.positions[short.id].z == 0
    assert state.world.physical_scene.positions[long.id].z == 70
    current = await client.get(url, headers=headers)
    assert current.status_code == 200, current.text
    public_only(current.json())
    views = {row['character_id']: row for row in current.json()['game_state']['feather_fall_descents']}
    assert views[short.id]['status'] == 'landed' and not views[short.id]['protected']
    assert views[long.id]['status'] == 'descending' and views[long.id]['protected']
    assert views[long.id]['remaining_feet'] == 70 and views[long.id]['remaining_rounds'] == 9
    before = deepcopy(session.game_state)
    replay = await client.post(url + '/casting/start', headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == progressed
    original = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert original.status_code == 200 and original.json() == paid.json()
    await db_session.refresh(session)
    await db_session.refresh(caster)
    await db_session.refresh(short)
    await db_session.refresh(long)
    assert session.game_state == before and caster.spell_slots == slots
    assert short.hp_current == long.hp_current == 30 and rolls == before_rolls
    assert not any(queues.values())
    dm.assert_awaited_once()
