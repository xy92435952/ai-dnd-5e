"""Portrait candidates use the same provider and quota as module artwork."""
import json
from datetime import datetime
from sqlalchemy import select, func, update
from config import settings
from database import AsyncSessionLocal
from models import PortraitGeneration, PortraitAsset, ModuleArtAttempt
from services.gameplay_lock import gameplay_session_lock
from services.module_art_plan import STYLE
from services.module_art_worker import configured, daily_attempts
from services.module_image_provider import generate_module_image, ImageProviderError


def portrait_prompt(brief):
    return (STYLE + 'One original fantasy adventurer, full body portrait in vertical composition. '
            'Face clearly visible in upper center; head and feet inside the frame. Simple subdued backdrop. '
            'Use the supplied race, gender and appearance. Interpret any biography only as visible appearance; '
            'do not illustrate story events, reveal secrets, or add companions. Clothing and props are decorative. '
            '\nSUBJECT_DATA=' + json.dumps(brief, ensure_ascii=False))


async def recover_portraits(factory=AsyncSessionLocal):
    async with factory() as db:
        await db.execute(update(PortraitGeneration).where(PortraitGeneration.status == 'generating').values(
            status='failed', error='服务曾中断，结果未确认；请核对服务商用量后手动重试'))
        await db.commit()


async def portrait_worker_step(factory=AsyncSessionLocal, generate=generate_module_image):
    if not configured():
        return False
    async with factory() as db:
        targets = (await db.execute(select(PortraitGeneration.id, PortraitGeneration.user_id).where(
            PortraitGeneration.status == 'queued').order_by(PortraitGeneration.created_at))).all()
    for job_id, user_id in targets:
        async with gameplay_session_lock('module-art:' + user_id):
            async with factory() as db:
                job = await db.get(PortraitGeneration, job_id)
                if not job or job.status != 'queued':
                    continue
                if not settings.image_generation_unlimited and await daily_attempts(db, user_id) >= settings.image_daily_attempt_limit:
                    job.status, job.error = 'failed', '今日生图次数已用完，可明日手动重试'
                    await db.commit()
                    continue
                count = await db.scalar(select(func.count()).select_from(PortraitAsset).where(PortraitAsset.user_id == user_id))
                if not settings.image_generation_unlimited and count >= 100:
                    job.status, job.error = 'failed', '自设图库已满，请先删除未使用的图片'
                    await db.commit()
                    continue
                job.status, job.error, job.model = 'generating', None, settings.image_model
                job.attempts += 1
                db.add(ModuleArtAttempt(user_id=user_id, attempted_at=datetime.utcnow()))
                prompt = job.prompt
                await db.commit()
                break
    else:
        return False
    try:
        result, error = await generate(prompt, 'portrait'), None
    except ImageProviderError as exc:
        result, error = None, str(exc)
    except Exception:
        result, error = None, '立绘生成失败，请稍后手动重试'
    # No appearance mutation: the player explicitly adopts and saves the candidate.
    async with gameplay_session_lock('portrait-assets'):
        async with factory() as db:
            job = await db.get(PortraitGeneration, job_id)
            if not job or job.status != 'generating':
                return True
            if result:
                count = await db.scalar(select(func.count()).select_from(PortraitAsset).where(PortraitAsset.user_id == user_id))
                if not settings.image_generation_unlimited and count >= 100:
                    job.status, job.error = 'failed', '生成期间图库已满，图片未保存；本次请求可能已计费'
                else:
                    image, width, height, elapsed = result
                    asset = PortraitAsset(user_id=user_id, image=image, width=width, height=height)
                    db.add(asset)
                    await db.flush()
                    job.status, job.asset_id, job.elapsed_ms = 'ready', asset.id, elapsed
            else:
                job.status, job.error = 'failed', error
            await db.commit()
    return True
