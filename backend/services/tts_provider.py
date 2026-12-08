"""Optional speech providers and bounded process-local audio caching."""
import asyncio
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol
from weakref import WeakValueDictionary

import httpx
from markdown_it import MarkdownIt

from config import Settings, settings

AUDIO_TYPES = {'mp3': 'audio/mpeg', 'wav': 'audio/wav', 'opus': 'audio/ogg', 'aac': 'audio/aac'}
MAX_CLIP_BYTES = 16 * 1024 * 1024
_MARKDOWN = MarkdownIt('commonmark')
_CONTROL = re.compile(r'[\x00-\x08\x0e-\x1f\x7f]')


@dataclass(frozen=True)
class SpeechAudio:
    content: bytes
    media_type: str


class TTSError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class TTSProvider(Protocol):
    async def synthesize(self, text: str, voice: str, *, user_id: str) -> SpeechAudio: ...


class DisabledTTSProvider:
    async def synthesize(self, text: str, voice: str, *, user_id: str) -> SpeechAudio:
        raise TTSError(503, '角色配音服务尚未配置密钥')


def clean_speech_text(text: str) -> str:
    blocks = []
    for token in _MARKDOWN.parse(_CONTROL.sub('', text)):
        if token.type == 'inline':
            blocks.append(''.join(
                item.content if item.type in {'text', 'code_inline', 'image'}
                else ' ' if item.type in {'softbreak', 'hardbreak'} else ''
                for item in token.children or ()
            ))
        elif token.type in {'fence', 'code_block'}:
            blocks.append(token.content)
    cleaned = ' '.join(' '.join(blocks).split())
    return '' if re.fullmatch(r'[*_~`#>+\s-]+', cleaned) else cleaned


class SpeechCache:
    def __init__(self, max_entries: int = 48, max_bytes: int = 16 * 1024 * 1024):
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.entries: OrderedDict[tuple[str, ...], SpeechAudio] = OrderedDict()
        self.size = 0
        self.locks: WeakValueDictionary[tuple[str, ...], asyncio.Lock] = WeakValueDictionary()

    def get(self, key: tuple[str, ...]) -> SpeechAudio | None:
        audio = self.entries.get(key)
        if audio is not None:
            self.entries.move_to_end(key)
        return audio

    def put(self, key: tuple[str, ...], audio: SpeechAudio) -> None:
        amount = len(audio.content)
        if amount > self.max_bytes:
            return
        previous = self.entries.pop(key, None)
        if previous is not None:
            self.size -= len(previous.content)
        self.entries[key] = audio
        self.size += amount
        while len(self.entries) > self.max_entries or self.size > self.max_bytes:
            _, expired = self.entries.popitem(last=False)
            self.size -= len(expired.content)

    def lock_for(self, key: tuple[str, ...]) -> asyncio.Lock:
        return self.locks.setdefault(key, asyncio.Lock())


_cache = SpeechCache()


class OpenAICompatibleTTSProvider:
    def __init__(self, cfg: Settings, cache: SpeechCache = _cache):
        self.cfg = cfg
        self.cache = cache

    async def synthesize(self, text: str, voice: str, *, user_id: str) -> SpeechAudio:
        cfg = self.cfg
        base = cfg.tts_base_url.strip().rstrip('/')
        # A cache hit must not disclose whether another account read the same text.
        key = (user_id, cfg.tts_provider, base, cfg.tts_model, voice, cfg.tts_response_format, text)
        async with self.cache.lock_for(key):
            audio = self.cache.get(key)
            if audio is None:
                audio = await self._request(base, text, voice)
                self.cache.put(key, audio)
            return audio

    async def _request(self, base: str, text: str, voice: str) -> SpeechAudio:
        cfg = self.cfg
        media_type = AUDIO_TYPES[cfg.tts_response_format]
        try:
            async with asyncio.timeout(cfg.tts_timeout_seconds):
                async with httpx.AsyncClient(timeout=cfg.tts_timeout_seconds, trust_env=cfg.tts_trust_env) as client:
                    async with client.stream('POST', f'{base}/audio/speech',
                        headers={'Authorization': f'Bearer {cfg.tts_api_key.strip()}', 'Accept': media_type},
                        json={'model': cfg.tts_model, 'input': text, 'voice': voice,
                              'response_format': cfg.tts_response_format},
                    ) as response:
                        response.raise_for_status()
                        content_type = response.headers.get('content-type', '').partition(';')[0].lower()
                        if content_type and not (content_type.startswith('audio/')
                                                 or content_type in {'application/octet-stream', 'application/ogg'}):
                            raise TTSError(502, '角色配音服务返回了无效音频')
                        content = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(content) + len(chunk) > MAX_CLIP_BYTES:
                                raise TTSError(502, '角色配音服务返回的音频过大')
                            content.extend(chunk)
                        if not content:
                            raise TTSError(502, '角色配音服务返回了空音频')
        except (TimeoutError, httpx.TimeoutException):
            raise TTSError(504, '角色配音服务响应超时') from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise TTSError(502, '角色配音服务暂时无法合成') from None
        return SpeechAudio(bytes(content), media_type)


PROVIDERS = {'openai_compatible': OpenAICompatibleTTSProvider}


def is_tts_configured(cfg: Settings = settings) -> bool:
    return bool(cfg.tts_enabled and cfg.tts_provider in PROVIDERS
                and cfg.tts_api_key.strip() and cfg.tts_base_url.strip())


def get_tts_provider(cfg: Settings = settings) -> TTSProvider:
    if not is_tts_configured(cfg):
        return DisabledTTSProvider()
    return PROVIDERS[cfg.tts_provider](cfg)
