import uuid
import aiofiles
from pathlib import Path
from fastapi import APIRouter, UploadFile, File, Form, HTTPException, Depends, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete

from database import get_db
from models import Module
from config import settings
from services.module_parser import extract_text, get_file_type, is_allowed_file, truncate_text
from services.langgraph_client import langgraph_client as dify_client
from services.local_rag_uploader import rag_uploader
from services.module_content import get_module_content, normalize_module_content
from services.authored_module_service import parse_authored_module, authored_rag_chunks
from api.deps import assert_module_access, get_user_id
from schemas.module_responses import ModuleListItem, ModuleDetail, ModuleUploadResponse

router = APIRouter(prefix="/modules", tags=["modules"])


@router.post('/starter', response_model=ModuleUploadResponse)
async def create_starter_module(background_tasks: BackgroundTasks,
                                db: AsyncSession = Depends(get_db),
                                user_id: str = Depends(get_user_id)):
    """An idempotent, private copy of the bundled adventure; no model parsing."""
    from sqlalchemy.exc import IntegrityError
    from services.gameplay_lock import gameplay_session_lock
    module_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'ai5edm:starter:beacon:v1:{user_id}'))
    async with gameplay_session_lock('starter:' + user_id):
        module = await db.get(Module, module_id)
        if module is None:
            content = (Path(__file__).resolve().parents[2] / 'examples/modules/the-last-beacon.json').read_bytes()
            authored = parse_authored_module(content)
            parsed = authored.content.model_dump(mode='json')
            parsed.update(name=authored.name, ruleset_id=authored.ruleset_id,
                          authored_schema_version=authored.schema_version,
                          starter_template={'id': 'the-last-beacon', 'version': 1})
            save_path = Path(settings.upload_dir) / f'{module_id}.json'
            save_path.parent.mkdir(parents=True, exist_ok=True)
            async with aiofiles.open(save_path, 'wb') as handle:
                await handle.write(content)
            module = Module(id=module_id, user_id=user_id, name=authored.name,
                            file_path=str(save_path), file_type='json', parse_status='done',
                            parsed_content=parsed, level_min=parsed['level_min'],
                            level_max=parsed['level_max'], recommended_party_size=parsed['recommended_party_size'])
            db.add(module)
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                module = await db.get(Module, module_id)
                if module is None:
                    raise
            background_tasks.add_task(rag_uploader.upload_module_chunks, module_id, authored_rag_chunks(parsed))
        return {'id': module.id, 'name': module.name, 'status': module.parse_status}


