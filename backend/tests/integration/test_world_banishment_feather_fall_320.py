"""Only the real arrival at a known authored world drop offers Feather Fall."""
from copy import deepcopy
from uuid import uuid4

import pytest

from services.banishment_continuation_service import records
from services.dnd_rules import calc_derived
from services.exploration_reaction_service import pending_exploration_reaction
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import journal, return_id
from tests.integration.test_banishment_return_feather_fall_176 import (
    return_battle, spell_and_end_instructions, upload_env,  # noqa: F401
)

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('return_battle', ['cast', 'decline', 'no-caster', 'ground', 'raised'], indirect=True)
async def test_world_return_authored_drop_uses_original_parent_and_bound_reactor(client, db_session, return_battle):
    b = return_battle
    await spell_and_end_instructions(client, db_session, b)
    if b.mode == 'cast':
        b.rescuer.level = 7
        b.rescuer.derived = calc_derived('Wizard', 7, b.rescuer.ability_scores)
        b.rescuer.spell_slots = {'1st': 2, '4th': 1}
        await db_session.commit()
    source_grid = deepcopy(b.combat.grid_data)
    original_rolls = list(b.rolls)
    await db_session.refresh(b.session)
    outside = f'/game/sessions/{b.session.id}'
    world = outside + '/banishment-returns'

    async def post(url, body, *, headers=b.host, status=200):
        response = await client.post(url, headers=headers, json=body)
        assert response.status_code == status, response.text
        return response.json()

    async def reload():
        for obj in (b.session, b.caster, b.victim, b.rescuer):
            await db_session.refresh(obj)

    async def visible_prompt(headers):
        response = await client.get(outside, headers=headers)
        assert response.status_code == 200, response.text
        assert not any(marker in response.text for marker in ('_world_return_feather_fall',
            '_world_banishment_returns', '_banishment_continuations', '_authored_fall_cells'))
        return response.json()['game_state'].get('pending_exploration_reaction')

    ended = await post(b.url + '/end', {'combat_id': b.combat.id, 'request_id': str(uuid4())})
    assert ended['combat_over']
    # Initialize multiplayer metadata once before measuring read-only recovery.
    assert await visible_prompt(b.host) is None and await visible_prompt(b.guest) is None
    await reload()
    key, = records(b.session)['casts']
    identity = return_id(key, b.victim.id)
    time = world_tick(b.session)
    before_end = records(b.session)['casts'][key]['cast']['targets'][b.victim.id]
    assert before_end['status'] == 'active'
    assert before_end['origin'].get('z', 0) == b.origin['z']
    assert not b.session.combat_active
    assert not journal(b.session)['events'] and b.rolls == original_rolls

    clear = {'character_id': b.caster.id, 'return_id': identity, 'request_id': str(uuid4()),
        'operation': 'end_concentration'}
    ended = await post(world, clear)
    assert ended['status'] == 'concentration_ended'
    await reload()
    after_end = records(b.session)['casts'][key]['cast']['targets'][b.victim.id]
    assert b.victim.hp_current == 30 and not b.caster.concentration
    assert not journal(b.session)['events'] and b.rolls == original_rolls
    assert world_tick(b.session) == time
    confirm = {'character_id': b.victim.id, 'return_id': identity, 'request_id': str(uuid4())}
    result = await post(world, confirm)
    await reload()
    if b.mode in {'ground', 'raised'}:
        assert result['status'] == ('completed' if b.mode == 'ground' else 'waiting'), result
        assert result['damage'] is None and b.victim.hp_current == 30
        assert pending_exploration_reaction(b.session) is None
        assert not journal(b.session)['events'] and b.rolls == original_rolls
        assert await post(world, confirm) == result
        return

    assert source_grid['_authored_fall_cells'][f"{b.origin['x']}_{b.origin['y']}"] == {
        'label': 'Twenty-foot drop', 'terrain': 'drop', 'fall_from_z_ft': 20, 'landing_z_ft': 0}
    scene = read_gameplay_state(b.session).world.physical_scene
    if b.mode == 'no-caster':
        assert result['status'] == 'completed' and result['damage'] == 7, result
        assert b.victim.hp_current == 23 and 'prone' in b.victim.conditions
        assert scene.positions[b.victim.id].z == 0 and await visible_prompt(b.guest) is None
        assert b.rolls == original_rolls + [(6, 3), (6, 4)] and world_tick(b.session) == time
        assert await post(world, confirm) == result
        return

    assert result['status'] == 'awaiting_choice', {
        'return': result, 'pre_confirm_target': after_end,
        'original_authored_fall': source_grid['_authored_fall_cells'],
        'retained_cells': records(b.session)['casts'][key]['arena']['grid_data'],
        'physical_scene': scene.model_dump() if scene else None, 'new_dice': b.rolls[len(original_rolls):],
    }
    assert after_end['world_return_reason'] == 'return_consequences'
    prompt = await visible_prompt(b.guest)
    assert prompt and prompt['type'] == 'feather_fall' and prompt['reactor_character_id'] == b.rescuer.id
    assert prompt['target_character_id'] == b.victim.id and await visible_prompt(b.host) is None
    assert scene.positions[b.victim.id].model_dump() == b.origin
    event = journal(b.session)['events'][identity]
    assert event['request_id'] == confirm['request_id'] and event['position'] == b.origin
    assert event['target_id'] == b.victim.id and event['fall']['landing_z_ft'] == 0 and not event['result']
    cast = b.mode == 'cast'
    assert b.victim.hp_current == 30 and b.rescuer.spell_slots == ({'1st': 2, '4th': 1} if cast else {'1st': 2})
    assert [row['spell_slot_level'] for row in prompt['options'] if row['type'] == 'feather_fall'] == (
        [1, 4] if cast else [1])
    assert world_tick(b.session) == time and b.rolls == original_rolls
    assert await post(world, confirm) == result
    await post(world, {**confirm, 'character_id': b.caster.id}, status=409)
    replayed_clear = await post(world, clear)
    assert {key: value for key, value in replayed_clear.items() if key != 'session_revision'} == {
        key: value for key, value in ended.items() if key != 'session_revision'}

    route = outside + '/exploration-reaction'
    choice = {'character_id': b.rescuer.id, 'prompt_id': prompt['id'],
        'reaction_type': 'feather_fall' if cast else 'decline'}
    if cast:
        choice['spell_slot_level'] = 4
    await post(route, choice, status=403)
    await post(route, {**choice, 'reaction_type': 'feather_fall', 'target_ids': [b.caster.id]},
        headers=b.guest, status=409)
    done = await post(route, choice, headers=b.guest)
    assert not done['pending_damage'] and not done['exploration_reaction_prompt']
    if cast:
        assert done['reaction_effect']['slot_level_number'] == 4
        assert done['reaction_effect']['target_ids'] == [b.victim.id]
        await post(route, {**choice, 'spell_slot_level': 1}, headers=b.guest, status=409)
    await reload()
    scene = read_gameplay_state(b.session).world.physical_scene
    assert b.victim.hp_current == (30 if cast else 23)
    assert ('prone' in b.victim.conditions) is not cast
    assert b.rescuer.spell_slots == ({'1st': 2, '4th': 0} if cast else {'1st': 2})
    assert scene.positions[b.victim.id].z == (20 if cast else 0)
    assert world_tick(b.session) == time
    assert b.rolls == original_rolls + ([] if cast else [(6, 3), (6, 4)])
    terminal = await post(world, confirm)
    assert terminal['status'] == 'completed' and terminal['damage'] == (0 if cast else 7)
    assert await post(world, confirm) == terminal
    assert await post(route, choice, headers=b.guest) == done
    assert await visible_prompt(b.host) is None and await visible_prompt(b.guest) is None
