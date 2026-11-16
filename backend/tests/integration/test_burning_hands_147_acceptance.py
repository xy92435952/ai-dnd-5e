"""Independent native HTTP contracts for the 147 Burning Hands package.

Base entities and malformed saved frames are trusted test fixtures; no geometry,
spell execution, cost or reaction resolver is replaced by a test double.
"""
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from api.auth import create_token
from models import SessionMember, User
from schemas.gameplay import WorldEntity
from services.character_control_service import set_character_control
from services.combat_death_save_service import turn_token
from services.dnd_rules import calc_derived
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.weapon_bond_service import plane_of
from tests.integration.test_authoritative_combat_spells import spell_battle  # noqa: F401
from tests.integration.test_spell_hit_shield import shield_battle  # noqa: F401

pytestmark = pytest.mark.integration
NAME = '灼热之手'
PRIVATE = {'area_plan', 'area_cast_snapshot', 'area_spell_policy', 'area_sequence',
    'area_damage', 'area_cast_state', '_object_bindings', 'object_combat',
    'area_shared_origin', '_object_visibility', 'public_visible',
    'ai_spell_continuation', 'pending_ready_spell_hit'}


async def refresh(db, *rows):
    for row in rows:
        await db.refresh(row)


def assert_public(value):
    if isinstance(value, dict):
        assert not (PRIVATE & value.keys()), PRIVATE & value.keys()
        for child in value.values():
            assert_public(child)
    elif isinstance(value, list):
        for child in value:
            assert_public(child)


def dice_spy(monkeypatch):
    from services import dnd_dice
    spy = Mock(wraps=dnd_dice.random.randint)
    monkeypatch.setattr(dnd_dice.random, 'randint', spy)
    return spy


def enemy(identity, **extra):
    return {'id': identity, 'name': identity, 'hp_current': 100,
        'ability_scores': {'dex': 10, 'con': 10},
        'derived': {'hp_max': 100, 'ac': 10, 'ability_modifiers': {'dex': 0, 'con': 0}},
        'conditions': [], 'condition_durations': {}, **extra}


@pytest.fixture
async def burning_battle(db_session, shield_battle, monkeypatch):
    session, caster, combat, headers, body, ward = shield_battle
    caster.char_class, caster.subclass, caster.level = 'Wizard', None, 5
    caster.ability_scores = {**caster.ability_scores, 'int': 18, 'dex': 10, 'con': 10}
    caster.derived = {**calc_derived('Wizard', 5, caster.ability_scores),
        'hp_max': 100, 'speed': 30}
    caster.proficient_saves = ['int', 'wis']
    caster.hp_current = ward.hp_current = 100
    caster.cantrips = []
    caster.known_spells = caster.prepared_spells = [NAME]
    caster.spell_slots = {'1st': 3, '2nd': 2}
    caster.equipment = {}
    caster.class_resources = {}
    ward.ability_scores = {**caster.ability_scores, 'dex': 10}
    ward.derived = {**calc_derived('Wizard', 5, ward.ability_scores),
        'hp_max': 100, 'speed': 30}
    ward.proficient_saves = ['int', 'wis']
    ward.known_spells = ward.prepared_spells = []
    ward.class_resources = {}
    set_character_control(session, ward, user_id=caster.user_id)
    combat.grid_data = {f'{x}_{y}': 'floor' for x in range(20) for y in range(12)}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        ward.id: {'x': 4, 'y': 8}, 'target': {'x': 6, 'y': 5}}
    session.game_state = {**session.game_state, 'enemies': [enemy('target')]}
    body.update(spell_name=NAME, spell_level=1, target_ids=['target'],
        aoe_center='5_5', area_include_origin=False)
    monkeypatch.setattr('api.combat.ai_turn_spell.narrate_action', AsyncMock(return_value=None))
    await db_session.commit()
    return session, caster, combat, headers, body, ward


