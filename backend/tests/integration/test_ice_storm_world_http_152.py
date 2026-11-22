"""One native HTTP lifecycle beyond the existing candidate exit checks.

Only candidate admission/policy, RNG and the external DM output are fixtures.
The spell, /end, encounter creation, world-time action and public views are real.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from models import CombatState, Module
from services.combat_death_save_service import turn_token
from services.combat_ice_storm_terrain_service import SOURCE_KEY, TERRAIN_OVERLAY_KEY
from services.location_graph_service import build_location_graph_from_module
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import burning_battle, dice_spy, refresh  # noqa: F401
from tests.integration.test_ice_storm_152_acceptance import ice_battle, cast, assert_public  # noqa: F401
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration


def capture(name, response):
    location = os.environ.get('B152_WORLD_EVIDENCE_DIR')
    if location:
        folder = Path(location)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / name).open('xb') as stream:
            stream.write(response.content)


async def test_http_same_site_reentry_preserves_hail_then_real_world_action_expires_it(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services import combat_ice_storm_rules
    from services.langgraph_client import langgraph_client

    session, caster, combat, headers, body, ward = ice_battle
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_POST_COMBAT_POLICY', 'world_clock')
    # Initial trusted fixture: one identified site and a real known Mending
    # target/material. No paid source, ledger, deadline or HP is fabricated.
    module = await db_session.get(Module, session.module_id)
    module.parsed_content = {'setting': 'Ice court', 'scenes': [
        {'id': 'ice-court', 'title': 'Ice court', 'description': 'One identified flat courtyard.'}],
        'monsters': [{'id': 'court-guard', 'name': 'Court guard', 'hp': 100, 'ac': 10,
            'ability_scores': {'str': 10, 'dex': 10, 'con': 10, 'int': 10, 'wis': 10, 'cha': 10}}]}
    session.current_scene = 'Ice court'
    session.game_state = {**session.game_state,
        'location_graph': build_location_graph_from_module(module.parsed_content),
        'current_plane': 'material'}
    mending = SimpleNamespace(ability_scores=caster.ability_scores)
    equip(mending)
    caster.cantrips = deepcopy(mending.cantrips)
    caster.equipment = {**caster.equipment,
        'gear': [*caster.equipment['gear'], *deepcopy(mending.equipment['gear'])]}
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 3, 'y': 8},
        'target': {'x': 19, 'y': 8}, 'keepalive': {'x': 19, 'y': 10}}
    combat.turn_order = [*combat.turn_order[1:], combat.turn_order[0]]
    combat.current_turn_index = len(combat.turn_order)-1
    body['expected_turn_token'] = turn_token(combat)
    enter_combat_clock(session, combat)
    await db_session.commit()
    combat_server_dice(d20=[10])
    rolls = dice_spy(monkeypatch)
    result, _, _ = await cast(client, session, headers, body)
    assert result.json()['damage'] == 0 and result.json()['target_results'] == []
    await refresh(db_session, session, caster, ward, combat)
    application_id, = session.game_state[SOURCE_KEY]['applications']
    cast_record = deepcopy(session.game_state[SOURCE_KEY]['applications'][application_id])
    assert cast_record['space']['location_id'] == 'ice-court'
    assert cast_record['space']['plane'] == 'material'
    assert rolls.call_count == 0
    url = f'/game/combat/{session.id}'
    wrapped = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert wrapped.status_code == 200, wrapped.text
    await refresh(db_session, session, combat)
    assert combat.round_number == 2 and combat.current_turn_index == 0
    before_exit = world_tick(session)

    async def close(current):
        response = await client.post(url+'/end', headers=headers,
            json={'combat_id': current.id, 'request_id': str(uuid4())})
        assert response.status_code == 200 and response.json()['combat_over'], response.text
        assert_public(response.json())
        await refresh(db_session, session, caster, ward)
        return response

    await close(combat)
    saved = deepcopy(session.game_state[SOURCE_KEY]['applications'][application_id])
    assert saved['active'] and saved['clock'] == 'world_time'
    assert saved['world_expires_at_tick'] == before_exit+1
    assert saved['fingerprint'] == cast_record['fingerprint']
    assert world_tick(session) == before_exit
    slots = deepcopy(caster.spell_slots)

    # Exercise the actual public action -> state applicator -> encounter setup
    # chain. The external DM output chooses an authored monster, not hail cells.
    dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
        'action_type': 'exploration', 'narrative': 'A guard arrives in the same court.',
        'player_choices': [], 'companion_reactions': '', 'needs_check': {'required': False},
        'state_delta': {'combat_trigger': True, 'initial_enemies': [{'monster_id': 'court-guard'}],
            'time_cost_minutes': 0}}, ensure_ascii=False)})
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)

    async def reenter(name):
        request = {'session_id': session.id, 'character_id': caster.id,
            'action_text': 'Remain in the court as the guard arrives.', 'idempotency_key': str(uuid4())}
        response = await client.post('/game/action', headers=headers, json=request)
        assert response.status_code == 200 and response.json().get('combat_triggered'), response.text
        assert_public(response.json())
        await refresh(db_session, session, caster, ward)
        current = await db_session.scalar(select(CombatState).where(CombatState.session_id == session.id))
        assert current is not None and current.id != combat.id
        assert session.game_state['location_graph']['current_location_id'] == 'ice-court'
        assert session.game_state['current_plane'] == 'material'
        snapshot = await client.get(url, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert_public(snapshot.json())
        capture(name, snapshot)
        snapshot_before = deepcopy((session.game_state[SOURCE_KEY], world_tick(session), caster.spell_slots,
            current.grid_data, current.entity_positions, current.turn_states))
        count = rolls.call_count
        replay = await client.post('/game/action', headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == response.json(), replay.text
        await refresh(db_session, session, caster, current)
        assert snapshot_before == (session.game_state[SOURCE_KEY], world_tick(session), caster.spell_slots,
            current.grid_data, current.entity_positions, current.turn_states)
        assert rolls.call_count == count
        return current, snapshot.json()

    renewed, public = await reenter('b-reentry-retained-combat-get.json')
    assert world_tick(session) == before_exit
    assert session.game_state[SOURCE_KEY]['applications'][application_id] == saved
    layer, = public['grid_data'][TERRAIN_OVERLAY_KEY]
    assert layer == {'effect': 'ice_storm', 'cells': saved['cells'], 'min_z': 0, 'max_z': 40,
        'expires_on': 'world_time', 'remaining_seconds': 6}
    assert renewed.grid_data[TERRAIN_OVERLAY_KEY] == [layer]
    assert caster.spell_slots == slots and caster.hp_current == ward.hp_current == 100

    # A newly created, untouched encounter can end without paying a second
    # interval. Mending is then the admitted real six-second exploration action.
    await close(renewed)
    assert world_tick(session) == before_exit
    assert session.game_state[SOURCE_KEY]['applications'][application_id] == saved
    dice_before_time = rolls.call_count
    request, started = await start_mending(client, session, caster, headers)
    assert started['credited_rounds'] == 1
    await refresh(db_session, session, caster, ward)
    assert world_tick(session) == saved['world_expires_at_tick']
    ended = session.game_state[SOURCE_KEY]['applications'][application_id]
    assert not ended['active'] and ended['ended_on'] == 'world_time'
    for key in ('fingerprint', 'cells', 'space', 'caster_id', 'world_handoff_tick', 'world_expires_at_tick'):
        assert ended[key] == saved[key]
    assert caster.spell_slots == slots and rolls.call_count == dice_before_time
    ended_before = deepcopy((session.game_state[SOURCE_KEY], world_tick(session), caster.spell_slots))
    duplicate = await client.post(f'/game/sessions/{session.id}/casting/start', headers=headers, json=request)
    assert duplicate.status_code == 200 and duplicate.json() == started, duplicate.text
    public_session = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public_session.status_code == 200, public_session.text
    assert_public(public_session.json())
    capture('b-world-expired-session-get.json', public_session)
    await refresh(db_session, session, caster)
    assert ended_before == (session.game_state[SOURCE_KEY], world_tick(session), caster.spell_slots)
    assert rolls.call_count == dice_before_time

    # Stop the unfinished one-minute repair through its real endpoint, with no
    # extra time, before the next encounter. Never overwrite saved activity state.
    stopped = await client.post(f'/game/sessions/{session.id}/casting/cancel', headers=headers,
        json={'character_id': caster.id, 'request_id': str(uuid4()),
            'casting_id': started['casting_id']})
    assert stopped.status_code == 200, stopped.text
    final_combat, final_public = await reenter('b-reentry-expired-combat-get.json')
    assert final_combat.id != renewed.id
    assert not final_public['grid_data'].get(TERRAIN_OVERLAY_KEY)
    assert not final_combat.grid_data.get(TERRAIN_OVERLAY_KEY)
    assert session.game_state[SOURCE_KEY]['applications'][application_id] == ended
    assert world_tick(session) == before_exit+1 and caster.spell_slots == slots
    assert dm.await_count == 2
