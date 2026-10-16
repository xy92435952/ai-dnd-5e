import io
import json
from collections import Counter
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from sqlalchemy import select

from api.auth import create_token
from api.deps import char_brief, entity_snapshot
from models import Character, CombatState, PortraitAsset, SessionMember, User
from services.gameplay_domain import initialize_gameplay

pytestmark = pytest.mark.asyncio


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


def image_bytes(fmt='PNG'):
    out = io.BytesIO()
    Image.new('RGB', (120, 180), '#8899aa').save(out, format=fmt)
    return out.getvalue()


async def upload(client, user):
    response = await client.post('/characters/portraits/upload', headers=auth(user),
                                 files={'file': ('../../portrait.svg', image_bytes(), 'text/plain')})
    assert response.status_code == 200, response.text
    return response.json()['asset_id']


def appearance(**extra):
    return {'gender': 'female', 'gender_label': '', 'portrait': {'source': 'builtin', 'asset_id': 'fighter-female-v1',
            'crop': {'x': .4, 'y': .2, 'zoom': 1.4}}, 'expected_appearance_revision': 0, **extra}


async def test_create_and_old_characters_keep_gender_and_art(client, sample_module, sample_user, sample_character):
    old = await client.get(f'/characters/{sample_character.id}', headers=auth(sample_user))
    assert old.json()['gender'] == 'unspecified'
    assert old.json()['portrait']['source'] == 'auto'
    request = {'module_id': sample_module.id, 'name': 'Heroine', 'race': 'Human', 'char_class': 'Fighter',
               'ability_scores': {'str': 15, 'dex': 13, 'con': 14, 'int': 10, 'wis': 12, 'cha': 8},
               'proficient_skills': ['运动', '感知'],
               **{key: value for key, value in appearance().items() if key != 'expected_appearance_revision'}}
    created = await client.post('/characters/create', headers=auth(sample_user), json=request)
    assert created.status_code == 200, created.text
    restored = await client.get(f"/characters/{created.json()['id']}", headers=auth(sample_user))
    assert restored.json()['gender'] == 'female'
    assert restored.json()['portrait'] == request['portrait']
    request['gender'] = 'male'
    assert (await client.post('/characters/create', headers=auth(sample_user), json=request)).status_code == 422


async def test_upload_validation_owner_library_and_delete(client, sample_user, db_session):
    assert (await client.post('/characters/portraits/upload', files={'file': ('x.png', image_bytes())})).status_code == 401
    for data, expected in [(b'<svg onload="alert(1)"></svg>', 422), (b'x' * (5 * 1024 * 1024 + 1), 413)]:
        result = await client.post('/characters/portraits/upload', headers=auth(sample_user), files={'file': ('x.png', data, 'image/png')})
        assert result.status_code == expected
    aid = await upload(client, sample_user)
    asset = await db_session.get(PortraitAsset, aid)
    with Image.open(io.BytesIO(asset.image)) as normalized:
        assert normalized.format == 'WEBP'
    library = await client.get('/characters/portraits/library', headers=auth(sample_user))
    assert library.json() == [{'asset_id': aid, 'width': 120, 'height': 180}]
    assert (await client.get(f'/characters/portraits/{aid}')).status_code == 401
    other = User(id='other-art', username='other-art', password_hash='unused')
    db_session.add(other)
    await db_session.commit()
    assert (await client.get(f'/characters/portraits/{aid}', headers=auth(other))).status_code == 403
    response = await client.get(f'/characters/portraits/{aid}', headers=auth(sample_user))
    assert response.headers['content-type'] == 'image/webp'
    assert response.headers['cache-control'] == 'private, no-store'
    assert (await client.delete(f'/characters/portraits/{aid}', headers=auth(other))).status_code == 404
    assert (await client.delete(f'/characters/portraits/{aid}', headers=auth(sample_user))).status_code == 204


