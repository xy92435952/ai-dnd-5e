"""A Ready move across an authored ledge still completes the original /move."""
from uuid import uuid4

import pytest

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import PENDING_MOVE, movement_frame
from tests.integration.test_combat_feather_fall_169 import public_only
from tests.integration.test_reaction_move_feather_fall_173 import authored_reaction_drop, capture, upload_env  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('authored_reaction_drop', ['feather_fall'], indirect=True)
async def test_ready_move_fall_preserves_the_native_outer_move(client, db_session, authored_reaction_drop):
    _, session, combat, hero, carrier, caster, _, host, guest, _, rolls = authored_reaction_drop
    url = f'/game/combat/{session.id}'
    guard_id = session.game_state['enemies'][0]['id']
    hero_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order) if row['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states,
        carrier.id: {**combat.turn_states[carrier.id], 'action_used': False},
        guard_id: {**combat.turn_states.get(guard_id, {}), 'reaction_used': True}}
    await db_session.commit()

    declaration = await client.post(url + '/ready-action', headers=guest, json={
        'entity_id': carrier.id, 'action_type': 'move', 'target_id': hero.id,
        'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    capture('nested-ready-declaration', declaration)
    assert declaration.status_code == 200, declaration.text
    await db_session.refresh(combat)
    assert combat.turn_states[carrier.id]['action_used']
    combat.current_turn_index = hero_turn
    await db_session.commit()

    original_dice = list(rolls)
    move = {'entity_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()), 'to_x': 3, 'to_y': 5}
    first = await client.post(url + '/move', headers=host, json=move)
    capture('nested-ready-root-wait', first)
    assert first.status_code == 200 and first.json()['pending_movement'], first.text
    assert first.json()['movement_used'] == 1 and first.json()['x'] == 4
    guest_read = await client.get(url, headers=guest)
    assert guest_read.status_code == 200, guest_read.text
    prompt = guest_read.json()['turn_states'][carrier.id]['pending_ready_trigger']
    assert prompt['trigger'] == 'readied_move'
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': hero.id,
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'ready_move'}
    entered = await client.post(url + '/reaction', headers=guest, json=release)
    capture('nested-ready-fall-window', entered)
    assert entered.status_code == 200 and entered.json()['pending_movement'], entered.text
    await db_session.refresh(combat)
    root = movement_frame(combat, hero.id, 0)
    child = movement_frame(combat, carrier.id, 1)
    assert root['request']['request_id'] == move['request_id'] and root['phase'] == 'ready'
    assert child['source']['kind'] == 'ready' and child['source']['parent_owner_id'] == hero.id
    assert child['result']['cost_ft'] == 5 and child['result']['path'] == [{'x': 4, 'y': 6}]
    assert combat.entity_positions[hero.id] == {'x': 4, 'y': 5, 'z': 20}
    assert combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 20}

    host_read = await client.get(url, headers=host)
    capture('nested-ready-caster-read', host_read)
    assert host_read.status_code == 200, host_read.text
    fall = host_read.json()['turn_states'][caster.id]['pending_attack_reaction']
    assert fall['trigger'] == 'fall_damage' and fall['target_id'] == carrier.id
    assert any(option['type'] == 'feather_fall' for option in fall['available_reactions'])
    for response in (first, guest_read, entered, host_read):
        public_only(response.json())
    cast = {'character_id': caster.id, 'combat_id': combat.id, 'target_id': carrier.id,
        'pending_reaction_id': fall['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    done = await client.post(url + '/reaction', headers=host, json=cast)
    capture('nested-ready-fall-terminal', done)
    assert done.status_code == 200 and not done.json()['pending_movement'], done.text
    outer = done.json()['movement_result']
    assert outer['movement_used'] == 2 and outer['entity_positions'][hero.id] == {'x': 3, 'y': 5, 'z': 20}
    ready = outer['ready_action_results'][0]
    assert ready['actor_id'] == carrier.id and ready['path'] == [{'x': 4, 'y': 6}]
    assert ready['cost_ft'] == 5 and ready['movement_stop']['reason'] == 'fall' and not ready['pending_movement']
    for endpoint, headers, request in (('/move', host, move), ('/reaction', guest, release), ('/reaction', host, cast)):
        replay = await client.post(url + endpoint, headers=headers, json=request)
        capture(f"nested-ready-terminal-replay-{request.get('reaction_type', 'move')}", replay)
        assert replay.status_code == 200 and not replay.json()['pending_movement'], replay.text
        assert replay.json()['entity_positions'] == done.json()['entity_positions']
        public_only(replay.json())

    await db_session.refresh(combat)
    await db_session.refresh(carrier)
    await db_session.refresh(caster)
    assert carrier.hp_current == 30 and combat.entity_positions[carrier.id] == {'x': 4, 'y': 6, 'z': 20}
    assert caster.spell_slots == {'1st': 1}
    assert all(not state.get(PENDING_MOVE) for state in combat.turn_states.values())
    assert combat.turn_states[carrier.id]['movement_used'] == 25 and combat.turn_states[carrier.id]['reaction_used']
    assert rolls == original_dice
