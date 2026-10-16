"""Single-worker durable image queue, deliberately separate from gameplay locks."""
import asyncio
from datetime import datetime
import logging

from sqlalchemy import select, update, func

from config import settings
from database import AsyncSessionLocal
from models import Module, ModuleArtJob, ModuleArtAsset, ModuleArtAttempt
from services.gameplay_lock import gameplay_session_lock
from services.module_content import get_module_content
from services.module_art_plan import plan_assets, source_items, source_hash
from services.module_visual_identity import shared_art_key
from services.module_image_provider import generate_module_image, ImageProviderError

logger = logging.getLogger(__name__)


def configured():
    return bool(settings.image_generation_enabled and settings.image_api_key and settings.image_base_url)


async def daily_attempts(db, user_id):
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return int(await db.scalar(select(func.count()).select_from(ModuleArtAttempt).where(
        ModuleArtAttempt.user_id == user_id, ModuleArtAttempt.attempted_at >= today)) or 0)


async def recover_interrupted(factory=AsyncSessionLocal):
    async with factory() as db:
        await db.execute(update(ModuleArtAsset).where(ModuleArtAsset.status == 'generating').values(
            status='failed', error='服务曾中断，结果未确认；请检查服务商用量后手动重试'))
        await db.commit()


async def claim_job(factory, module_id, user_id):
    # Queue, cancellation and deletion share this lock, only for short DB work.
    async with gameplay_session_lock('module-art:' + user_id):
        async with factory() as db:
            job = await db.get(ModuleArtJob, module_id)
            if not job or job.status not in ('waiting', 'active'):
                return None
            module = await db.get(Module, module_id)
            if not module or module.parse_status == 'failed':
                job.status, job.error = 'failed', '模组不存在或解析失败'
                await db.commit()
                return None
            if module.parse_status != 'done':
                return None
            if job.status == 'waiting':
                planned = plan_assets(get_module_content(module), job.max_images)
                if not planned:
                    job.status, job.error = 'failed', '未识别到可配图的场景或人物，请检查模组解析结果'
                    await db.commit()
                    return None
                for item in planned:
                    db.add(ModuleArtAsset(module_id=module.id, user_id=job.user_id,
                                          created_at=datetime.utcnow(), **item))
                job.status = 'active'
                await db.flush()
            # Copy a confirmed same-person portrait across narrative/combat entries.
            # Successful assets stay immutable; authorization still checks the target source.
            sources = {(kind, key): item for kind, key, item in source_items(get_module_content(module))}
            rows = (await db.scalars(select(ModuleArtAsset).where(ModuleArtAsset.module_id == module.id)
                                    .order_by(ModuleArtAsset.created_at, ModuleArtAsset.id))).all()
            def reuse_key(row):
                # Author-edited briefs must not be replaced by a shared portrait
                # generated from the old appearance, or spread to other entries.
                if '"visible_description"' in row.prompt:
                    return ('edited-brief', row.id)
                source = sources.get((row.kind, row.target_key), {})
                if row.kind == 'monster' and not source.get('appearance') and not source.get('visual'):
                    return ('generic-monster', row.prompt)
                return shared_art_key(source)
            ready = {}
            for row in rows:
                source = sources.get((row.kind, row.target_key), {})
                shared = reuse_key(row)
                if row.status == 'ready' and shared and row.source_hash == source_hash(source):
                    ready.setdefault(shared, row)
            for row in rows:
                source = sources.get((row.kind, row.target_key), {})
                original = ready.get(reuse_key(row))
                if row.status == 'queued' and original and row.source_hash == source_hash(source):
                    row.image = await db.scalar(select(ModuleArtAsset.image).where(ModuleArtAsset.id == original.id))
                    row.width, row.height, row.model = original.width, original.height, original.model
                    row.status, row.error, row.elapsed_ms = 'ready', None, 0
            await db.flush()
            asset = await db.scalar(select(ModuleArtAsset).where(
                ModuleArtAsset.module_id == module.id, ModuleArtAsset.status == 'queued')
                .order_by(ModuleArtAsset.created_at, ModuleArtAsset.id).limit(1))
            if asset is None:
                failures = await db.scalar(select(func.count()).select_from(ModuleArtAsset).where(
                    ModuleArtAsset.module_id == module.id, ModuleArtAsset.status == 'failed'))
                job.status = 'partial' if failures else 'complete'
                await db.commit()
                return None
            if not settings.image_generation_unlimited and await daily_attempts(db, job.user_id) >= settings.image_daily_attempt_limit:
                await db.execute(update(ModuleArtAsset).where(ModuleArtAsset.module_id == module.id,
                    ModuleArtAsset.status == 'queued').values(status='failed', error='今日生图次数已用完，可明日手动重试'))
                job.status = 'partial'
                await db.commit()
                return None
            asset_id, prompt, kind = asset.id, asset.prompt, asset.kind
            attempted_at = datetime.utcnow()
            claimed = await db.execute(update(ModuleArtAsset).where(
                ModuleArtAsset.id == asset_id, ModuleArtAsset.status == 'queued').values(
                status='generating', error=None, attempts=ModuleArtAsset.attempts + 1,
                attempted_at=attempted_at, model=settings.image_model))
            if claimed.rowcount:
                db.add(ModuleArtAttempt(user_id=user_id, attempted_at=attempted_at))
            await db.commit()
            return (asset_id, prompt, kind) if claimed.rowcount else None


async def worker_step(factory=AsyncSessionLocal, generate=generate_module_image):
    if not configured():
        return False
    async with factory() as db:
        jobs = (await db.execute(select(ModuleArtJob.module_id, ModuleArtJob.user_id).where(
            ModuleArtJob.status.in_(['waiting', 'active'])).order_by(ModuleArtJob.created_at))).all()
    for module_id, user_id in jobs:
        claimed = await claim_job(factory, module_id, user_id)
        if claimed:
            asset_id, prompt, kind = claimed
            break
    else:
        return False
    # No DB transaction or gameplay lock remains open while the provider works.
    try:
        result = await generate(prompt, kind)
        error = None
    except ImageProviderError as exc:
        result, error = None, str(exc)
    except Exception:
        result, error = None, '生图任务失败，请手动重试'
    async with gameplay_session_lock('module-art:' + user_id):
        async with factory() as db:
            asset = await db.get(ModuleArtAsset, asset_id)
            if asset and asset.status == 'generating':
                if result:
                    asset.image, asset.width, asset.height, asset.elapsed_ms = result
                    asset.status = 'ready'
                else:
                    asset.status, asset.error = 'failed', error
                await db.commit()
    return True


async def module_art_loop():
    from services.portrait_generation import recover_portraits, portrait_worker_step
    await recover_interrupted()
    await recover_portraits()
    while True:
        try:
            busy = await worker_step()
            busy = await portrait_worker_step() or busy
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning('Artwork queue unavailable; retrying the queue scan')
            busy = False
        if not busy:
            await asyncio.sleep(3)
