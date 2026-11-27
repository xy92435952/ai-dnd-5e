"""Continue the exact paid AI Thunderwave after a displaced enemy casts Feather Fall."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from schemas.ws_events import CombatUpdate
from services.ai_counterspell_service import AI_AREA_FALL_RECEIPT_BOUND
from services.ai_spell_enemy_shield_service import require_paid_ai_shield_receipts
from services.combat_area_push_continuation_service import require_ai_area_fall_receipt
from services.combat_command_service import combat_receipt, replay_combat_response
from services.combat_movement_frame_service import take_movement_frame
from services.combat_turn_state_service import get_turn_state


STALE = '原AI雷鸣波、羽落或反制回执已改变，请刷新。'


def require_ai_enemy_fall_origin(session, combat, window, frame, parent):
    caster_id = frame['source']['caster_id']
    current = get_turn_state(combat, caster_id)
    prompt = frame['prompt']
    if (current.get('ai_spell_continuation') != parent or current.get('action_used') is not True
            or not parent.get(AI_AREA_FALL_RECEIPT_BOUND)
            or not prompt.get('area_push_feather_fall_counterspell')
            or prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id):
        raise HTTPException(409, STALE)
    response = require_ai_area_fall_receipt(session, combat, frame, prompt)
    if not response or not response.get('pending_counterspell') or not response.get('pending_damage'):
        raise HTTPException(409, STALE)
    require_paid_ai_shield_receipts(session, combat, caster_id, parent)
    for choice in window.choices:
        row = combat_receipt(session, f"reaction:{choice['event_id']}")
        if not row or row.combat_id != window.combat_id or row.actor_character_id != choice['actor_id']:
            raise HTTPException(409, STALE)
        replay_combat_response(row, choice['payload'])


async def continue_ai_enemy_fall(db, session, combat, window, event, frame):
    from api.combat.schemas import ReactionRequest
    from services.area_push_feather_fall_counterspell_service import _close_owned_ai_fall, _remember_ai_wait
    from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
    from services.combat_area_push_fall_service import _target, finish_enemy_area_fall, set_area_push_fall_wait
    from services.enemy_feather_fall_counterspell_service import finish_enemy_fall_spell
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
    from services.move_feather_fall_counterspell_service import counter_prompt
    from services.state_revision_service import combat_revision_after_commit

    caster_id, owner = frame['source']['caster_id'], window.caster_id
    previous = require_ai_area_fall_receipt(session, combat, frame, frame['prompt'])
    saved = deepcopy(get_turn_state(combat, caster_id).get('ai_spell_continuation') or {})
    if not previous or not saved.get(AI_AREA_FALL_RECEIPT_BOUND):
        raise HTTPException(409, STALE)
    if window.reactor_id and not window.cast_state.get('closing_combat'):
        prompt = await counter_prompt(db, session, combat, window)
        set_area_push_fall_wait(combat, owner, frame, window.pending_spell_id, prompt=prompt)
        refresh_waiting_receipts(session, window, prompt)
        response = _remember_ai_wait(session, combat, window, frame, previous, prompt)
        return response, CombatUpdate(**response)

    closing = bool(window.cast_state.get('closing_combat'))
    target = None if closing else await _target(db, session, owner)
    if target is None:
        window.outcome = 'cancelled'
    effect = finish_enemy_fall_spell(db, session, combat, window, target)
    if closing:
        response = await _close_owned_ai_fall(db, session, combat, window, frame, previous)
    else:
        if not window.choices:
            raise HTTPException(409, STALE)
        request = ReactionRequest.model_validate(window.choices[-1]['payload'])
        observer = await db.get(Character, request.character_id)
        if observer is None or str(observer.session_id) != str(session.id):
            raise HTTPException(409, STALE)
        hazard, _ = await finish_enemy_area_fall(db, session, combat, event, frame, target, effect)
        if hazard is not None:
            effect = {**effect, 'hazard': hazard}
        take_movement_frame(combat, owner, frame['depth'])
        saved['hit_resolution'] = frame['pending']
        _, response = await resume_paid_ai_cast(db, session=session, combat=combat, character=observer,
            req=request, saved=saved, caster_id=caster_id, user_id=session.host_user_id or session.user_id,
            effect=effect, return_result=True, defer_publication=True)
        if not response.get('reaction_prompt'):
            response.update(pending_movement=False, pending_counterspell=False)
    response = {**response, 'reaction_effect': effect,
        'combat_revision': combat_revision_after_commit(db, session)}
    return response, CombatUpdate(**response)
