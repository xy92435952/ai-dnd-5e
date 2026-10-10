from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from api.deps import get_user_id, assert_character_write_access
from api.module_art import require_enabled
from config import settings
from database import get_db
from models import Character, PortraitGeneration, PortraitAsset
from schemas.character_appearance import Gender
from services.gameplay_lock import gameplay_session_lock
from services.module_art_worker import daily_attempts
from services.portrait_generation import portrait_prompt

router = APIRouter(prefix='/portrait-generation', tags=['portrait-generation'])


class PortraitBrief(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    request_id: UUID
    character_id: str | None = Field(default=None, max_length=100)
    name: str = Field(default='', max_length=100)
    race: str = Field(default='', max_length=50)
    char_class: str = Field(default='', max_length=50)
    gender: Gender = 'unspecified'
    gender_label: str = Field(default='', max_length=40)
    appearance_description: str = Field(min_length=6, max_length=1800)


async def check_character(db, character_id, user_id):
    if character_id:
        character = await db.get(Character, character_id)
        if not character:
            raise HTTPException(404, '角色不存在')
        await assert_character_write_access(character, user_id, db)


async def job_result(db, job):
    if job is None:
        return None
    missing = job.status == 'ready' and not await db.scalar(select(PortraitAsset.id).where(PortraitAsset.id == job.asset_id))
    return {'id': job.id, 'status': 'removed' if missing else job.status,
            'asset_id': None if missing else job.asset_id, 'attempts': job.attempts,
            'error': job.error, 'brief': job.brief, 'model': job.model, 'elapsed_ms': job.elapsed_ms}


async def check_capacity(db, user_id):
    if not settings.image_generation_unlimited and await daily_attempts(db, user_id) >= settings.image_daily_attempt_limit:
        raise HTTPException(429, '今日生图次数已用完（角色与模组共用额度）')
    active = await db.scalar(select(PortraitGeneration.id).where(PortraitGeneration.user_id == user_id,
        PortraitGeneration.status.in_(['queued', 'generating'])).limit(1))
    if active:
        raise HTTPException(409, '已有一张角色立绘正在生成，请等待完成')
    count = await db.scalar(select(func.count()).select_from(PortraitAsset).where(PortraitAsset.user_id == user_id))
    if not settings.image_generation_unlimited and count >= 100:
        raise HTTPException(409, '自设图库已满，请先删除未使用的图片')


@router.post('')
async def generate_portrait(req: PortraitBrief, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await require_enabled(db, user_id)
    await check_character(db, req.character_id, user_id)
    brief = req.model_dump(mode='json', exclude={'request_id', 'character_id'})
    async with gameplay_session_lock('module-art:' + user_id):
        existing = await db.scalar(select(PortraitGeneration).where(PortraitGeneration.user_id == user_id,
            PortraitGeneration.request_id == str(req.request_id)))
        if existing:
            if existing.brief != brief or existing.character_id != req.character_id:
                raise HTTPException(409, '此请求编号已用于另一份外貌描述')
            return await job_result(db, existing)
        await check_capacity(db, user_id)
        job = PortraitGeneration(user_id=user_id, request_id=str(req.request_id), character_id=req.character_id,
            brief=brief, prompt=portrait_prompt(brief))
        db.add(job)
        await db.commit()
        return await job_result(db, job)


@router.get('')
async def latest_portrait(character_id: str | None = None, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    job = await db.scalar(select(PortraitGeneration).where(PortraitGeneration.user_id == user_id,
        PortraitGeneration.character_id == character_id).order_by(PortraitGeneration.created_at.desc(), PortraitGeneration.id.desc()).limit(1))
    return await job_result(db, job)


@router.post('/{job_id}/retry')
async def retry_portrait(job_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    await require_enabled(db, user_id)
    async with gameplay_session_lock('module-art:' + user_id):
        job = await db.get(PortraitGeneration, job_id)
        if not job or job.user_id != user_id:
            raise HTTPException(404, '生成任务不存在')
        if job.status != 'failed':
            raise HTTPException(409, '仅可重试失败立绘')
        if not settings.image_generation_unlimited and job.attempts >= 2:
            raise HTTPException(409, '每张失败立绘最多手动重试一次')
        await check_character(db, job.character_id, user_id)
        await check_capacity(db, user_id)
        job.status, job.error = 'queued', None
        await db.commit()
        return await job_result(db, job)