@router.post("/upload", response_model=ModuleUploadResponse)
async def upload_module(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    generate_art: bool = Form(False),
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Import a validated JSON package, or parse a prose document asynchronously."""
    if generate_art:
        from api.module_art import require_enabled
        await require_enabled(db, user_id)
    if not file.filename or not is_allowed_file(file.filename):
        raise HTTPException(400, "不支持的文件格式，请上传 PDF / DOCX / MD / TXT / JSON 模组包")

    # 检查文件大小
    content = await file.read()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(content) > max_bytes:
        raise HTTPException(400, f"文件过大，最大支持 {settings.max_upload_mb}MB")

    # 保存文件
    file_type = get_file_type(file.filename)
    authored = parse_authored_module(content) if file_type == "json" else None
    parsed = authored.content.model_dump(mode="json") if authored else None
    if authored:
        parsed.update(name=authored.name, ruleset_id=authored.ruleset_id,
                      authored_schema_version=authored.schema_version)
    file_id = str(uuid.uuid4())
    save_name = f"{file_id}.{file_type}"
    save_path = Path(settings.upload_dir) / save_name

    async with aiofiles.open(save_path, "wb") as f:
        await f.write(content)

    # 去掉扩展名作为模组名
    module_name = authored.name if authored else Path(file.filename).stem

    # 创建数据库记录
    module = Module(
        id=file_id,
        user_id=user_id,
        name=module_name,
        file_path=str(save_path),
        file_type=file_type,
        parse_status="done" if authored else "processing",
        parsed_content=parsed,
        level_min=parsed["level_min"] if authored else 1,
        level_max=parsed["level_max"] if authored else 5,
        recommended_party_size=parsed["recommended_party_size"] if authored else 4,
    )
    try:
        db.add(module)
        if generate_art:
            from api.module_art import queue_job
            from services.gameplay_lock import gameplay_session_lock
            async with gameplay_session_lock('module-art:' + user_id):
                await db.flush()
                await queue_job(db, module, user_id, settings.image_max_per_module)
                await db.commit()
        else:
            await db.commit()
    except Exception:
        await db.rollback()
        save_path.unlink(missing_ok=True)
        raise
    await db.refresh(module)

    # 后台解析
    if authored:
        background_tasks.add_task(rag_uploader.upload_module_chunks, file_id, authored_rag_chunks(parsed))
    else:
        background_tasks.add_task(_parse_module_bg, file_id, str(save_path), file_type)

    return {"id": module.id, "name": module.name, "status": module.parse_status}


async def _parse_module_bg(module_id: str, file_path: str, file_type: str):
    """后台任务：提取文本 → LangGraph WF1 → 更新数据库 → 上传 RAG chunks"""
    import logging
    logger = logging.getLogger(__name__)
    from database import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        try:
            text = await extract_text(file_path, file_type)
            text = truncate_text(text)
            logger.info(f"模组 {module_id}: 文本提取完成, {len(text)} 字符, 开始 AI 解析...")

            # WF1 返回 (module_data_dict, rag_chunks_list)
            parsed, rag_chunks = await dify_client.parse_module(text)
            parsed = normalize_module_content(parsed)
            print(f"[BG] 模组 {module_id}: parsed keys={list(parsed.keys())[:5]}, monsters={len(parsed.get('monsters',[]))}, chunks={len(rag_chunks)}", flush=True)
            logger.info(f"模组 {module_id}: AI 解析完成, parsed keys={list(parsed.keys())[:5]}, chunks={len(rag_chunks)}")

            result = await db.execute(select(Module).where(Module.id == module_id))
            module = result.scalar_one_or_none()
            if module:
                module.parsed_content = parsed
                module.level_min = parsed.get("level_min", 1)
                module.level_max = parsed.get("level_max", 5)
                module.recommended_party_size = parsed.get("recommended_party_size", 4)
                module.parse_status = "done"
                await db.commit()
                logger.info(f"模组 {module_id}: 数据库更新完成")

            # 上传 RAG chunks 到 Dify Knowledge Base（失败不影响主流程）
            if rag_chunks:
                try:
                    uploaded = await rag_uploader.upload_module_chunks(module_id, rag_chunks)
                    import logging
                    logging.getLogger(__name__).info(
                        f"模组 {module_id}: RAG 上传完成，共 {uploaded} 个 chunks"
                    )
                except Exception as rag_err:
                    import logging
                    logging.getLogger(__name__).warning(
                        f"模组 {module_id}: RAG 上传失败（不影响模组使用）: {rag_err}"
                    )

        except Exception as e:
            logger.error(f"模组 {module_id}: 解析失败: {e}", exc_info=True)
            result = await db.execute(select(Module).where(Module.id == module_id))
            module = result.scalar_one_or_none()
            if module:
                module.parse_status = "failed"
                module.parse_error = str(e)
                await db.commit()


@router.get("/", response_model=list[ModuleListItem])
async def list_modules(db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    """获取当前用户的模组列表"""
    result = await db.execute(select(Module).where(Module.user_id == user_id).order_by(Module.created_at.desc()))
    modules = result.scalars().all()
    out = []
    for m in modules:
        parsed = get_module_content(m)
        out.append({
            "id": m.id,
            "name": m.name,
            "file_type": m.file_type,
            "parse_status": m.parse_status,
            "level_min": m.level_min,
            "level_max": m.level_max,
            "recommended_party_size": m.recommended_party_size,
            "setting": parsed.get("setting", ""),
            "tone": parsed.get("tone", ""),
            "created_at": m.created_at.isoformat() if m.created_at else None,
        })
    return out


@router.get("/{module_id}", response_model=ModuleDetail)
async def get_module(
    module_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """获取模组详情"""
    result = await db.execute(select(Module).where(Module.id == module_id))
    module = result.scalar_one_or_none()
    if not module:
        raise HTTPException(404, "模组不存在")
    assert_module_access(module, user_id)
    parsed = get_module_content(module)
    return {
        "id": module.id,
        "name": module.name,
        "file_type": module.file_type,
        "parse_status": module.parse_status,
        "parse_error": module.parse_error,
        "level_min": module.level_min,
        "level_max": module.level_max,
        "recommended_party_size": module.recommended_party_size,
        "parsed_content": parsed,
        "created_at": module.created_at.isoformat() if module.created_at else None,
    }


@router.delete("/{module_id}")
async def delete_module(
    module_id: str,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """删除模组"""
    result = await db.execute(select(Module).where(Module.id == module_id))
    module = result.scalar_one_or_none()
    if not module:
        raise HTTPException(404, "模组不存在")

    # 删除文件
    assert_module_access(module, user_id)

    file_path = Path(module.file_path)
    if file_path.is_file():
        file_path.unlink()

    from services.gameplay_lock import gameplay_session_lock
    async with gameplay_session_lock('module-art:' + user_id):
        from models import ModuleArtAsset, ModuleArtJob
        await db.execute(delete(ModuleArtAsset).where(ModuleArtAsset.module_id == module_id))
        await db.execute(delete(ModuleArtJob).where(ModuleArtJob.module_id == module_id))
        await db.delete(module)
        await db.commit()

    # 清理 Dify Knowledge Base 中的对应 chunks（异步，失败不影响主流程）
    try:
        await rag_uploader.delete_module_chunks(module_id)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"清理模组 RAG chunks 失败: {e}")

    return {"ok": True}
