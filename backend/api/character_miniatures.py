import unicodedata

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from api.deps import assert_session_access, get_user_id
from config import settings
from database import get_db
from models import Character, MiniatureAsset, Session
from schemas.character_appearance import MiniatureAssetResult
from services.gameplay_lock import gameplay_session_lock
from services.miniature_asset_service import MAX_GLB_BYTES, MAX_MINIATURES, validate_glb_bytes

router = APIRouter(prefix='/characters/miniatures', tags=['character-miniatures'])


@router.get('/library', response_model=list[MiniatureAssetResult])
async def library(db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    query = select(
        MiniatureAsset.id.label('asset_id'), MiniatureAsset.label, MiniatureAsset.byte_size,
        MiniatureAsset.triangle_count, MiniatureAsset.created_at,
    ).where(MiniatureAsset.user_id == user_id).order_by(MiniatureAsset.created_at.desc(), MiniatureAsset.id)
    return (await db.execute(query)).mappings().all()


@router.post('/upload', response_model=MiniatureAssetResult)
async def upload(file: UploadFile = File(...), db: AsyncSession = Depends(get_db),
                 user_id: str = Depends(get_user_id)):
    try:
        name = (file.filename or '').replace('\\', '/').rsplit('/', 1)[-1]
        if not name.lower().endswith('.glb'):
            raise HTTPException(422, '请选择 .glb 模型文件')
        data = await file.read(MAX_GLB_BYTES + 1)
    finally:
        await file.close()
    triangles = await run_in_threadpool(validate_glb_bytes, data)
    label = ''.join(c for c in unicodedata.normalize('NFKC', name[:-4])
                    if c.isprintable() and c not in '/\\<>:"|?*').strip(' .')[:80] or '微缩棋子'
    async with gameplay_session_lock('portrait-assets'):
        count = await db.scalar(select(func.count(MiniatureAsset.id)).where(MiniatureAsset.user_id == user_id))
        if not settings.image_generation_unlimited and count >= MAX_MINIATURES:
            raise HTTPException(409, '已有 25 枚自设棋子，请先删除未使用的模型')
        asset = MiniatureAsset(user_id=user_id, label=label, glb_data=data,
                               byte_size=len(data), triangle_count=triangles)
        db.add(asset)
        await db.commit()
        return MiniatureAssetResult(asset_id=asset.id, label=label, byte_size=len(data),
                                    triangle_count=triangles, created_at=asset.created_at)


@router.get('/{asset_id}', response_class=Response, responses={
    200: {'content': {'model/gltf-binary': {'schema': {'type': 'string', 'format': 'binary'}}}},
    304: {'description': 'The caller still has access to the cached model.'},
})
async def download(asset_id: str, request: Request, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    owner = await db.scalar(select(MiniatureAsset.user_id).where(MiniatureAsset.id == asset_id))
    if owner is None:
        raise HTTPException(404, '棋子不存在')
    if owner != user_id:
        sessions = await db.scalars(select(Session).join(Character, Character.session_id == Session.id).where(
            Character.miniature['source'].as_string() == 'upload',
            Character.miniature['asset_id'].as_string() == asset_id,
            Session.is_multiplayer.is_(True),
        ))
        for session in sessions.unique():
            try:
                await assert_session_access(session, user_id, db)
                break
            except HTTPException as exc:
                if exc.status_code != 403:
                    raise
        else:
            raise HTTPException(403, '无权查看这枚棋子')
    # Assets are immutable. Even a browser memory-cache hit must recheck
    # room membership and the current binding before reusing private bytes.
    etag = f'"{asset_id}"'
    if request.headers.get('if-none-match') == etag:
        return Response(status_code=304, headers={'ETag': etag, 'Cache-Control': 'private, no-store'})
    data = await db.scalar(select(MiniatureAsset.glb_data).where(MiniatureAsset.id == asset_id))
    if data is None:
        raise HTTPException(404, '棋子不存在')
    return Response(data, media_type='model/gltf-binary', headers={
        'ETag': etag,
        'Cache-Control': 'private, no-store',
        'X-Content-Type-Options': 'nosniff',
        'Content-Disposition': 'attachment; filename=miniature.glb',
    })


@router.delete('/{asset_id}', status_code=204)
async def delete(asset_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    # Same lock as character creation and appearance edits: a model cannot be
    # deleted between validation of its owner and committing a new binding.
    async with gameplay_session_lock('portrait-assets'):
        asset = await db.scalar(select(MiniatureAsset).where(
            MiniatureAsset.id == asset_id, MiniatureAsset.user_id == user_id))
        if not asset:
            raise HTTPException(404, '棋子不存在')
        attached = await db.scalar(select(Character.id).where(
            Character.miniature['asset_id'].as_string() == asset_id).limit(1))
        if attached:
            raise HTTPException(409, '这枚棋子已绑定角色，请先更换角色的棋子并保存')
        await db.delete(asset)
        await db.commit()