async def test_room_shares_image_and_snapshot_but_restricts_changes(client, db_session, sample_session, sample_user, sample_character, monkeypatch):
    guest = User(id='art-guest', username='art-guest', password_hash='unused')
    outsider = User(id='art-outsider', username='art-outsider', password_hash='unused')
    sample_session.is_multiplayer = True
    sample_session.host_user_id = sample_user.id
    sample_session.combat_active = True
    db_session.add_all([guest, outsider,
        SessionMember(session_id=sample_session.id, user_id=sample_user.id, character_id=sample_character.id, role='host'),
        SessionMember(session_id=sample_session.id, user_id=guest.id, role='player')])
    initialize_gameplay(sample_session, [sample_character])
    combat = CombatState(session_id=sample_session.id, turn_order=[{'character_id': sample_character.id, 'is_enemy': False}],
                         current_turn_index=0, round_number=1, turn_states={}, entity_positions={})
    db_session.add(combat)
    await db_session.commit()
    broadcast = AsyncMock()
    monkeypatch.setattr('api.character_art.broadcast_to_session', broadcast)
    aid = await upload(client, sample_user)
    value = appearance(portrait={'source': 'upload', 'asset_id': aid, 'crop': {'x': .3, 'y': .1, 'zoom': 2}})
    url = f'/characters/{sample_character.id}/appearance'
    assert (await client.patch(url, headers=auth(guest), json=value)).status_code == 403
    response = await client.patch(url, headers=auth(sample_user), json=value)
    assert response.status_code == 200, response.text
    assert response.json()['appearance_revision'] == 1
    assert broadcast.await_count == 1
    event = broadcast.call_args.args[1]
    assert event.reason == 'character_appearance'
    assert event.combat_revision == 1 and event.session_revision == 1
    assert (await client.get(f'/characters/portraits/{aid}', headers=auth(guest))).status_code == 200
    assert (await client.get(f'/characters/portraits/{aid}', headers=auth(outsider))).status_code == 403
    assert (await client.delete(f'/characters/portraits/{aid}', headers=auth(sample_user))).status_code == 409
    await db_session.refresh(sample_character)
    for projected in (char_brief(sample_character), entity_snapshot(sample_character)):
        assert projected['gender'] == 'female'
        assert projected['portrait'] == value['portrait']
    snapshot = await client.get(f'/game/combat/{sample_session.id}', headers=auth(guest))
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()['entities'][sample_character.id]['portrait'] == value['portrait']
    room_snapshot = await client.get(f'/game/rooms/{sample_session.id}', headers=auth(guest))
    assert room_snapshot.status_code == 200, room_snapshot.text
    member = next(row for row in room_snapshot.json()['members'] if row['user_id'] == sample_user.id)
    assert member['character_appearance']['portrait'] == value['portrait']
    # A retry is idempotent, while a stale tab cannot overwrite a newer crop.
    retry = await client.patch(url, headers=auth(sample_user), json=value)
    assert retry.status_code == 200 and retry.json()['appearance_revision'] == 1
    assert broadcast.await_count == 1
    value['gender'] = 'male'
    assert (await client.patch(url, headers=auth(sample_user), json=value)).status_code == 409
    # Room membership grants viewing only, never adoption of an unrelated asset.
    guest_character = Character(user_id=guest.id, name='Guest', race='Human', char_class='Fighter', hp_current=10, ability_scores={})
    db_session.add(guest_character)
    await db_session.commit()
    assert (await client.patch(f'/characters/{guest_character.id}/appearance', headers=auth(guest), json=value)).status_code == 403


@pytest.mark.parametrize('portrait', [
    {'source': 'builtin', 'asset_id': '../../secret'},
    {'source': 'upload', 'asset_id': 'https://example.com/image'},
    {'source': 'auto', 'asset_id': 'fighter-male-v1'},
    {'source': 'emblem', 'crop': {'zoom': 4}},
    {'source': 'emblem', 'crop': {'x': -1}},
])
async def test_reject_invalid_art(client, sample_user, sample_character, portrait):
    res = await client.patch(f'/characters/{sample_character.id}/appearance', headers=auth(sample_user),
                             json=appearance(portrait=portrait))
    assert res.status_code == 422, res.text


