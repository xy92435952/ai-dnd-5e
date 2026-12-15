import json
import re
import struct
from pathlib import Path
from typing import get_args
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from api.auth import create_token
from api.deps import char_brief, entity_snapshot
from models import Character, CombatState, MiniatureAsset, Session, SessionMember, User
from schemas.character_appearance import CharacterMiniature, MiniaturePreset
from services.gameplay_domain import initialize_gameplay
from services.miniature_asset_service import MAX_GLB_BYTES, validate_glb_bytes

pytestmark = pytest.mark.asyncio
BASE = '/characters/miniatures'


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


def glb(*, indexed=False, **overrides):
    binary = struct.pack('<9f', 0, 0, 0, 1, 0, 0, 0, 1, 0)
    doc = {
        'asset': {'version': '2.0'}, 'scene': 0, 'scenes': [{'nodes': [0]}],
        'nodes': [{'mesh': 0}], 'meshes': [{'primitives': [{'attributes': {'POSITION': 0}}]}],
        'accessors': [{'bufferView': 0, 'componentType': 5126, 'count': 3, 'type': 'VEC3',
                       'min': [0, 0, 0], 'max': [1, 1, 0]}],
        'bufferViews': [{'buffer': 0, 'byteLength': 36}],
    }
    if indexed:
        binary += struct.pack('<6H', 0, 1, 2, 2, 1, 0)
        doc['bufferViews'].append({'buffer': 0, 'byteOffset': 36, 'byteLength': 12})
        doc['accessors'].append({'bufferView': 1, 'componentType': 5123, 'count': 6, 'type': 'SCALAR'})
        doc['meshes'][0]['primitives'][0]['indices'] = 1
    doc['buffers'] = [{'byteLength': len(binary)}]
    doc.update(overrides)
    payload = json.dumps(doc).encode()
    payload += b' ' * (-len(payload) % 4)
    return (struct.pack('<5I', 0x46546C67, 2, 28 + len(payload) + len(binary), len(payload), 0x4E4F534A)
            + payload + struct.pack('<II', len(binary), 0x004E4942) + binary)


async def upload(client, user, data=None, name='../../晨星.GLB'):
    return await client.post(f'{BASE}/upload', headers=auth(user), files={
        'file': (name, data if data is not None else glb(), 'application/octet-stream')})


def binding(asset_id):
    return {'source': 'upload', 'asset_id': asset_id, 'preset_id': None,
            'scale': 1.2, 'finish': 'basalt', 'facing_deg': -60}


