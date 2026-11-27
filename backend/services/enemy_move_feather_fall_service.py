"""Cast a hostile mover's Feather Fall on its original paid movement."""
from copy import deepcopy

from fastapi import HTTPException
from models import GameLog
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state
from services.move_feather_fall_counterspell_service import KIND, counter_prompt, require_waiting_receipt


_STALE = '原敌方羽落术、落差或AI移动回执已改变，请刷新。'


def enemy_parent_matches(combat, window):
    from services.combat_fall_move_service import _matches_drop, _matches_move_participant

    cast, caster_id = window.cast_state, window.caster_id
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    if (window.pending_snapshot != {'movement_owner_id': caster_id, 'target_id': caster_id}
            or not enemy_fall_window_matches(combat, window, event)):
        return False
    if cast.get('opening') is True:
        return (combat.entity_positions or {}).get(caster_id) == event['position'] and _matches_drop(combat, event)
    frame = movement_frame(combat, caster_id, 0)
    request = (frame or {}).get('request') or {}
    return bool(frame and frame.get('kind') is None and frame.get('phase') == 'hazard'
        and frame.get('fall_wait') == window.pending_spell_id and frame.get('origin') == event['position']
        and frame.get('turn_token') == window.turn_token and request.get('entity_id') == caster_id
        and request.get('request_id') == cast['movement_request_id']
        and _matches_move_participant(combat, caster_id, frame, event))


def require_enemy_fall_origin(session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import require_ai_move_fall_parent
    from services.combat_evasive_service import move_command_payload

    cast = window.cast_state
    if cast.get('opening') or not enemy_parent_matches(combat, window):
        raise HTTPException(409, _STALE)
    owner = window.caster_id
    frame = movement_frame(combat, owner, 0)
    if not require_ai_move_fall_parent(session, combat, owner, frame):
        raise HTTPException(409, _STALE)
    request = MoveRequest(**frame['request'])
    row = require_waiting_receipt(session, window, f'move:{request.request_id}', owner, move_command_payload(request))
    require_enemy_fall_payment(session, combat, window)
    return row


async def stage_enemy_fall(db, session, combat, enemy, event, request_id):
    caster_id = event['target_id']
    state = get_turn_state(combat, caster_id)
    ai_move = (state.get('ai_attack_continuation') or {}).get('movement') or {}
    if not request_id or request_id != ai_move.get('request_id') or ai_move.get('completed'):
        return None, None
    window = await begin_enemy_fall_window(db, session, combat, enemy, event,
        pending={'movement_owner_id': caster_id, 'target_id': caster_id},
        parent={'parent_kind': KIND, 'opening': True, 'movement_owner_id': caster_id, 'movement_request_id': request_id})
    if window is None:
        return None, None
    return await open_enemy_fall_counter(db, session, combat, enemy, window)


def protected_enemy_fall(event, effect):
    from services.combat_fall_move_service import TRIGGER

    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'protected': True, 'feather_fall': effect}


async def continue_enemy_fall(db, session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_control_service import ai_combat_driver_user_id
    from services.combat_ai_move_continuation_service import record_ai_move_result, remember_ai_move_fall_progress
    from services.combat_evasive_service import move_command_payload
    from services.combat_fall_move_service import _falling_target, _ordinary_fall_origin, land_fall, offer_fall_reaction
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_hazard_service import hazard_result_to_log_text
    from services.instant_counterspell_service import matches
    from services.move_feather_fall_counterspell_service import _cancel
    from services.state_revision_service import combat_revision_after_commit

    owner, cast = window.caster_id, window.cast_state
    event = cast['fall_snapshot']['event']
    frame = movement_frame(combat, owner, 0)
    if window.outcome == 'cancelled' or cast.get('closing_combat') or not matches(session, combat, window):
        response = await _cancel(db, session, combat, window)
        return response, CombatUpdate(**response)
    request = MoveRequest(**frame['request'])
    key = f'move:{request.request_id}'
    effect = None
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, owner)
        moved = deepcopy(combat_receipt(session, key).response)
    else:
        enemy = await _falling_target(db, session, owner)
        effect = finish_enemy_fall_spell(db, session, combat, window, enemy)
        prompt = None
        if effect.get('counterspelled'):
            prompt = await offer_fall_reaction(db, session, combat, event, enemy, parent={'movement_owner_id': owner})
        if prompt:
            frame['fall_wait'] = prompt['pending_reaction_id']
            frame['child_receipts'] = [*frame.get('child_receipts', []), *[
                {'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': choice['payload']}
                for choice in window.choices]]
            save_movement_frame(combat, owner, frame)
            moved = deepcopy(combat_receipt(session, key).response)
            moved.update(reaction_prompt=prompt, pending_counterspell=False, pending_defense=False, pending_damage=True)
        else:
            take_movement_frame(combat, owner, 0)
            if effect.get('counterspelled'):
                hazard, _ = await land_fall(db, session, combat, enemy, event,
                    continuation=_ordinary_fall_origin(owner, request.request_id))
                hazard['feather_fall'] = effect
                db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                    content=hazard_result_to_log_text(hazard), dice_result={'hazard': hazard}))
            else:
                hazard = protected_enemy_fall(event, effect)
            frame.pop('fall_wait')
            frame['hazard_results'][owner] = hazard
            # Taking fall damage may itself remove the actor from the battlefield.
            if position := (combat.entity_positions or {}).get(owner):
                frame['origin'] = deepcopy(position)
            from api.combat.movement import _execute_combat_move
            operator = await ai_combat_driver_user_id(db, session)
            moved = await _execute_combat_move(str(session.id), request, db, operator, continuation=frame)

        moved['combat_revision'] = combat_revision_after_commit(db, session)
        if moved.get('combat'):
            moved['combat']['combat_revision'] = moved['combat_revision']
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=owner,
            payload=move_command_payload(request), response=moved)
        if not moved.get('combat_over'):
            record_ai_move_result(combat, owner, request, moved)
        await remember_ai_move_fall_progress(db, session, combat, owner, request, moved)

    response = {'action': 'reaction', 'reaction_effect': effect, 'actor_id': owner,
        'target_id': owner, 'movement_result': moved, 'narration': moved.get('narration'),
        **{key: moved.get(key) for key in ('combat', 'combat_revision', 'entity_positions', 'reaction_prompt', 'outcome')},
        **{key: bool(moved.get(key)) for key in ('pending_movement', 'pending_defense', 'pending_counterspell',
            'pending_damage', 'pending_save', 'pending_concentration', 'combat_over')}}
    return response, CombatUpdate(**response)
