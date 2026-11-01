"""Character sheet writes participate in the campaign's transaction and queue."""
from functools import wraps
from inspect import signature

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState, Session
from services.adjudication_service import assert_no_pending_adjudication
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_command_service import (
    assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite,
    combat_receipt, replay_combat_response, remember_combat_response,
)
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.gameplay_lock import gameplay_session_lock
from services.rest_service import close_hit_dice_window
from services.state_revision_service import advance_revisions

_DEFERRED_COMMIT = "character_mutation_deferred_commit"


async def commit_character_changes(db):
    """Endpoint transactions commit effects and revisions together.

    Trusted internal callers and isolated helper tests retain their own commit.
    HTTP entry points must use campaign_character_write.
    """
    if getattr(db, "info", {}).get(_DEFERRED_COMMIT):
        await db.flush()
    else:
        await db.commit()


def campaign_character_write(policy="downtime"):
    def decorate(function):
        parameters = signature(function)

        @wraps(function)
        async def wrapped(*args, **kwargs):
            from api.deps import assert_can_act, assert_character_write_access, broadcast_to_session
            bound = parameters.bind(*args, **kwargs).arguments
            db, character_id, user_id = bound["db"], bound["character_id"], bound["user_id"]
            char = await db.get(Character, character_id)
            if not char:
                raise HTTPException(404, "角色不存在")
            bound_session_id = char.session_id
            async with gameplay_session_lock(bound_session_id or f"character:{character_id}"):
                await db.refresh(char)
                if char.session_id != bound_session_id:
                    raise HTTPException(409, "角色所在战役已改变，请刷新")
                await assert_character_write_access(char, user_id, db)
                session = await db.get(Session, bound_session_id) if bound_session_id else None
                if bound_session_id and session is None:
                    raise HTTPException(409, "角色所属战役不存在，请修复存档")
                req = bound["req"]
                command_key = None
                combat = None
                payload = {"kind": function.__name__, "character_id": character_id, **req.model_dump()}
                if session:
                    await db.refresh(session)
                    if policy == "manual":
                        raise HTTPException(409, "战役中的资源由规则结算，不能直接改写角色表；请使用战利品、商店或休息流程")
                    if not req.request_id or req.expected_session_revision is None:
                        raise HTTPException(422, "战役角色操作需要请求 ID 和当前战役版本，请刷新角色")
                    command_key = f"character-command:{character_id}:{req.request_id}"
                    record = combat_receipt(session, command_key)
                    resuming = None
                    if record is not None:
                        replay = replay_combat_response(record, payload)
                        from services.exploration_activity_service import current_activity
                        activity = current_activity(session)
                        if (replay.get('pending_activity') and activity and activity.phase in {'running', 'waiting'}
                                and activity.character_id == character_id and activity.request_id == req.request_id):
                            resuming = activity
                        else:
                            return replay
                    if not resuming and req.expected_session_revision != int(session.session_revision or 0):
                        raise HTTPException(409, "战役状态已改变，请刷新角色后重新选择操作")
                    assert_no_pending_adjudication(session, allow_activity_id=resuming.id if resuming else None)
                    if session.combat_active and policy != "item":
                        raise HTTPException(409, "请先结束战斗，再整理装备、交易或准备法术")
                    await assert_can_act(session, user_id, character_id, db,
                                         require_current_turn=bool(session.combat_active), allow_incapacitated=bool(resuming))
                    if session.combat_active:
                        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session.id)
                                                 .order_by(CombatState.created_at.desc()))
                        if combat is None:
                            raise HTTPException(409, "战斗状态尚未同步，请刷新")
                        if req.combat_id != str(combat.id) or req.expected_turn_token != turn_token(combat):
                            raise HTTPException(409, "物品操作所属战斗回合已改变，请刷新")
                        assert_no_pending_boss_window(session)
                        assert_no_pending_attack(combat)
                        assert_no_pending_spell(combat)
                        assert_no_pending_smite(combat)
                        await assert_no_pending_reaction(db, combat)
                    elif req.combat_id or req.expected_turn_token:
                        raise HTTPException(409, "物品操作所属战斗已经结束，请刷新")

                previous = db.info.get(_DEFERRED_COMMIT)
                db.info[_DEFERRED_COMMIT] = True
                try:
                    response = await function(*args, **kwargs)
                    if session:
                        from services.exploration_activity_service import attach_activity_command
                        activity_paths = {'use_know_your_enemy': ('post', 'know-your-enemy'),
                                          'update_prepared_spells': ('patch', 'prepared-spells'),
                                          'bind_weapon': ('post', 'weapon-bond'),
                                          'replace_pact_tome': ('post', 'pact-tome/replacement')}
                        if function.__name__ in activity_paths:
                            method, path = activity_paths[function.__name__]
                            attach_activity_command(session, character_id, req.request_id, method=method, path=path, body=req.model_dump())
                        close_hit_dice_window(session, keep_preparation=True)
                        await advance_revisions(db, session, session_changed=True,
                                                combat_changed=bool(session.combat_active))
                        response.update(request_id=req.request_id, session_revision=session.session_revision,
                                        combat_revision=session.combat_revision)
                        # Use the existing private, bounded command ledger; the key
                        # separates sheet operations from all combat command kinds.
                        remember_combat_response(session, key=command_key,
                                                 combat_id=str(combat.id) if combat else "exploration",
                                                 actor_id=character_id, payload=payload, response=response)
                    await db.commit()
                except BaseException:
                    await db.rollback()
                    raise
                finally:
                    if previous is None:
                        db.info.pop(_DEFERRED_COMMIT, None)
                    else:
                        db.info[_DEFERRED_COMMIT] = previous

                if session and session.is_multiplayer:
                    from schemas.ws_events import GameplayUpdated
                    await broadcast_to_session(session, GameplayUpdated(reason="character_changed").with_revisions(
                        session_revision=session.session_revision, combat_revision=session.combat_revision))
                return response
        return wrapped
    return decorate
