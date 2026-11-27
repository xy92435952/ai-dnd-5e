"""Resume a paid Ready Thunderwave after the displaced enemy's fire or cold response."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


_MISMATCH = '雷鸣波推离所属的准备释放或原移动已改变，请刷新。'


def human_ready_wave_movement(combat, ready):
    """Locate a human's actual voluntary movement that triggered Ready Thunderwave."""
    from api.combat.schemas import MoveRequest
    from services.combat_linked_pushing_ready_service import _borrowed_root
    from services.combat_ready_trigger_service import held_ordinary_ready_area

    owner = ready.get('_movement_owner_id')
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (not owner or str(ready.get('target_id')) != owner or ready.get('_movement_depth') != 0
            or not 0 <= index < len(order) or order[index].get('is_enemy')
            or str(order[index].get('character_id')) != owner
            or (ready.get('spell_identity') or {}).get('spell_id') != '5e_2014:spell:thunderwave'
            or not held_ordinary_ready_area(ready)):
        return None
    frame = movement_frame(combat, owner, 0) or _borrowed_root(combat, owner)
    if (not frame or frame.get('kind') is not None or frame.get('phase') != 'ready'
            or frame.get('turn_token') != turn_token(combat) or not frame.get('route')):
        return None
    try:
        request = MoveRequest.model_validate(frame.get('request'))
    except ValueError:
        return None
    if (not request.request_id or request.entity_id != owner or request.combat_id != str(combat.id)
            or request.expected_turn_token != turn_token(combat)):
        return None
    return request


def _require_ready_wave_receipts(session, combat, ready):
    from services.combat_evasive_service import move_command_payload
    from services.ready_enemy_spell_shield_counterspell_service import (
        _declaration, _ready_release_origin, _require_ready_release_response, require_ready_spell_origin,
    )
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    human = human_ready_wave_movement(combat, ready)
    if human is None:
        require_ready_spell_origin(session, combat, ready, ready['target_id'], required=True)
        return
    release = _ready_release_origin(combat, ready)
    if release is None:
        raise HTTPException(409, _MISMATCH)
    origins = [_declaration(session, combat, ready), release,
        {'key': f'move:{human.request_id}', 'actor_id': human.entity_id, 'payload': move_command_payload(human)}]
    _require_movement_receipts(session, str(combat.id), origins)
    _require_ready_release_response(session, ready, release)


def supports_ready_area_hazard(session, combat, pending, cast_state, continuation):
    """Only a recorded Ready declaration and actual trigger may fund the defense."""
    from services.combat_ready_trigger_service import held_ordinary_ready_area, ordinary_ready_spell_parent

    origin = cast_state.get('origin') or {}
    ready = origin.get('ready_action') or {}
    if (continuation.get('family') != 'area_ready' or origin.get('source') != 'ready_spell'
            or continuation.get('movement_depth') != 1
            or str(ready.get('actor_id')) != str(continuation.get('caster_id'))
            or not held_ordinary_ready_area(ready)
            or (not ordinary_ready_spell_parent(combat, ready, ready['target_id'])
                and human_ready_wave_movement(combat, ready) is None)):
        return False
    _require_ready_wave_receipts(session, combat, ready)
    return True


async def require_ready_area_defense_origin(db, session, combat, window, frame, parent):
    """Validate the original movement and paid human release before an observer pays."""
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    ready = parent.get('ready_action') or {}
    owner = ready.get('_movement_owner_id')
    outer = movement_frame(combat, owner, ready.get('_movement_depth', 0)) or {}
    entries = outer.get('ready_actions') or []
    if (frame['source']['family'] != 'area_ready' or parent.get('engine') != 'character'
            or parent.get('combat_id') != str(combat.id) or parent.get('turn_token') != turn_token(combat)
            or parent.get('pending_reaction_id') != window.reaction_id
            or outer.get('kind') is not None or outer.get('phase') != 'ready'
            or not entries or entries[-1].get('actor_id') != frame['source']['caster_id']
            or not entries[-1].get('awaiting_damage')):
        raise HTTPException(409, _MISMATCH)
    _require_ready_wave_receipts(session, combat, ready)
    _require_movement_receipts(session, str(combat.id), [
        *outer.get('child_receipts', []), *outer.get('protection_receipts', []),
        *outer.get('bound_parent_receipts', []),
    ])
    request_id = (outer.get('request') or {}).get('request_id')
    move = combat_receipt(session, f'move:{request_id}')
    response = (move.response if move else None) or {}
    prompt = response.get('reaction_prompt') or {}
    if (not response.get('pending_movement') or prompt.get('instant_spell_id') != window.pending_spell_id
            or response.get('entity_id') != owner):
        raise HTTPException(409, _MISMATCH)
    caster = await db.get(Character, frame['source']['caster_id'])
    if caster is None or str(caster.session_id) != str(session.id):
        raise HTTPException(409, _MISMATCH)
    return response


