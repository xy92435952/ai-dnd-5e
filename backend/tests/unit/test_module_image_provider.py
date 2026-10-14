import base64
import io
import json

import httpx
import pytest
from PIL import Image

from config import settings
from services.module_image_provider import generate_module_image, ImageProviderError


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['valid', 'error', 'url', 'invalid_image', 'redirect', 'timeout'])
async def test_provider_is_bounded_decodes_images_and_does_not_retry_or_fetch_urls(monkeypatch, mode):
    monkeypatch.setattr(settings,'image_base_url','https://image-provider.invalid/v1')
    monkeypatch.setattr(settings,'image_api_key','private-image-secret')
    calls=[]
    stream=io.BytesIO()
    Image.new('RGB',(128,128),'green').save(stream,format='PNG')
    def handler(request):
        calls.append(request)
        assert str(request.url)=='https://image-provider.invalid/v1/images/generations'
        payload=json.loads(request.content)
        assert payload['n']==1 and payload['size']=='1536x1024'
        assert payload['response_format']=='b64_json'
        if mode=='error': return httpx.Response(503,json={'error':'private-image-secret'})
        if mode=='redirect': return httpx.Response(302,headers={'Location':'http://127.0.0.1/private'})
        if mode=='url': return httpx.Response(200,json={'data':[{'url':'http://127.0.0.1/private'}]})
        if mode=='timeout': raise httpx.ReadTimeout('private-image-secret',request=request)
        return httpx.Response(200,json={'data':[{'b64_json':base64.b64encode(stream.getvalue() if mode=='valid' else b'not an image').decode()}]})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))
    if mode=='valid':
        image,width,height,elapsed=await generate_module_image('A quiet harbor','scene')
        assert (width,height)==(128,128) and elapsed>=0
        with Image.open(io.BytesIO(image)) as decoded: assert decoded.format=='WEBP'
    else:
        with pytest.raises(ImageProviderError) as error:
            await generate_module_image('A quiet harbor','scene')
        assert 'private-image-secret' not in str(error.value)
    assert len(calls)==1
