"""Independent native HTTP acceptance for the Thunderwave 148 package.

Trusted fixture entities are isolated. Geometry, saves, damage and forced
movement are never replaced by test doubles; only narration and dice are fixed.
"""
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401
from tests.integration.test_burning_hands_147_acceptance import (
    burning_battle, dice_spy, enemy, refresh,  # noqa: F401
)

pytestmark = pytest.mark.integration
NAME = '雷鸣波'
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', 'save_cover', 'area_save_cover',
    '_object_bindings', 'object_combat', 'area_shared_origin',
    'area_shared_cutting_words_complete', 'ai_spell_continuation',
    'pending_ready_spell_hit', 'push_origins', 'sound_heard_by',
    'battle_position', 'movement_applications', 'snapshot_fingerprint',
    'staged_position', 'staged_geometry_revision'}


def dictionaries(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from dictionaries(child)
    elif isinstance(value, list):
        for child in value:
            yield from dictionaries(child)


def assert_public(value):
    for row in dictionaries(value):
        assert not PRIVATE.intersection(row), PRIVATE.intersection(row)
        assert not (isinstance(row.get('continuation'), dict)
            and row['continuation'].get('kind') == 'spell_save')


def boom(value):
    rows = [row for row in dictionaries(value)
        if row.get('effect') == 'thunderous_boom']
    assert rows, value
    assert all(row['range_ft'] == 300 for row in rows)
    return rows[0]


@pytest.fixture
async def thunder_battle(db_session, burning_battle):
    session, caster, combat, headers, body, ward = burning_battle
    caster.known_spells = caster.prepared_spells = [NAME]
    ward.ability_scores = {**ward.ability_scores, 'con': 10}
    ward.derived = {**ward.derived, 'ability_modifiers': {'con': 0, 'dex': 0}}
    ward.proficient_saves = ['int', 'wis']
    combat.turn_order = [
        {'character_id': caster.id, 'initiative': 20, 'is_enemy': False},
        {'character_id': ward.id, 'initiative': 19, 'is_enemy': False},
        {'character_id': 'target', 'initiative': 10, 'is_enemy': True},
        {'character_id': 'outside', 'initiative': 9, 'is_enemy': True}]
    session.game_state = {**session.game_state,
        'enemies': [enemy('target'), enemy('outside')]}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        ward.id: {'x': 5, 'y': 4}, 'target': {'x': 6, 'y': 5},
        'outside': {'x': 8, 'y': 5}}
    body.update(spell_name=NAME, spell_level=1, target_ids=[],
        aoe_center='5_5', area_include_origin=False, area_face_offset_ft=0)
    await db_session.commit()
    return session, caster, combat, headers, body, ward


