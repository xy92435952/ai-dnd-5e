"""Turn-bound entry points for standard environmental actions and parley."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from api.combat._shared import _broadcast_combat
from api.combat.mutation_route import CombatMutationRoute
from api.combat.schemas import CombatParleyRequest, CombatPropRequest
from api.deps import assert_can_act, get_session_or_404, get_user_id
from database import get_db
from models import Character, GameLog
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_action
from services.combat_command_service import remember_combat_response
from services.combat_damage_service import check_combat_over
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_parley_service import resolve_parley
from services.combat_prop_service import resolve_prop_interaction
from services.combat_turn_command_service import prepare_turn_command, turn_command_key, turn_command_payload
from services.combat_turn_state_service import get_turn_state, promote_additional_action, save_turn_state
from services.state_revision_service import combat_revision_after_commit, commit_revisioned

router = APIRouter(prefix='/game', tags=['combat'], route_class=CombatMutationRoute)


async def _standard_action(db, session_id, user_id, req, *, kind, settle):
    session = await get_session_or_404(session_id, db)
    combat, replay = await prepare_turn_command(db, session, req, user_id=user_id, kind=kind)
    if replay is not None:
        return replay
    await assert_can_act(session, user_id, req.entity_id, db)
    actor = await db.get(Character, req.entity_id)
    if actor is None:
        raise HTTPException(403, '必须使用当前控制的角色。')
    try:
        validate_can_take_action(actor)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    ts = get_turn_state(combat, req.entity_id)
    if ts.get('attacks_made', 0) > 0 and ts.get('additional_actions_remaining', 0):
        ts['action_used'] = True
        promote_additional_action(ts)
    if ts.get('action_used') or ts.get('attacks_made', 0) > 0:
        raise HTTPException(400, '本回合已没有可用的标准动作。')
    alarm_was_rung = bool((session.game_state or {}).get('alarm_rung'))
    resolved = await settle(db, session, combat, actor, req)
    # Save against the current state so damage-related side effects are retained.
    current = get_turn_state(combat, req.entity_id)
    if ts.get('actions_completed') != current.get('actions_completed'):
        current.update({key: ts[key] for key in ('additional_actions_remaining', 'actions_completed',
            'attacks_made', 'attacks_previous_actions', 'attacks_forgone')})
    current['action_used'] = True
    save_turn_state(combat, req.entity_id, current)
    over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session_id,
        enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=check_combat_over)
    encounter = (session.game_state or {}).get('last_encounter_result') if over else None
    evidence = {
        **resolved['dice_result'], 'actor_character_id': str(actor.id), 'combat_id': str(combat.id),
    }
    if kind == 'parley':
        evidence['surrendered_ids'] = [target['target_id'] for target in resolved['target_states']]
    log = GameLog(session_id=session_id, role='system', content=resolved['narration'], log_type='combat',
                  dice_result=evidence)
    db.add(log)
    await db.flush()
    response = {**resolved, 'action': kind, 'actor_id': req.entity_id, 'actor_name': actor.name,
        'combat_id': req.combat_id, 'request_id': req.request_id, 'log_id': str(log.id), 'log_role': log.role,
        'combat_revision': combat_revision_after_commit(db, session), 'combat_over': over, 'outcome': outcome,
        'encounter_result': encounter, 'turn_state': get_turn_state(combat, req.entity_id)}
    remember_combat_response(session, key=turn_command_key(req), combat_id=req.combat_id, actor_id=req.entity_id,
        payload=turn_command_payload(req, kind), response=response)
    alarm_changed = not alarm_was_rung and bool((session.game_state or {}).get('alarm_rung'))
    await commit_revisioned(db, session, session_changed=over or alarm_changed, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(actor_id=req.entity_id,
        actor_name=actor.name, action=kind, narration=resolved['narration'], dice_result=resolved['dice_result'],
        target_id=resolved.get('target_id'), target_state=resolved.get('target_state'), combat_over=over,
        outcome=outcome, encounter_result=encounter, log_id=str(log.id), log_role=log.role), db=db)
    return response


@router.post('/combat/{session_id}/prop-interact', response_model=CombatActionResult)
async def prop_interact(session_id: str, req: CombatPropRequest,
                        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _standard_action(db, session_id, user_id, req, kind='interact_prop', settle=resolve_prop_interaction)


@router.post('/combat/{session_id}/parley', response_model=CombatActionResult)
async def combat_parley(session_id: str, req: CombatParleyRequest,
                        db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    return await _standard_action(db, session_id, user_id, req, kind='parley', settle=resolve_parley)
