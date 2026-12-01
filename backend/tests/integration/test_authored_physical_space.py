"""Upload -> real save identities -> private targets -> one-minute repair."""
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from models import Character, GameLog, Module, Session, User
from services.authored_module_service import authored_rag_chunks, parse_authored_module
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.langgraph_client import langgraph_client
from services.long_casting_clock_service import world_tick
from services.physical_space_service import bind_authored_physical_scene
from tests.integration.test_authored_module_import import auth, upload, upload_env  # noqa: F401
from tests.integration.test_long_casting_player import body, post, view
from tests.integration.test_mending_executor import equip

pytestmark = pytest.mark.integration
PACKAGE = Path(__file__).resolve().parents[3] / 'examples/modules/menders-workshop.json'


def package():
    return json.loads(PACKAGE.read_text(encoding='utf-8'))


async def create(client, db, user, character, module_id):
    equip(character)
    # Only the authored world's broken objects, no fixture inventory target.
    character.equipment = {**character.equipment, 'gear': character.equipment['gear'][:1]}
    await db.commit()
    response = await client.post('/game/sessions', headers=auth(user), json={
        'module_id': module_id, 'player_character_id': character.id, 'companion_ids': []})
    assert response.status_code == 200, response.text
    session = await db.get(Session, response.json()['session_id'])
    await db.refresh(session)
    return session


async def imported(client, user, value=None):
    response = await upload(client, user, json.dumps(value or package()).encode())
    assert response.status_code == 200, response.text
    return response.json()['id']


async def repair(client, s, c, headers, target):
    initial = await view(client, s, c, headers)
    req = body(c, initial, spell_name='5e_2014:spell:mending', target=target)
    first = await post(client, s, headers, 'start', req)
    assert await post(client, s, headers, 'start', req) == first
    for index in range(1, 10):
        state = await view(client, s, c, headers)
        assert state['casting']['credited_rounds'] == index
        step = body(c, state, casting_id=first['casting_id'])
        result = await post(client, s, headers, 'continue', step)
        assert await post(client, s, headers, 'continue', step) == result
    assert result['phase'] == 'completed'
    return req, result


async def test_upload_create_touch_repair_reload_and_private_geometry(
        client, db_session, sample_user, sample_character, upload_env):
    module_id = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    c, headers = sample_character, auth(sample_user)
    state = read_gameplay_state(s)
    geometry = state.world.physical_scene
    assert geometry.scene == s.current_scene and geometry.location_id == 'workshop'
    assert geometry.positions[c.id].model_dump() == {'x': 1, 'y': 1, 'z': 0}
    assert geometry.width == 10 and geometry.height == 8
    initial = await view(client, s, c, headers)
    assert {item['target']['entity_id'] for item in initial['targets']} == {'bell'}
    target = {'kind': 'world', 'entity_id': 'bell', 'break_id': 'split'}
    req, completed = await repair(client, s, c, headers, target)
    await db_session.refresh(s)
    await db_session.refresh(c)
    bell = read_gameplay_state(s).world.entities['bell']
    assert [entry.repaired for entry in bell.physical_damage.breaks] == [True, False]
    assert bell.state == {'charges': 0, 'magic_lost': True, 'soiled': True}
    assert world_tick(s) == 10 and c.spell_slots == {'1st': 4, '2nd': 2}
    assert c.equipment['gear'][0]['quantity'] == 2 and c.equipment['gold'] == 5
    assert await post(client, s, headers, 'start', req) == completed
    snapshot = await client.get(f'/game/sessions/{s.id}', headers=headers)
    for private in ('physical_scene', 'physical_space', 'physical_damage', 'party_start', 'hidden-jar'):
        assert private not in snapshot.text
    logs = (await db_session.scalars(select(GameLog).where(GameLog.session_id == s.id))).all()
    assert len([log for log in logs if (log.dice_result or {}).get('type') == 'mending']) == 1
    parsed = (await db_session.get(Module, module_id)).parsed_content
    assert not parsed['gameplay_world']['entities']['bell']['physical_damage']['breaks'][0]['repaired']
    assert 'physical_space' not in str(authored_rag_chunks(parsed))
    assert 'hidden-jar' not in str(authored_rag_chunks(parsed))