async def test_native_cube_con_damage_push_and_replay(client, db_session,
        thunder_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = thunder_battle
    # A half-cover cell must not add a DEX-only bonus to this CON save.
    combat.grid_data = {**combat.grid_data, '5_4': 'half_cover'}
    await db_session.commit()
    combat_server_dice(d20=[14, 18], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    response = await client.post(url+'/spell', headers=headers, json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert not result.get('pending_movement') and not result.get('pending_save')
    assert_public(result)
    rows = {row['target_id']: row for row in result['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {ward.id: 6, 'target': 3}
    assert rows[ward.id]['save']['ability'] == 'con'
    assert rows[ward.id]['save']['total'] == 14
    assert rows[ward.id]['save'].get('cover_bonus', 0) == 0
    assert rows['target']['save']['success'] is True
    assert boom(result)['origin'] == {'x': 4, 'y': 5}
    await refresh(db_session, session, caster, ward, combat)
    assert ward.hp_current == 94 and caster.hp_current == 100
    assert {e['id']: e['hp_current'] for e in session.game_state['enemies']} == {
        'target': 97, 'outside': 100}
    assert combat.entity_positions[ward.id] == {'x': 7, 'y': 2}
    assert combat.entity_positions['target'] == {'x': 6, 'y': 5}
    assert not combat.turn_states.get(ward.id, {}).get('movement_used', 0)
    assert not combat.turn_states.get(ward.id, {}).get('reaction_used')
    assert caster.spell_slots == {'1st': 2, '2nd': 2}
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    saved = deepcopy((session.game_state, session.combat_revision,
        combat.turn_states, combat.entity_positions, caster.spell_slots, ward.hp_current))
    count = rolls.call_count
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    assert_public(replay.json())
    await refresh(db_session, session, caster, ward, combat)
    assert saved == (session.game_state, session.combat_revision,
        combat.turn_states, combat.entity_positions, caster.spell_slots, ward.hp_current)
    assert rolls.call_count == count


async def test_empty_cube_still_emits_saved_boom_without_damage_dice(client,
        db_session, thunder_battle, monkeypatch):
    session, caster, combat, headers, body, ward = thunder_battle
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        ward.id: {'x': 2, 'y': 5}, 'target': {'x': 12, 'y': 5},
        'outside': {'x': 14, 'y': 5}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    assert_public(prepared.json())
    await refresh(db_session, caster)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    command = {'pending_spell_id': prepared.json()['pending_spell_id']}
    response = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['target_results'] == [] and result['damage'] == 0
    assert not result.get('pending_defense') and not result.get('pending_movement')
    assert boom(result)['origin'] == {'x': 4, 'y': 5}
    assert_public(result)
    assert rolls.call_count == 0
    await refresh(db_session, caster, ward, session, combat)
    assert caster.spell_slots == {'1st': 2, '2nd': 2}
    assert caster.hp_current == ward.hp_current == 100
    assert all(e['hp_current'] == 100 for e in session.game_state['enemies'])
    replay = await client.post(url+'/spell-confirm', headers=headers, json=command)
    assert replay.status_code == 200 and replay.json() == result, replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        public = await client.get(path, headers=headers)
        assert public.status_code == 200, public.text
        assert_public(public.json())
    assert rolls.call_count == 0


async def test_ai_saved_cube_resumes_under_current_driver_once(client,
        db_session, thunder_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, caster, combat, headers, _, ward = thunder_battle
    guest = User(id=str(uuid4()), username='c148-driver-'+uuid4().hex, password_hash='unused')
    db_session.add(guest)
    await db_session.flush()
    guest_headers = {'Authorization': f'Bearer {create_token(guest.id, guest.username)}'}
    session.is_multiplayer, session.host_user_id = True, caster.user_id
    ward.user_id = guest.id
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    set_character_control(session, ward, user_id=guest.id)
    db_session.add_all([
        SessionMember(session_id=session.id, user_id=caster.user_id,
            character_id=caster.id, role='host', last_seen_at=datetime.utcnow()),
        SessionMember(session_id=session.id, user_id=guest.id,
            character_id=ward.id, role='player', last_seen_at=datetime.utcnow())])
    session.game_state = {**session.game_state, 'enemies': [enemy('target',
        name='C148 enemy caster', level=5, known_spells=[NAME],
        spell_slots={'1st': 2}, equipment={},
        derived={'hp_max': 100, 'ac': 10, 'spell_save_dc': 15})]}
    combat.turn_order = [{'character_id': 'target', 'is_enemy': True},
        {'character_id': caster.id, 'is_player': True},
        {'character_id': ward.id, 'is_player': True}]
    combat.current_turn_index = 0
    combat.entity_positions = {'target': {'x': 4, 'y': 5},
        caster.id: {'x': 6, 'y': 5}, ward.id: {'x': 6, 'y': 6}}
    await db_session.commit()
    decision = AsyncMock(return_value={'action_type': 'spell', 'action_name': NAME,
        'target_id': caster.id, 'spell_level': 1, 'aoe_center': '5_5',
        'area_include_origin': False, 'area_face_offset_ft': 1.25, '_planned': True})
    monkeypatch.setattr(ai_combat_agent, 'get_ai_decision', decision)
    monkeypatch.setattr(ai_combat_agent, 'calc_difficulty', lambda _: 'normal')
    combat_server_dice(d20=[1], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    command = {'expected_turn_token': turn_token(combat)}
    waiting = await client.post(url+'/ai-turn', headers=headers, json=command)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    assert_public(waiting.json())
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    transferred = await client.post(f'/game/rooms/{session.id}/transfer', headers=headers,
        json={'new_host_user_id': guest.id})
    assert transferred.status_code == 200, transferred.text
    count = rolls.call_count
    assert (await client.post(url+'/ai-turn', headers=headers, json=command)).status_code == 403
    held = await client.post(url+'/ai-turn', headers=guest_headers, json=command)
    assert held.status_code == 409, held.text  # Existing saved pure-save root guard.
    assert rolls.call_count == count and decision.await_count == 1
    public = (await client.get(url, headers=guest_headers)).json()
    assert_public(public)
    prompt = public['turn_states'][ward.id]['pending_indomitable']
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    assert (await client.post(url+'/reaction', headers=headers, json=answer)).status_code == 403
    final = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert final.status_code == 200 and not final.json().get('pending_save'), final.text
    assert {row['target_id']: row['damage'] for row in final.json()['target_results']} == {
        caster.id: 6, ward.id: 6}
    assert_public(final.json())
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 94
    assert combat.entity_positions[caster.id] == {'x': 8, 'y': 5}
    assert combat.entity_positions[ward.id] == {'x': 8, 'y': 7}
    assert boom(final.json())['origin'] == {'x': 4, 'y': 5}
    assert ward.class_resources['indomitable_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert not any(ts.get('pending_indomitable') or ts.get('ai_spell_continuation')
        for ts in combat.turn_states.values())
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, ward.hp_current))
    count = rolls.call_count
    replay = await client.post(url+'/reaction', headers=guest_headers, json=answer)
    assert replay.status_code == 200 and not replay.json().get('pending_save'), replay.text
    assert_public(replay.json())
    await refresh(db_session, session, caster, ward, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        caster.hp_current, ward.hp_current)
    assert rolls.call_count == count and decision.await_count == 1

async def declare_cube(client, battle, *, include_origin=False, offset=2.5):
    session, caster, combat, headers, _, mover = battle
    command = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': NAME, 'spell_level': 1, 'aoe_direction': '1_0',
        'area_include_origin': include_origin, 'area_face_offset_ft': offset,
        'expected_turn_token': turn_token(combat), 'request_id': str(uuid4())}
    result = await client.post(f'/game/combat/{session.id}/ready-action',
        headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert_public(result.json())
    return command, result


async def test_ready_original_face_offset_and_dc_follow_moved_caster(client,
        db_session, thunder_battle, combat_turn_intent, combat_server_dice, monkeypatch):
    session, caster, combat, headers, _, mover = thunder_battle
    session.game_state = {**session.game_state,
        'enemies': [enemy('target'), enemy('old_only')]}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        mover.id: {'x': 4, 'y': 8}, 'target': {'x': 8, 'y': 6},
        'old_only': {'x': 5, 'y': 6}}
    combat.turn_order = [*combat.turn_order[:3],
        {'character_id': 'old_only', 'initiative': 9, 'is_enemy': True}]
    await db_session.commit()
    combat_server_dice(d20=[14], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration, declared = await declare_cube(client, thunder_battle, offset=2.5)
    await refresh(db_session, caster, combat)
    original = deepcopy(combat.turn_states[caster.id]['ready_action'])
    assert original['area_face_offset_ft'] == 2.5 and original['aoe_direction'] == '1_0'
    assert 'area_plan' not in original and caster.spell_slots == {'1st': 2, '2nd': 2}
    moved = await client.post(url+'/move', headers=headers, json={
        'entity_id': caster.id, 'to_x': 6, 'to_y': 5,
        **await combat_turn_intent(session.id)})
    assert moved.status_code == 200 and not moved.json().get('pending_movement'), moved.text
    await refresh(db_session, caster, combat)
    assert combat.entity_positions[caster.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[caster.id]['ready_action']['area_cast_snapshot'] == original['area_cast_snapshot']
    # Trusted fixture change exercises original paid facts, not an in-game respec UI.
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    await db_session.commit()
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 5, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    waiting = await client.post(url+'/move', headers=headers, json=movement)
    assert waiting.status_code == 200 and waiting.json().get('pending_movement'), waiting.text
    public = (await client.get(url, headers=headers)).json()
    assert_public(public)
    prompt = public['turn_states'][caster.id]['pending_ready_trigger']
    answer = {'character_id': caster.id, 'combat_id': combat.id, 'reaction_type': 'ready_spell',
        'target_id': mover.id, 'pending_reaction_id': prompt['pending_reaction_id']}
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    outcome = parent.json()['ready_action_results'][0]
    assert {r['target_id']: r['damage'] for r in outcome['target_results']} == {'target': 6}
    assert outcome['target_results'][0]['save']['dc'] == 15
    assert boom(outcome)['origin'] == {'x': 6, 'y': 5}
    assert_public(parent.json())
    await refresh(db_session, session, caster, mover, combat)
    assert combat.entity_positions['target'] == {'x': 10, 'y': 7}
    assert combat.entity_positions['old_only'] == {'x': 5, 'y': 6}
    assert {e['id']: e['hp_current'] for e in session.game_state['enemies']} == {'target': 94, 'old_only': 100}
    assert caster.hp_current == mover.hp_current == 100
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and caster.concentration is None
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert not combat.turn_states[mover.id].get('pending_movement')
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    count = rolls.call_count
    for route, request, expected in (('/reaction', answer, released.json()),
            ('/move', movement, parent.json()), ('/ready-action', declaration, declared.json())):
        replay = await client.post(url+route, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == expected, replay.text
        assert_public(replay.json())
    assert rolls.call_count == count


async def test_enemy_paid_ready_empty_cube_keeps_trigger_separate(client, db_session,
        thunder_battle, combat_turn_intent, monkeypatch):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service
    session, caster, combat, headers, _, mover = thunder_battle
    derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}
    held_caster = enemy('target', name='C148 held Thunderwave', level=5,
        known_spells=[NAME], spell_slots={'1st': 1}, derived=derived,
        concentration=build_ready_spell_concentration_name(NAME))
    # Trusted already-paid enemy Ready fixture; not an autonomous declaration claim.
    ready = build_ready_spell_payload(actor_id='target', actor_name=held_caster['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True,
        slot_key='1st', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_direction='1_0', area_include_origin=False,
        area_face_offset_ft=1.25,
        area_cast_snapshot=capture_area_cast(held_caster, spell_service.get(NAME), 1, derived))
    session.game_state = {**session.game_state, 'enemies': [held_caster]}
    combat.current_turn_index = 1
    combat.turn_states = {'target': {'action_used': True, 'ready_action': ready}}
    combat.entity_positions = {'target': {'x': 4, 'y': 5},
        caster.id: {'x': 12, 'y': 5}, mover.id: {'x': 3, 'y': 6}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    movement = {'entity_id': mover.id, 'to_x': 3, 'to_y': 7,
        **await combat_turn_intent(session.id)}
    result = await client.post(url+'/move', headers=headers, json=movement)
    assert result.status_code == 200 and not result.json().get('pending_movement'), result.text
    outcome = result.json()['ready_action_results'][0]
    assert outcome['target_results'] == [] and outcome['target_state'] is None
    assert outcome['target_id'] is None and outcome['damage'] == 0
    assert boom(outcome)['origin'] == {'x': 4, 'y': 5}
    assert_public(result.json())
    await refresh(db_session, session, caster, mover, combat)
    assert caster.hp_current == mover.hp_current == 100
    assert combat.entity_positions[mover.id] == {'x': 3, 'y': 7}
    assert not combat.turn_states[mover.id].get('reaction_used')
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert session.game_state['enemies'][0].get('concentration') is None
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    assert rolls.call_count == 0
    replay = await client.post(url+'/move', headers=headers, json=movement)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    assert_public(replay.json())
    assert rolls.call_count == 0


@pytest.mark.parametrize('missing', ['area_face_offset_ft', 'area_include_origin'])
async def test_new_paid_ready_missing_original_cube_fact_refuses_to_guess(client,
        db_session, thunder_battle, combat_turn_intent, monkeypatch, missing):
    session, caster, combat, headers, _, mover = thunder_battle
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        mover.id: {'x': 4, 'y': 8}, 'target': {'x': 6, 'y': 5},
        'outside': {'x': 12, 'y': 5}}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    await declare_cube(client, thunder_battle)
    await refresh(db_session, caster, combat)
    states = deepcopy(combat.turn_states)
    states[caster.id]['ready_action'].pop(missing)
    combat.turn_states = states  # Deliberately malformed new paid record.
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    await refresh(db_session, session, caster, mover, combat)
    saved = deepcopy((session.game_state, session.combat_revision,
        combat.turn_states, combat.entity_positions, caster.spell_slots))
    result = await client.post(url+'/move', headers=headers, json={
        'entity_id': mover.id, 'to_x': 5, 'to_y': 8,
        **await combat_turn_intent(session.id)})
    assert result.status_code == 409, result.text
    await refresh(db_session, session, caster, mover, combat)
    assert saved == (session.game_state, session.combat_revision,
        combat.turn_states, combat.entity_positions, caster.spell_slots)
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and rolls.call_count == 0

async def test_nonpreset_face_offset_includes_face_neighbor_and_self_without_self_push(
        client, db_session, thunder_battle, combat_server_dice, monkeypatch):
    session, caster, combat, headers, body, ward = thunder_battle
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        ward.id: {'x': 4, 'y': 6}, 'target': {'x': 5, 'y': 3},
        'outside': {'x': 8, 'y': 5}}
    body.update(area_include_origin=True, area_face_offset_ft=1.25)
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[4])
    rolls = dice_spy(monkeypatch)
    result = await client.post(f'/game/combat/{session.id}/spell', headers=headers, json=body)
    assert result.status_code == 200, result.text
    rows = {row['target_id']: row for row in result.json()['target_results']}
    assert {key: row['damage'] for key, row in rows.items()} == {caster.id: 8, ward.id: 8}
    assert_public(result.json())
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 92
    assert combat.entity_positions[caster.id] == {'x': 4, 'y': 5}
    assert combat.entity_positions[ward.id] == {'x': 4, 'y': 8}
    assert rows[caster.id]['forced_movement']['blocked_by'] == 'no_direction'
    assert rows[caster.id]['forced_movement']['distance_ft'] == 0
    assert rows[ward.id]['forced_movement']['distance_ft'] == 10
    assert all(e['hp_current'] == 100 for e in session.game_state['enemies'])
    assert boom(result.json())['origin'] == {'x': 4, 'y': 5}
    assert caster.spell_slots == {'1st': 2, '2nd': 2}
    assert [call.args for call in rolls.call_args_list].count((1, 8)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