@pytest.mark.parametrize('include_origin,entry', [(False, 'spell'), (True, 'spell-roll')])
async def test_native_cone_friends_origin_cover_and_wall(client, db_session, burning_battle,
        combat_server_dice, monkeypatch, include_origin, entry):
    session, caster, combat, headers, body, ward = burning_battle
    identities = ['target', 'clear', 'wall', 'side', 'behind']
    session.game_state = {**session.game_state, 'enemies': [enemy(key) for key in identities]}
    ward.derived = {**ward.derived, 'resistances': ['fire']}
    combat.turn_order = combat.turn_order[:2] + [
        {'character_id': key, 'is_enemy': True} for key in identities]
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        ward.id: {'x': 6, 'y': 6},  # Exact cone side boundary, friendly target.
        'target': {'x': 7, 'y': 4}, 'clear': {'x': 5, 'y': 5},
        'wall': {'x': 7, 'y': 5}, 'side': {'x': 6, 'y': 7},
        'behind': {'x': 3, 'y': 5}}
    combat.grid_data = {**combat.grid_data, '5_5': 'half_cover',
        '6_4': 'three_quarters_cover', '6_5': 'wall'}
    body['area_include_origin'] = include_origin
    await db_session.commit()
    combat_server_dice(d20=[13], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    request = deepcopy(body)
    response = await client.post(url+'/'+entry, headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert_public(response.json())
    route = '/'+entry
    if entry == 'spell-roll':
        await refresh(db_session, caster, session)
        assert caster.spell_slots == {'1st': 3, '2nd': 2}
        assert all(row['hp_current'] == 100 for row in session.game_state['enemies'])
        route, request = '/spell-confirm', {'pending_spell_id': response.json()['pending_spell_id']}
        response = await client.post(url+route, headers=headers, json=request)
        assert response.status_code == 200, response.text
    rows = {row['target_id']: row for row in response.json()['target_results']}
    expected = {ward.id: 2, 'target': 4, 'clear': 9}
    if include_origin:
        expected[caster.id] = 9
    assert {key: row['damage'] for key, row in rows.items()} == expected
    assert rows[ward.id]['save']['cover_bonus'] == 2
    assert rows['target']['save']['cover_bonus'] == 5
    assert rows[ward.id]['save']['total'] == 15 and rows['target']['save']['total'] == 18
    assert all(row['save']['d20'] == 13 for row in rows.values())
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 3
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == len(expected)
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == (91 if include_origin else 100)
    assert ward.hp_current == 98
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 96, 'clear': 91, 'wall': 100, 'side': 100, 'behind': 100}
    assert caster.spell_slots == {'1st': 2, '2nd': 2}
    frozen = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, caster.hp_current, ward.hp_current))
    count = rolls.call_count
    replay = await client.post(url+route, headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == response.json(), replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        snapshot = await client.get(path, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert_public(snapshot.json())
    assert_public(response.json())
    await refresh(db_session, session, caster, ward, combat)
    assert frozen == (session.game_state, session.combat_revision, combat.turn_states,
        caster.spell_slots, caster.hp_current, ward.hp_current)
    assert rolls.call_count == count


async def test_pure_objects_ignite_without_damage_dice_or_cutting_words(client, db_session,
        burning_battle, monkeypatch):
    session, caster, combat, headers, body, bard = burning_battle
    bard.char_class, bard.subclass, bard.level = 'Bard', 'Lore', 5
    bard.derived = {**calc_derived('Bard', 5, bard.ability_scores, 'Lore'), 'hp_max': 100}
    bard.class_resources = {'bardic_inspiration_remaining': 2}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        bard.id: {'x': 3, 'y': 5}, 'target': {'x': 12, 'y': 5}}
    session.game_state = {**session.game_state, 'location_graph': {'current_location_id': 'room'}}
    world = read_gameplay_state(session)
    definitions = {
        'magic_wood': (True, False, True, 'party', (6, 5)),
        'hidden_wood': (True, False, None, 'dm', (7, 4)),
        'carried': (True, True, False, 'party', (7, 5)),
        'stone': (False, False, False, 'party', (7, 6))}
    for key, (flammable, carried, magical, scope, _) in definitions.items():
        world.world.entities[key] = WorldEntity.model_validate({
            'id': key, 'kind': 'object', 'name': key, 'location_id': 'room',
            'visibility': {'scope': scope},
            'object_combat': {'material': 'wood' if flammable else 'stone', 'ac': 15,
                'hp_max': 30, 'hp_current': 30, 'flammable': flammable,
                'worn_or_carried': carried, 'magical': magical,
                'fire_response': 'immune', 'damage_threshold': 100}})
    write_gameplay_state(session, world)
    combat.grid_data = {**combat.grid_data, '_object_bindings': {
        'version': 1, 'location_id': 'room', 'plane': plane_of(None, session),
        'object_ids': list(definitions), 'positions': {
            key: {'x': row[4][0], 'y': row[4][1]} for key, row in definitions.items()},
        'geometry_revisions': {key: 0 for key in definitions}}}
    body['target_ids'] = []
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    first = await client.post(url+'/spell', headers=headers, json=body)
    assert first.status_code == 200, first.text
    assert first.json()['target_results'] == [] and first.json()['damage'] == 0
    assert not first.json().get('pending_defense') and not first.json().get('pending_save')
    assert first.json()['object_results'][0]['effect'] == 'ignition'
    assert [row['id'] for row in first.json()['object_results']] == ['magic_wood']
    assert 'hidden_wood' not in first.text
    assert rolls.call_count == 0
    await refresh(db_session, session, caster, bard, combat)
    entities = read_gameplay_state(session).world.entities
    assert {key: row.object_combat.hp_current for key, row in entities.items()
        if key in definitions} == {key: 30 for key in definitions}
    assert {key: entities[key].object_combat.burning for key in definitions} == {
        'magic_wood': True, 'hidden_wood': True, 'carried': False, 'stone': False}
    assert len(entities['magic_wood'].object_combat.applications) == 1
    assert len(entities['hidden_wood'].object_combat.applications) == 1
    assert bard.class_resources['bardic_inspiration_remaining'] == 2
    assert not combat.turn_states.get(bard.id, {}).get('reaction_used')
    assert caster.spell_slots == {'1st': 2, '2nd': 2}
    saved = deepcopy((session.game_state, session.combat_revision, combat.turn_states))
    replay = await client.post(url+'/spell', headers=headers, json=body)
    assert replay.status_code == 200 and replay.json() == first.json(), replay.text
    for path in (url, f'/game/sessions/{session.id}'):
        snapshot = await client.get(path, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert 'hidden_wood' not in snapshot.text
        assert_public(snapshot.json())
    assert_public(first.json())
    await refresh(db_session, session, combat)
    assert saved == (session.game_state, session.combat_revision, combat.turn_states)
    assert rolls.call_count == 0


async def test_ai_original_cone_save_resumes_under_current_driver_once(client,
        db_session, burning_battle, combat_server_dice, monkeypatch):
    from services import ai_combat_agent
    session, caster, combat, headers, _, ward = burning_battle
    guest = User(id=str(uuid4()), username='c147-driver-'+uuid4().hex, password_hash='unused')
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
        name='C147 enemy caster', level=5, known_spells=[NAME],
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
        'area_include_origin': False, '_planned': True})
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
        caster.id: 9, ward.id: 9}
    assert_public(final.json())
    await refresh(db_session, session, caster, ward, combat)
    assert caster.hp_current == ward.hp_current == 91
    assert ward.class_resources['indomitable_remaining'] == 2
    assert session.game_state['enemies'][0]['hp_current'] == 100
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 2
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 3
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