@pytest.mark.parametrize('invalid', [
    'old-save', 'unknown-location', 'unknown-entity', 'wrong-location', 'location-position',
    'npc-damage', 'location-damage', 'wrong-plane', 'position-bounds', 'terrain-bounds',
    'duplicate-start', 'wall-start', 'wall-target', 'unknown-terrain', 'noncanonical-key',
    'reserved-grid-key', 'bool-coordinate', 'fraction-coordinate', 'too-many-starts',
    'oversized-layout', 'unknown-layout-field',
])
async def test_invalid_author_package_rejected_without_file_or_module(
        client, db_session, sample_user, upload_env, invalid):
    raw = package()
    content = raw['content']
    space = content['scenes'][0]['physical_space']
    world = content['gameplay_world']
    entities = world['entities']
    if invalid == 'old-save': world['physical_scene'] = {'scene': 'old', 'location_id': 'workshop', 'plane': 'material'}
    if invalid == 'unknown-location': content['scenes'][0]['id'] = 'missing'
    if invalid == 'unknown-entity': space['entities']['missing'] = {'x': 2, 'y': 2}
    if invalid == 'wrong-location': entities['bell']['location_id'] = 'gallery'
    if invalid == 'location-position': space['entities']['workshop'] = {'x': 2, 'y': 2}
    if invalid == 'npc-damage': entities['bell']['kind'] = 'npc'
    if invalid == 'location-damage': entities['bell']['kind'] = 'location'
    if invalid == 'wrong-plane': entities['bell']['state']['current_plane'] = 'ethereal'
    if invalid == 'position-bounds': space['entities']['bell']['x'] = 10
    if invalid == 'terrain-bounds': space['grid_data']['10_0'] = 'wall'
    if invalid == 'duplicate-start': space['party_start'][1] = space['party_start'][0]
    if invalid == 'wall-start': space['grid_data']['1_1'] = 'wall'
    if invalid == 'wall-target': space['grid_data']['2_1'] = 'total_cover'
    if invalid == 'unknown-terrain': space['grid_data']['1_0'] = 'lava'
    if invalid == 'noncanonical-key': space['grid_data']['01_0'] = 'wall'
    if invalid == 'reserved-grid-key': space['grid_data']['_private'] = 'wall'
    if invalid == 'bool-coordinate': space['party_start'][0]['x'] = True
    if invalid == 'fraction-coordinate': space['party_start'][0]['x'] = 1.5
    if invalid == 'too-many-starts': space['party_start'].append({'x': 1, 'y': 7})
    if invalid == 'oversized-layout': space['width'] = 41
    if invalid == 'unknown-layout-field': space['character_ids'] = ['fake-save-character']
    before = list((await db_session.scalars(select(Module.id))).all())
    response = await upload(client, sample_user, json.dumps(raw).encode())
    assert response.status_code == 422, response.text
    assert list((await db_session.scalars(select(Module.id))).all()) == before
    assert not list(upload_env[0].iterdir())


async def test_multiplayer_start_binds_both_actual_players_and_enforces_target_permissions(
        client, db_session, sample_user, sample_character, upload_env):
    module_id = await imported(client, sample_user)
    equip(sample_character)
    guest = User(id='physical-guest', username='physical-guest', password_hash='unused')
    gc = Character(id='physical-guest-character', user_id=guest.id, is_player=True,
        name='工坊访客', race='Human', char_class='Wizard', level=3, hp_current=12,
        derived=sample_character.derived, ability_scores=sample_character.ability_scores)
    equip(gc)
    db_session.add_all([guest, gc])
    await db_session.commit()
    response = await client.post('/game/rooms/create', headers=auth(sample_user), json={'module_id': module_id, 'max_players': 2})
    assert response.status_code == 200, response.text
    sid = response.json()['session_id']
    join = await client.post('/game/rooms/join', headers=auth(guest), json={'room_code': response.json()['room_code']})
    assert join.status_code == 200, join.text
    for user, character in ((sample_user, sample_character), (guest, gc)):
        for endpoint, payload in [('claim-character', {'character_id': character.id}), ('start-ready', {'ready': True})]:
            response = await client.post(f'/game/rooms/{sid}/{endpoint}', headers=auth(user), json=payload)
            assert response.status_code == 200, response.text
    started = await client.post(f'/game/rooms/{sid}/start', headers=auth(sample_user))
    assert started.status_code == 200, started.text
    s = await db_session.get(Session, sid)
    await db_session.refresh(s)
    positions = read_gameplay_state(s).world.physical_scene.positions
    assert (positions[sample_character.id].x, positions[sample_character.id].y) == (1, 1)
    assert (positions[gc.id].x, positions[gc.id].y) == (1, 2)
    other = await client.get(f'/game/sessions/{sid}/casting/{gc.id}', headers=auth(sample_user))
    assert other.status_code == 403
    for user, character in ((sample_user, sample_character), (guest, gc)):
        private = await view(client, s, character, auth(user))
        assert any(item['target'].get('entity_id') == 'bell' for item in private['targets'])
        assert not any(item['target'].get('entity_id') == 'hidden-jar' for item in private['targets'])
    before = deepcopy(s.game_state)
    retry = await client.post(f'/game/rooms/{sid}/start', headers=auth(sample_user))
    assert retry.status_code in (200, 409)
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.physical_scene.positions == positions
    assert s.game_state['gameplay']['world'] == before['gameplay']['world']


