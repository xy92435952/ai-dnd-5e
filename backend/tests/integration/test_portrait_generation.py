import asyncio
import io
from uuid import uuid4
from unittest.mock import AsyncMock
import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from api.auth import create_token
from config import settings
from models import PortraitGeneration, PortraitAsset, User
from services.portrait_generation import portrait_worker_step, recover_portraits
from services.module_art_worker import daily_attempts
from services.module_image_provider import ImageProviderError

pytestmark = pytest.mark.asyncio


@pytest.fixture
def enabled(monkeypatch, sample_user):
    for name, value in {'image_generation_enabled': True, 'image_generation_unlimited': False, 'image_api_key': 'fake',
                       'image_base_url': 'https://images.invalid/v1', 'image_daily_attempt_limit': 24,
                       'image_allowed_usernames': sample_user.username}.items():
        monkeypatch.setattr(settings, name, value)
    return {'Authorization': 'Bearer ' + create_token(sample_user.id, sample_user.username)}


def brief(character=None, **values):
    return {'request_id': str(uuid4()), 'character_id': character.id if character else None,
            'race': 'Elf', 'char_class': 'Ranger', 'gender': 'female',
            'appearance_description': 'Silver hair, amber eyes and a green travel cloak.', **values}


def generated():
    stream = io.BytesIO()
    Image.new('RGB', (100, 150), 'green').save(stream, 'WEBP')
    return stream.getvalue(), 100, 150, 123


async def test_idempotent_candidate_is_saved_privately_and_only_explicitly_applied(client, engine,
        db_session, sample_character, sample_user, enabled):
    payload = brief(sample_character)
    first, repeat = await asyncio.gather(*[client.post('/portrait-generation', headers=enabled, json=payload) for _ in range(2)])
    assert first.status_code == repeat.status_code == 200
    assert first.json()['id'] == repeat.json()['id']
    assert (await client.post('/portrait-generation', headers=enabled, json=brief())).status_code == 409
    factory = async_sessionmaker(engine, expire_on_commit=False)
    generate = AsyncMock(return_value=generated())
    assert await portrait_worker_step(factory, generate)
    assert not await portrait_worker_step(factory, generate)
    generate.assert_awaited_once()
    job = (await client.get('/portrait-generation', headers=enabled,
                            params={'character_id': sample_character.id})).json()
    assert job['status'] == 'ready' and job['attempts'] == 1
    assert 'prompt' not in job
    await db_session.refresh(sample_character)
    assert sample_character.portrait is None
    adopted = await client.patch('/characters/' + sample_character.id + '/appearance', headers=enabled, json={
        'gender': 'female', 'appearance_description': payload['appearance_description'],
        'portrait': {'source': 'upload', 'asset_id': job['asset_id']}, 'expected_appearance_revision': 0})
    assert adopted.status_code == 200
    assert adopted.json()['appearance_description'] == payload['appearance_description']
    restored = (await client.get('/characters/' + sample_character.id, headers=enabled)).json()
    assert restored['portrait']['asset_id'] == job['asset_id']
    assert restored['appearance_description'] == payload['appearance_description']
    old_client = await client.patch('/characters/' + sample_character.id + '/appearance', headers=enabled, json={
        'gender': 'female', 'portrait': restored['portrait'], 'expected_appearance_revision': 1})
    assert old_client.status_code == 200 and old_client.json()['appearance_description'] == payload['appearance_description']
    assert await daily_attempts(db_session, sample_user.id) == 1