async def test_binary_checks_and_owner_library(client, sample_user, db_session, monkeypatch):
    assert (await client.get(f'{BASE}/library')).status_code == 401
    assert (await client.post(f'{BASE}/upload', files={'file': ('a.glb', glb())})).status_code == 401
    assert (await upload(client, sample_user, name='model.png')).status_code == 422
    assert (await upload(client, sample_user, b'x' * (MAX_GLB_BYTES + 1))).status_code == 413
    valid = glb()
    for data in (
        b'bad', b'not!' + valid[4:], valid[:-1], valid[:4] + struct.pack('<I', 1) + valid[8:],
        valid[:16] + b'fake' + valid[20:], valid[:20] + b'\xff' + valid[21:],
        valid[:-44] + struct.pack('<I', 100) + valid[-40:],
        glb(images=[{'uri': 'https://example.org/a.png'}]), glb(buffers=[{'uri': 'data:xx'}]),
        glb(extensionsRequired=['KHR_draco_mesh_compression']), glb(extensionsRequired=['EXT_meshopt_compression']),
        glb(extensionsRequired=['KHR_texture_basisu']), glb(meshes=[]), glb(nodes=[{}] * 4097),
        glb(nodes=[{'mesh': 0, 'children': [0]}]), glb(textures=[{}] * 33),
        glb(scene=1), glb(scenes=[{'nodes': []}]), glb(indexed=True)[:-2] + b'\x03\x00',
        glb(accessors=[{'count': 1200003, 'type': 'VEC3', 'componentType': 5126, 'bufferView': 0}]),
        glb(nodes=[{'mesh': 0}] * 401, meshes=[{'primitives': [{'attributes': {'POSITION': 0}}] * 1000}]),
        glb(meshes=[{'primitives': [{'indices': -1, 'attributes': {'POSITION': 0}}]}]),
    ):
        result = await upload(client, sample_user, data)
        assert result.status_code == 422, result.text
    assert not await db_session.scalar(select(MiniatureAsset.id))
    assert validate_glb_bytes(valid) == 1
    indexed = glb(indexed=True)
    result = await upload(client, sample_user, indexed)
    assert result.status_code == 200, result.text
    row = result.json()
    assert row['label'] == '晨星' and row['triangle_count'] == 2 and row['byte_size'] == len(indexed)
    assert (await client.get(f'{BASE}/library', headers=auth(sample_user))).json() == [row]
    url = f"{BASE}/{row['asset_id']}"
    assert (await client.get(url)).status_code == 401
    result = await client.get(url, headers=auth(sample_user))
    assert result.content == indexed
    assert result.headers['content-type'] == 'model/gltf-binary'
    assert result.headers['cache-control'] == 'private, no-store'
    assert result.headers['x-content-type-options'] == 'nosniff'
    assert result.headers['content-disposition'] == 'attachment; filename=miniature.glb'
    monkeypatch.setattr('api.character_miniatures.MAX_MINIATURES', 1)
    monkeypatch.setattr('api.character_miniatures.settings.image_generation_unlimited', False)
    assert (await upload(client, sample_user)).status_code == 409
    assert (await client.delete(url, headers=auth(sample_user))).status_code == 204
    assert (await client.get(url, headers=auth(sample_user))).status_code == 404


async def test_room_attachment_access_and_realtime_projection(client, sample_user, sample_session,
                                                            sample_character, db_session, monkeypatch):
    guest = User(username='mini-guest', password_hash='unused')
    outside = User(username='outside', password_hash='unused')
    sample_session.is_multiplayer = sample_session.combat_active = True
    sample_session.host_user_id = sample_user.id
    initialize_gameplay(sample_session, [sample_character])
    db_session.add_all([guest, outside])
    await db_session.flush()
    other = Session(module_id=sample_session.module_id, is_multiplayer=True, host_user_id=outside.id)
    db_session.add(other)
    await db_session.flush()
    guest_char = Character(user_id=guest.id, name='A', char_class='Fighter', race='Human', hp_current=8, ability_scores={})
    db_session.add_all([guest_char,
        SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=sample_character.id, role='host'),
        SessionMember(session_id=sample_session.id, user_id=guest.id, role='player'),
        SessionMember(session_id=other.id, user_id=outside.id, role='host'),
        CombatState(session_id=sample_session.id, turn_order=[{'character_id': sample_character.id, 'is_enemy': False}],
                    current_turn_index=0, round_number=1, turn_states={}, entity_positions={})])
    await db_session.commit()
    broadcast = AsyncMock()
    monkeypatch.setattr('api.character_art.broadcast_to_session', broadcast)
    aid = (await upload(client, sample_user)).json()['asset_id']
    binary = f'{BASE}/{aid}'
    url = f'/characters/{sample_character.id}/appearance'
    body = {'miniature': binding(aid), 'expected_appearance_revision': 0}
    assert (await client.get(binary, headers=auth(guest))).status_code == 403
    assert (await client.patch(url, headers=auth(guest), json=body)).status_code == 403
    patched = await client.patch(url, headers=auth(sample_user), json=body)
    assert patched.status_code == 200, patched.text
    assert patched.json()['appearance_revision'] == 1
    assert (await client.patch(url, headers=auth(sample_user), json=body)).json() == patched.json()
    assert broadcast.await_count == 1
    event = broadcast.call_args.args[1]
    assert event.reason == 'character_appearance' and event.session_revision == event.combat_revision == 1
    downloaded = await client.get(binary, headers=auth(guest))
    assert downloaded.content == glb()
    cached = {**auth(guest), 'If-None-Match': downloaded.headers['etag']}
    assert (await client.get(binary, headers=cached)).status_code == 304
    assert (await client.get(binary, headers=auth(outside))).status_code == 403
    assert (await client.get(f'{BASE}/library', headers=auth(guest))).json() == []
    assert (await client.delete(binary, headers=auth(guest))).status_code == 404
    assert (await client.delete(binary, headers=auth(sample_user))).status_code == 409
    assert (await client.patch(f'/characters/{guest_char.id}/appearance', headers=auth(guest), json=body)).status_code == 403
    await db_session.refresh(sample_character)
    combat = await client.get(f'/game/combat/{sample_session.id}', headers=auth(guest))
    room = await client.get(f'/game/rooms/{sample_session.id}', headers=auth(guest))
    host = next(row for row in room.json()['members'] if row['user_id'] == sample_user.id)
    for projection in (entity_snapshot(sample_character), char_brief(sample_character),
                       combat.json()['entities'][sample_character.id], host['character_appearance']):
        assert projection['miniature'] == binding(aid)
    legacy = {'gender': 'male', 'expected_appearance_revision': 1}
    assert (await client.patch(url, headers=auth(sample_user), json=legacy)).json()['miniature'] == binding(aid)
    changed = {'miniature': {'source': 'standee'}, 'expected_appearance_revision': 1}
    assert (await client.patch(url, headers=auth(sample_user), json=changed)).status_code == 409
    changed['expected_appearance_revision'] = 2
    assert (await client.patch(url, headers=auth(sample_user), json=changed)).status_code == 200
    assert (await client.get(binary, headers=cached)).status_code == 403
    assert (await client.delete(binary, headers=auth(sample_user))).status_code == 204


