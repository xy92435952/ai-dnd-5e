"""Native Ice Storm contracts using the approved production admission."""
from copy import deepcopy
from hashlib import sha256
import os
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from services.dnd_rules import calc_derived
from services.combat_death_save_service import turn_token
from services.spell_service import SPELL_REGISTRY
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)

pytestmark = pytest.mark.integration
NAME = next(key for key, row in SPELL_REGISTRY.items() if row.get('name_en') == 'Ice Storm')
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', 'area_save_choices', 'save_cover', 'area_save_cover',
    '_object_bindings', 'object_combat', 'area_shared_origin', 'public_visible',
    'ai_spell_continuation', 'pending_ready_spell_hit', 'snapshot_fingerprint',
    '_ice_storm_terrain_sources'}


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


@pytest.fixture
async def ice_battle(db_session, burning_battle):
    from services import combat_ice_storm_rules

    assert combat_ice_storm_rules.ICE_STORM_CUTTING_WORDS_ORDER == 'bludgeoning'
    assert combat_ice_storm_rules.ICE_STORM_POST_COMBAT_POLICY == 'world_clock'
    assert combat_ice_storm_rules.ice_storm_area_enabled()
    return await prepare_ice_scene(db_session, burning_battle)


async def prepare_ice_scene(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.level = 9
    caster.derived = {**calc_derived('Wizard', 9, caster.ability_scores),
        'hp_max': 100, 'speed': 30}
    caster.known_spells = caster.prepared_spells = [NAME]
    caster.spell_slots = {'4th': 2, '5th': 1}
    caster.equipment = {'gear': ['Dust', 'Water']}
    session.game_state = {**session.game_state, 'enemies': [
        enemy('target'), enemy('keepalive')]}
    combat.turn_order = [
        {'character_id': caster.id, 'initiative': 20, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 19, 'is_enemy': False},
        {'character_id': 'target', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'keepalive', 'initiative': 9, 'is_enemy': True}]
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 10, 'y': 5},
        'target': {'x': 11, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    body.pop('area_include_origin', None)
    body.update(spell_name=NAME, spell_level=4, target_ids=[], aoe_center='10_5')
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def cast(client, session, headers, body, route='spell-roll'):
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/'+route, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert_public(response.json())
    if route == 'spell-roll':
        body = {'pending_spell_id': response.json()['pending_spell_id']}
        route = 'spell-confirm'
        response = await client.post(url+'/'+route, headers=headers, json=body)
        assert response.status_code == 200, response.text
        assert_public(response.json())
    capture = os.environ.get('C152_PUBLIC_ARTIFACT_DIR')
    if capture:
        folder = Path(capture)
        folder.mkdir(parents=True, exist_ok=True)
        case = os.environ.get('PYTEST_CURRENT_TEST', 'unknown')
        name = sha256(case.encode()).hexdigest()[:16]
        with (folder/(name+'-response.json')).open('xb') as stream:
            stream.write(response.content)
        with (folder/(name+'-case.txt')).open('x', encoding='utf-8') as stream:
            stream.write(case)
    return response, url+'/'+route, body


async def replay_readonly(client, db, session, caster, ward, combat, headers,
        response, route, command, rolls):
    await refresh(db, session, caster, ward, combat)
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, ward.hp_current))
    count = rolls.call_count
    replay = await client.post(route, headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    assert_public(replay.json())
    for path in (f'/game/combat/{session.id}', f'/game/sessions/{session.id}'):
        current = await client.get(path, headers=headers)
        assert current.status_code == 200, current.text
        assert_public(current.json())
    await refresh(db, session, caster, ward, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, caster.spell_slots, ward.hp_current)
    assert rolls.call_count == count


@pytest.mark.parametrize('level,route,d8_count,failed_damage,saved_damage', [
    (4, 'spell', 2, 8, 4), (5, 'spell-roll', 3, 10, 5)])
async def test_two_types_shared_once_save_half_then_only_cold_resistance(
        client, db_session, ice_battle, combat_server_dice, monkeypatch,
        level, route, d8_count, failed_damage, saved_damage):
    session, caster, combat, headers, body, ward = ice_battle
    ward.derived = {**ward.derived, 'resistances': ['cold']}
    actors = deepcopy(session.game_state['enemies'])
    actors[0]['resistances'] = ['cold']
    session.game_state = {**session.game_state, 'enemies': actors}
    body['spell_level'] = level
    await db_session.commit()
    combat_server_dice(d20=[20, 1], damage=[2])
    rolls = dice_spy(monkeypatch)
    response, route_url, command = await cast(client, session, headers, body, route)
    rows = {row['target_id']: row for row in response.json()['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {
        ward.id: saved_damage, 'target': failed_damage}, response.text
    assert rows[ward.id]['save']['success'] and not rows['target']['save']['success']
    assert rows[ward.id]['save']['ability'] == rows['target']['save']['ability'] == 'dex'
    assert rows[ward.id]['save']['dc'] == rows['target']['save']['dc'] == 16
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 100-saved_damage and caster.hp_current == 100
    assert session.game_state['enemies'][0]['hp_current'] == 100-failed_damage
    assert caster.spell_slots == ({'4th': 1, '5th': 1} if level == 4 else {'4th': 2, '5th': 0})
    assert caster.equipment == {'gear': ['Dust', 'Water']}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 2 and calls.count((1, 8)) == d8_count
    assert calls.count((1, 6)) == 4 and len(calls) == 6+d8_count
    await replay_readonly(client, db_session, session, caster, ward, combat, headers,
        response, route_url, command, rolls)


async def test_native_cylinder_includes_center_radius_and_height_boundary_not_wall_shadow(
        client, db_session, ice_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = ice_battle
    identities = ('boundary', 'too_high', 'outside_circle', 'wall_shadow', 'keepalive')
    session.game_state = {**session.game_state, 'enemies': [enemy(key) for key in identities]}
    combat.turn_order = combat.turn_order[:2] + [
        {'character_id': key, 'initiative': 10-index, 'is_enemy': True}
        for index, key in enumerate(identities)]
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 10, 'y': 5},
        'boundary': {'x': 10, 'y': 9, 'z': 40},
        'too_high': {'x': 10, 'y': 7, 'z': 45},
        'outside_circle': {'x': 14, 'y': 6},
        'wall_shadow': {'x': 12, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    combat.grid_data = {**combat.grid_data, '11_5': 'wall'}
    # The supplied target does not replace actual cylinder membership.
    body['target_ids'] = ['outside_circle']
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[2])
    rolls = dice_spy(monkeypatch)
    response, route, command = await cast(client, session, headers, body)
    rows = {row['target_id']: row for row in response.json()['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {ward.id: 12, 'boundary': 12}, response.text
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 88 and caster.hp_current == 100
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        key: 88 if key == 'boundary' else 100 for key in identities}
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 2 and calls.count((1, 8)) == 2 and calls.count((1, 6)) == 4
    await replay_readonly(client, db_session, session, caster, ward, combat, headers,
        response, route, command, rolls)


async def test_empty_hail_uses_real_movement_until_original_caster_next_end_without_stacking(
        client, db_session, ice_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    from services import ai_combat_agent

    session, caster, combat, headers, body, ward = ice_battle
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 5, 'y': 5},
        'target': {'x': 19, 'y': 8}, 'keepalive': {'x': 19, 'y': 10}}
    combat.grid_data = {**combat.grid_data, '7_5': 'difficult', '13_5': 'wall'}
    await db_session.commit()
    combat_server_dice(d20=[20], damage=[2])
    rolls = dice_spy(monkeypatch)
    response, route, command = await cast(client, session, headers, body)
    assert response.json()['target_results'] == [] and response.json()['damage'] == 0
    assert not response.json().get('pending_defense') and not response.json().get('pending_save')
    assert rolls.call_count == 0

    await replay_readonly(client, db_session, session, caster, ward, combat, headers,
        response, route, command, rolls)
    url = f'/game/combat/{session.id}'

    async def overlays():
        public = await client.get(url, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
        grid = public.json()['grid_data']
        assert grid['7_5'] == 'difficult' and grid['13_5'] == 'wall'
        return [row for row in grid.get('_terrain_overlays', []) if row['effect'] == 'ice_storm']

    assert any('6_5' in row['cells'] for row in await overlays())
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    assert await overlays()  # Casting-turn end does not expire the hail.
    for x, expected in ((6, 2), (7, 4)):
        movement = await client.post(url+'/move', headers=headers, json={
            'entity_id': ward.id, 'to_x': x, 'to_y': 5,
            **await combat_turn_intent(session.id)})
        assert movement.status_code == 200, movement.text
        await refresh(db_session, combat)
        assert combat.turn_states[ward.id]['movement_used'] == expected
    # Existing difficult terrain plus hail still costs only two per entered cell.
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', AsyncMock(
        return_value={'action_type': 'dodge', '_planned': True}))
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    for _ in range(2):
        await refresh(db_session, combat)
        advanced = await client.post(url+'/ai-turn', headers=headers,
            json={'expected_turn_token': turn_token(combat)})
        assert advanced.status_code == 200, advanced.text
    await refresh(db_session, combat)
    assert combat.round_number == 2 and combat.current_turn_index == 0
    assert await overlays()  # Original caster next-start alone is not expiry.
    moved = await client.post(url+'/move', headers=headers, json={
        'entity_id': caster.id, 'to_x': 6, 'to_y': 5,
        **await combat_turn_intent(session.id)})
    assert moved.status_code == 200, moved.text
    await refresh(db_session, combat)
    assert combat.turn_states[caster.id]['movement_used'] == 4
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    assert await overlays() == []
    for x, expected in ((8, 1), (7, 3)):
        moved = await client.post(url+'/move', headers=headers, json={
            'entity_id': ward.id, 'to_x': x, 'to_y': 5,
            **await combat_turn_intent(session.id)})
        assert moved.status_code == 200, moved.text
        await refresh(db_session, combat)
        assert combat.turn_states[ward.id]['movement_used'] == expected
    assert rolls.call_count == 0


async def test_player_ready_fixed_cylinder_keeps_paid_level_components_and_original_dc(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.spell_service import spell_service

    session, caster, combat, headers, _, mover = ice_battle
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, mover.id: {'x': 3, 'y': 8},
        'target': {'x': 10, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[2])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': NAME, 'spell_level': 4, 'aoe_center': '10_5',
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    declared = await client.post(url+'/ready-action', headers=headers, json=declaration)
    assert declared.status_code == 200, declared.text
    assert_public(declared.json())
    await refresh(db_session, caster, combat)
    saved = deepcopy(combat.turn_states[caster.id]['ready_action'])
    assert saved['area_spell_policy'] == 1 and saved['aoe_center'] == '10_5'
    assert saved['area_cast_snapshot']['spell_level'] == 4
    assert saved['area_cast_snapshot']['damage_schema'] == 'ice_storm_mixed_v1'
    assert saved['area_cast_snapshot']['spell_context']['spell_save_dc'] == 16
    assert 'area_plan' not in saved and rolls.call_count == 0
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    caster.known_spells = caster.prepared_spells = []
    caster.equipment = {}
    await db_session.commit()
    original_get = spell_service.get

    def changed_catalog(name):
        spell = original_get(name)
        return {**spell, 'damage_dice': '99d8+99d6', 'upcast_dice': '9d6', 'save': 'con'} \
            if spell and spell.get('name_en') == 'Ice Storm' else spell

    monkeypatch.setattr(spell_service, 'get', changed_catalog)
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 4, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    prompt = public.json()['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome, = parent.json()['ready_action_results']
    row, = outcome['target_results']
    assert row['target_id'] == 'target' and row['damage'] == 12
    assert row['save']['dc'] == 16 and row['save']['ability'] == 'dex'
    await refresh(db_session, session, caster, mover, combat)
    assert session.game_state['enemies'][0]['hp_current'] == 88
    assert caster.hp_current == mover.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 4, 'y': 8}
    assert caster.spell_slots == {'4th': 1, '5th': 1} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 1 and calls.count((1, 8)) == 2 and calls.count((1, 6)) == 4
    await replay_readonly(client, db_session, session, caster, mover, combat, headers,
        released, url+'/reaction', answer, rolls)
    assert (await client.post(url+'/move', headers=headers, json=movement)).json() == parent.json()
    assert (await client.post(url+'/ready-action', headers=headers, json=declaration)).json() == declared.json()
    assert rolls.call_count == len(calls)


async def test_enemy_existing_paid_ready_fixed_center_does_not_hit_movement_trigger(
        client, db_session, ice_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service

    session, caster, combat, headers, _, mover = ice_battle
    derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 16}
    actor = enemy('target', level=9, known_spells=[NAME], spell_slots={'4th': 1},
        derived=derived, concentration=build_ready_spell_concentration_name(NAME))
    # Trusted already-paid enemy frame; no autonomous enemy declaration claimed.
    held = build_ready_spell_payload(actor_id='target', actor_name=actor['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=4,
        trigger_match='any_movement', slot_already_consumed=True, slot_key='4th', slots_remaining=1)
    held.update(area_spell_policy=1, aoe_center='10_5',
        area_cast_snapshot=capture_area_cast(actor, spell_service.get(NAME), 4, derived))
    actor['derived'] = {**derived, 'spell_save_dc': 99}
    actor['known_spells'] = []
    session.game_state = {**session.game_state, 'enemies': [actor, enemy('keepalive')]}
    combat.entity_positions = {'target': {'x': 2, 'y': 5}, caster.id: {'x': 10, 'y': 5},
        mover.id: {'x': 15, 'y': 5}, 'keepalive': {'x': 19, 'y': 10}}
    combat.turn_states = {'target': {'action_used': True, 'ready_action': held}}
    combat.current_turn_index = 1
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[2])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 16, 'to_y': 5,
        **await combat_turn_intent(session.id)}
    released = await client.post(url+'/move', headers=headers, json=movement)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    outcome, = released.json()['ready_action_results']
    row, = outcome['target_results']
    assert row['target_id'] == caster.id and row['damage'] == 12
    assert row['save']['dc'] == 16 and row['save']['ability'] == 'dex'
    await refresh(db_session, session, caster, mover, combat)
    assert caster.hp_current == 88 and mover.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 16, 'y': 5}
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    assert session.game_state['enemies'][0]['concentration'] is None
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 1 and calls.count((1, 8)) == 2 and calls.count((1, 6)) == 4
    await replay_readonly(client, db_session, session, caster, mover, combat, headers,
        released, url+'/move', movement, rolls)


