import asyncio
import json

import httpx
import pytest

from api import tts as routes
from api.auth import create_token
from config import Settings
from services import tts_provider

pytestmark = pytest.mark.integration


def auth(user):
    return {'Authorization': f'Bearer {create_token(user.id, user.username)}'}


def configure(monkeypatch, **overrides):
    cfg = Settings(_env_file=None, **({
        'tts_enabled': True, 'tts_provider': 'openai_compatible', 'tts_api_key': 'test-voice-key',
        'tts_base_url': 'https://tts.example.invalid/v1/', 'tts_response_format': 'mp3',
        'tts_timeout_seconds': 15.0, 'tts_trust_env': False, 'tts_max_chars': 600,
        'tts_model': 'model-voice', 'tts_voice_dm': 'onyx', 'tts_voice_npc': 'alloy',
        'tts_voice_companion': 'nova', 'tts_voice_whisper': 'echo',
    } | overrides))
    monkeypatch.setattr(routes, 'settings', cfg)
    return cfg


def mock_upstream(monkeypatch, handler):
    client_class = httpx.AsyncClient
    clients = []

    def create_client(**kwargs):
        clients.append(kwargs)
        return client_class(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(tts_provider.httpx, 'AsyncClient', create_client)
    return clients


@pytest.mark.parametrize('overrides', [
    {'tts_enabled': False, 'tts_api_key': '', 'tts_base_url': ''},
    {'tts_enabled': False},
    {'tts_provider': 'disabled'},
    {'tts_provider': 'unknown-provider'},
    {'tts_api_key': '   '},
    {'tts_base_url': '   '},
])
async def test_unconfigured_permissions_and_no_upstream(client, sample_user, monkeypatch, overrides):
    cfg = configure(monkeypatch, **overrides)

    def unexpected(_):
        pytest.fail('disabled speech attempted an upstream request')

    calls = mock_upstream(monkeypatch, unexpected)
    assert (await client.get('/tts/capabilities')).status_code == 401
    assert (await client.post('/tts/synthesize', json={'text': '未登录'})).status_code == 401
    headers = auth(sample_user)
    result = await client.get('/tts/capabilities', headers=headers)
    assert result.status_code == 200
    assert result.json() == {
        'enabled': cfg.tts_enabled, 'configured': False, 'provider': cfg.tts_provider,
        'voices': {'dm': 'onyx', 'npc': 'alloy', 'companion': 'nova', 'whisper': 'echo'}, 'max_chars': 600,
    }
    assert 'test-voice-key' not in result.text and 'example.invalid' not in result.text
    refused = await client.post('/tts/synthesize', headers=headers, json={'text': '墨迹冻住了。'})
    assert refused.status_code == 503 and refused.json()['detail'] == '角色配音服务尚未配置密钥'
    assert calls == []


async def test_synthesis_sends_clean_text_maps_roles_and_reuses_cache(client, sample_user, monkeypatch):
    configure(monkeypatch, tts_response_format='opus')
    upstream = []

    async def speak(request):
        await asyncio.sleep(0)
        assert str(request.url) == 'https://tts.example.invalid/v1/audio/speech'
        assert request.headers['Authorization'] == 'Bearer test-voice-key'
        assert request.headers['Accept'] == 'audio/ogg'
        upstream.append(json.loads(request.content))
        return httpx.Response(200, headers={'content-type': 'audio/ogg'}, content=b'voice-fixture')

    calls = mock_upstream(monkeypatch, speak)
    headers = auth(sample_user)
    assert (await client.get('/tts/capabilities', headers=headers)).json()['configured'] is True
    for role, voice in [('dm', 'onyx'), ('npc', 'alloy'), ('companion', 'nova'), ('whisper', 'echo')]:
        result = await client.post('/tts/synthesize', headers=headers, json={
            'role': role, 'text': '# 门开启\n\n**快走**，看看[火光](https://example.invalid)。',
        })
        assert result.status_code == 200 and result.content == b'voice-fixture'
        assert result.headers['content-type'] == 'audio/ogg'
        assert result.headers['cache-control'] == 'private, max-age=300'
        assert upstream[-1] == {'input': '门开启 快走，看看火光。', 'voice': voice,
                                'model': 'model-voice', 'response_format': 'opus'}

    same = await client.post('/tts/synthesize', headers=headers,
                             json={'text': '门开启 快走，看看火光。'})
    assert same.status_code == 200 and len(upstream) == 4
    override = {'role': 'npc', 'voice': '  cedar  ', 'text': '停下。'}
    responses = await asyncio.gather(*[
        client.post('/tts/synthesize', headers=headers, json=override) for _ in range(2)
    ])
    assert all(response.status_code == 200 for response in responses)
    assert len(upstream) == 5 and upstream[-1]['voice'] == 'cedar'
    assert all(call == {'timeout': 15.0, 'trust_env': False} for call in calls)


async def test_synthesis_text_bounds_and_clean_provider_errors(client, sample_user, monkeypatch):
    configure(monkeypatch, tts_max_chars=12)
    failures = []

    def speak(request):
        text = json.loads(request.content)['input']
        failures.append(text)
        if text == '超时':
            raise httpx.ReadTimeout('upstream details with test-voice-key', request=request)
        if text == '坏响应':
            return httpx.Response(200, headers={'content-type': 'application/json'}, json={'error': 'provider secret'})
        if text == '大音频':
            return httpx.Response(200, content=b'12345')
        return httpx.Response(503, content=b'private upstream error')

    mock_upstream(monkeypatch, speak)
    monkeypatch.setattr(tts_provider, 'MAX_CLIP_BYTES', 4)
    for text, status in [
        ('  **   **  ', 422), ('一' * 13, 422), ('一' * 601, 422),
        ('超时', 504), ('坏响应', 502), ('大音频', 502), ('拒绝', 502),
    ]:
        result = await client.post('/tts/synthesize', headers=auth(sample_user), json={'text': text})
        assert result.status_code == status, result.text
        assert all(secret not in result.text for secret in ('test-voice-key', 'provider secret', 'private upstream'))
    assert failures == ['超时', '坏响应', '大音频', '拒绝']


def test_lru_limits_count_and_audio_bytes():
    cache = tts_provider.SpeechCache(max_entries=2, max_bytes=6)
    audio = tts_provider.SpeechAudio(b'123', 'audio/mpeg')
    cache.put(('a',), audio)
    cache.put(('b',), audio)
    assert cache.get(('a',)) is audio
    cache.put(('c',), audio)
    assert cache.get(('b',)) is None
    cache.put(('d',), tts_provider.SpeechAudio(b'12345', 'audio/mpeg'))
    assert list(cache.entries) == [('d',)] and cache.size == 5
    cache.put(('oversize',), tts_provider.SpeechAudio(b'1234567', 'audio/mpeg'))
    assert list(cache.entries) == [('d',)] and cache.size == 5


def test_openapi_exposes_typed_capabilities_and_binary_formats():
    from main import app

    paths = app.openapi()['paths']
    read = paths['/tts/capabilities']['get']['responses']['200']['content']['application/json']
    assert read['schema']['$ref'].endswith('/TTSCapabilitiesResponse')
    synth = paths['/tts/synthesize']['post']
    assert set(synth['responses']['200']['content']) == {'audio/mpeg', 'audio/wav', 'audio/ogg', 'audio/aac'}
    assert '503' in synth['responses']
