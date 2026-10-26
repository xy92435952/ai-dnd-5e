"""Close one saved movement attack without replaying its roll or paid costs."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


def cancel_absent_movement_attack(combat, *, actor_id, target_id, owner_id, source,
        depth=None, rolled=False):
    frame = movement_frame(combat, owner_id, depth)
    entries = ((frame or {}).get('ready_actions') if source == 'ready'
        else [(entry.get('result') or {}) for entry in (frame or {}).get('opportunities', [])]) or []
    result = next((entry for entry in reversed(entries) if entry.get('awaiting_attack')
        and str(entry.get('actor_id')) == str(actor_id) and str(entry.get('target_id')) == str(target_id)), None)
    if result is None:
        raise HTTPException(409, '原移动攻击的等待记录已经改变，请刷新。')
    result.update(awaiting_attack=False, awaiting_damage=False, cancelled=True, damage=0,
        cancellation_reason='participant_absent', narration='攻击者或目标已离场，本次攻击取消。')
    result.pop('reaction_prompt', None)
    if result.get('attack_result'):
        result['attack_result'].update(hit=False, cancelled=True)
    state = get_turn_state(combat, actor_id)
    for key in ('pending_movement_attack', 'movement_attack_continuation', 'pending_movement_maneuver',
            'pending_ready_trigger', 'ready_trigger_decision'):
        state.pop(key, None)
    if source == 'ready' and rolled:
        state.pop('ready_action', None)
        state['ready_action_resolved'] = {'action_type': 'attack', 'target_id': str(target_id),
            'hit': False, 'damage': 0, 'cancelled': True, 'awaiting_damage': False}
    save_turn_state(combat, actor_id, state)
    from services.combat_move_continuation_service import public_move_state
    result['turn_state'] = public_move_state(state)
    save_movement_frame(combat, owner_id, frame)
    return deepcopy(result)