async def test_actual_enemy_ai_chooses_target_ground_center_and_keeps_mixed_report(
        client, db_session, ice_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent

    session, hero, combat, headers, _, ward = ice_battle
    actor = enemy('target', level=9, known_spells=[NAME], spell_slots={'4th': 2},
        equipment={'gear': ['Dust', 'Water']}, ability_scores=deepcopy(hero.ability_scores),
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 16, 'spell_ability': 'int'})
    session.game_state = {**session.game_state, 'enemies': [actor, enemy('keepalive')]}
    hero.derived = {**hero.derived, 'resistances': ['cold']}
    combat.entity_positions = {'target': {'x': 2, 'y': 5},
        hero.id: {'x': 10, 'y': 5, 'z': 20}, ward.id: {'x': 10, 'y': 7, 'z': 45},
        'keepalive': {'x': 12, 'y': 5}}
    combat.grid_data = {**combat.grid_data, '11_5': 'wall'}
    combat.current_turn_index = 2
    await db_session.commit()
    # The planner supplies a creature but no point. Actual AI integration must
    # derive its XY ground center, not use target z20 as an illegal circle.
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': hero.id, 'spell_level': 4, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[2])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    final = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert final.status_code == 200, final.text
    assert_public(final.json())
    report = final.json()['dice_result']
    assert report['type'] == 'ai_spell' and report['spell']['spell_name'] == NAME
    assert report['spell']['spell_level'] == 4 and report['spell']['save'] == 'dex'
    row, = final.json()['target_results']
    assert row['target_id'] == hero.id and row['damage'] == 8
    assert row['save']['dc'] == 16 and not row['save']['success']
    components = report['dice']['damage_components']
    assert {item['damage_type']: item['damage'] for item in components} == {
        'bludgeoning': 4, 'cold': 8}
    assert report['dice']['base_roll']['notation'] == '2d8+4d6'
    assert report['dice']['base_roll']['total'] == 12
    assert report['dice']['extra_rolls'] == []
    await refresh(db_session, session, hero, ward, combat)
    assert hero.hp_current == 92 and ward.hp_current == 100
    assert all(actor['hp_current'] == 100 for actor in session.game_state['enemies'])
    assert session.game_state['enemies'][0]['spell_slots'] == {'4th': 1}
    assert combat.turn_states['target']['action_used'] and combat.current_turn_index == 3
    assert not final.json().get('combat_over') and decision.await_count == 1
    calls = [call.args for call in rolls.call_args_list]
    assert calls.count((1, 20)) == 1 and calls.count((1, 8)) == 2 and calls.count((1, 6)) == 4
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, hero.hp_current, ward.hp_current))
    # Existing completed ordinary AI-turn tokens reject stale commands; unlike
    # an explicitly saved reaction receipt, they are not replayable HTTP200.
    replay = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert replay.status_code == 409 and 'stale' in replay.text, replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    await refresh(db_session, session, hero, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        combat.current_turn_index, hero.hp_current, ward.hp_current)
    assert decision.await_count == 1 and rolls.call_count == len(calls)


