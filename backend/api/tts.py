"""Authenticated speech capability and binary output endpoints."""
from fastapi import APIRouter, Depends, HTTPException, Response

from api.deps import get_user_id
from config import settings
from schemas.tts import TTSCapabilitiesResponse, TTSSynthesizeRequest
from services.tts_provider import AUDIO_TYPES, TTSError, clean_speech_text, get_tts_provider, is_tts_configured

router = APIRouter(prefix='/tts', tags=['tts'], dependencies=[Depends(get_user_id)])


def _voices():
    return {role: getattr(settings, f'tts_voice_{role}') for role in ('dm', 'npc', 'companion', 'whisper')}


@router.get('/capabilities', response_model=TTSCapabilitiesResponse)
async def get_capabilities():
    return TTSCapabilitiesResponse(
        enabled=settings.tts_enabled, configured=is_tts_configured(settings),
        provider=settings.tts_provider, voices=_voices(), max_chars=settings.tts_max_chars,
    )


@router.post('/synthesize', response_class=Response, responses={
    200: {'description': 'Speech audio', 'content': {
        media_type: {'schema': {'type': 'string', 'format': 'binary'}} for media_type in AUDIO_TYPES.values()
    }},
    502: {'description': 'Speech provider failed'},
    503: {'description': 'Speech provider is disabled or not configured'},
    504: {'description': 'Speech provider timed out'},
})
async def synthesize(req: TTSSynthesizeRequest, user_id: str = Depends(get_user_id)):
    if not is_tts_configured(settings):
        raise HTTPException(503, '角色配音服务尚未配置密钥')
    text = clean_speech_text(req.text)
    if not text:
        raise HTTPException(422, '配音文本不能为空')
    if len(text) > settings.tts_max_chars:
        raise HTTPException(422, '配音文本超出字符上限')
    voice = (req.voice or '').strip() or _voices()[req.role]
    try:
        audio = await get_tts_provider(settings).synthesize(text, voice, user_id=user_id)
    except TTSError as error:
        raise HTTPException(error.status, str(error)) from None
    return Response(audio.content, media_type=audio.media_type, headers={'Cache-Control': 'private, max-age=300'})