async def test_creation_legacy_and_preset_contract(client, sample_module, sample_character, sample_user):
    headers = auth(sample_user)
    old = (await client.get(f'/characters/{sample_character.id}', headers=headers)).json()
    assert old['miniature'] == CharacterMiniature().model_dump()
    req = {'module_id': sample_module.id, 'name': 'Rook', 'race': 'Human', 'char_class': 'Fighter',
           'ability_scores': {'str': 15, 'dex': 13, 'con': 14, 'int': 10, 'wis': 12, 'cha': 8},
           'proficient_skills': ['运动', '感知'], 'miniature': binding(str(uuid4()))}
    assert (await client.post('/characters/create', headers=headers, json=req)).status_code == 403
    req['miniature'] = binding((await upload(client, sample_user)).json()['asset_id'])
    response = await client.post('/characters/create', headers=headers, json=req)
    assert response.status_code == 200, response.text
    char = response.json()
    assert char['miniature'] == req['miniature']
    url = f"/characters/{char['id']}"
    assert (await client.get(url, headers=headers)).json()['miniature'] == char['miniature']
    for invalid in [{'source': 'upload'}, {'source': 'preset'}, {'source': 'auto', 'asset_id': str(uuid4())},
                    {'source': 'standee', 'preset_id': 'fighter'}, {'source': 'preset', 'preset_id': 'unknown'},
                    {'source': 'upload', 'asset_id': 'not-a-uuid'}, {**req['miniature'], 'preset_id': 'fighter'},
                    {'scale': .5}, {'scale': 1.61}, {'finish': 'chrome'}, {'facing_deg': 181}, {'x': 2}]:
        result = await client.patch(url + '/appearance', headers=headers,
                                    json={'expected_appearance_revision': 0, 'miniature': invalid})
        assert result.status_code == 422
    preset = {'source': 'preset', 'preset_id': 'wizard', 'finish': 'ivory', 'scale': 1.6, 'facing_deg': 180}
    result = await client.patch(url + '/appearance', headers=headers, json={'expected_appearance_revision': 0, 'miniature': preset})
    assert result.json()['miniature'] == {**preset, 'asset_id': None}
    source = Path(__file__).parents[3] / 'frontend/src/utils/miniaturePresetResolver.js'
    labels = source.read_text('utf8').split('export const miniatureLabels = {')[1].split('}')[0]
    assert set(get_args(MiniaturePreset)) == set(re.findall(r'(\w+):', labels))
