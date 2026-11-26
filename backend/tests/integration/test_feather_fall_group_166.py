"""Independent native verification of one authored simultaneous falling event."""
from copy import deepcopy
from collections import deque
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_mending_targets import companion, scene

pytestmark = pytest.mark.integration


async def snapshot(db, session, actors):
    await db.refresh(session)
    values = []
    for actor in actors:
        await db.refresh(actor)
        values.append((actor.id, actor.hp_current, actor.spell_slots, actor.class_resources,
            actor.conditions, actor.condition_durations, actor.equipment))
    return deepcopy((session.game_state, session.session_revision, session.combat_revision, values))


def public_only(value):
    if isinstance(value, dict):
        assert not {'_feather_fall_group', '_feather_fall_groups', '_feather_fall_sources', '_feather_fall_motion',
            'fall_resolution', 'trap_resolution', '_concentration_check'}.intersection(value), value
        for child in value.values():
            public_only(child)
    elif isinstance(value, list):
        for child in value:
            public_only(child)


@pytest.fixture
async def authored_group(db_session, falling, monkeypatch):
    from services import dnd_dice
    from services.langgraph_client import langgraph_client

    session, caster, target, headers, url, _ = falling
    peer = await companion(db_session, session, target)
    peer.name, peer.user_id, peer.is_player = 'Second falling creature 166', session.user_id, True
    peer.hp_current = 30
    target.hp_current = 30
    caster.spell_slots = {'1st': 2}
    caster.equipment = {'gear': ['Small Feather']}
    session.game_state = {**{k: v for k, v in session.game_state.items()
        if k != 'pending_exploration_reaction'},
        'companion_ids': list(dict.fromkeys([*(session.game_state.get('companion_ids') or []), caster.id, peer.id]))}
    scene(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': 20},
        target.id: {'x': 6, 'y': 5, 'z': 20}, peer.id: {'x': 7, 'y': 5, 'z': 20}})
    await db_session.commit()
    queues, rolls = {20: deque([1, 1]), 6: deque([3, 3, 4, 4])}, []

    def die(low, high):
        assert low == 1 and queues.get(high), ('unexpected die', low, high, rolls)
        value = queues[high].popleft()
        rolls.append((high, value))
        return value

    monkeypatch.setattr(dnd_dice.random, 'randint', die)
    trap = {'id': 'authored-group-' + str(uuid4()), 'name': 'One collapsing platform 166',
        'is_fall': True, 'landing_z_ft': 0, 'fall_distance_ft': 20,
        'save_ability': 'dex', 'save_dc': 30, 'half_on_save': False,
        'damage_dice': '2d6', 'damage_type': 'fall'}
    # One authored event explicitly binds both falling creatures. The primary
    # target is also supplied to exercise the parent's valid legacy fallback.
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'The same platform collapses under both creatures.',
        'needs_check': {'required': False}, 'state_delta': {'trap_triggers': [{
            'target_id': target.id, 'target_character_ids': [target.id, peer.id], 'trap': trap}]},
        'player_choices': [{'text': 'Inspect the landing', 'kind': 'explore'}]})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
    root = {'session_id': session.id, 'character_id': target.id,
        'action_text': 'Inspect the shared platform.', 'idempotency_key': str(uuid4())}
    return session, caster, target, peer, headers, url, root, queues, rolls, dm


@pytest.mark.parametrize('selection', ['all', 'nonfirst'])
async def test_one_authored_fall_binds_selected_group_and_preserves_original_receipts(
        client, db_session, authored_group, selection):
    from services.gameplay_domain import read_gameplay_state

    session, caster, target, peer, headers, url, root, queues, rolls, dm = authored_group
    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    prompt = started.json().get('exploration_reaction_prompt')
    assert prompt and prompt['type'] == 'feather_fall', started.text
    assert {row['id'] for row in prompt.get('falling_targets', [])} == {target.id, peer.id}, (
        'A single authored simultaneous fall must retain both actual targets', prompt)
    assert prompt['max_targets'] == 5 and prompt['reactor_character_id'] == caster.id
    before = await snapshot(db_session, session, [caster, target, peer])
    assert target.hp_current == peer.hp_current == 30 and caster.spell_slots == {'1st': 2}
    fresh = await client.get(url, headers=headers)
    assert fresh.status_code == 200, fresh.text
    assert fresh.json()['game_state']['pending_exploration_reaction']['id'] == prompt['id']
    selected = [target.id, peer.id] if selection == 'all' else [peer.id]
    request = {'prompt_id': prompt['id'], 'character_id': caster.id,
        'reaction_type': 'feather_fall', 'target_ids': selected}
    invalid = await client.post(url + '/exploration-reaction', headers=headers,
        json={**request, 'target_ids': [caster.id]})
    assert invalid.status_code in {400, 409}, invalid.text
    assert await snapshot(db_session, session, [caster, target, peer]) == before
    done = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    assert done.status_code == 200, done.text
    terminal = await snapshot(db_session, session, [caster, target, peer])
    assert target.hp_current == (30 if selection == 'all' else 24)
    assert peer.hp_current == 30 and caster.spell_slots == {'1st': 1}
    assert 'pending_exploration_reaction' not in session.game_state
    positions = read_gameplay_state(session).world.physical_scene.positions
    assert all(positions[identity].z == 20 for identity in selected)
    changed = await client.post(url + '/exploration-reaction', headers=headers,
        json={**request, 'target_ids': [target.id]})
    assert changed.status_code == 409, changed.text
    one = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    two = await client.post(url + '/exploration-reaction', headers=headers, json=request)
    assert one.status_code == two.status_code == 200 and one.json() == two.json() == done.json()
    parent = await client.post('/game/action', headers=headers, json=root)
    assert parent.status_code == 200 and not parent.json().get('exploration_reaction_prompt'), parent.text
    for response in [started, fresh, done, one, two, parent]:
        public_only(response.json())
    assert await snapshot(db_session, session, [caster, target, peer]) == terminal
    assert not any(queues.values()) and sorted(rolls) == [(6, 3), (6, 3), (6, 4), (6, 4), (20, 1), (20, 1)]
    dm.assert_awaited_once()
