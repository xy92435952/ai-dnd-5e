"""Height-sensitive vision through native Counterspell and shared fear checks."""

from copy import deepcopy

import pytest

from services.combat_fear_service import fear_in_sight
from services.instant_counterspell_service import windows
from tests.integration.test_boss_feather_fall_179 import (
    get, native_boss, post, reaction, state, upload_env,  # noqa: F401 - fixtures
)
from tests.integration.test_enemy_ally_boss_feather_fall_280 import (
    ALLY, ALLY_POINT, assert_falls, assert_rescuer, open_action, prepare,
)


pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    'native_boss', ['two-falls', 'lair-cast'], indirect=True, ids=['legendary', 'lair'])
@pytest.mark.parametrize(('dark', 'vertical_ft', 'visible'), [
    pytest.param(True, 10, True, id='darkvision-edge'),
    pytest.param(True, 15, False, id='darkvision-outside'),
    pytest.param(False, 15, True, id='clear-vertical'),
])
async def test_native_counterspell_uses_height_for_darkvision(
        client, db_session, native_boss, dark, vertical_ft, visible):
    b = native_boss
    targets, points = await prepare(db_session, b, 1, observer=True)
    caster = b.combat.entity_positions[ALLY]
    assert caster == ALLY_POINT
    b.rescuer.derived = {**b.rescuer.derived, 'senses': {'darkvision': 10}}
    if dark:
        grid = deepcopy(b.combat.grid_data)
        grid[f"{caster['x']}_{caster['y']}"] = 'darkness'
        b.combat.grid_data = grid
    b.combat.entity_positions = {**b.combat.entity_positions,
        b.rescuer.id: {**caster, 'y': caster['y'] + 2, 'z': caster['z'] + vertical_ft}}
    await db_session.commit()

    endpoint, command, opening, roll_at = await open_action(client, db_session, b, targets)
    public = await get(client, b, 'read-guest-counterspell', b.guest)
    prompt = public['turn_states'].get(b.rescuer.id, {}).get('pending_spell_reaction')
    pending = (bool(opening.get('pending_counterspell')), bool(prompt), bool(windows(b.session)))
    assert pending == (visible, visible, visible), (
        'Native Counterspell did not respect the visible radius',
        b.kind, dark, vertical_ft, pending)
    assert_rescuer(b, {'1st': 0, '2nd': 0}, True)
    assert b.rescuer.spell_slots == {'3rd': 1}
    assert b.rolls[roll_at:] == [(6, 6), (6, 6), (20, 1)]

    if prompt:
        assert prompt['caster_id'] == ALLY
        await post(client, b, 'decline-visible-hostile-caster', '/reaction', b.guest,
            reaction(b, b.rescuer, prompt, 'decline', target_id=ALLY))
        await state(db_session, b)

    assert not windows(b.session)
    assert b.rescuer.spell_slots == {'3rd': 1}
    terminal = await post(client, b, 'read-original-boss-receipt', endpoint, b.host, command)
    assert not terminal.get('reaction_prompt') and not terminal.get('pending_counterspell')
    assert_falls(b, terminal, targets, points, [True])
    assert await post(client, b, 'replay-boss-receipt', endpoint, b.host, command) == terminal
    assert b.rolls[roll_at:] == [(6, 6), (6, 6), (20, 1)]


@pytest.mark.parametrize(('sense', 'terrain', 'actor_condition', 'source_condition'), [
    ('blindsight', 'fog', ['blinded'], []),
    ('truesight', 'magical_darkness', [], ['invisible']),
    ('darkvision', 'darkness', [], []),
])
@pytest.mark.parametrize(('height', 'visible'), [(10, True), (15, False)], ids=['edge', 'outside'])
async def test_shared_fear_visibility_uses_height_of_special_senses(
        sense, terrain, actor_condition, source_condition, height, visible):
    actor = {'id': 'observer', 'conditions': ['frightened', *actor_condition],
        'condition_durations': {'frightened_source_id': 'source'}, 'senses': {sense: 10}}
    source = {'id': 'source', 'conditions': source_condition}
    positions = {'observer': {'x': 0, 'y': 0}, 'source': {'x': 2, 'y': 0, 'z': height}}
    assert await fear_in_sight(None, actor, positions=positions, grid={'2_0': terrain},
        enemies=[source]) is visible


@pytest.mark.parametrize(('position', 'terrain', 'visible'), [
    pytest.param({'x': 2, 'y': 0}, 'darkness', True, id='legacy-ground'),
    pytest.param({'x': 2, 'y': 0, 'z': None}, 'darkness', False, id='invalid-special-sense'),
    pytest.param({'x': 2, 'y': 0, 'z': None}, 'clear', True, id='invalid-ordinary-sight'),
])
async def test_shared_fear_visibility_preserves_legacy_ground_and_planar_sight(position, terrain, visible):
    actor = {'id': 'observer', 'conditions': ['frightened'], 'senses': {'darkvision': 10},
        'condition_durations': {'frightened_source_id': 'source'}}
    positions = {'observer': {'x': 0, 'y': 0}, 'source': position}
    assert await fear_in_sight(None, actor, positions=positions, grid={'2_0': terrain},
        enemies=[{'id': 'source'}]) is visible
