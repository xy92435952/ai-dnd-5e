from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, Response
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from starlette.concurrency import run_in_threadpool

from api.deps import get_user_id, assert_character_write_access, assert_session_access, broadcast_to_session
from database import get_db
from config import settings
from models import Character, PortraitAsset, Session
from schemas.character_appearance import AppearanceUpdate, AppearanceResult, PortraitUploadResult
from schemas.ws_events import GameplayUpdated
from services.character_appearance_service import MAX_UPLOAD_BYTES, appearance_fields, normalize_image, validate_appearance
from services.gameplay_lock import gameplay_session_lock
from services.state_revision_service import advance_revisions

router = APIRouter(prefix='/characters', tags=['character-art'])


@router.get('/portraits/library', response_model=list[PortraitUploadResult])
async def portrait_library(db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    rows = (await db.execute(select(PortraitAsset.id, PortraitAsset.width, PortraitAsset.height)
                            .where(PortraitAsset.user_id == user_id).order_by(PortraitAsset.created_at.desc()))).all()
    return [{'asset_id': row.id, 'width': row.width, 'height': row.height} for row in rows]


@router.post('/portraits/upload', response_model=PortraitUploadResult)
async def upload_portrait(file: UploadFile = File(...), db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    try:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
    finally:
        await file.close()
    image, width, height = await run_in_threadpool(normalize_image, data)
    async with gameplay_session_lock('portrait-assets'):
        count = await db.scalar(select(func.count()).select_from(PortraitAsset).where(PortraitAsset.user_id == user_id))
        if not settings.image_generation_unlimited and count >= 100:
            raise HTTPException(409, '已达到 100 张自设图片上限，请先删除未使用的图片')
        asset = PortraitAsset(user_id=user_id, image=image, width=width, height=height)
        db.add(asset)
        await db.commit()
        return {'asset_id': asset.id, 'width': width, 'height': height}


@router.get('/portraits/{asset_id}')
async def get_portrait(asset_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    asset = await db.get(PortraitAsset, asset_id)
    if not asset:
        raise HTTPException(404, '立绘不存在')
    allowed = asset.user_id == user_id
    if not allowed:
        characters = (await db.scalars(select(Character).where(Character.portrait['asset_id'].as_string() == asset_id))).all()
        for character in characters:
            session = await db.get(Session, character.session_id) if character.session_id else None
            if not session:
                continue
            try:
                await assert_session_access(session, user_id, db)
                allowed = True
                break
            except HTTPException:
                continue
    if not allowed:
        raise HTTPException(403, '无权查看这张立绘')
    return Response(asset.image, media_type='image/webp', headers={'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@router.delete('/portraits/{asset_id}', status_code=204)
async def delete_portrait(asset_id: str, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    async with gameplay_session_lock('portrait-assets'):
        asset = await db.get(PortraitAsset, asset_id)
        if not asset or asset.user_id != user_id:
            raise HTTPException(404, '立绘不存在')
        attached = await db.scalar(select(Character.id).where(Character.portrait['asset_id'].as_string() == asset_id).limit(1))
        if attached:
            raise HTTPException(409, '这张图片正在被角色使用，请先更换立绘')
        await db.delete(asset)
        await db.commit()


@router.patch('/{character_id}/appearance', response_model=AppearanceResult)
async def update_appearance(character_id: str, req: AppearanceUpdate, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    character = await db.get(Character, character_id)
    if not character:
        raise HTTPException(404, '角色不存在')
    session_id = character.session_id
    async with gameplay_session_lock('portrait-assets'), gameplay_session_lock(session_id or f'character:{character_id}'):
        await db.refresh(character)
        if character.session_id != session_id:
            raise HTTPException(409, '角色所在战役已改变，请刷新')
        await assert_character_write_access(character, user_id, db)
        value = req.model_dump(exclude={'expected_appearance_revision'})
        current = appearance_fields(character)
        for optional in ('appearance_description', 'miniature'):
            if optional not in req.model_fields_set:
                value[optional] = current[optional]
        if all(current[key] == item for key, item in value.items()):
            return {'id': character.id, **appearance_fields(character)}
        if req.expected_appearance_revision != current['appearance_revision']:
            raise HTTPException(409, '角色外观已在另一处修改，请重新加载后再保存')
        await validate_appearance(req, db, user_id, character=character)
        for key, item in value.items():
            if item != current[key]:
                setattr(character, key, item)
                if key in ('portrait', 'miniature'):
                    flag_modified(character, key)
        character.appearance_revision = current['appearance_revision'] + 1
        session = await db.get(Session, session_id) if session_id else None
        if session:
            await db.refresh(session)
            await advance_revisions(db, session, session_changed=True, combat_changed=bool(session.combat_active))
        await db.commit()
        if session and session.is_multiplayer:
            await broadcast_to_session(session, GameplayUpdated(reason='character_appearance').with_revisions(
                session_revision=session.session_revision, combat_revision=session.combat_revision))
        return {'id': character.id, **appearance_fields(character)}
