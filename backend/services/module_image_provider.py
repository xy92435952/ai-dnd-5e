"""Provider adapter with bounded responses and no automatic billable retries."""
import base64
import json
import time

import httpx
from starlette.concurrency import run_in_threadpool

from config import settings
from services.character_appearance_service import normalize_image


class ImageProviderError(Exception):
    pass


async def generate_module_image(prompt, kind):
    payload = {'model': settings.image_model, 'prompt': prompt, 'n': 1,
               'size': '1536x1024' if kind == 'scene' else '1024x1536',
               'quality': settings.image_quality, 'output_format': 'png',
               'response_format': 'b64_json'}
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(settings.image_timeout_seconds, connect=20),
                                     trust_env=settings.image_trust_env, follow_redirects=False) as client:
            async with client.stream('POST', settings.image_base_url.rstrip('/') + '/images/generations',
                                     headers={'Authorization': 'Bearer ' + settings.image_api_key}, json=payload) as response:
                if response.status_code != 200:
                    raise ImageProviderError(f'生图服务返回 HTTP {response.status_code}，可稍后手动重试')
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 12 * 1024 * 1024:
                        raise ImageProviderError('生图响应过大，已停止接收')
        data = json.loads(body)
        encoded = data['data'][0].get('b64_json')
        if not isinstance(encoded, str):
            # Do not fetch arbitrary provider-returned URLs (private-network / token leakage risk).
            raise ImageProviderError('服务商未返回 base64 图片，请使用支持 b64_json 的图像接口')
        raw = base64.b64decode(encoded, validate=True)
        image, width, height = await run_in_threadpool(normalize_image, raw)
        return image, width, height, round((time.monotonic() - started) * 1000)
    except httpx.TimeoutException as exc:
        raise ImageProviderError('生图请求超时，服务商可能已处理；请检查用量后手动重试') from exc
    except httpx.HTTPError as exc:
        raise ImageProviderError('生图服务连接失败，请稍后手动重试') from exc
    except ImageProviderError:
        raise
    except Exception as exc:
        raise ImageProviderError('返回的图片无法读取，未替换已有美术') from exc
