"""Resume the actual movement that released a paid Ready Thunderwave."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_area_enemy_hazard_ready_service import (
    close_ready_area_wait, human_ready_wave_movement, require_ready_area_defense_origin,
)
from services.combat_area_spell_service import area_results
from services.combat_command_service import combat_receipt
from services.combat_movement_frame_service import movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state
from services.enemy_feather_fall_counterspell_service import finish_enemy_fall_spell


STALE = '原准备雷鸣波、移动或坠落回执已改变，请刷新。'


async def require_ready_fall_origin(db, session, combat, window, frame, parent):
    ready = frame['cast_state']['origin']['ready_action']
    mover_id = ready['_movement_owner_id']
    if frame['source']['family'] == 'area_ready_ai':
        from services.combat_area_enemy_hazard_npc_ready_service import require_npc_ready_area_origin

        response = require_npc_ready_area_origin(session, combat, window, frame, parent)
    else:
        response = await require_ready_area_defense_origin(db, session, combat, window, frame, parent)
        if human_ready_wave_movement(combat, ready) is None:
            from services.combat_ai_move_continuation_service import require_ai_move_fall_parent

            outer = movement_frame(combat, mover_id, 0)
            if not require_ai_move_fall_parent(session, combat, mover_id, outer):
                raise HTTPException(409, STALE)
    ready_results = response.get('ready_action_results') or []
    result = ready_results[-1] if ready_results else {}
    pending = frame['pending']
    targets = area_results(pending)
    dice = result.get('dice_detail') or {}
    shared = pending['area_sequence']['shared_damage']['dice']
    positions = response.get('entity_positions') or {}
    live = combat.entity_positions or {}
    mover = get_turn_state(combat, mover_id)
    if (result.get('actor_id') != frame['source']['caster_id'] or not result.get('awaiting_damage')
            or result.get('target_results') != targets or dice.get('target_results') != targets
            or any(dice.get(key) != value for key, value in shared.items())
            or response.get('movement_used') != mover.get('movement_used')
            or positions.get(mover_id) != live.get(mover_id)
            or positions.get(window.caster_id) != frame['origin']):
        raise HTTPException(409, STALE)


async def _refresh_ready_wait(db, session, combat, window, frame, ready):
    from services.combat_area_push_continuation_service import pause_area_push
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_ready_spell_hit_service import ReadySpellHitPending
    from services.move_feather_fall_counterspell_service import counter_prompt

    caster_id = frame['source']['caster_id']
    if frame['source']['family'] == 'area_ready_ai':
        from services.enemy_shield_counterspell_service import _enemy

        caster = _enemy(session, caster_id)
    else:
        caster = await db.get(Character, caster_id)
        if caster is not None and str(caster.session_id) != str(session.id):
            raise HTTPException(409, STALE)
    outer = movement_frame(combat, ready['_movement_owner_id'], 0) or {}
    request_id = (outer.get('request') or {}).get('request_id')
    if caster is None or not request_id:
        raise HTTPException(409, STALE)
    prompt = await counter_prompt(db, session, combat, window)
    try:
        await pause_area_push(db, session=session, combat=combat, caster=caster,
            pending=frame['pending'], cast_state=frame['cast_state'], prompt=prompt)
    except ReadySpellHitPending as waiting:
        prompt = waiting.result['reaction_prompt']
    else:
        raise HTTPException(409, STALE)
    await refresh_ordinary_move_counter_receipts(db, session, combat, window, prompt, ready['_movement_owner_id'])
    row = combat_receipt(session, f'move:{request_id}')
    if row is None or row.response is None:
        raise HTTPException(409, STALE)
    response = {**row.response, 'action': 'reaction', 'reaction_prompt': prompt}
    return response, CombatUpdate(**response)


async def continue_ready_enemy_fall(db, session, combat, window, event, frame):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_area_push_continuation_service import finish_ready_area_movement
    from services.combat_area_push_fall_service import _target, finish_enemy_area_fall
    from services.combat_ray_concentration_service import continue_ray_frame
    from services.combat_ready_spell_hit_service import FRAME

    pending, cast = frame['pending'], frame['cast_state']
    ready = cast['origin']['ready_action']
    caster_id, owner = frame['source']['caster_id'], window.caster_id
    parent = deepcopy(get_turn_state(combat, caster_id).get(FRAME) or {})
    closing = bool(window.cast_state.get('closing_combat'))
    if not parent or parent.get('ready_action') != ready:
        raise HTTPException(409, STALE)
    if window.reactor_id and not closing:
        return await _refresh_ready_wait(db, session, combat, window, frame, ready)

    target = None if closing else await _target(db, session, owner)
    if target is None:
        window.outcome = 'cancelled'
    effect = finish_enemy_fall_spell(db, session, combat, window, target)
    if closing:
        sequence = pending['area_sequence']
        progress = sequence['push_state']['progress'][owner]
        applied = sequence['checkpoints'][owner]['application']['target_state']
        applied['forced_movement'] = {**progress['result'], 'pending_movement': False}
        response = close_ready_area_wait(db, session, combat, window, frame,
            {'action': 'reaction', 'reaction_effect': effect}, targets=area_results(pending))
        return response, CombatUpdate(**response)

    if not window.choices:
        raise HTTPException(409, STALE)
    request = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, request.character_id)
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    operator = await character_operator(db, session, observer) or str(session.host_user_id or session.user_id)
    hazard, _ = await finish_enemy_area_fall(db, session, combat, event, frame, target, effect)
    if hazard is not None:
        effect = {**effect, 'hazard': hazard}
    take_movement_frame(combat, owner, frame['depth'])
    context = pending if frame['source']['family'] == 'area_ready_ai' else {
        **parent['context'], 'pending': pending, 'cast_state': cast,
    }
    resumed = await continue_ray_frame(db, session=session, combat=combat, character=observer, req=request,
        effect={**effect, 'area_push_child': True}, frame=parent, context=context, pending=pending,
        origin=frame['source'], user_id=operator)
    response = await finish_ready_area_movement(db, session=session, combat=combat, ready=ready,
        pending=pending, req=request, user_id=operator, response=resumed, remember_fall_wait=True)
    answer = {**response, 'reaction_effect': effect}
    return answer, CombatUpdate(**answer)
