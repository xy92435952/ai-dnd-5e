from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id, get_session_or_404
from config import settings
from database import get_db
from models import Module, User, ModuleArtJob, ModuleArtAsset
from services.gameplay_lock import gameplay_session_lock
from services.module_art_worker import configured, daily_attempts
from services.module_art_visibility import visible_art

router = APIRouter(prefix='/module-art', tags=['module-art'])


class ArtRequest(BaseModel):
    max_images: int = Field(default=6, ge=1, le=12)


async def permitted(db, user_id):
    user = await db.get(User, user_id)
    allowed = {name.strip() for name in settings.image_allowed_usernames.split(',') if name.strip()}
    return bool(configured() and user and user.username in allowed)


async def require_enabled(db, user_id):
    if not await permitted(db, user_id):
        raise HTTPException(403, '此账号尚未启用模组自动配图')


async def owned_module(db, module_id, user_id):
    module = await db.get(Module, module_id)
    if not module or module.user_id != user_id:
        raise HTTPException(404, '模组不存在')
    return module


async def queue_job(db, module, user_id, max_images):
    await require_enabled(db, user_id)
    existing = await db.get(ModuleArtJob, module.id)
    if existing:
        return existing
    active = await db.scalar(select(func.count()).select_from(ModuleArtJob).where(
        ModuleArtJob.user_id == user_id, ModuleArtJob.status.in_(['waiting', 'active'])))
    if active >= 2:
        raise HTTPException(409, '已有两个模组正在配图，请等待完成')
    if await daily_attempts(db, user_id) >= settings.image_daily_attempt_limit:
        raise HTTPException(429, '今日生图次数已用完')
    job = ModuleArtJob(module_id=module.id, user_id=user_id,
                       max_images=min(max_images, max(1, min(settings.image_max_per_module, 12))))
    db.add(job)
    return job


@router.get('/capabilities')
async def capabilities(db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return {'enabled': await permitted(db, user_id),
            'max_images': max(1, min(settings.image_max_per_module, 12)),
            'daily_limit': settings.image_daily_attempt_limit,
            'attempts_today': await daily_attempts(db, user_id)}


@router.post('/modules/{module_id}')
async def start_art(module_id: str, req: ArtRequest, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    module = await owned_module(db, module_id, user_id)
    async with gameplay_session_lock('module-art:' + user_id):
        job = await queue_job(db, module, user_id, req.max_images)
        await db.commit()
        return {'status': job.status}


@router.get('/modules/{module_id}')
async def get_art(module_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await owned_module(db, module_id, user_id)
    job = await db.get(ModuleArtJob, module_id)
    rows = (await db.scalars(select(ModuleArtAsset).where(ModuleArtAsset.module_id == module_id)
                            .order_by(ModuleArtAsset.created_at, ModuleArtAsset.id))).all()
    return {'status': job.status if job else 'none', 'error': job.error if job else None,
            'max_images': job.max_images if job else settings.image_max_per_module,
            'assets': [{key: getattr(row, key) for key in ('id', 'kind', 'target_key', 'name', 'status',
                'builtin_id', 'error', 'attempts', 'model', 'elapsed_ms', 'width', 'height')} for row in rows]}


@router.post('/assets/{asset_id}/retry')
async def retry_art(asset_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await require_enabled(db, user_id)
    async with gameplay_session_lock('module-art:' + user_id):
        asset = await db.get(ModuleArtAsset, asset_id)
        if not asset or asset.user_id != user_id:
            raise HTTPException(404, '图片不存在')
        if asset.status != 'failed' or asset.attempts >= 2:
            raise HTTPException(409, '仅可重试失败图片，每张最多发起两次请求')
        if await daily_attempts(db, user_id) >= settings.image_daily_attempt_limit:
            raise HTTPException(429, '今日生图次数已用完')
        job = await db.get(ModuleArtJob, asset.module_id)
        if not job or job.status == 'cancelled':
            raise HTTPException(409, '任务已停止')
        asset.status, asset.error, job.status = 'queued', None, 'active'
        await db.commit()
    return {'status': 'queued'}


@router.post('/modules/{module_id}/cancel')
async def cancel_art(module_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await owned_module(db, module_id, user_id)
    async with gameplay_session_lock('module-art:' + user_id):
        job = await db.get(ModuleArtJob, module_id)
        if job:
            job.status = 'cancelled'
            rows = (await db.scalars(select(ModuleArtAsset).where(ModuleArtAsset.module_id == module_id,
                ModuleArtAsset.status == 'queued'))).all()
            for asset in rows:
                asset.status, asset.error = 'cancelled', '已停止后续生成'
            await db.commit()
    return {'status': 'cancelled'}


@router.get('/sessions/{session_id}')
async def session_art(session_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await visible_art(db, await get_session_or_404(session_id, db), user_id)


@router.get('/assets/{asset_id}')
async def asset_bytes(asset_id: str, session_id: str | None = None,
                      db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    asset = await db.get(ModuleArtAsset, asset_id)
    if not asset or asset.status != 'ready':
        raise HTTPException(404, '图片尚未就绪')
    if session_id:
        session = await get_session_or_404(session_id, db)
        projection = await visible_art(db, session, user_id)
        visible = {p['asset_id'] for p in projection['portraits'].values()}
        if projection['scene']:
            visible.add(projection['scene']['asset_id'])
        if asset.module_id != session.module_id or asset_id not in visible:
            raise HTTPException(404, '图片尚未公开')
    elif asset.user_id != user_id:
        raise HTTPException(404, '图片不存在')
    image = await db.scalar(select(ModuleArtAsset.image).where(ModuleArtAsset.id == asset_id))
    return Response(image, media_type='image/webp', headers={'Cache-Control': 'private, no-store',
                                                          'X-Content-Type-Options': 'nosniff'})