async def test_enemy_paid_ready_pure_ignition_keeps_trigger_separate(client,
        db_session, burning_battle, combat_turn_intent, monkeypatch):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_ready_action_service import build_ready_spell_payload
    from services.combat_ready_spell_concentration_service import build_ready_spell_concentration_name
    from services.spell_service import spell_service
    session, caster, combat, headers, _, mover = burning_battle
    mover.char_class, mover.subclass, mover.level = 'Bard', 'Lore', 5
    mover.derived = {**calc_derived('Bard', 5, mover.ability_scores, 'Lore'), 'hp_max': 100}
    mover.class_resources = {'bardic_inspiration_remaining': 2}
    derived = {'hp_max': 100, 'ac': 10, 'spell_save_dc': 15}
    held_caster = enemy('target', name='C147 held Burning Hands', level=5,
        known_spells=[NAME], spell_slots={'1st': 1}, derived=derived,
        concentration=build_ready_spell_concentration_name(NAME))
    # Trusted already-paid enemy Ready frame; no autonomous enemy declaration claim.
    ready = build_ready_spell_payload(actor_id='target', actor_name=held_caster['name'],
        target_id=mover.id, target_name=mover.name, spell_name=NAME, spell_level=1,
        trigger_match='any_movement', slot_already_consumed=True,
        slot_key='1st', slots_remaining=1)
    ready.update(area_spell_policy=1, aoe_direction='1_0', area_include_origin=False,
        area_cast_snapshot=capture_area_cast(held_caster, spell_service.get(NAME), 1, derived))
    session.game_state = {**session.game_state, 'enemies': [held_caster],
        'location_graph': {'current_location_id': 'room'}}
    world = read_gameplay_state(session)
    identity = 'c147-enemy-ready-magic-wood'
    world.world.entities[identity] = WorldEntity.model_validate({
        'id': identity, 'kind': 'object', 'name': 'Enemy Ready crate', 'location_id': 'room',
        'visibility': {'scope': 'party'}, 'object_combat': {'material': 'wood',
            'ac': 15, 'hp_current': 30, 'hp_max': 30, 'flammable': True,
            'worn_or_carried': False, 'magical': True}})
    write_gameplay_state(session, world)
    combat.grid_data = {**combat.grid_data, '_object_bindings': {
        'version': 1, 'location_id': 'room', 'plane': plane_of(None, session),
        'object_ids': [identity], 'positions': {identity: {'x': 6, 'y': 5}},
        'geometry_revisions': {identity: 0}}}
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
    assert outcome['dice_detail']['object_results'][0]['effect'] == 'ignition'
    assert outcome['dice_detail']['object_results'][0]['id'] == identity
    assert_public(result.json())
    await refresh(db_session, session, caster, mover, combat)
    profile = read_gameplay_state(session).world.entities[identity].object_combat
    assert profile.hp_current == 30 and profile.burning and len(profile.applications) == 1
    assert caster.hp_current == mover.hp_current == 100
    assert mover.class_resources['bardic_inspiration_remaining'] == 2
    assert not combat.turn_states[mover.id]['reaction_used']
    assert combat.entity_positions[mover.id] == {'x': 3, 'y': 7}
    assert session.game_state['enemies'][0]['spell_slots'] == {'1st': 1}
    assert session.game_state['enemies'][0].get('concentration') is None
    assert combat.turn_states['target']['reaction_used']
    assert not combat.turn_states['target'].get('ready_action')
    assert rolls.call_count == 0
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, mover.class_resources))
    replay = await client.post(url+'/move', headers=headers, json=movement)
    assert replay.status_code == 200 and replay.json() == result.json(), replay.text
    for route in (url, f'/game/sessions/{session.id}'):
        snapshot = await client.get(route, headers=headers)
        assert snapshot.status_code == 200, snapshot.text
        assert_public(snapshot.json())
    await refresh(db_session, session, mover, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, mover.class_resources)
    assert rolls.call_count == 0