async def test_catalog_matches_frontend():
    from pathlib import Path
    root = Path(__file__).parents[3]
    assert json.loads((root / 'backend/data/character_art_catalog.json').read_text(encoding='utf-8')) == json.loads((root / 'frontend/src/data/characterArtCatalog.json').read_text(encoding='utf-8'))
    catalog = json.loads((root / 'backend/data/character_art_catalog.json').read_text(encoding='utf-8'))['assets']
    races = {'human', 'elf', 'dwarf', 'halfling', 'gnome', 'half-elf', 'half-orc', 'dragonborn', 'tiefling'}
    classes = {'fighter', 'paladin', 'barbarian', 'ranger', 'rogue', 'monk', 'cleric', 'druid', 'bard', 'wizard', 'sorcerer', 'warlock'}
    # Fix the intended matrix independently of the catalog so a missing pair fails too.
    assert Counter((a['race'], a['class'], a['gender']) for a in catalog) == Counter(
        (race, cls, gender) for race in races for cls in classes for gender in ['male', 'female'])
    assert len({asset['id'] for asset in catalog}) == len(catalog)
    art_root = root / 'frontend/public/assets/character-library-v1'
    prompt_items = [item for manifest in art_root.glob('*prompts.json')
                    for item in json.loads(manifest.read_text(encoding='utf-8'))['assets']]
    assert Counter(item['id'] for item in prompt_items) == Counter(a['id'] for a in catalog)
    prompts = {item['id']: item for item in prompt_items}
    import re
    todo = (root / 'docs/character-art-todo.md').read_text(encoding='utf-8')
    tick = chr(96)
    assert set(re.findall(r'- \[x\].*?' + tick + '([^' + tick + ']+)' + tick, todo)) == {a['id'] for a in catalog}
    for asset in catalog:
        record = prompts[asset['id']]
        assert record['prompt'].strip()
        assert (record['race'], record.get('class', record.get('cls')), record['gender']) == (
            asset['race'], asset['class'], asset['gender'])
        path = root / 'frontend/public' / asset['path'].lstrip('/')
        with Image.open(path) as portrait:
            assert portrait.format == 'WEBP'
            assert portrait.size == (800, 1200)
            portrait.load()
        original_path = path.parent / 'originals' / f"{asset['id']}.png"
        with Image.open(original_path) as original:
            assert original.format == 'PNG'
            assert original.width * 3 == original.height * 2
            original.load()
        assert sha256(original_path.read_bytes()).hexdigest() == record['original_sha256']
        assert sha256(path.read_bytes()).hexdigest() == record['webp_sha256']


def nonhuman_portrait_assets():
    from pathlib import Path
    path = Path(__file__).parents[2] / 'data/character_art_catalog.json'
    return [asset for asset in json.loads(path.read_text(encoding='utf-8'))['assets'] if asset['race'] != 'human']


@pytest.mark.parametrize('asset', nonhuman_portrait_assets(), ids=lambda asset: asset['id'])
async def test_nonhuman_portrait_saves_and_reloads(client, sample_user, sample_character, asset):
    gender = asset['gender']
    portrait = {'source': 'builtin', 'asset_id': asset['id'],
                'crop': {'x': .5, 'y': 0, 'zoom': 1.8}}
    response = await client.patch(f'/characters/{sample_character.id}/appearance',
                                  headers=auth(sample_user), json=appearance(gender=gender, portrait=portrait))
    assert response.status_code == 200, response.text
    restored = await client.get(f'/characters/{sample_character.id}', headers=auth(sample_user))
    assert restored.json()['portrait'] == portrait
    assert restored.json()['gender'] == gender
    assert restored.json()['race'] == sample_character.race
