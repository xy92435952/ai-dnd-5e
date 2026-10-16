import hashlib
import json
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
    max_images: int | None = Field(default=None, ge=1)


class ArtBriefRequest(BaseModel):
    description: str = Field(min_length=1, max_length=1800)
    expected_revision: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.patch('/assets/{asset_id}/brief')
async def edit_art_brief(asset_id: str, req: ArtBriefRequest,
                         db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    from services.module_art_plan import STYLE
    async with gameplay_session_lock('module-art:' + user_id):
        asset = await db.get(ModuleArtAsset, asset_id)
        if not asset or asset.user_id != user_id:
            raise HTTPException(404, '图片不存在')
        if asset.status not in ('failed', 'deferred', 'cancelled'):
            raise HTTPException(409, '请先停止生成；已完成图片需要候选图工作流，当前不覆盖原图')
        if hashlib.sha256(asset.prompt.encode()).hexdigest() != req.expected_revision:
            raise HTTPException(409, '描述已被更新，请重新读取后再编辑')
        description = req.description.strip()
        if not description:
            raise HTTPException(422, '请填写公开外观描述')
        framing = 'Wide landscape environment, no characters. ' if asset.kind == 'scene' else 'One subject, full character portrait, face in upper center. '
        asset.prompt = STYLE + framing + '\nSUBJECT_DATA=' + json.dumps({'visible_description': description}, ensure_ascii=False)
        await db.commit()
    return {'status': asset.status}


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
    if not settings.image_generation_unlimited and active >= 2:
        raise HTTPException(409, '已有两个模组正在配图，请等待完成')
    if not settings.image_generation_unlimited and await daily_attempts(db, user_id) >= settings.image_daily_attempt_limit:
        raise HTTPException(429, '今日生图次数已用完')
    job = ModuleArtJob(module_id=module.id, user_id=user_id,
                       max_images=0 if settings.image_generation_unlimited else min(max_images or settings.image_max_per_module, max(1, min(settings.image_max_per_module, 12))))
    db.add(job)
    return job


@router.get('/capabilities')
async def capabilities(db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return {'enabled': await permitted(db, user_id),
            'unlimited': settings.image_generation_unlimited,
            'max_images': None if settings.image_generation_unlimited else max(1, min(settings.image_max_per_module, 12)),
            'daily_limit': None if settings.image_generation_unlimited else settings.image_daily_attempt_limit,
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
    module = await owned_module(db, module_id, user_id)
    from services.module_preflight import module_preflight
    job = await db.get(ModuleArtJob, module_id)
    rows = (await db.scalars(select(ModuleArtAsset).where(ModuleArtAsset.module_id == module_id)
                            .order_by(ModuleArtAsset.created_at, ModuleArtAsset.id))).all()
    return {'status': job.status if job else 'none', 'error': job.error if job else None,
            'preflight': module_preflight(module, rows),
            'max_images': job.max_images if job else settings.image_max_per_module,
            'assets': [{key: getattr(row, key) for key in ('id', 'kind', 'target_key', 'name', 'status',
                'builtin_id', 'error', 'attempts', 'model', 'elapsed_ms', 'width', 'height') } | art_brief_fields(row.prompt) for row in rows]}


def art_brief_fields(prompt):
    try:
        brief = json.loads(prompt.split('SUBJECT_DATA=', 1)[1])
        description = brief.get('visible_description') or brief.get('visible_environment') or brief.get('appearance') or brief.get('name') or ''
    except (ValueError, IndexError, AttributeError):
        description = ''
    return {'art_brief': description, 'brief_revision': hashlib.sha256(prompt.encode()).hexdigest()}


@router.post('/assets/{asset_id}/retry')
async def retry_art(asset_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await require_enabled(db, user_id)
    async with gameplay_session_lock('module-art:' + user_id):
        asset = await db.get(ModuleArtAsset, asset_id)
        if not asset or asset.user_id != user_id:
            raise HTTPException(404, '图片不存在')
        if asset.status != 'failed':
            raise HTTPException(409, '仅可重试失败图片')
        if not settings.image_generation_unlimited and asset.attempts >= 2:
            raise HTTPException(409, '仅可重试失败图片，每张最多发起两次请求')
        if not settings.image_generation_unlimited and await daily_attempts(db, user_id) >= settings.image_daily_attempt_limit:
            raise HTTPException(429, '今日生图次数已用完')
        job = await db.get(ModuleArtJob, asset.module_id)
        if not job or job.status == 'cancelled':
            raise HTTPException(409, '任务已停止')
        asset.status, asset.error, job.status = 'queued', None, 'active'
        await db.commit()
    return {'status': 'queued'}


@router.post('/modules/{module_id}/resume')
async def resume_art(module_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await require_enabled(db, user_id)
    if not settings.image_generation_unlimited:
        raise HTTPException(409, '补全配图需要启用不限量模式')
    module = await owned_module(db, module_id, user_id)
    if module.parse_status != 'done':
        raise HTTPException(409, '请等待模组解析完成')
    from services.module_art_plan import plan_assets
    async with gameplay_session_lock('module-art:' + user_id):
        job = await queue_job(db, module, user_id, None)
        from services.module_content import get_module_content
        rows = (await db.scalars(select(ModuleArtAsset).where(ModuleArtAsset.module_id == module_id))).all()
        existing = {(a.kind, a.target_key): a for a in rows}
        planned = plan_assets(get_module_content(module), 0)
        if not planned:
            raise HTTPException(409, '未识别到可配图的场景或人物，请检查模组解析结果')
        for item in planned:
            asset = existing.get((item['kind'], item['target_key']))
            if asset is None:
                db.add(ModuleArtAsset(module_id=module_id, user_id=user_id, **item))
            elif asset.status in ('deferred', 'cancelled', 'failed') and asset.source_hash == item['source_hash']:
                asset.status, asset.error = item['status'], item['error']
        # Keep completed bytes and in-flight requests. Repeated clicks only resume missing work.
        job.max_images, job.status, job.error = 0, 'active', None
        await db.commit()
    return {'status': 'active'}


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
