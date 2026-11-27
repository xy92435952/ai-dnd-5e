"""The same trusted authored fall must respect range and descent with either target syntax."""
import json

import pytest

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_feather_fall_group_166 import authored_group, snapshot  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip
from tests.integration.test_mending_targets import scene


@pytest.mark.integration
@pytest.mark.parametrize('shape', ['single-target-id', 'one-target-array'])
@pytest.mark.parametrize('geometry', ['65-feet', 'blocked', '60-feet', 'missing-landing', 'wrong-scene'])
async def test_one_authored_exploration_fall_has_same_geometry_for_both_target_syntaxes(
        client, db_session, authored_group, shape, geometry):
    session, caster, target, witness, headers, url, root, _, rolls, dm = authored_group
    equip(caster)
    caster.equipment = {**caster.equipment, 'gear': [*caster.equipment['gear'], 'Small Feather']}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    destination_x = {'65-feet': 18, 'blocked': 11}.get(geometry, 17)
    scene(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': 20},
        target.id: {'x': destination_x, 'y': 5, 'z': 20}, witness.id: {'x': 8, 'y': 8, 'z': 0}})
    if geometry == 'blocked':
        state = read_gameplay_state(session)
        state.world.physical_scene.grid_data = {'8_5': 'wall'}
        write_gameplay_state(session, state)
    if geometry == 'wrong-scene':
        state = read_gameplay_state(session)
        state.world.physical_scene.scene = f'{session.current_scene}-previous'
        write_gameplay_state(session, state)
    reply = json.loads(dm.return_value['result'])
    proposal, = reply['state_delta']['trap_triggers']
    assert proposal['target_id'] == target.id and proposal['trap']['landing_z_ft'] == 0
    proposal.pop('target_character_ids')
    if geometry == 'missing-landing':
        proposal['trap'].pop('landing_z_ft')
    if shape == 'one-target-array':
        proposal['target_character_ids'] = [target.id]
    dm.return_value = {**dm.return_value, 'result': json.dumps(reply)}
    await db_session.commit()

    starting_slots = caster.spell_slots['1st']
    started = await client.post('/game/action', headers=headers, json=root)
    legacy_geometry = geometry in {'missing-landing', 'wrong-scene'}
    if legacy_geometry and shape == 'one-target-array':
        assert started.status_code == 409, started.text
        await snapshot(db_session, session, [caster, target])
        assert target.hp_current == 30 and caster.spell_slots['1st'] == starting_slots and rolls == []
        return
    assert started.status_code == 200, started.text
    prompt = started.json()['exploration_reaction_prompt']
    frozen = list(rolls)
    assert frozen == [(20, 1), (6, 3), (6, 3)]
    await snapshot(db_session, session, [caster, target])
    if geometry in {'65-feet', 'blocked'}:
        assert not prompt, ('Authored single fall offered Feather Fall outside legal geometry', geometry,
            destination_x, prompt and prompt['reactor_character_id'], target.hp_current, caster.spell_slots)
        assert target.hp_current == 24 and caster.spell_slots['1st'] == starting_slots
        assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 0
        again = await client.post('/game/action', headers=headers, json=root)
        assert again.status_code == 200 and again.json() == started.json()
        assert rolls == frozen
        return

    assert prompt['reactor_character_id'] == caster.id and target.hp_current == 30
    choice = {'character_id': caster.id, 'prompt_id': prompt['id'], 'reaction_type': 'feather_fall'}
    if shape == 'one-target-array':
        choice['target_ids'] = [target.id]
    selected = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert selected.status_code == 200, selected.text
    await snapshot(db_session, session, [caster, target])
    assert target.hp_current == 30 and caster.spell_slots['1st'] == starting_slots - 1
    before_tick = world_tick(session)
    role_view = await client.get(url, headers=headers)
    assert role_view.status_code == 200, role_view.text
    descent = next((row for row in role_view.json()['game_state'].get('feather_fall_descents', [])
                    if row['character_id'] == target.id), None)
    if legacy_geometry:
        assert descent is None and rolls == frozen
        reread = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
        assert reread.status_code == 200 and reread.json() == selected.json()
        return
    assert descent and descent['current_z'] == 20 and descent['remaining_rounds'] == 10, (
        'Authored single fall spent Feather Fall but failed to register protected descent',
        shape, read_gameplay_state(session).world.physical_scene.positions[target.id].model_dump(), caster.spell_slots)
    _, progressed = await start_mending(client, session, caster, headers)
    assert progressed['credited_rounds'] == 1
    terminal = await snapshot(db_session, session, [caster, target])
    position = read_gameplay_state(session).world.physical_scene.positions[target.id]
    assert position.z == 0 and world_tick(session) == before_tick + 1
    assert target.hp_current == 30 and 'prone' not in target.conditions
    reread = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert reread.status_code == 200 and reread.json() == selected.json()
    assert await snapshot(db_session, session, [caster, target]) == terminal
    assert rolls == frozen
    dm.assert_awaited_once()