async def test_permissions_validation_and_request_conflicts(client, db_session, sample_character, sample_user, enabled, monkeypatch):
    payload = brief(sample_character)
    assert (await client.post('/portrait-generation', headers=enabled, json={**payload, 'appearance_description': '   '})).status_code == 422
    assert (await client.post('/portrait-generation', headers=enabled, json=payload)).status_code == 200
    assert (await client.post('/portrait-generation', headers=enabled, json={**payload, 'gender': 'male'})).status_code == 409
    other = User(username='portrait-outsider', password_hash='x'); db_session.add(other); await db_session.commit()
    headers = {'Authorization': 'Bearer ' + create_token(other.id, other.username)}
    assert (await client.post('/portrait-generation', headers=headers, json=payload)).status_code == 403
    monkeypatch.setattr(settings, 'image_allowed_usernames', other.username)
    assert (await client.post('/portrait-generation', headers=headers, json=payload)).status_code == 403
    assert (await client.get('/portrait-generation', headers=headers, params={'character_id': sample_character.id})).json() is None


async def test_failure_retry_recovery_and_shared_quota(client, engine, db_session, sample_user, sample_module, enabled, monkeypatch):
    job = (await client.post('/portrait-generation', headers=enabled, json=brief())).json()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    fail = AsyncMock(side_effect=ImageProviderError('provider unavailable'))
    assert await portrait_worker_step(factory, fail)
    monkeypatch.setattr(settings, 'image_daily_attempt_limit', 1)
    sample_module.user_id = sample_user.id; await db_session.commit()
    assert (await client.post('/module-art/modules/' + sample_module.id, headers=enabled, json={'max_images': 1})).status_code == 429
    assert (await client.post('/portrait-generation/' + job['id'] + '/retry', headers=enabled)).status_code == 429
    monkeypatch.setattr(settings, 'image_daily_attempt_limit', 24)
    assert (await client.post('/portrait-generation/' + job['id'] + '/retry', headers=enabled)).status_code == 200
    assert await portrait_worker_step(factory, fail)
    assert (await client.post('/portrait-generation/' + job['id'] + '/retry', headers=enabled)).status_code == 409
    row = await db_session.get(PortraitGeneration, job['id']); row.status = 'generating'; await db_session.commit()
    await recover_portraits(factory); await db_session.refresh(row)
    assert row.status == 'failed' and '中断' in row.error
    assert not await portrait_worker_step(factory, fail)
    assert fail.await_count == 2


async def test_deleted_candidate_does_not_reset_quota_or_regenerate(client, engine, db_session, sample_user, enabled):
    await client.post('/portrait-generation', headers=enabled, json=brief())
    generate = AsyncMock(return_value=generated())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await portrait_worker_step(factory, generate)
    job = (await client.get('/portrait-generation', headers=enabled)).json()
    other = User(username='private-image-outsider', password_hash='x'); db_session.add(other); await db_session.commit()
    headers = {'Authorization': 'Bearer ' + create_token(other.id, other.username)}
    assert (await client.get('/characters/portraits/' + job['asset_id'], headers=headers)).status_code == 403
    assert (await client.delete('/characters/portraits/' + job['asset_id'], headers=enabled)).status_code == 204
    assert (await client.get('/portrait-generation', headers=enabled)).json()['status'] == 'removed'
    assert await daily_attempts(db_session, sample_user.id) == 1
    assert not await portrait_worker_step(factory, generate)
    assert not (await db_session.scalars(select(PortraitAsset))).all()


async def test_unlimited_portrait_retries_survive_exhausted_daily_cap(client, engine, db_session, enabled, monkeypatch):
    monkeypatch.setattr(settings, 'image_generation_unlimited', True)
    monkeypatch.setattr(settings, 'image_daily_attempt_limit', 0)
    response = await client.post('/portrait-generation', headers=enabled, json=brief())
    assert response.status_code == 200
    job = response.json()
    factory = async_sessionmaker(engine, expire_on_commit=False)
    fail = AsyncMock(side_effect=ImageProviderError('unavailable'))
    for _ in range(3):
        assert await portrait_worker_step(factory, fail)
        assert (await client.post('/portrait-generation/' + job['id'] + '/retry', headers=enabled)).status_code == 200
    assert await portrait_worker_step(factory, AsyncMock(return_value=generated()))
    saved = (await client.get('/portrait-generation', headers=enabled)).json()
    assert saved['status'] == 'ready' and saved['attempts'] == 4