async def declare_east(client, battle):
    session, caster, combat, headers, _, mover = battle
    command = {'entity_id': caster.id, 'combat_id': combat.id, 'action_type': 'spell',
        'target_id': mover.id, 'trigger': 'target_moves', 'trigger_match': 'any_movement',
        'spell_name': NAME, 'spell_level': 1, 'aoe_direction': '1_0',
        'area_include_origin': False, 'expected_turn_token': turn_token(combat),
        'request_id': str(uuid4())}
    result = await client.post(f'/game/combat/{session.id}/ready-action',
        headers=headers, json=command)
    assert result.status_code == 200, result.text
    assert_public(result.json())
    return command, result


async def move_trigger(client, battle, combat_turn_intent):
    session, caster, combat, headers, _, mover = battle
    url = f'/game/combat/{session.id}'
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
    answer = {'character_id': caster.id, 'combat_id': combat.id,
        'reaction_type': 'ready_spell', 'target_id': mover.id,
        'pending_reaction_id': prompt['pending_reaction_id']}
    return movement, answer


async def test_ready_saved_direction_moves_with_caster_not_trigger(client, db_session,
        burning_battle, combat_server_dice, combat_turn_intent, monkeypatch):
    session, caster, combat, headers, _, mover = burning_battle
    session.game_state = {**session.game_state,
        'enemies': [enemy('target'), enemy('old_cone_only')]}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        mover.id: {'x': 4, 'y': 8}, 'target': {'x': 8, 'y': 5},
        'old_cone_only': {'x': 7, 'y': 6}}
    combat.turn_order = [*combat.turn_order,
        {'character_id': 'old_cone_only', 'is_enemy': True}]
    await db_session.commit()
    combat_server_dice(d20=[16], damage=[3])
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    declaration, declared = await declare_east(client, burning_battle)
    await refresh(db_session, caster, combat)
    original = deepcopy(combat.turn_states[caster.id]['ready_action'])
    assert original['aoe_direction'] == '1_0' and original['area_include_origin'] is False
    assert 'area_plan' not in original
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and rolls.call_count == 0
    assert (await client.post(url+'/ready-action', headers=headers, json=declaration)).json() == declared.json()
    approach = {'entity_id': caster.id, 'to_x': 6, 'to_y': 5,
        **await combat_turn_intent(session.id)}
    moved = await client.post(url+'/move', headers=headers, json=approach)
    assert moved.status_code == 200 and not moved.json().get('pending_movement'), moved.text
    await refresh(db_session, caster, combat)
    assert combat.entity_positions[caster.id] == {'x': 6, 'y': 5}
    assert combat.turn_states[caster.id]['ready_action']['area_cast_snapshot'] == original['area_cast_snapshot']
    # Trusted fixture mutation tests original paid DC, not a supported character respec.
    caster.derived = {**caster.derived, 'spell_save_dc': 99}
    # Paid Ready holds a completed casting. Occupying a hand now must not recast it.
    caster.equipment = {'gear': [{'name': 'Lantern', 'held': True}]}
    await db_session.commit()
    movement, answer = await move_trigger(client, burning_battle, combat_turn_intent)
    released = await client.post(url+'/reaction', headers=headers, json=answer)
    assert released.status_code == 200 and not released.json().get('pending_movement'), released.text
    parent = await client.post(url+'/move', headers=headers, json=movement)
    assert parent.status_code == 200 and not parent.json().get('pending_movement'), parent.text
    result = parent.json()['ready_action_results'][0]
    assert {row['target_id']: row['damage'] for row in result['target_results']} == {'target': 4}
    assert result['target_results'][0]['save']['dc'] == 15
    await refresh(db_session, session, caster, mover, combat)
    assert {row['id']: row['hp_current'] for row in session.game_state['enemies']} == {
        'target': 96, 'old_cone_only': 100}
    assert caster.hp_current == mover.hp_current == 100
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and caster.concentration is None
    assert combat.entity_positions[mover.id] == {'x': 5, 'y': 8}
    assert combat.turn_states[caster.id]['reaction_used']
    assert not combat.turn_states[caster.id].get('ready_action')
    assert not combat.turn_states[caster.id].get('pending_ready_spell_hit')
    assert [call.args for call in rolls.call_args_list].count((1, 20)) == 1
    assert [call.args for call in rolls.call_args_list].count((1, 6)) == 3
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, mover.hp_current))
    count = rolls.call_count
    for route, request, expected in (('/reaction', answer, released.json()),
            ('/move', movement, parent.json()), ('/ready-action', declaration, declared.json())):
        replay = await client.post(url+route, headers=headers, json=request)
        assert replay.status_code == 200 and replay.json() == expected, replay.text
        assert_public(replay.json())
    public = (await client.get(url, headers=headers)).json()
    assert not public['reaction_pending']
    assert_public(public)
    await refresh(db_session, session, caster, mover, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, mover.hp_current)
    assert rolls.call_count == count


