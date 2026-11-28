"""A failed disarm starts the original positioned fall before landing damage."""

import json

import pytest

from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from tests.integration.test_feather_fall_group_166 import authored_group, snapshot  # noqa: F401
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip
from tests.integration.test_mending_targets import scene


@pytest.mark.integration
@pytest.mark.parametrize('outcome', ['near-failure', 'distant-failure', 'success'])
async def test_positioned_fall_after_failed_exploration_disarm(client, db_session, authored_group, outcome):
    session, caster, target, witness, headers, url, root, queues, rolls, dm = authored_group
    equip(caster)
    caster.equipment = {**caster.equipment, 'gear': [*caster.equipment['gear'], 'Small Feather']}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    destination = 18 if outcome == 'distant-failure' else 9
    scene(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': 20},
        target.id: {'x': destination, 'y': 5, 'z': 20}, witness.id: {'x': 8, 'y': 8, 'z': 0}})

    reply = json.loads(dm.return_value['result'])
    trigger, = reply['state_delta']['trap_triggers']
    trap = {**trigger['trap'], 'disarm_dc': 15, 'trigger_on_failed_disarm': True}
    reply['state_delta'] = {'trap_disarms': [{'actor_id': target.id, 'trap': trap}]}
    dm.return_value = {**dm.return_value, 'result': json.dumps(reply)}
    root['action_text'] = 'I try to disarm the platform release.'
    success = outcome == 'success'
    if success:
        queues[20].clear()
        queues[20].append(20)
    await db_session.commit()

    initial_slots = dict(caster.spell_slots)
    opened = await client.post('/game/action', headers=headers, json=root)
    assert opened.status_code == 200, opened.text
    data = opened.json()
    prompt = data['exploration_reaction_prompt']
    assert rolls == ([(20, 20)] if success else [(20, 1), (20, 1), (6, 3), (6, 3)])
    frozen_rolls = list(rolls)
    settled = await snapshot(db_session, session, [caster, target])
    recorded = session.game_state['trap_states'][trap['id']]
    original_check = recorded['last_check']
    assert recorded['last_actor_id'] == target.id and original_check['success'] is success
    assert recorded['disarmed'] is success and recorded['triggered'] is not success
    check, *_ = data['dice_display']
    assert check['kind'] == 'ability_check' and check['actor_id'] == target.id
    assert check['raw'] == (20 if success else 1) and check['triggered'] is not success
    assert (await client.post('/game/action', headers=headers, json=root)).json() == data
    assert await snapshot(db_session, session, [caster, target]) == settled

    if outcome != 'near-failure':
        assert prompt is None, 'A successful disarm or a fall 65 feet away must not open a Feather Fall choice'
        assert target.hp_current == (30 if success else 24)
        assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == (20 if success else 0)
        assert caster.spell_slots == initial_slots
        assert ('last_trigger' in recorded) is not success
        if not success:
            assert recorded['last_trigger']['damage'] == 6
        assert rolls == frozen_rolls
        dm.assert_awaited_once()
        return

    assert prompt['reactor_character_id'] == caster.id and prompt['target_character_id'] == target.id
    assert target.hp_current == 30 and caster.spell_slots == initial_slots and 'last_trigger' not in recorded
    view = (await client.get(url, headers=headers)).json()
    assert view['game_state']['pending_exploration_reaction']['id'] == prompt['id']
    choice = {'prompt_id': prompt['id'], 'character_id': caster.id, 'reaction_type': 'feather_fall'}
    path = url + '/exploration-reaction'
    selected = await client.post(path, headers=headers, json=choice)
    assert selected.status_code == 200, selected.text
    await snapshot(db_session, session, [caster, target])
    assert caster.spell_slots == {**initial_slots, '1st': initial_slots['1st'] - 1} and target.hp_current == 30
    assert session.game_state['trap_states'][trap['id']]['last_check'] == original_check
    assert session.game_state['trap_states'][trap['id']]['last_trigger']['damage'] == 0
    current_tick = world_tick(session)
    saved = await client.get(url, headers=headers)
    assert saved.status_code == 200, saved.text
    descents = saved.json()['game_state'].get('feather_fall_descents', [])
    descent = next((row for row in descents if row['character_id'] == target.id), None)
    assert descent and descent['current_z'] == 20 and descent['landing_z_ft'] == 0, (
        'A known positioned disarm fall must preserve its original location and descent')
    final_parent = await client.post('/game/action', headers=headers, json=root)
    assert final_parent.status_code == 200 and not final_parent.json()['exploration_reaction_prompt']
    _, progressed = await start_mending(client, session, caster, headers)
    assert progressed['credited_rounds'] == 1
    final = await snapshot(db_session, session, [caster, target])
    assert read_gameplay_state(session).world.physical_scene.positions[target.id].z == 0
    assert world_tick(session) == current_tick + 1 and 'prone' not in target.conditions and target.hp_current == 30
    assert (await client.post(path, headers=headers, json=choice)).json() == selected.json()
    assert await snapshot(db_session, session, [caster, target]) == final
    assert rolls == frozen_rolls
    dm.assert_awaited_once()
