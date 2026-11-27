"""Resume the exact parent of a paid hostile environmental defense."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_movement_frame_service import movement_frame, movement_origin_matches, take_movement_frame
from services.combat_turn_state_service import get_turn_state


_FLAG = 'enemy_hazard_absorb_counterspell'
_FORCED_SOURCES = {'pushing', 'area_push', 'reaction_move'}
_MISMATCH = '原环境伤害所属移动已改变，请刷新。'


def supports_enemy_hazard(continuation):
    source = continuation['source']
    after = continuation.get('after') or {}
    if source == 'ordinary_move':
        return bool(continuation.get('movement_request_id'))
    if source == 'turn_start':
        return bool((after.get('origin') or {}).get('key'))
    if source in _FORCED_SOURCES:
        return continuation.get('enemy_hazard_parent') is True
    return source == 'banishment_return' and after.get('kind') == 'banishment_command'


def _forced_parent(source):
    if source == 'pushing':
        from services import combat_pushing_hazard_service
        return combat_pushing_hazard_service
    if source == 'reaction_move':
        from services import combat_reaction_hazard_service
        return combat_reaction_hazard_service
    from services import combat_area_push_continuation_service
    return combat_area_push_continuation_service


def _movement_parent(combat, window):
    saved = window.cast_state['continuation']
    owner, request_id = saved['movement_owner_id'], saved['movement_request_id']
    frame = movement_frame(combat, owner, 0)
    if not frame or frame.get('kind') is not None or frame.get('phase') != 'hazard':
        return None
    if (frame['turn_token'] != window.turn_token or frame['request']['request_id'] != request_id
            or frame['request']['entity_id'] != owner or window.caster_id not in (frame.get('hazard_targets') or [])
            or window.caster_id in (frame.get('hazard_results') or {}) or not frame.get('route')):
        return None
    position = (combat.entity_positions or {}).get(owner)
    if not movement_origin_matches(combat, owner, frame) and not (owner == window.caster_id and position is None):
        return None
    return frame


def parent_matches(combat, window):
    source = window.cast_state['continuation']['source']
    if source == 'ordinary_move':
        return _movement_parent(combat, window) is not None
    if source in _FORCED_SOURCES:
        return _forced_parent(source).enemy_hazard_parent_matches(combat, window)
    if source == 'turn_start':
        from services.combat_turn_start_hazard_service import enemy_hazard_parent_matches
    else:
        from services.combat_banishment_return_command_service import enemy_hazard_parent_matches
    return enemy_hazard_parent_matches(combat, window)


async def require_origin_receipt(db, session, combat, window):
    source = window.cast_state['continuation']['source']
    if source in _FORCED_SOURCES:
        await _forced_parent(source).require_enemy_hazard_origin(db, session, combat, window)
        return
    if source == 'ordinary_move':
        from api.combat.schemas import MoveRequest
        from services.combat_evasive_service import move_command_payload

        frame = _movement_parent(combat, window)
        if frame is None:
            raise HTTPException(409, _MISMATCH)
        request = MoveRequest(**frame['request'])
        record = combat_receipt(session, f'move:{request.request_id}')
        prompt = ((record.response if record else None) or {}).get('reaction_prompt') or {}
        if (not record or record.combat_id != window.combat_id or record.actor_character_id != request.entity_id
                or not prompt.get(_FLAG) or prompt.get('instant_spell_id') != window.pending_spell_id):
            raise HTTPException(409, _MISMATCH)
        replay_combat_response(record, move_command_payload(request))
        return
    if source == 'turn_start':
        from services.combat_turn_start_hazard_service import require_enemy_hazard_origin
    else:
        from services.combat_banishment_return_command_service import require_enemy_hazard_origin
    require_enemy_hazard_origin(session, combat, window)


async def resume_enemy_hazard(db, *, session, combat, window, result, prompt):
    source = window.cast_state['continuation']['source']
    if source == 'ordinary_move':
        return await _resume_movement(db, session, combat, window, result, prompt)
    if source in _FORCED_SOURCES:
        return await _forced_parent(source).resume_enemy_hazard(db, session=session, combat=combat,
            window=window, result=result, prompt=prompt)
    if source == 'turn_start':
        from services.combat_turn_start_hazard_service import resume_enemy_hazard as resume_parent
    else:
        from services.combat_banishment_return_command_service import resume_enemy_hazard as resume_parent
    return await resume_parent(db, session=session, combat=combat, window=window, result=result, prompt=prompt)


async def _resume_movement(db, session, combat, window, result, prompt):
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    from models import Character
    from services.ai_counterspell_service import identity
    from services.character_control_service import character_operator
    from services.combat_ai_control_service import ai_combat_driver_user_id
    from services.combat_ai_move_continuation_service import ai_move_summary, record_ai_move_result
    from services.combat_evasive_service import move_command_payload
    from services.combat_move_absence_service import cancel_absent_move
    from services.combat_move_route_service import _merge
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.state_revision_service import combat_revision_after_commit

    frame = _movement_parent(combat, window)
    if frame is None:
        raise HTTPException(409, _MISMATCH)
    request = MoveRequest(**frame['request'])
    owner = request.entity_id
    move_key = f'move:{request.request_id}'
    old = combat_receipt(session, move_key)
    if old is None or old.response is None:
        raise HTTPException(409, _MISMATCH)
    closing = bool(window.cast_state.get('closing_combat'))
    if prompt:
        moved = {**deepcopy(old.response), 'reaction_prompt': prompt}
    else:
        take_movement_frame(combat, owner, 0)
        frame['hazard_results'][window.caster_id] = result
        if closing or owner not in (combat.entity_positions or {}):
            actor = await load_movement_actor(db, session, owner)
            moved = _merge(cancel_absent_move(combat, request, actor, frame, session=session), frame['route'], request)
            moved['narration'] = '移动者已经离场，原移动结束。'
            if closing:
                moved.update(combat_over=True, combat=None)
        else:
            actor = await db.get(Character, owner)
            operator = await character_operator(db, session, actor) if actor else await ai_combat_driver_user_id(db, session)
            moved = await _execute_combat_move(str(session.id), request, db, operator, continuation=frame)
        prompt = moved.get('reaction_prompt')
        moved.update(pending_counterspell=bool(prompt and prompt.get('instant_spell_id')),
            pending_defense=bool(prompt and (prompt.get('instant_spell_id') or prompt.get('trigger') == 'hazard_absorb')),
            pending_damage=bool(prompt and (prompt.get('instant_spell_id') or prompt.get('trigger') == 'fall_damage')))
        if not closing and result and not result.get('cancelled'):
            from models import GameLog
            from services.combat_hazard_service import hazard_result_to_log_text
            db.add(GameLog(session_id=session.id, role='system', content=hazard_result_to_log_text(result),
                log_type='combat', dice_result={'hazard': result}))

    moved['combat_revision'] = combat_revision_after_commit(db, session)
    if moved.get('combat'):
        moved['combat']['combat_revision'] = moved['combat_revision']
    remember_combat_response(session, key=move_key, combat_id=window.combat_id,
        actor_id=owner, payload=move_command_payload(request), response=moved)
    state = get_turn_state(combat, owner)
    ai_movement = (state.get('ai_attack_continuation') or {}).get('movement') or {}
    if ai_movement.get('request_id') == request.request_id:
        record_ai_move_result(combat, owner, request, moved, continue_attack=not (closing or moved.get('combat_over')))
        ai_key = identity(window.combat_id, window.turn_token)
        original = combat_receipt(session, ai_key)
        if original and original.response:
            outcome = {**deepcopy(original.response), **moved, 'movement_result': ai_move_summary(moved),
                'player_can_react': bool(prompt), 'ai_turn_continues': not (prompt or moved.get('combat_over')),
                'ai_counter_complete': bool(moved.get('combat_over'))}
            remember_combat_response(session, key=ai_key, combat_id=window.combat_id, actor_id=owner,
                payload={'combat_id': window.combat_id, 'expected_turn_token': window.turn_token}, response=outcome)

    return {**enemy_hazard_choice_fields(window, result, prompt), 'movement_result': moved,
        **{key: moved.get(key) for key in ('combat', 'combat_revision', 'entity_positions', 'turn_state', 'outcome')},
        **{key: bool(moved.get(key)) for key in ('pending_movement', 'pending_defense', 'pending_counterspell',
            'pending_damage', 'combat_over')}}
