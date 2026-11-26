"""An actual saved world descent must survive a same-scene encounter."""
from copy import deepcopy
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from models import CombatState, Module
from services.combat_death_save_service import turn_token
from services.feather_fall_motion_service import KEY
from services.gameplay_domain import read_gameplay_state
from services.location_graph_service import build_location_graph_from_module
from services.long_casting_clock_service import world_tick
from tests.integration.test_feather_fall_materials import falling  # noqa: F401
from tests.integration.test_feather_fall_group_166 import authored_group, public_only  # noqa: F401
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip
from tests.integration.test_mending_targets import scene

pytestmark = pytest.mark.integration


def original_descent_facts(ledger):
    """Permit new combat bindings without weakening the original cast facts."""
    cast_keys = ('cast_id', 'caster_id', 'fall_id', 'stamp')
    target_keys = ('target_id', 'name', 'origin', 'landing_z_ft', 'current_z',
        'cast_tick', 'last_tick', 'deadline_tick', 'protected', 'landed', 'status',
        'original_trap_resolution')
    return {cast_id: {
        **{key: cast.get(key) for key in cast_keys},
        'targets': [{key: row.get(key) for key in target_keys}
                    for row in cast['targets']],
    } for cast_id, cast in ledger['casts'].items()}


async def test_saved_world_descent_keeps_height_on_combat_entry_and_next_round(
        client, db_session, authored_group, monkeypatch):
    from services.langgraph_client import langgraph_client
    from services import ai_combat_agent

    session, caster, short, long, headers, url, root, queues, rolls, original_dm = authored_group
    # The general smoke seed leaves an inactive, unclosed combat container.
    # This fixture models a first encounter after the genuine exploration fall;
    # discard that unused seed container before any gameplay or paid facts exist.
    await db_session.execute(delete(CombatState).where(CombatState.session_id == session.id))
    module = await db_session.get(Module, session.module_id)
    module.parsed_content = {'setting': 'C167 Court',
        'scenes': [{'id': 'c167-court', 'title': 'C167 Court', 'description': 'Same verified physical scene.'}],
        'monsters': [{'id': 'c167-guard', 'name': 'C167 Guard', 'hp': 100, 'ac': 10,
            'ability_scores': {'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10}}]}
    session.current_scene = 'C167 Court'
    session.game_state = {**session.game_state,
        'location_graph': build_location_graph_from_module(module.parsed_content), 'current_plane': 'material'}
    scene(session, caster, {caster.id: {'x': 5, 'y': 5, 'z': 75},
        short.id: {'x': 6, 'y': 5, 'z': 20}, long.id: {'x': 7, 'y': 5, 'z': 130}})
    equip(caster)
    caster.equipment = {**caster.equipment, 'gear': [*caster.equipment['gear'], 'Small Feather']}
    caster.known_spells = caster.prepared_spells = ['Feather Fall']
    await db_session.commit()
    started = await client.post('/game/action', headers=headers, json=root)
    assert started.status_code == 200, started.text
    prompt = started.json()['exploration_reaction_prompt']
    choice = {'prompt_id': prompt['id'], 'character_id': caster.id,
        'reaction_type': 'feather_fall', 'target_ids': [short.id, long.id]}
    paid = await client.post(url + '/exploration-reaction', headers=headers, json=choice)
    assert paid.status_code == 200, paid.text
    original_dm.assert_awaited_once()
    mend_request, mending = await start_mending(client, session, caster, headers)
    assert mending['credited_rounds'] == 1
    cancelled = await client.post(url + '/casting/cancel', headers=headers, json={
        'request_id': str(uuid4()), 'character_id': caster.id, 'casting_id': mending['casting_id']})
    assert cancelled.status_code == 200, cancelled.text
    await db_session.refresh(session)
    await db_session.refresh(caster)
    state = read_gameplay_state(session)
    assert world_tick(session) == 1
    assert state.world.physical_scene.positions[short.id].z == 0
    assert state.world.physical_scene.positions[long.id].z == 70
    original_motion = deepcopy(session.game_state[KEY])
    slots = deepcopy(caster.spell_slots)
    # The only new randomness is the four real initiative rolls. No new fall
    # damage or reaction dice are permitted during entry or round advancement.
    queues[20].extend([10] * 4)
    encounter_dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'A guard enters this same court.',
        'player_choices': [], 'needs_check': {'required': False}, 'state_delta': {
            'combat_trigger': True, 'initial_enemies': [{'monster_id': 'c167-guard'}],
            'time_cost_minutes': 0}})})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', encounter_dm)
    enter_request = {'session_id': session.id, 'character_id': short.id,
        'action_text': 'Observe the arriving guard.', 'idempotency_key': str(uuid4())}
    entered = await client.post('/game/action', headers=headers, json=enter_request)
    assert entered.status_code == 200 and entered.json().get('combat_triggered'), entered.text
    await db_session.refresh(session)
    combat = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
    assert combat is not None and world_tick(session) == 1
    actual = combat.entity_positions.get(long.id)
    physical = read_gameplay_state(session).world.physical_scene
    assert actual and actual.get('z', 0) == 70, (
        'Same-tick combat entry must preserve the real saved Feather Fall height',
        {'actual': actual, 'expected': {'x': 7, 'y': 5, 'z': 70}, 'world_tick': world_tick(session),
         'world_position': physical.positions[long.id].model_dump() if physical and long.id in physical.positions else None})
    assert original_descent_facts(session.game_state[KEY]) == original_descent_facts(original_motion)
    combat_url = f'/game/combat/{session.id}'
    entry_view = await client.get(combat_url, headers=headers)
    assert entry_view.status_code == 200, entry_view.text
    assert entry_view.json()['entity_positions'][long.id]['z'] == 70
    public_only(entry_view.json())
    initial_rolls = list(rolls)
    replay = await client.post('/game/action', headers=headers, json=enter_request)
    assert replay.status_code == 200 and replay.json() == entered.json()
    assert rolls == initial_rolls
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(return_value={
        'action_type': 'dodge', 'action_name': 'Dodge', 'reason': 'offline clock verification', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    for expected_round, expected_height in ((2, 10), (3, 0)):
        for _ in range(len(combat.turn_order)):
            await db_session.refresh(combat)
            if combat.round_number >= expected_round:
                break
            current = combat.turn_order[combat.current_turn_index]
            intent = {'combat_id': combat.id, 'expected_turn_token': turn_token(combat)}
            if current.get('is_player') is not True:
                result = await client.post(combat_url + '/ai-turn', headers=headers, json=intent)
            else:
                result = await client.post(combat_url + '/end-turn', headers=headers,
                    json={**intent, 'request_id': str(uuid4())})
            assert result.status_code == 200, result.text
        await db_session.refresh(combat)
        await db_session.refresh(session)
        await db_session.refresh(caster)
        await db_session.refresh(short)
        await db_session.refresh(long)
        assert combat.round_number == expected_round and world_tick(session) == expected_round
        assert combat.entity_positions[long.id].get('z', 0) == expected_height
        assert short.hp_current == long.hp_current == 30 and caster.spell_slots == slots
        assert rolls == initial_rolls and not any(queues.values())
        final = await client.get(combat_url, headers=headers)
        assert final.status_code == 200, final.text
        assert final.json()['entity_positions'][long.id]['z'] == expected_height
        descent = next(row for row in final.json().get('feather_fall_descents', [])
            if row['character_id'] == long.id)
        assert descent['remaining_feet'] == expected_height
        assert descent['protected'] is (expected_round == 2)
        assert descent['landed'] is (expected_round == 3)
        public_only(final.json())
    cast_id, = original_motion['casts']
    original_cast = original_motion['casts'][cast_id]
    final_cast = session.game_state[KEY]['casts'][cast_id]
    for key in ('cast_id', 'caster_id', 'fall_id', 'stamp'):
        assert final_cast[key] == original_cast[key]
    original_target = next(row for row in original_cast['targets'] if row['target_id'] == long.id)
    final_target = next(row for row in final_cast['targets'] if row['target_id'] == long.id)
    for key in ('target_id', 'origin', 'landing_z_ft', 'cast_tick', 'deadline_tick', 'original_trap_resolution'):
        assert final_target.get(key) == original_target.get(key)
    assert final_target['current_z'] == 0 and final_target['landed'] and not final_target['protected']
    # A real exit at the untouched start of R3 must not spend another interval
    # or discard the landing position when returning to exploration.
    ended = await client.post(combat_url + '/end', headers=headers,
        json={'combat_id': combat.id, 'request_id': str(uuid4())})
    assert ended.status_code == 200 and ended.json()['combat_over'], ended.text
    public_only(ended.json())
    await db_session.refresh(session)
    await db_session.refresh(caster)
    assert not session.combat_active and world_tick(session) == 3
    after = read_gameplay_state(session).world.physical_scene
    assert after is not None and after.positions[long.id].z == 0
    assert caster.spell_slots == slots and rolls == initial_rolls
    public_session = await client.get(url, headers=headers)
    assert public_session.status_code == 200, public_session.text
    public_only(public_session.json())
    encounter_dm.assert_awaited_once()
