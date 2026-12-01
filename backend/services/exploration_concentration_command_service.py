"""End the concentration selected in the actor's exploration view."""
from fastapi import HTTPException

from schemas.narrative_cantrip import ExplorationConcentrationView
from services.adjudication_service import assert_no_pending_adjudication
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response,
)
from services.combat_concentration_end_service import end_concentration_for_character
from services.concentration_identity_service import active_concentration_instance_id
from services.exploration_narrative_cantrip_service import result
from services.long_casting_clock_service import world_tick
from services.state_revision_service import advance_revisions
from services.world_banishment_concentration_service import has_world_banishment_hold


def _reference(session, caster):
    instance = active_concentration_instance_id(caster)
    return combat_command_fingerprint({
        'session': str(session.id), 'caster': str(caster.id), 'spell': caster.concentration,
        # A legacy hold has no stored cast ID and is bound to this snapshot.
        'instance': instance, 'legacy_revision': None if instance else int(session.session_revision or 0),
    })


def _assert_available(session):
    if session.combat_active:
        raise HTTPException(409, '请在当前战场结束专注。')
    assert_no_pending_adjudication(session)
    assert_no_pending_boss_window(session)


def project_concentration(session, caster):
    if not caster.concentration or has_world_banishment_hold(session, caster):
        return None
    disabled_reason = None
    try:
        _assert_available(session)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        disabled_reason = exc.detail
    return ExplorationConcentrationView(
        spell_name=caster.concentration, reference=_reference(session, caster), disabled_reason=disabled_reason,
    )


async def end_exploration_concentration(db, session, caster, request):
    key = f'exploration-concentration-end:{request.request_id}'
    payload = request.model_dump(mode='json')
    if previous := combat_receipt(session, key):
        if previous.actor_character_id != str(caster.id) or previous.combat_id != 'exploration':
            raise HTTPException(403, '该角色不能取回此专注回执。')
        return replay_combat_response(previous, payload), None
    _assert_available(session)
    if (request.expected_world_tick, request.expected_session_revision) != (
            world_tick(session), int(session.session_revision or 0)):
        raise HTTPException(409, '场景或游戏时间已变化，请刷新专注状态。')
    if not caster.concentration or request.concentration_ref != _reference(session, caster):
        raise HTTPException(409, '这次专注已经改变，请刷新专注状态。')
    if has_world_banishment_hold(session, caster):
        raise HTTPException(409, '请在放逐返场面板结束这次专注。')

    ended = await end_concentration_for_character(db, session, caster)
    stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
    settled = result(session, request, 'resolved', ended.narration)
    remember_combat_response(session, key=key, combat_id='exploration', actor_id=str(caster.id),
        payload=payload, response=settled)
    return settled, stamp