@pytest.mark.parametrize('missing', ['aoe_direction', 'area_include_origin'])
async def test_new_paid_ready_without_original_aim_refuses_to_guess(client, db_session,
        burning_battle, combat_turn_intent, monkeypatch, missing):
    session, caster, combat, headers, _, mover = burning_battle
    rolls = dice_spy(monkeypatch)
    await declare_east(client, burning_battle)
    await refresh(db_session, caster, combat)
    states = deepcopy(combat.turn_states)
    states[caster.id]['ready_action'].pop(missing)
    combat.turn_states = states  # Deliberately malformed new paid record, not a user edit API.
    await db_session.commit()
    url = f'/game/combat/{session.id}'
    ended = await client.post(url+'/end-turn', headers=headers,
        json=await combat_turn_intent(session.id))
    assert ended.status_code == 200, ended.text
    movement = {'entity_id': mover.id, 'to_x': 5, 'to_y': 8,
        **await combat_turn_intent(session.id)}
    await refresh(db_session, session, caster, mover, combat)
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, mover.hp_current))
    # The actual movement trigger validates a held spell before creating a
    # prompt. Refusing here is earlier and safer than waiting for release.
    result = await client.post(url+'/move', headers=headers, json=movement)
    assert result.status_code == 409, result.text
    await refresh(db_session, session, caster, mover, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states,
        combat.entity_positions, caster.spell_slots, caster.hp_current, mover.hp_current)
    assert caster.spell_slots == {'1st': 2, '2nd': 2} and rolls.call_count == 0
    assert missing not in combat.turn_states[caster.id]['ready_action']
    assert not combat.turn_states[caster.id].get('reaction_used')
    assert not combat.turn_states[mover.id].get('pending_movement')