@pytest.mark.parametrize('policy', ['world_clock', 'combat_end'])
async def test_real_untouched_round_exit_obeys_explicit_candidate_hail_policy(
        client, db_session, ice_battle, combat_turn_intent, monkeypatch, policy):
    from services import combat_ice_storm_rules
    from services.combat_ice_storm_terrain_service import SOURCE_KEY
    from services.long_casting_clock_service import enter_combat_clock, world_tick

    session, caster, combat, headers, body, ward = ice_battle
    monkeypatch.setattr(combat_ice_storm_rules, 'ICE_STORM_POST_COMBAT_POLICY', policy)
    combat.entity_positions = {caster.id: {'x': 3, 'y': 5}, ward.id: {'x': 3, 'y': 8},
        'target': {'x': 19, 'y': 8}, 'keepalive': {'x': 19, 'y': 10}}
    # Initial trusted initiative puts the caster last. A real end-turn wraps
    # into untouched R2, so the subsequent real /end adds zero game intervals.
    combat.turn_order = [*combat.turn_order[1:], combat.turn_order[0]]
    combat.current_turn_index = 3
    body['expected_turn_token'] = turn_token(combat)
    enter_combat_clock(session, combat)
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    first, _, _ = await cast(client, session, headers, body)
    assert first.json()['damage'] == 0 and first.json()['target_results'] == []
    await refresh(db_session, session, caster, combat)
    applications = session.game_state[SOURCE_KEY]['applications']
    application_id, = applications
    original = deepcopy(applications[application_id])
    assert original['active'] and original['caster_id'] == caster.id
    assert '10_5' in original['cells'] and original['clock'] == 'caster_next_turn_end'
    assert caster.spell_slots == {'4th': 1, '5th': 1} and rolls.call_count == 0
    url = f'/game/combat/{session.id}'
    before_wrap = world_tick(session)
    advanced = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert advanced.status_code == 200, advanced.text
    await refresh(db_session, session, caster, combat)
    assert combat.round_number == 2 and combat.current_turn_index == 0
    assert combat.turn_order[0]['character_id'] == ward.id
    assert not combat.turn_states[ward.id].get('action_used')
    assert world_tick(session) == before_wrap+1
    assert session.game_state[SOURCE_KEY]['applications'][application_id]['active']
    before_exit = world_tick(session)
    command = {'combat_id': combat.id, 'request_id': str(uuid4())}
    ended = await client.post(url+'/end', headers=headers, json=command)
    assert ended.status_code == 200 and ended.json()['combat_over'], ended.text
    assert_public(ended.json())
    await refresh(db_session, session, caster, ward)
    assert not session.combat_active and world_tick(session) == before_exit
    applications = session.game_state[SOURCE_KEY]['applications']
    assert set(applications) == {application_id}
    row = applications[application_id]
    assert row['handoff_policy'] == policy and row['fingerprint'] == original['fingerprint']
    assert row['cells'] == original['cells'] and row['caster_id'] == caster.id
    if policy == 'world_clock':
        assert row['active'] and row['clock'] == 'world_time'
        assert row['world_handoff_tick'] == before_exit
        assert row['world_expires_at_tick'] == before_exit+1
    else:
        assert not row['active'] and row['ended_on'] == 'combat_end'
        assert 'world_expires_at_tick' not in row
    assert caster.spell_slots == {'4th': 1, '5th': 1}
    assert caster.hp_current == ward.hp_current == 100 and rolls.call_count == 0
    frozen = deepcopy((session.game_state, session.combat_revision, caster.spell_slots))
    public = await client.get(f'/game/sessions/{session.id}', headers=headers)
    assert public.status_code == 200, public.text
    assert_public(public.json())
    replay = await client.post(url+'/end', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == ended.json(), replay.text
    await refresh(db_session, session, caster)
    assert frozen == (session.game_state, session.combat_revision, caster.spell_slots)
    assert world_tick(session) == before_exit and rolls.call_count == 0
