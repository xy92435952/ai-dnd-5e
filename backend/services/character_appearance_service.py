import io
import json
import warnings
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from sqlalchemy import select

from models import MiniatureAsset, PortraitAsset
from schemas.character_appearance import CharacterAppearance, CharacterPortrait, CharacterMiniature
from schemas.entity_visual import ENTITY_ART_ASSETS

CATALOG = json.loads((Path(__file__).parents[1] / 'data/character_art_catalog.json').read_text(encoding='utf-8'))
ASSETS = ENTITY_ART_ASSETS
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 16_000_000


def appearance_fields(character):
    return {
        'gender': getattr(character, 'gender', None) or 'unspecified',
        'gender_label': getattr(character, 'gender_label', None) or '',
        'appearance_description': getattr(character, 'appearance_description', None) or '',
        'portrait': getattr(character, 'portrait', None) or CharacterPortrait().model_dump(),
        'miniature': getattr(character, 'miniature', None) or CharacterMiniature().model_dump(),
        'appearance_revision': getattr(character, 'appearance_revision', None) or 0,
    }


async def validate_appearance(value: CharacterAppearance, db, user_id, *, character=None):
    miniature = value.miniature
    if miniature.source == 'upload':
        owner = await db.scalar(select(MiniatureAsset.user_id).where(MiniatureAsset.id == miniature.asset_id))
        current = getattr(character, 'miniature', None) or {}
        attached = current.get('source') == 'upload' and current.get('asset_id') == miniature.asset_id
        if owner is None or (owner != user_id and not attached):
            raise HTTPException(403, '无权使用这枚自设棋子')
    portrait = value.portrait
    if portrait.source == 'builtin':
        asset = ASSETS.get(portrait.asset_id)
        if not asset:
            raise HTTPException(422, '内置立绘不存在')
        if value.gender in ('male', 'female') and asset.get('gender') in ('male', 'female') and value.gender != asset['gender']:
            raise HTTPException(422, '立绘性别与角色性别不一致，请重新选择')
    if portrait.source == 'upload':
        try:
            UUID(portrait.asset_id)
        except ValueError:
            raise HTTPException(422, '无效的立绘资源 ID')
        asset = await db.get(PortraitAsset, portrait.asset_id)
        existing = getattr(character, 'portrait', None) or {}
        # A newly authorized controller may crop the portrait already on this
        # character, but cannot borrow another user's unrelated private upload.
        already_attached = existing.get('source') == 'upload' and existing.get('asset_id') == portrait.asset_id
        if not asset or (asset.user_id != user_id and not already_attached):
            raise HTTPException(403, '无权使用这张自设立绘')


def normalize_image(data):
    """Decode and re-encode, stripping metadata, filenames and animation."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, '图片不能超过 5 MB')
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                if source.format not in ('PNG', 'JPEG', 'WEBP'):
                    raise HTTPException(415, '请上传 PNG、JPEG 或 WebP 静态图片')
                if getattr(source, 'is_animated', False):
                    raise HTTPException(415, '暂不支持动画图片')
                if source.width * source.height > MAX_PIXELS or min(source.size) < 64:
                    raise HTTPException(422, '图片至少为 64×64，且不能超过 1600 万像素')
                source.load()
                normalized = ImageOps.exif_transpose(source).convert('RGBA')
                normalized.thumbnail((1600, 1600))
                output = io.BytesIO()
                normalized.save(output, format='WEBP', quality=88, method=4)
                return output.getvalue(), normalized.width, normalized.height
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise HTTPException(422, '图片无法读取，请更换有效的 PNG、JPEG 或 WebP') from exc
