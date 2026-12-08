"""Authenticated, offline author compilation and publication."""
import json
from io import BytesIO

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_user_id
from api.modules import upload_module
from database import get_db
from schemas.module_responses import ModuleUploadResponse
from schemas.module_studio import ModuleStudioCompileRequest, ModuleStudioCompileResponse, ModuleStudioPublishRequest
from services.module_studio_compiler import compile_outline_to_authored_module

router = APIRouter(prefix='/modules/studio', tags=['modules'])


@router.post('/compile', response_model=ModuleStudioCompileResponse, dependencies=[Depends(get_user_id)])
def compile_module(req: ModuleStudioCompileRequest):
    return compile_outline_to_authored_module(req)


@router.post('/publish', response_model=ModuleUploadResponse)
async def publish_module(req: ModuleStudioPublishRequest, background_tasks: BackgroundTasks,
                         db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    try:
        encoded = json.dumps(req.module_package, ensure_ascii=False, allow_nan=False).encode('utf-8')
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise HTTPException(422, '模组包必须是有效的 UTF-8 JSON') from exc
    file = UploadFile(filename='studio.module.json', file=BytesIO(encoded))
    return await upload_module(background_tasks, file=file, generate_art=False, db=db, user_id=user_id)