async def test_fresh_and_unpaid_cast_require_both_hands_without_extra_cost(client,
        db_session, burning_battle, monkeypatch):
    session, caster, combat, headers, body, _ = burning_battle
    caster.equipment = {'gear': [{'name': 'Lantern', 'held': True}]}
    await db_session.commit()
    rolls = dice_spy(monkeypatch)
    url = f'/game/combat/{session.id}'
    fresh = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert fresh.status_code == 400, fresh.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert not combat.turn_states.get(caster.id, {}).get('action_used')
    assert rolls.call_count == 0
    caster.equipment = {'gear': [{'name': 'Lantern', 'held': False}]}
    await db_session.commit()
    body['request_id'] = str(uuid4())
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    await refresh(db_session, caster, combat)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    # Trusted state change between prepare/confirm, not a claim that pending
    # casting exposes a new inventory interaction UI.
    caster.equipment = {'gear': [{'name': 'Lantern', 'held': True}]}
    await db_session.commit()
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    cancelled = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert cancelled.status_code == 200 and cancelled.json().get('cancelled'), cancelled.text
    assert_public(cancelled.json())
    await refresh(db_session, caster, session, combat)
    assert caster.spell_slots == {'1st': 3, '2nd': 2}
    assert not combat.turn_states[caster.id].get('action_used')
    assert not combat.turn_states[caster.id].get('pending_spell')
    assert session.game_state['enemies'][0]['hp_current'] == 100
    before = deepcopy((session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots))
    replay = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert replay.status_code == 200 and replay.json() == cancelled.json(), replay.text
    await refresh(db_session, caster, session, combat)
    assert before == (session.game_state, session.combat_revision, combat.turn_states, caster.spell_slots)
    assert rolls.call_count == 0

async def test_human_save_pending_hides_whole_cover_map_but_keeps_public_bonus(client,
        db_session, burning_battle, combat_server_dice):
    """An owner's pending spell must not expose the private all-target save map."""
    import json
    import os
    from pathlib import Path
    session, caster, combat, headers, body, ward = burning_battle
    ward.char_class, ward.subclass, ward.level = 'Fighter', None, 13
    ward.derived = {**calc_derived('Fighter', 13, ward.ability_scores), 'hp_max': 100}
    ward.proficient_saves = ['str', 'con']
    ward.class_resources = {'indomitable_remaining': 2}
    combat.entity_positions = {caster.id: {'x': 4, 'y': 5},
        ward.id: {'x': 6, 'y': 5}, 'target': {'x': 6, 'y': 6}}
    combat.grid_data = {**combat.grid_data, '5_5': 'half_cover'}
    await db_session.commit()
    combat_server_dice(d20=[1], damage=[3])
    url = f'/game/combat/{session.id}'
    prepared = await client.post(url+'/spell-roll', headers=headers, json=body)
    assert prepared.status_code == 200, prepared.text
    request = {'pending_spell_id': prepared.json()['pending_spell_id']}
    waiting = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert waiting.status_code == 200 and waiting.json().get('pending_save'), waiting.text
    public = await client.get(url, headers=headers)
    assert public.status_code == 200, public.text
    snapshot = public.json()
    if os.environ.get('C147_PRIVACY_EVIDENCE_DIR'):
        path = Path(os.environ['C147_PRIVACY_EVIDENCE_DIR']) / 'ordinary-save-get.json'
        assert not path.exists()
        path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    def dictionaries(value, path='$'):
        if isinstance(value, dict):
            yield path, value
            for key, child in value.items():
                yield from dictionaries(child, path+'.'+key)
        elif isinstance(value, list):
            for index, child in enumerate(value):
                yield from dictionaries(child, path+f'[{index}]')
    leaked = [(path, key) for path, row in dictionaries(snapshot)
        for key in ('save_cover', 'area_save_cover') if key in row]
    assert not leaked, leaked
    prompt = snapshot['turn_states'][ward.id]['pending_indomitable']
    assert any(row.get('ability') == 'dex' and row.get('cover_bonus') == 2
        and row.get('d20') == 1 for _, row in dictionaries(prompt)), prompt
    assert_public(snapshot)
    answer = {'character_id': ward.id, 'combat_id': combat.id, 'reaction_type': 'decline',
        'pending_reaction_id': prompt['pending_reaction_id']}
    result = await client.post(url+'/reaction', headers=headers, json=answer)
    assert result.status_code == 200 and not result.json().get('pending_save'), result.text
    assert_public(result.json())
    completed = await client.post(url+'/spell-confirm', headers=headers, json=request)
    assert completed.status_code == 200 and not completed.json().get('pending_save'), completed.text
    rows = completed.json()['target_results']
    assert {row['target_id']: row['save']['cover_bonus'] for row in rows} == {ward.id: 2, 'target': 2}
    assert all(row['damage'] == 9 for row in rows)
