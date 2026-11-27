"""One paid reaction step can move a grappler and a dragged creature over two ledges."""
from copy import deepcopy
from uuid import uuid4

import pytest

from models import Module
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.game_combat_setup_service import _authored_battlefield
from tests.integration.test_reaction_move_feather_fall_173 import (
    authored_reaction_drop, public_only, start_reaction_move, upload_env,  # noqa: F401
)


pytestmark = pytest.mark.integration
CARRIER_DROP = {'x': 4, 'y': 6, 'z': 20}
PASSENGER_DROP = {'x': 4, 'y': 7, 'z': 20}


async def add_carrier_ledge(db, fixture):
    _, session, combat, *_ = fixture
    module = await db.get(Module, session.module_id)
    parsed = deepcopy(module.parsed_content)
    cells = parsed['scenes'][0]['battlefield']['cells']
    ledge = next(cell for cell in cells if (cell['x'], cell['y']) == (4, 7))
    cells.append({**ledge, 'y': 6, 'label': 'Carrier ledge'})
    module.parsed_content = parsed
    authored = _authored_battlefield(module, session.game_state)
    assert authored['_authored_fall_cells']['4_6']['fall_from_z_ft'] == 20
    combat.grid_data = {**combat.grid_data, **authored}
    await db.commit()


async def native(client, url, endpoint, headers, payload=None, status=200):
    action = client.get if payload is None else client.post
    response = await action(url + endpoint, headers=headers, **({} if payload is None else {'json': payload}))
    assert response.status_code == status, response.text
    body = response.json()
    if status == 200:
        public_only(body)
        assert 'boss_fall_group' not in repr(body)
    return body


def grouped_prompt(board, caster, carrier, passenger):
    prompt = board['turn_states'][caster.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'fall_damage'
    assert prompt.get('falling_targets') == [{'id': member.id, 'name': member.name} for member in (carrier, passenger)]
    assert prompt['max_targets'] == 5 and prompt['target_id'] == carrier.id
    return prompt


def fall_choice(caster, combat, prompt, selected=None):
    request = {'character_id': caster.id, 'combat_id': combat.id, 'target_id': prompt['target_id'],
        'pending_reaction_id': prompt['pending_reaction_id'], 'reaction_type': 'feather_fall'}
    return {**request, 'feather_fall_target_ids': [actor.id for actor in selected]} if selected is not None else request


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
@pytest.mark.parametrize('selection', ['both', 'passenger', 'carrier', 'legacy'])
async def test_native_maneuver_one_step_groups_only_its_falling_participants(
        client, db_session, authored_reaction_drop, selection):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, queues, rolls = battle
    await add_carrier_ledge(db_session, battle)
    selected = {'both': [carrier, passenger], 'passenger': [passenger], 'carrier': [carrier], 'legacy': [carrier]}[selection]
    if selection != 'both':
        queues[6].extend([3, 4])
    url, _, damage, before_damage, move, first = await start_reaction_move(client, battle)
    board = await native(client, url, '', host)
    assert board['entity_positions'][carrier.id] == CARRIER_DROP
    assert board['entity_positions'][passenger.id] == PASSENGER_DROP
    prompt = grouped_prompt(board, caster, carrier, passenger)
    assert not (await native(client, url, '', guest))['turn_states'].get(caster.id, {}).get('pending_attack_reaction')
    await db_session.refresh(combat)
    frame = movement_frame(combat, carrier.id, 0)
    assert frame['result']['cost_ft'] == 5 and frame['result']['path'] == [{'x': 4, 'y': 6}]
    assert await native(client, url, '/reaction', guest, move) == first
    entered = list(rolls)
    cast = fall_choice(caster, combat, prompt, None if selection == 'legacy' else selected)
    await native(client, url, '/reaction', host, {**cast, 'feather_fall_target_ids': [hero.id]}, status=409)
    await native(client, url, '/reaction', guest, cast, status=403)
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 2} and rolls == entered
    terminal = await native(client, url, '/reaction', host, cast)
    assert not terminal['pending_movement']
    restored_move = await native(client, url, '/reaction', guest, move)
    restored_damage = await native(client, url, '/damage-roll', host, damage)
    movement = restored_move['reaction_effect']
    assert movement['path'] == [{'x': 4, 'y': 6}] and movement['cost_ft'] == 5 and movement['stop_reason'] == 'fall'
    assert restored_damage['total_damage'] == before_damage['total_damage']
    assert restored_damage['maneuver_damage'] == before_damage['maneuver_damage']
    assert not restored_move['pending_movement'] and not restored_damage['pending_movement']
    settled = await native(client, url, '', host)
    protected = {actor.id for actor in selected}
    for actor, entry in ((carrier, CARRIER_DROP), (passenger, PASSENGER_DROP)):
        await db_session.refresh(actor)
        saved = actor.id in protected
        assert actor.hp_current == (30 if saved else 23)
        assert ('prone' in actor.conditions) is not saved
        assert settled['entity_positions'][actor.id] == {**entry, 'z': 20 if saved else 0}
    assert rolls == entered + ([] if selection == 'both' else [(6, 3), (6, 4)]) and not any(queues.values())
    await db_session.refresh(hero)
    await db_session.refresh(caster)
    await db_session.refresh(combat)
    assert caster.spell_slots == {'1st': 1} and hero.class_resources['superiority_dice_remaining'] == 2
    assert combat.turn_states[carrier.id]['movement_used'] == 25 and combat.turn_states[carrier.id]['reaction_used']
    assert movement_frame(combat, carrier.id, 0) is None
    assert await native(client, url, '/reaction', host, cast) == terminal
    assert await native(client, url, '/reaction', guest, move) == restored_move
    assert await native(client, url, '/damage-roll', host, damage) == restored_damage