@pytest.mark.parametrize('kind', ['prose', 'no-marker', 'wrong-version', 'damaged-layout'])
async def test_untrusted_or_invalid_module_does_not_guess_positions(
        client, db_session, sample_module, sample_user, sample_character, kind):
    parsed = package()['content']
    parsed.update(authored_schema_version=1, ruleset_id='dnd5e-2014')
    sample_module.file_type = 'json'
    if kind == 'prose': sample_module.file_type = 'docx'
    if kind == 'no-marker': parsed.pop('authored_schema_version')
    if kind == 'wrong-version': parsed['authored_schema_version'] = 2
    if kind == 'damaged-layout': parsed['scenes'][0]['physical_space']['entities']['bad-reference'] = {'x': 0, 'y': 0}
    sample_module.parsed_content = parsed
    await db_session.commit()
    s = await create(client, db_session, sample_user, sample_character, sample_module.id)
    state = read_gameplay_state(s)
    assert state.world.physical_scene is None
    if kind != 'damaged-layout':
        assert state.world.entities['bell'].physical_damage is None
    private = await view(client, s, sample_character, auth(sample_user))
    assert private['targets'] == []


async def test_narrative_same_scene_movement_invalidates_get_does_not_respawn_and_reentry_keeps_repairs(
        client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    module_id = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    headers = auth(sample_user)
    await repair(client, s, sample_character, headers, {'kind': 'world', 'entity_id': 'bell', 'break_id': 'split'})

    async def move(identity, location):
        dm = AsyncMock(return_value={'success': True, 'result': json.dumps({
            'narrative': '你沿着工坊通道移动。', 'action_type': 'movement', 'needs_check': {'required': False},
            'state_delta': {'time_cost_minutes': 0, 'scene_vibe': {'location_id': location,
                'location': '工坊工作台' if location == 'workshop' else '工坊陈列室'}}})})
        monkeypatch.setattr(langgraph_client, 'call_dm_agent', dm)
        request = {'session_id': s.id, 'action_text': identity, 'idempotency_key': identity}
        response = await client.post('/game/action', headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert (await client.post('/game/action', headers=headers, json=request)).json() == response.json()
        assert dm.await_count == 1
        await db_session.refresh(s)

    await move('walk-inside-workshop', 'workshop')
    assert read_gameplay_state(s).world.physical_scene is None
    for _ in range(2):
        assert (await view(client, s, sample_character, headers))['targets'] == []
    await db_session.refresh(s)
    assert read_gameplay_state(s).world.physical_scene is None
    await move('enter-gallery', 'gallery')
    geometry = read_gameplay_state(s).world.physical_scene
    assert geometry.location_id == 'gallery' and geometry.scene == s.current_scene
    private = await view(client, s, sample_character, headers)
    assert {item['target']['entity_id'] for item in private['targets']} == {'mirror'}
    await move('return-to-workshop', 'workshop')
    world = read_gameplay_state(s).world
    assert world.physical_scene.location_id == 'workshop'
    assert world.entities['bell'].physical_damage.breaks[0].repaired
    private = await view(client, s, sample_character, headers)
    assert [item['target']['break_id'] for item in private['targets']] == ['handle']


@pytest.mark.parametrize('reason', ['slots', 'duplicate', 'world-id', 'plane', 'away', 'combat'])
async def test_binding_fails_closed_without_partial_positions(
        client, db_session, sample_user, sample_character, upload_env, reason):
    module_id = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    module = await db_session.get(Module, module_id)
    c = sample_character
    state = read_gameplay_state(s)
    state.world.physical_scene = None
    write_gameplay_state(s, state)
    party = [c]
    if reason == 'slots': party = [c] * 7
    if reason == 'duplicate': party = [c, c]
    if reason == 'world-id':
        entity = state.world.entities['bell'].model_copy(deep=True)
        entity.id = c.id
        state.world.entities[c.id] = entity
        write_gameplay_state(s, state)
    if reason == 'plane': s.game_state = {**s.game_state, 'current_plane': 'ethereal'}
    if reason == 'away': c.class_resources = {'world_presence': {'status': 'departed'}}
    if reason == 'combat': s.combat_active = True
    before = deepcopy(s.game_state)
    assert not bind_authored_physical_scene(s, module, party)
    assert s.game_state == before and read_gameplay_state(s).world.physical_scene is None


async def test_missing_or_moved_runtime_entity_is_not_recreated_from_template(
        client, db_session, sample_user, sample_character, upload_env):
    module_id = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    state = read_gameplay_state(s)
    state.world.physical_scene = None
    state.world.entities.pop('bell')
    state.world.entities['sentinel'].state = {'creature_type': 'construct', 'present': False}
    state.world.entities['lamp'].location_id = 'gallery'
    write_gameplay_state(s, state)
    module = await db_session.get(Module, module_id)
    assert bind_authored_physical_scene(s, module, [sample_character])
    world = read_gameplay_state(s).world
    assert 'bell' not in world.entities
    assert not {'bell', 'lamp', 'sentinel'}.intersection(world.physical_scene.positions)
    saved = deepcopy(s.game_state)
    assert not bind_authored_physical_scene(s, module, [sample_character])
    assert s.game_state == saved


def test_distributed_json_schema_contains_layout_contract():
    raw = package()
    parsed = parse_authored_module(json.dumps(raw).encode())
    assert parsed.content.scenes[0].physical_space.width == 10
    schema = json.loads((PACKAGE.parent / 'module.schema.json').read_text(encoding='utf-8'))
    assert 'physical_space' in schema['$defs']['AuthoredScene']['properties']
    assert schema['$defs']['AuthoredPhysicalSpace']['properties']['width']['maximum'] == 40


async def test_conversation_normalizing_scene_name_keeps_trusted_touch(
        client, db_session, sample_user, sample_character, upload_env, monkeypatch):
    module_id = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    original = read_gameplay_state(s).world.physical_scene.model_copy(deep=True)
    assert original.scene != '工坊工作台'
    monkeypatch.setattr(langgraph_client, 'call_dm_agent', AsyncMock(return_value={'success': True,
        'result': json.dumps({'narrative': '你向修补匠问好。', 'action_type': 'dialogue',
            'needs_check': {'required': False}, 'state_delta': {'time_cost_minutes': 0,
                'scene_vibe': {'location_id': 'workshop', 'location': '工坊工作台'}}})}))
    response = await client.post('/game/action', headers=auth(sample_user), json={
        'session_id': s.id, 'action_text': '你好', 'idempotency_key': 'greeting'})
    assert response.status_code == 200, response.text
    await db_session.refresh(s)
    current = read_gameplay_state(s).world.physical_scene
    assert current.scene == s.current_scene == '工坊工作台'
    assert current.positions == original.positions and current.grid_data == original.grid_data
    assert {item['target']['entity_id'] for item in (await view(client, s, sample_character, auth(sample_user)))['targets']} == {'bell'}


async def test_arrival_binding_rolls_back_with_surrounding_transaction(
        client, db_session, sample_user, sample_character, upload_env):
    module_id = await imported(client, sample_user)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    state = read_gameplay_state(s)
    state.world.physical_scene = None
    state.world.entities['bell'].physical_damage.breaks[0].repaired = True
    write_gameplay_state(s, state)
    await db_session.commit()
    module = await db_session.get(Module, module_id)
    assert bind_authored_physical_scene(s, module, [sample_character])
    await db_session.flush()
    await db_session.rollback()
    await db_session.refresh(s)
    world = read_gameplay_state(s).world
    assert world.physical_scene is None and world.entities['bell'].physical_damage.breaks[0].repaired


async def test_authored_construct_shell_repairs_without_healing(
        client, db_session, sample_user, sample_character, upload_env):
    raw = package()
    raw['content']['scenes'][0]['physical_space']['party_start'] = [{'x': 1, 'y': 5}]
    module_id = await imported(client, sample_user, raw)
    s = await create(client, db_session, sample_user, sample_character, module_id)
    headers = auth(sample_user)
    targets = (await view(client, s, sample_character, headers))['targets']
    assert [t['target']['entity_id'] for t in targets] == ['sentinel']
    await repair(client, s, sample_character, headers, {'kind': 'world', 'entity_id': 'sentinel', 'break_id': 'shell'})
    await db_session.refresh(s)
    construct = read_gameplay_state(s).world.entities['sentinel']
    assert construct.physical_damage.breaks[0].repaired
    assert construct.statistics.hp_current == 3


async def test_single_player_ai_companion_uses_separate_authored_slot(
        client, db_session, sample_user, sample_character, upload_env):
    module_id = await imported(client, sample_user)
    companion = Character(id='physical-companion', user_id=sample_user.id, is_player=False,
        name='助手', race='Human', char_class='Fighter', level=1, hp_current=12,
        derived=sample_character.derived, ability_scores=sample_character.ability_scores)
    db_session.add(companion)
    await db_session.commit()
    response = await client.post('/game/sessions', headers=auth(sample_user), json={
        'module_id': module_id, 'player_character_id': sample_character.id, 'companion_ids': [companion.id]})
    assert response.status_code == 200, response.text
    s = await db_session.get(Session, response.json()['session_id'])
    state = read_gameplay_state(s)
    assert state.controllers[companion.id].kind == 'ai'
    assert state.world.physical_scene.positions[companion.id].model_dump() == {'x': 1, 'y': 2, 'z': 0}
    assert state.world.physical_scene.positions[sample_character.id].model_dump() == {'x': 1, 'y': 1, 'z': 0}
