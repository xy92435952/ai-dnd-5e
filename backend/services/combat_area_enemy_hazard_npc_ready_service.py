"""Resume a saved NPC's paid Ready Thunderwave through its actual triggering move."""
from fastapi import HTTPException

from api.combat.schemas import MoveRequest
from services.combat_command_service import combat_receipt, replay_combat_response
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import move_command_payload
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state


_MISMATCH = '敌方旧准备雷鸣波的原施法或触发移动已改变，请刷新。'


def _held_spell_matches(state, ready):
    held = state.get('ready_action') or {}
    return (not state.get('reaction_used') and held == {
        key: value for key, value in ready.items() if key not in {'_movement_owner_id', '_movement_depth'}
    })


def _move_origin(session, combat, ready):
    owner = ready.get('_movement_owner_id')
    frame = movement_frame(combat, owner, 0) or {}
    entries = frame.get('ready_actions') or []
    if (frame.get('kind') is not None or frame.get('phase') != 'ready' or not frame.get('route')
            or frame.get('turn_token') != turn_token(combat)
            or not entries or entries[-1].get('actor_id') != ready.get('actor_id')
            or not entries[-1].get('actor_is_enemy') or not entries[-1].get('awaiting_damage')):
        return None
    try:
        req = MoveRequest.model_validate(frame.get('request'))
    except ValueError:
        return None
    if (not req.request_id or req.entity_id != owner or req.combat_id != str(combat.id)
            or req.expected_turn_token != frame['turn_token'] or frame['request'] != req.model_dump()):
        return None
    record = combat_receipt(session, f'move:{req.request_id}')
    if (not record or record.combat_id != str(combat.id) or record.actor_character_id != owner
            or not record.response or record.response.get('entity_id') != owner
            or not record.response.get('pending_movement')):
        return None
    return frame, replay_combat_response(record, move_command_payload(req))


def supports_npc_ready_area_hazard(session, combat, pending, cast_state, continuation):
    """Accept the old paid save identity on an actual ordinary move, or its continuation."""
    from services.ready_enemy_weapon_shield_service import matches_ready_movement

    origin = cast_state.get('origin') or {}
    ready = origin.get('ready_action') or {}
    owner, caster_id = ready.get('_movement_owner_id'), continuation.get('caster_id')
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (not session.combat_active or continuation.get('family') != 'area_ready_ai'
            or continuation.get('movement_depth') != 1 or origin.get('source') != 'ready_spell'
            or not owner or ready.get('target_id') != owner or ready.get('_movement_depth') != 0
            or not caster_id or ready.get('actor_id') != caster_id
            or caster_id == continuation.get('movement_owner_id')
            or ready.get('slot_already_consumed') is not True
            or ready.get('area_spell_policy') != 1 or pending.get('ready_cast') != ready
            or not ready.get('area_cast_snapshot') or pending.get('area_cast_snapshot') != ready['area_cast_snapshot']
            or (pending.get('area_plan') or {}).get('kind') != 'thunderwave'
            or (pending.get('spell_data') or {}).get('name_en') != 'Thunderwave'
            or not 0 <= index < len(order) or order[index].get('is_enemy')
            or str(order[index].get('character_id')) != owner
            or not any(row.get('is_enemy') and str(row.get('character_id')) == caster_id for row in order)):
        return False
    state = get_turn_state(combat, caster_id)
    if state.get('action_used') is not True:
        return False
    if matches_ready_movement(combat, owner, 0, ordinary=True) and _held_spell_matches(state, ready):
        return True
    return bool(state.get('reaction_used') and not state.get('ready_action') and _move_origin(session, combat, ready))


def require_npc_ready_area_origin(session, combat, window, frame, parent):
    """Reject altered movement receipts before the observer can spend a resource."""
    from services.combat_area_push_continuation_service import area_push_origin
    from services.enemy_shield_counterspell_service import _enemy
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    ready = parent.get('ready_action') or {}
    pending, cast = frame['pending'], frame['cast_state']
    feather_fall = window.cast_state.get('parent_kind') == 'area_push_feather_fall'
    displaced_id = window.cast_state['movement_owner_id'] if feather_fall else window.caster_id
    continuation = area_push_origin(combat, pending, cast, displaced_id)
    state = get_turn_state(combat, frame['source']['caster_id'])
    if (not state.get('reaction_used') or state.get('ready_action')
            or parent.get('engine') != 'enemy' or parent.get('combat_id') != str(combat.id)
            or parent.get('turn_token') != window.turn_token
            or parent.get('pending_reaction_id') != window.reaction_id
            or ready != cast['origin'].get('ready_action')
            or not supports_npc_ready_area_hazard(session, combat, pending, cast, continuation)):
        raise HTTPException(409, _MISMATCH)
    move = _move_origin(session, combat, ready)
    if move is None:
        raise HTTPException(409, _MISMATCH)
    outer, response = move
    prompt = response.get('reaction_prompt') or {}
    if feather_fall:
        target_id = prompt.get('movement_owner_id') if prompt.get('area_push_feather_fall_counterspell') else None
    else:
        target_id = prompt.get('hazard_target_id')
    caster = _enemy(session, frame['source']['caster_id'])
    if (prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id
            or target_id != displaced_id
            or caster is None):
        raise HTTPException(409, _MISMATCH)
    if (feather_fall and window.caster_id != displaced_id and 'slots_remaining' in ready
            and (caster.get('spell_slots') or {}).get(ready.get('slot_key')) != ready['slots_remaining']):
        raise HTTPException(409, _MISMATCH)
    _require_movement_receipts(session, str(combat.id), [
        *outer.get('child_receipts', []), *outer.get('protection_receipts', []),
        *outer.get('bound_parent_receipts', []),
    ])
    return response
