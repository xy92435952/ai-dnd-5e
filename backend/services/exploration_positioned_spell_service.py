"""Coordinate a positioned exploration spell through payment and counterspell."""
from dataclasses import dataclass
from typing import Callable

from fastapi import HTTPException

from schemas.physical_damage import TouchPosition
from services.banishment_continuation_service import scope
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.exploration_narrative_cantrip_service import result
from services.long_casting_action_service import stop_casting_for_activity
from services.long_casting_clock_service import interrupt_casts_for_events, world_tick
from services.spell_material_service import MaterialPlan, pay_spell_material
from services.state_revision_service import advance_revisions
from services.world_state_service import advance_world_time


@dataclass(frozen=True)
class PositionedCast:
    origin: TouchPosition
    point: TouchPosition
    material: MaterialPlan | None
    facts: dict
    pay: Callable[[], None]
    target_identity: str | None = None
    additional_targets: tuple[tuple[str, TouchPosition], ...] = ()
    replaces_concentration: bool = False

    def same_target(self, other):
        return (self.origin, self.point, self.target_identity, self.additional_targets) == (
            other.origin, other.point, other.target_identity, other.additional_targets)


async def cast_positioned_spell(db, session, caster, request, user_id, *, key, label, prepare, finish):
    from services.exploration_sleep_counterspell import begin_area_counterspell
    from services.instant_counterspell_service import record_resolution

    payload = request.model_dump(mode='json')
    if previous := combat_receipt(session, key):
        if previous.actor_character_id != str(caster.id) or previous.combat_id != 'exploration':
            raise HTTPException(403, '该角色不能取回此施法。')
        return replay_combat_response(previous, payload), None
    if (request.expected_world_tick, request.expected_session_revision) != (
            world_tick(session), int(session.session_revision or 0)):
        raise HTTPException(409, '场景或游戏时间已变化，请重新选择。')

    first = await prepare(db, session, caster, request)
    anchor = scope(session)
    due = advance_world_time(session, 0, source_action_id=key, coordinated=True, casting=True)
    await interrupt_casts_for_events(db, session, due['event_ids'])
    current = None
    if not due['interrupted'] and scope(session) == anchor:
        try:
            current = await prepare(db, session, caster, request) if due['event_ids'] else first
        except HTTPException as exc:
            if exc.status_code not in {400, 409}:
                raise

    if current is None or not current.same_target(first):
        settled = result(session, request, 'interrupted', '施法前场景已变化，本次未支付施法资源。')
    else:
        await stop_casting_for_activity(db, session, caster, activity='other_action')
        current.pay()
        pay_spell_material(caster, current.material, session=session)
        if current.replaces_concentration and caster.concentration:
            from services.combat_concentration_effect_service import set_concentration_with_cleanup

            await set_concentration_with_cleanup(db, session, caster, None)
        saved = {**current.facts, 'anchor': anchor, 'origin': current.origin.model_dump(),
                 'actual_center': current.point.model_dump()}
        window = await begin_area_counterspell(db, session, caster, request, user_id, saved)
        if window and window.reactor_id:
            settled = result(session, request, 'pending_counterspell', f'{label}等待反制选择。')
        else:
            settled = await finish(db, session, caster, request, saved, window.outcome if window else 'cancelled')
            if window:
                if settled['status'] == 'interrupted':
                    window.outcome = 'cancelled'
                record_resolution(db, session, window)

    stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
    settled['session_revision'] = stamp.session_revision
    remember_combat_response(session, key=key, combat_id='exploration', actor_id=str(caster.id),
        payload=payload, response=settled)
    return settled, stamp