def close_ready_area_wait(db, session, combat, window, frame, result, *, displaced_id, targets=None):
    from services.combat_ai_move_continuation_service import ai_move_fall_receipt_key
    from services.combat_ready_spell_hit_service import FRAME
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.state_revision_service import combat_revision_after_commit

    caster_id = frame['source']['caster_id']
    ready = frame['cast_state']['origin']['ready_action']
    take_movement_frame(combat, displaced_id, frame['depth'])
    take_movement_frame(combat, ready['_movement_owner_id'], ready.get('_movement_depth', 0))
    caster_state = get_turn_state(combat, caster_id)
    caster_state.pop(FRAME, None)
    save_turn_state(combat, caster_id, caster_state)
    ended = {'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
        'pending_damage': False, 'pending_save': False, 'pending_movement': False, 'combat_over': True}
    state = read_gameplay_state(session)
    ai_key = ai_move_fall_receipt_key(window.combat_id, window.turn_token)
    for key, row in state.adjudication.combat_commands.items():
        if row.combat_id != window.combat_id or not row.response:
            continue
        for view in (row.response, row.response.get('movement_result') or {}):
            if (view.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id:
                view.update(ended)
                if key == ai_key:
                    view.update(ai_counter_complete=True, ai_turn_resumable=False,
                        combat=None, cancelled=True, player_can_react=False)
                if targets is not None:
                    for entry in view.get('ready_action_results') or []:
                        if entry.get('actor_id') == caster_id and entry.get('awaiting_damage'):
                            entry.update(ended, awaiting_damage=False, target_results=deepcopy(targets))
                            if isinstance(entry.get('dice_detail'), dict):
                                entry['dice_detail']['target_results'] = deepcopy(targets)
    write_gameplay_state(session, state)
    return {**result, **ended, 'cancelled': True,
        'combat_revision': combat_revision_after_commit(db, session)}


async def resume_ready_area_hazard(db, *, session, combat, window, frame, result, prompt):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_area_push_continuation_service import (
        finish_ready_area_movement, pause_area_push, settle_enemy_area_hazard,
    )
    from services.combat_ray_concentration_service import continue_ray_frame
    from services.combat_ready_spell_hit_service import FRAME, ReadySpellHitPending
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    caster_id = frame['source']['caster_id']
    pending, cast = frame['pending'], frame['cast_state']
    ready = cast['origin']['ready_action']
    parent = deepcopy(get_turn_state(combat, caster_id).get(FRAME) or {})
    enemy_ready = frame['source']['family'] == 'area_ready_ai'
    hazard = enemy_hazard_choice_fields(window, result, prompt)
    if window.cast_state.get('closing_combat'):
        return close_ready_area_wait(db, session, combat, window, frame, hazard, displaced_id=window.caster_id)
    if not parent or parent.get('ready_action') != ready:
        raise HTTPException(409, _MISMATCH)
    if prompt:
        if enemy_ready:
            from services.enemy_shield_counterspell_service import _enemy
            caster = _enemy(session, caster_id)
        else:
            caster = await db.get(Character, caster_id)
        if caster is None:
            raise HTTPException(409, _MISMATCH)
        try:
            await pause_area_push(db, session=session, combat=combat, caster=caster, pending=pending,
                cast_state=cast, prompt=prompt)
        except ReadySpellHitPending as waiting:
            next_prompt = waiting.result['reaction_prompt']
        else:
            raise HTTPException(409, _MISMATCH)
        refresh_waiting_receipts(session, window, next_prompt)
        return {**hazard, 'pending_movement': True, 'pending_counterspell': True,
            'pending_defense': True, 'reaction_prompt': next_prompt}
    if not window.choices or result is None:
        raise HTTPException(409, _MISMATCH)
    req = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, req.character_id)
    if not observer or str(observer.session_id) != str(session.id):
        raise HTTPException(409, _MISMATCH)
    operator = await character_operator(db, session, observer) or str(session.host_user_id or session.user_id)
    settle_enemy_area_hazard(combat, window, frame, result, hazard)
    context = pending if enemy_ready else {**parent['context'], 'pending': pending, 'cast_state': cast}
    resumed = await continue_ray_frame(db, session=session, combat=combat, character=observer, req=req,
        effect={**hazard['reaction_effect'], 'area_push_child': True}, frame=parent, context=context,
        pending=pending, origin=frame['source'], user_id=operator)
    response = await finish_ready_area_movement(db, session=session, combat=combat, ready=ready,
        pending=pending, req=req, user_id=operator, response=resumed)
    return {**hazard, **response, 'reaction_effect': hazard['reaction_effect'],
        'target_state': hazard['target_state'], 'target_new_hp': hazard['target_new_hp']}
