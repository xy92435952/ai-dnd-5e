"""Native acceptance of approved defaults, without policy or admission patches.

RNG/external narration remain local doubles. This file never sets the Fireball
or Ice Storm policy constants, and does not use the candidate ice_battle fixture.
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

from models import CombatState, GameLog, Module
from services.combat_death_save_service import turn_token
from services.combat_ice_storm_terrain_service import SOURCE_KEY, TERRAIN_OVERLAY_KEY
from services.dnd_rules import calc_derived
from services.location_graph_service import build_location_graph_from_module
from services.long_casting_clock_service import enter_combat_clock, world_tick
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)
from tests.integration.test_ice_storm_152_acceptance import prepare_ice_scene
from tests.integration.test_ice_storm_cw_http_152 import state
from tests.integration.test_long_casting_player import start as start_mending
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', 'save_cover', 'area_save_cover',
    'area_shared_origin', 'area_shared_cutting_words_complete', 'single_attack',
    'single_damage', 'single_cast_snapshot', 'toll_cast_snapshot', 'toll_target_facts',
    'toll_spell_policy', '_ice_storm_terrain_sources', 'wild_magic_parent',
    'wild_magic_ready_parent', 'wild_magic_cast_state', 'wild_magic_deferred_resolution',
    'wild_magic_declaration_snapshot', '_object_bindings', 'object_combat'}


def assert_public(value):
    if isinstance(value, dict):
        assert not PRIVATE.intersection(value), PRIVATE.intersection(value)
        assert not (isinstance(value.get('continuation'), dict)
            and value['continuation'].get('kind') == 'spell_save')
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


def capture(name, response):
    folder = os.environ.get('C_E01_PUBLIC_ARTIFACT_DIR')
    if folder:
        target = Path(folder)
        target.mkdir(parents=True, exist_ok=True)
        with (target/name).open('xb') as stream:
            stream.write(response.content)


@pytest.fixture(autouse=True)
def approved_defaults():
    from services import combat_fireball_target_service as fire
    from services import combat_ice_storm_rules as ice
    assert fire.FIREBALL_SPREAD_RULE == 'radius_only'
    assert ice.ICE_STORM_CUTTING_WORDS_ORDER == 'bludgeoning'
    assert ice.ICE_STORM_POST_COMBAT_POLICY == 'world_clock'
    assert ice.ice_storm_area_enabled()


@pytest.fixture
async def approved_ice_battle(db_session, burning_battle):
    return await prepare_ice_scene(db_session, burning_battle)


async def cast(client, session, headers, body):
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    response = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert response.status_code == 200, response.text
    assert_public(response.json())
    return response, url+'/spell-confirm', command


async def test_actual_catalog_exposes_enabled_rules_and_original_toll_provenance(client):
    for index, url in enumerate(('/game/spells', '/game/spells/class/Wizard')):
        response = await client.get(url)
        assert response.status_code == 200, response.text
        rows = {row['name_en']: row for row in response.json()}
        assert rows['Fireball']['fireball_spread_rule'] == 'radius_only'
        assert rows['Ice Storm']['area_shape'] == 'cylinder'
        assert 'fireball_spread_rule' not in rows['Ice Storm']
        assert 'area_shape' not in rows['Fireball']
        for name in ('Fireball', 'Ice Storm', 'Toll the Dead'):
            assert rows[name]['support']['combat_mode'] == 'action'
        toll = rows['Toll the Dead']
        assert toll['identity']['spell_id'] == '5e_2014:spell:toll-the-dead'
        assert toll['save'] == 'wis' and toll['damage_type'] == 'necrotic'
        assert toll['component_definition']['components'] == ['V', 'S']
        assert toll['component_definition']['verification'] == 'third_party_hosted_original_book_component_header'
        assert toll['component_definition']['source_url'].startswith('https://fliphtml5.com/fqnlh/lnee/')
        capture(f'c-default-catalog-{index}.json', response)


async def test_default_fireball_reaches_target_when_detour_exceeds_four_steps(
        client, db_session, burning_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = burning_battle
    caster.known_spells = caster.prepared_spells = ['火球术']
    caster.spell_slots = {'3rd': 2}
    caster.equipment = {'gear': ['Component Pouch']}
    session.game_state = {**session.game_state, 'enemies': [enemy('detour'), enemy('outside')]}
    combat.turn_order = combat.turn_order[:2] + [
        {'character_id': 'detour', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'outside', 'initiative': 9, 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 2, 'y': 6}, ward.id: {'x': 2, 'y': 1},
        'detour': {'x': 11, 'y': 6}, 'outside': {'x': 12, 'y': 7}}
    combat.grid_data = {**combat.grid_data, **{f'9_{y}': 'wall' for y in range(4, 9)}}
    body.update(spell_name='火球术', spell_level=3, target_ids=[], aoe_center='8_6')
    body.pop('area_include_origin', None)
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    result, route, command = await cast(client, session, headers, body)
    assert {row['target_id']: row['damage'] for row in result.json()['target_results']} == {'detour': 24}
    assert result.json()['dice_detail']['area_center'] == {'x': 8, 'y': 6}
    await refresh(db_session, session, caster, combat, ward)
    assert {actor['id']: actor['hp_current'] for actor in session.game_state['enemies']} == {
        'detour': 76, 'outside': 100}
    assert caster.hp_current == ward.hp_current == 100 and caster.spell_slots == {'3rd': 1}
    assert [call.args for call in rolls.call_args_list] == [(1, 20), *[(1, 6)]*8]
    before = await state(db_session, session, combat, [caster, ward])
    assert (await client.post(route, headers=headers, json=command)).json() == result.json()
    snapshot = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert_public(snapshot.json())
    assert await state(db_session, session, combat, [caster, ward]) == before
    assert rolls.call_count == 9
    capture('c-default-fireball-response.json', result)
    capture('c-default-fireball-session.json', snapshot)


async def test_default_cw_removes_bludgeoning_before_cold_and_replays_public_original_roll(
        client, db_session, approved_ice_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, bard = approved_ice_battle
    bard.char_class, bard.subclass, bard.level = 'Bard', 'Lore', 5
    bard.derived = {**calc_derived('Bard', 5, bard.ability_scores, 'Lore'), 'hp_max': 100}
    bard.class_resources = {'bardic_inspiration_remaining': 2}
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['resistances'] = ['cold']
    session.game_state = {**session.game_state, 'enemies': actors}
    combat.entity_positions = {**combat.entity_positions, bard.id: {'x': 5, 'y': 5}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4, 4, 3, 3, 3, 3, 4])
    rolls = dice_spy(monkeypatch)
    waiting, route, command = await cast(client, session, headers, body)
    assert waiting.json()['pending_defense'] and waiting.json()['damage'] == 0, waiting.text
    await refresh(db_session, caster, session, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 100 and caster.spell_slots['4th'] == 1
    url = f'/game/combat/{session.id}'
    snapshot = await client.get(url, headers=headers)
    assert snapshot.status_code == 200, snapshot.text
    assert_public(snapshot.json())
    prompt = snapshot.json()['turn_states'][bard.id]['pending_attack_reaction']
    assert prompt['trigger'] == 'area_shared_damage' and prompt['attacker_id'] == caster.id
    choice = {'character_id': bard.id, 'combat_id': combat.id, 'reaction_type': 'cutting_words_damage',
        'target_id': caster.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    final = await client.post(url+'/reaction', headers=headers, json=choice)
    assert final.status_code == 200 and not final.json()['pending_defense'], final.text
    assert_public(final.json())
    assert {row['target_id']: row['damage'] for row in final.json()['target_results']} == {'target': 10}
    assert final.json()['reaction_effect']['cutting_words']['roll'] == 4
    await refresh(db_session, session, caster, bard, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 90
    assert bard.hp_current == 100 and bard.class_resources['bardic_inspiration_remaining'] == 1
    assert combat.turn_states[bard.id]['reaction_used'] and caster.spell_slots['4th'] == 1
    assert [call.args for call in rolls.call_args_list] == [
        (1, 20), (1, 8), (1, 8), *[(1, 6)]*4, (1, 8)]
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    stored, = [row['dice_result']['dice'] for row in public.json()['logs']
        if (row.get('dice_result') or {}).get('dice', {}).get('cutting_words_choices')]
    assert [(part['damage_type'], part['damage']) for part in stored['damage_components']] == [
        ('bludgeoning', 8), ('cold', 12)]
    assert stored['shared_damage_reduction'] == 4
    before = await state(db_session, session, combat, [caster, bard])
    assert (await client.post(url+'/reaction', headers=headers, json=choice)).json() == final.json()
    completed = await client.post(route, headers=headers, json=command)
    assert completed.status_code == 200 and not completed.json()['pending_defense'], completed.text
    assert (await client.post(route, headers=headers, json=command)).json() == completed.json()
    assert await state(db_session, session, combat, [caster, bard]) == before
    assert rolls.call_count == 8
    capture('c-default-cw-response.json', final)
    capture('c-default-cw-session.json', public)


async def test_default_world_clock_keeps_hail_on_reentry_then_real_six_seconds_expires(
        client, db_session, approved_ice_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.langgraph_client import langgraph_client

    session, caster, combat, headers, body, ward = approved_ice_battle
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

    renewed, public = await reenter('c-default-reentry-retained-combat-get.json')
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
    capture('c-default-world-expired-session-get.json', public_session)
    await refresh(db_session, session, caster)
    assert ended_before == (session.game_state[SOURCE_KEY], world_tick(session), caster.spell_slots)
    assert rolls.call_count == dice_before_time

    # Stop the unfinished one-minute repair through its real endpoint, with no
    # extra time, before the next encounter. Never overwrite saved activity state.
    stopped = await client.post(f'/game/sessions/{session.id}/casting/cancel', headers=headers,
        json={'character_id': caster.id, 'request_id': str(uuid4()),
            'casting_id': started['casting_id']})
    assert stopped.status_code == 200, stopped.text
    final_combat, final_public = await reenter('c-default-reentry-expired-combat-get.json')
    assert final_combat.id != renewed.id
    assert not final_public['grid_data'].get(TERRAIN_OVERLAY_KEY)
    assert not final_combat.grid_data.get(TERRAIN_OVERLAY_KEY)
    assert session.game_state[SOURCE_KEY]['applications'][application_id] == ended
    assert world_tick(session) == before_exit+1 and caster.spell_slots == slots
    assert dm.await_count == 2