@pytest.mark.parametrize('authored_reaction_drop', ['passenger_feather_fall'], indirect=True)
async def test_ready_move_groups_dragged_fall_and_resumes_root_move(client, db_session, authored_reaction_drop):
    battle = authored_reaction_drop
    _, session, combat, hero, carrier, caster, passenger, host, guest, _, rolls = battle
    await add_carrier_ledge(db_session, battle)
    url = f'/game/combat/{session.id}'
    guard = session.game_state['enemies'][0]['id']
    initial_turn = combat.current_turn_index
    combat.current_turn_index = next(i for i, row in enumerate(combat.turn_order) if row['character_id'] == carrier.id)
    combat.turn_states = {**combat.turn_states, carrier.id: {**combat.turn_states[carrier.id], 'action_used': False},
        guard: {**combat.turn_states.get(guard, {}), 'reaction_used': True}}
    await db_session.commit()
    await native(client, url, '/ready-action', guest, {'entity_id': carrier.id, 'action_type': 'move', 'target_id': hero.id,
        'move_to_x': 3, 'move_to_y': 6, 'combat_id': combat.id,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())})
    combat.current_turn_index = initial_turn
    await db_session.commit()
    before = list(rolls)
    move = {'entity_id': hero.id, 'combat_id': combat.id, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4()), 'to_x': 3, 'to_y': 5}
    root = await native(client, url, '/move', host, move)
    assert root['pending_movement'] and root['movement_used'] == 1
    ready_read = await client.get(url, headers=guest)
    assert ready_read.status_code == 200, ready_read.text
    ready = ready_read.json()['turn_states'][carrier.id]['pending_ready_trigger']
    assert ready['trigger'] == 'readied_move'
    release = {'character_id': carrier.id, 'combat_id': combat.id, 'target_id': hero.id,
        'pending_reaction_id': ready['pending_reaction_id'], 'reaction_type': 'ready_move'}
    child = await native(client, url, '/reaction', guest, release)
    assert child['pending_movement']
    board = await native(client, url, '', host)
    prompt = grouped_prompt(board, caster, carrier, passenger)
    assert board['entity_positions'][hero.id] == {'x': 4, 'y': 5, 'z': 20}
    assert board['entity_positions'][carrier.id] == CARRIER_DROP and board['entity_positions'][passenger.id] == PASSENGER_DROP
    cast = fall_choice(caster, combat, prompt, [carrier, passenger])
    complete = await native(client, url, '/reaction', host, cast)
    outer = complete['movement_result']
    assert outer['movement_used'] == 2 and outer['entity_positions'][hero.id] == {'x': 3, 'y': 5, 'z': 20}
    route = next(row for row in outer['ready_action_results'] if row['actor_id'] == carrier.id)
    assert route['path'] == [{'x': 4, 'y': 6}] and route['cost_ft'] == 5 and route['movement_stop']['reason'] == 'fall'
    assert not complete['pending_movement'] and rolls == before
    for endpoint, headers, request in [('/move', host, move), ('/reaction', guest, release), ('/reaction', host, cast)]:
        replay = await native(client, url, endpoint, headers, request)
        assert not replay['pending_movement'] and replay['entity_positions'] == complete['entity_positions']
    await db_session.refresh(caster)
    assert caster.spell_slots == {'1st': 1}
