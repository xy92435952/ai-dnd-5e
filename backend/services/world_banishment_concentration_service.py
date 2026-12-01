"""A player's explicit, zero-time end of one world-owned Banishment source.

No new cast, geometry, dice or NPC command authority. The outer route owns the
campaign lock, current acting-character permission, transaction and broadcast.
"""
from fastapi import HTTPException

from services.banishment_continuation_service import records, _world_actors
from services.combat_banishment_service import _cast_concentration_intact
from services.combat_core_spell_service import field


def has_world_banishment_hold(session, caster):
    from services.combat_banishment_service import has_banishment_concentration

    return has_banishment_concentration(caster) and any(
        row['phase'] == 'active' and row['cast']['caster_id'] == str(caster.id)
        and _cast_concentration_intact(caster, row['cast'])
        for row in records(session)['casts'].values()
    )


async def _owned_caster(db, session, row, actors, user_id, character_id):
    from services.character_control_service import character_operator
    caster = actors.get(row['cast']['caster_id'])
    # Driving NPC returns is procedural authority, not permission to abandon an
    # enemy's concentration. AI companion Characters retain existing control.
    if caster is None or isinstance(caster, dict) or str(caster.id) != str(character_id):
        return None
    return caster if await character_operator(db, session, caster) == user_id else None


async def concentration_entry(db, session, key, row, actors, *, user_id, character_id, blocked_reason):
    caster = await _owned_caster(db, session, row, actors, user_id, character_id)
    if caster is None or row['phase'] != 'active' or not _cast_concentration_intact(caster, row['cast']):
        return None
    target_id = next(iter(row['cast']['targets']), None)
    if target_id is None:
        return None
    from services.world_banishment_return_service import return_id
    reason = '战斗中请使用战场的结束专注操作。' if session.combat_active else blocked_reason
    return {'id': return_id(key, target_id), 'caster_name': field(caster, 'name', '施法者'),
        'can_end': not reason, 'disabled_reason': reason}


def _result(identity):
    return {'return_id': identity, 'status': 'concentration_ended',
        'message': '这次放逐专注已结束。安全落点会直接返场；仍有落点或危险待处理的目标，请继续确认返场。'}


async def end_world_concentration(db, session, request, *, user_id):
    from services.world_banishment_return_service import locate, journal, save_journal
    _, row, _, _ = locate(session, request.return_id)
    actors, _ = await _world_actors(db, session, records(session), readonly=True)
    caster = await _owned_caster(db, session, row, actors, user_id, request.character_id)
    if caster is None:
        raise HTTPException(403, '只能由施法角色的当前控制者结束这次专注。')
    saved = journal(session)
    body = request.model_dump()
    previous = saved['requests'].get(request.request_id)
    if previous:
        if previous != body:
            raise HTTPException(409, '同一个请求不能更改返场操作或专注来源。')
        return _result(request.return_id)
    if session.combat_active or row['phase'] == 'combat_owned':
        raise HTTPException(409, '请在当前战场结束这次专注。')
    from services.adjudication_service import assert_no_pending_adjudication
    assert_no_pending_adjudication(session)
    if row['phase'] != 'active' or not _cast_concentration_intact(caster, row['cast']):
        raise HTTPException(409, '这次放逐专注已经改变，请刷新；不会结束新的专注。')
    # Shared cleanup handles every target of this source and preserves pending
    # hazards instead of silently paying damage or fabricating a safe square.
    from services.combat_concentration_end_service import end_concentration_for_character
    await end_concentration_for_character(db, session, caster)
    saved = journal(session)
    saved['requests'][request.request_id] = body
    save_journal(session, saved)
    return _result(request.return_id)
