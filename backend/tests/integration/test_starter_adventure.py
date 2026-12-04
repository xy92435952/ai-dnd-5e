import json
from pathlib import Path
from unittest.mock import AsyncMock
import pytest
from api.auth import create_token
from config import settings
from models import Character, Module, User
from services.local_rag_uploader import rag_uploader

PRESETS = json.loads((Path(__file__).resolve().parents[3] / 'frontend/src/data/starterCharacters.json').read_text(encoding='utf-8'))


def auth(user):
    return {'Authorization': 'Bearer ' + create_token(user.id, user.username)}


@pytest.fixture
def starter_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))
    monkeypatch.setattr(rag_uploader, 'upload_module_chunks', AsyncMock(return_value=1))


async def test_private_idempotent_starter_copy(client, db_session, sample_user, starter_env):
    first = await client.post('/modules/starter', headers=auth(sample_user))
    assert first.status_code == 200, first.text
    again = await client.post('/modules/starter', headers=auth(sample_user))
    assert again.json() == first.json()
    other = User(id='starter-other', username='starter-other', password_hash='unused')
    db_session.add(other)
    await db_session.commit()
    second = await client.post('/modules/starter', headers=auth(other))
    assert second.status_code == 200, second.text
    assert second.json()['id'] != first.json()['id']
    forbidden = await client.get('/modules/' + first.json()['id'], headers=auth(other))
    assert forbidden.status_code in (403, 404)
    row = await db_session.get(Module, first.json()['id'])
    assert Path(row.file_path).read_bytes()
    assert row.parsed_content['starter_template']['version'] == 1


@pytest.mark.parametrize('preset', PRESETS, ids=lambda p: p['id'])
async def test_full_preset_creates_and_starts_solo(client, db_session, sample_user, starter_env, preset):
    module = (await client.post('/modules/starter', headers=auth(sample_user))).json()
    character = await client.post('/characters/create', headers=auth(sample_user), json={**preset['character'], 'module_id': module['id']})
    assert character.status_code == 200, character.text
    cid = character.json()['id']
    row = await db_session.get(Character, cid)
    assert row.equipment['weapons']
    assert len(row.proficient_skills) == len(preset['character']['proficient_skills']) + 2
    assert row.derived['hp_max'] > 0
    if preset['id'] == 'cleric':
        assert len(row.cantrips) == 3
        assert len(row.prepared_spells) >= 4
    started = await client.post('/game/sessions', headers=auth(sample_user), json={
        'module_id': module['id'], 'player_character_id': cid, 'companion_ids': []})
    assert started.status_code == 200, started.text
    snapshot = await client.get('/game/sessions/' + started.json()['session_id'], headers=auth(sample_user))
    assert snapshot.status_code == 200
    opening_choices = snapshot.json()['game_state']['last_turn']['player_choices']
    assert len(opening_choices) == 3
    assert all(choice.get('text') for choice in opening_choices)
