"""Bind and continue AI Thunderwave's paid terrain contact."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.ai_counterspell_service import identity, remember_result
from services.ai_spell_enemy_shield_service import require_paid_ai_shield_receipts
from services.combat_command_service import combat_command_fingerprint, combat_receipt, replay_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state


_MISMATCH = 'AI雷鸣波的原施法或地格反应回执已改变，请刷新。'
_DIGEST = 'area_ai_receipt_digest'


def ai_area_hazard_prompt(prompt):
    return bool((prompt or {}).get('area_push_pending') and prompt.get('enemy_hazard_absorb_counterspell'))


def supports_ai_area_hazard(session, combat, pending, cast_state, continuation):
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    caster_id = continuation['caster_id']
    return (session.combat_active and continuation['movement_depth'] == 0
        and cast_state['origin'] == {'source': 'ai_spell'} and pending.get('area_spell_policy') == 1
        and not pending.get('ready_cast') and (pending.get('area_plan') or {}).get('kind') == 'thunderwave'
        and (pending.get('spell_data') or {}).get('name_en') == 'Thunderwave'
        and 0 <= index < len(order) and str(order[index].get('character_id')) == caster_id)


def _receipt(session, combat, window, caster_id):
    command = {'combat_id': window.combat_id, 'expected_turn_token': window.turn_token}
    receipt = combat_receipt(session, identity(window.combat_id, window.turn_token))
    if (not receipt or receipt.combat_id != str(combat.id)
            or receipt.actor_character_id != caster_id or receipt.response is None):
        raise HTTPException(409, _MISMATCH)
    return replay_combat_response(receipt, command)


def _waiting_receipt(session, combat, window, caster_id):
    response = _receipt(session, combat, window, caster_id)
    prompt = response.get('reaction_prompt') or {}
    if (response.get('actor_id') != caster_id or response.get('ai_counter_complete')
            or not response.get('pending_movement') or not response.get('pending_counterspell')
            or not ai_area_hazard_prompt(prompt) or prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id
            or prompt.get('hazard_target_id') != window.caster_id):
        raise HTTPException(409, _MISMATCH)
    return response


def bind_ai_area_hazard(session, combat, prompt):
    from services.instant_counterspell_service import save, windows

    window = windows(session).get(prompt.get('instant_spell_id'))
    continuation = (window.cast_state.get('continuation') or {}) if window else {}
    if continuation.get('family') != 'area_ai':
        return
    response = _waiting_receipt(session, combat, window, continuation['caster_id'])
    window.cast_state[_DIGEST] = combat_command_fingerprint(response)
    save(session, window)


async def require_ai_area_hazard_origin(db, session, combat, window, frame, parent):
    caster_id = frame['source']['caster_id']
    current = get_turn_state(combat, caster_id)
    if (not supports_ai_area_hazard(session, combat, frame['pending'], frame['cast_state'],
                window.cast_state['continuation'])
            or current.get('ai_spell_continuation') != parent or current.get('action_used') is not True
            or parent.get('turn_token') != turn_token(combat)):
        raise HTTPException(409, _MISMATCH)
    response = _waiting_receipt(session, combat, window, caster_id)
    if window.cast_state.get(_DIGEST) != combat_command_fingerprint(response):
        raise HTTPException(409, _MISMATCH)
    require_paid_ai_shield_receipts(session, combat, caster_id, parent)
    for row in window.choices:
        key = f"reaction:{row['event_id']}"
        receipt = combat_receipt(session, key)
        if not receipt or receipt.combat_id != window.combat_id or receipt.actor_character_id != row['actor_id']:
            raise HTTPException(409, _MISMATCH)
        replay_combat_response(receipt, row['payload'])


def _refresh_ai_wait(session, combat, window, frame, saved, response, prompt):
    from services.combat_movement_frame_service import save_movement_frame
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    owner = window.caster_id
    parent = frame['source']['caster_id']
    prompt = {**deepcopy(prompt), 'movement_owner_id': owner, 'area_push_pending': True}
    pending = frame['pending']
    progress = pending['area_sequence']['push_state']['progress'][owner]
    progress['waiting_prompt'] = deepcopy(prompt)
    frame['prompt'] = deepcopy(prompt)
    save_movement_frame(combat, owner, frame)
    saved['hit_resolution']['area_sequence'] = deepcopy(pending['area_sequence'])
    saved['hit_resolution']['spell_target'] = prompt['reactor_character_id']
    turn = get_turn_state(combat, parent)
    turn['ai_spell_continuation'] = saved
    save_turn_state(combat, parent, turn)
    refresh_waiting_receipts(session, window, prompt)
    response.update(reaction_prompt=prompt)
    remember_result(session, combat, parent, window.turn_token, response)
    return response


def _close_ai_area_hazard(session, combat, window, frame, response, progress):
    from services.combat_area_spell_service import area_results
    from services.combat_movement_frame_service import take_movement_frame

    pending = frame['pending']
    caster_id = frame['source']['caster_id']
    owner = window.caster_id
    live = deepcopy((combat.entity_positions or {}).get(owner))
    target = pending['area_sequence']['checkpoints'][owner]['application']['target_state']
    target['forced_movement'] = {**deepcopy(progress['result']), 'to': live}
    target['position'] = live
    rows = area_results(pending)
    response.update(target_results=rows, pending_save=False, pending_defense=False, pending_counterspell=False,
        pending_movement=False, pending_damage=False, player_can_react=False, reaction_prompt=None,
        combat_over=True, cancelled=True)
    if isinstance(response.get('dice_detail'), dict):
        response['dice_detail']['target_results'] = deepcopy(rows)
    take_movement_frame(combat, owner, frame['depth'])
    turn = get_turn_state(combat, caster_id)
    turn.pop('ai_spell_continuation', None)
    save_turn_state(combat, caster_id, turn)
    remember_result(session, combat, caster_id, window.turn_token, response, complete=True)
    return response


async def resume_ai_area_hazard(db, *, session, combat, window, frame, result, prompt):
    from api.combat.schemas import ReactionRequest
    from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
    from services.combat_area_push_continuation_service import settle_enemy_area_hazard
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.state_revision_service import combat_revision_after_commit

    caster_id = frame['source']['caster_id']
    saved = deepcopy(get_turn_state(combat, caster_id).get('ai_spell_continuation') or {})
    previous = _receipt(session, combat, window, caster_id)
    hazard = enemy_hazard_choice_fields(window, result, prompt)
    if prompt:
        response = _refresh_ai_wait(session, combat, window, frame, saved, previous, prompt)
    else:
        progress = settle_enemy_area_hazard(combat, window, frame, result, hazard)
        if window.cast_state.get('closing_combat'):
            response = _close_ai_area_hazard(session, combat, window, frame, previous, progress)
        else:
            req = ReactionRequest.model_validate(window.choices[-1]['payload'])
            observer = await db.get(Character, req.character_id)
            if observer is None or str(observer.session_id) != str(session.id):
                raise HTTPException(409, _MISMATCH)
            saved['hit_resolution'] = frame['pending']
            _, response = await resume_paid_ai_cast(db, session=session, combat=combat, character=observer,
                req=req, saved=saved, caster_id=caster_id, user_id=session.host_user_id or session.user_id,
                effect=hazard['reaction_effect'], return_result=True, defer_publication=True)
            if not response.get('reaction_prompt'):
                response.update(pending_movement=False, pending_counterspell=False)
    response.pop('ai_counter_complete', None)
    return {**hazard, **response, 'reaction_effect': hazard.get('reaction_effect'),
        'combat_revision': combat_revision_after_commit(db, session)}
