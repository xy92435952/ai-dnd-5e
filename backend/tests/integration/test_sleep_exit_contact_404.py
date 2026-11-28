"""The live combat exit hands its final, scoped positions to exploration Wake."""
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from schemas.gameplay import WorldEntity, WorldEvent, WorldPatch
from schemas.physical_damage import PhysicalScene
from services.gameplay_domain import invalidate_physical_scene, read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_exploration_approach import intent, post as approach, view
from tests.integration.test_sleep_equipment import sleep_targets, spell_battle  # noqa: F401
from tests.integration.test_slow_ai_spell_delay import post, turn

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('variant', [
    'mapped', 'authored_wall', 'legacy', 'changed_scene', 'invalidated', 'unmapped', 'hazard',
    'different_map', 'final_departure',
])
async def test_combat_sleep_and_final_positions_handoff(
        client, db_session, sleep_targets, combat_server_dice, monkeypatch, variant):
    session, caster, combat, headers, cast_body, ward = sleep_targets
    url = f'/game/combat/{session.id}'
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'room'},
        'enemies': [{**actor, 'source_monster_id': identity}
            for actor, identity in zip(session.game_state['enemies'], ['sentry', 'skeleton'])]}
    combat.entity_positions = {**combat.entity_positions, caster.id: {'x': 3, 'y': 5}}
    combat.grid_data = {'3_4': {'terrain': 'wall', 'label': 'West wall'}}
    state = read_gameplay_state(session)
    for identity, name in [('sentry', 'Goblin'), ('skeleton', 'Skeleton')]:
        if variant != 'unmapped' or identity != 'sentry':
            state.world.entities[identity] = WorldEntity(id=identity, name=name, kind='npc',
                location_id='room', state={'hostile': False})
    if variant in {'authored_wall', 'different_map'}:
        state.world.physical_scene = PhysicalScene(scene=session.current_scene, location_id='room',
            plane='material', width=20, height=12,
            positions={caster.id: {'x': 1, 'y': 1}, 'sentry': {'x': 6, 'y': 5}},
            grid_data={'3_4' if variant == 'authored_wall' else '4_4': 'wall'})
    if variant == 'final_departure':
        state.world.entities['urn'] = WorldEntity(id='urn', name='Urn', kind='object', location_id='room')
        state.world.events['departure'] = WorldEvent(id='departure', due_minute=0, description='The urn leaves.',
            effects=WorldPatch(entities=[WorldEntity(id='urn', name='Urn', kind='object', location_id='elsewhere')]))
    write_gameplay_state(session, state)
    if variant != 'legacy':
        enter_combat_clock(session, combat)
    await db_session.commit()

    moved = await post(client, url, headers, 'move',
        {**turn(combat), 'entity_id': caster.id, 'to_x': 5, 'to_y': 5, 'request_id': str(uuid4())})
    assert not moved.get('pending_movement')
    await db_session.refresh(combat)
    assert combat.entity_positions[caster.id] == {'x': 5, 'y': 5}

    monkeypatch.setattr('api.combat.spell_rolls.narrate_action', AsyncMock(return_value=None))
    combat_server_dice(d20=[20], damage=[2])
    cast = await post(client, url, headers, 'spell', {**cast_body, 'spell_name': 'Sleep', 'aoe_center': '6_5'})
    assert cast['dice_detail']['sleep_pool'] == 10
    await db_session.refresh(session)
    await db_session.refresh(combat)
    if variant == 'changed_scene':
        session.current_scene = 'Another room'
    if variant == 'invalidated':
        invalidate_physical_scene(session)
    if variant == 'hazard':
        combat.grid_data = {**combat.grid_data, '0_0': {'terrain': 'hazard', 'damage_dice': '1d6'}}
    await db_session.commit()

    end = {'combat_id': combat.id, 'request_id': str(uuid4())}
    closed = await post(client, url, headers, 'end', end)
    assert closed['combat_over']
    assert await post(client, url, headers, 'end', end) == closed
    await db_session.refresh(session)
    await db_session.refresh(ward)
    assert not session.combat_active and world_tick(session) == 1
    assert ward.condition_durations['unconscious'] == session.game_state['enemies'][0]['condition_durations']['unconscious'] == 9
    scene = read_gameplay_state(session).world.physical_scene
    setup = session, caster, headers
    if variant not in {'mapped', 'authored_wall'}:
        if variant == 'final_departure':
            assert read_gameplay_state(session).world.entities['urn'].location_id == 'elsewhere'
        assert scene is None
        assert not (await view(client, setup))['available']
        return

    assert scene.positions[caster.id].model_dump() == {'x': 5, 'y': 5, 'z': 0}
    assert scene.positions['sentry'].model_dump() == {'x': 6, 'y': 5, 'z': 0}
    assert scene.grid_data == {'3_4': 'wall'}
    candidates = (await view(client, setup))['targets']
    assert {row['target']['id'] for row in candidates
        if row['is_magically_asleep'] and row['within_touch']} == {ward.id, 'sentry'}
    target = {'kind': 'character', 'id': ward.id} if variant == 'mapped' else {'kind': 'world', 'id': 'sentry'}
    command = {**await intent(client, setup), 'operation': 'wake', 'target': target}
    woken = await approach(client, setup, command)
    assert woken['status'] == 'woken' and woken['elapsed_seconds'] == 6
    assert await approach(client, setup, command) == woken
    assert await post(client, url, headers, 'end', end) == closed
    await db_session.refresh(ward)
    await db_session.refresh(session)
    await db_session.refresh(caster)
    conditions = ward.conditions if target['kind'] == 'character' else session.game_state['enemies'][0]['conditions']
    assert conditions == ['prone']
    assert world_tick(session) == 2 and caster.spell_slots == {'1st': 2}
    assert read_gameplay_state(session).world.physical_scene == scene
