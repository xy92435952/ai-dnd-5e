"""Permission-checked late selection and explicit legacy attribution."""
from fastapi import HTTPException

from models import Character, Session
from services.gameplay_lock import gameplay_session_lock


async def learn_magical_secrets(character_id, req, db, user_id):
    from api.deps import assert_character_write_access, assert_can_act, broadcast_to_session
    from services.character_level_up_receipt_service import replay_level_up, remember_level_up
    from services.magical_secrets_learning_service import select_grants, learning_view
    from services.bard_spell_learning_service import apply_plan
    from services.spell_source_policy_service import effective_spell_sources
    from services.adjudication_service import assert_no_pending_adjudication
    from services.gameplay_domain import read_gameplay_state
    from schemas.ws_events import GameplayUpdated
    char = await db.get(Character, character_id)
    if char is None:
        raise HTTPException(404, '角色不存在。')
    bound = char.session_id
    async with gameplay_session_lock(bound or f'character:{character_id}'):
        await db.refresh(char)
        if char.session_id != bound:
            raise HTTPException(409, '角色所在战役已变化，请刷新。')
        await assert_character_write_access(char, user_id, db)
        key = 'magical-secrets:' + req.request_id
        payload = {'kind':'magical_secrets_learning', 'character_id':character_id, **req.model_dump()}
        cached = replay_level_up(char, key, payload)
        if cached is not None:
            return cached
        session = await db.get(Session, bound) if bound else None
        if bound and session is None:
            raise HTTPException(409, '角色所属战役不存在。')
        if session:
            await db.refresh(session)
            if req.expected_session_revision != int(session.session_revision or 0):
                raise HTTPException(409, '战役状态已变化，请刷新后重新选择。')
            if session.combat_active:
                raise HTTPException(409, '请先结束战斗再学习魔法奥秘。')
            assert_no_pending_adjudication(session)
            if any(row.caster_id == str(char.id) and row.phase in {'casting','ready'}
                   for row in read_gameplay_state(session).adjudication.long_castings.values()):
                raise HTTPException(409, '请先完成或停止当前施法。')
            await assert_can_act(session, user_id, char.id, db, require_current_turn=False)
        if req.expected_level != char.level or req.combat_id or req.expected_turn_token:
            raise HTTPException(409, '角色等级或战斗状态已变化，请刷新。')
        try:
            plan = select_grants(char, req.magical_secrets, policy=effective_spell_sources(session, char),
                                 adopt_existing=req.adopt_existing)
            apply_plan(char, plan)
            result = {'request_id':req.request_id, **learning_view(char)}
            if session:
                from services.state_revision_service import advance_revisions
                await advance_revisions(db, session, session_changed=True, combat_changed=False)
                result.update(session_revision=session.session_revision, combat_revision=session.combat_revision)
            remember_level_up(char, key, payload, result)
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        if session and session.is_multiplayer:
            await broadcast_to_session(session, GameplayUpdated(reason='character_changed').with_revisions(
                session_revision=session.session_revision, combat_revision=session.combat_revision))
        return result
