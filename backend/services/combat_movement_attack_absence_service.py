"""Close one saved movement attack without replaying its roll or paid costs."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


def cancel_absent_movement_attack(combat, *, actor_id, target_id, owner_id, source,
        depth=None, rolled=False, attack_roll=None):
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
    if attack_roll:
        result['attack_result'] = deepcopy(attack_roll)
    if result.get('attack_result'):
        result['attack_result'].update(hit=False, cancelled=True)
    state = get_turn_state(combat, actor_id)
    for key in ('pending_movement_attack', 'movement_attack_continuation', 'pending_movement_maneuver',
            'pending_ready_trigger', 'ready_trigger_decision'):
        state.pop(key, None)
    if source == 'opportunity':
        state.pop('opportunity_trigger_decision', None)
        state.pop('pending_opportunity_trigger', None)
    if source == 'ready' and rolled:
        state.pop('ready_action', None)
        state['ready_action_resolved'] = {'action_type': 'attack', 'target_id': str(target_id),
            'hit': False, 'damage': 0, 'cancelled': True, 'awaiting_damage': False}
    save_turn_state(combat, actor_id, state)
    from services.combat_move_continuation_service import public_move_state
    result['turn_state'] = public_move_state(state)
    save_movement_frame(combat, owner_id, frame)
    return deepcopy(result)


async def movement_attack_absence(db, session, actor, frame):
    from services.combat_banishment_service import is_banished
    from services.combat_incoming_attack_service import incoming_damage_source
    target = await incoming_damage_source(db, session, (frame.get('context') or {}).get('target_id'))
    return is_banished(actor), is_banished(target)


async def cancel_absent_movement_choice(db, *, session, combat, character, req):
    """Validate the saved choice before cancelling; never spend or roll it."""
    from models import GameLog
    from services.combat_death_save_service import turn_token
    from services.combat_movement_precision_service import FRAME, PROMPT
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_move_continuation_service import public_move_state
    state = get_turn_state(combat, character.id)
    frame, prompt = state.get(FRAME) or {}, state.get(PROMPT) or {}
    source_absent, target_absent = await movement_attack_absence(db, session, character, frame)
    if not (source_absent or target_absent):
        return None
    context = frame.get('context') or {}
    stage = frame.get('maneuver_stage')
    positions = combat.entity_positions or {}
    position_changed = False
    for field, identity, absent in (('actor_position', str(character.id), source_absent),
            ('target_position', str(context.get('target_id')), target_absent)):
        # Older GWF frames kept their original positions only in attack context.
        saved = frame.get(field, (context.get('positions') or {}).get(identity))
        live = positions.get(identity)
        position_changed |= saved != live and not (absent and live is None)
    if (not prompt or frame.get('source') not in {'ready', 'opportunity'}
            or stage not in {None, 'hit', 'gwf'} or req.combat_id != str(combat.id)
            or req.pending_spell_id or req.attack_maneuver is not None
            or req.pending_reaction_id != prompt.get('pending_reaction_id')
            or req.pending_reaction_id != frame.get('pending_reaction_id')
            or frame.get('turn_token') != turn_token(combat) or position_changed
            or not movement_frame(combat, frame.get('movement_owner_id'), frame.get('movement_depth', 0))):
        raise HTTPException(409, '原准备／借机攻击的选择已经改变，请刷新。')
    declining = req.reaction_type == 'decline' and req.target_id in {None, context.get('target_id')}
    if stage == 'hit':
        valid = any(option.get('type') == req.reaction_type and option.get('target_id') == req.target_id
            and option.get('maneuver_item_key') == req.maneuver_item_key
            and option.get('maneuver_distance_ft') == req.maneuver_distance_ft for option in prompt.get('options', []))
        valid = (valid or declining) and not (frame.get('hit_pending') or {}).get('maneuver')
        valid &= req.gwf_dice is None
    else:
        valid = req.target_id in {None, context.get('target_id')} and req.maneuver_item_key is None and req.maneuver_distance_ft is None
        if stage == 'gwf':
            from services.combat_weapon_dice_choice_service import selected_dice
            selected_dice(frame['rolled_attack']['damage_roll'], req)
        else:
            valid &= req.reaction_type in {'precision_attack', 'decline'} and req.gwf_dice is None
    if not valid:
        raise HTTPException(409, '所选战技、目标或骰子不属于原攻击。')
    result = cancel_absent_movement_attack(combat, actor_id=str(character.id), target_id=context['target_id'],
        owner_id=frame['movement_owner_id'], source=frame['source'], depth=frame.get('movement_depth', 0),
        rolled=True, attack_roll=frame['attack_roll'])
    effect = {'cancelled': True, 'cancellation_reason': 'participant_absent',
        'target_id': context['target_id'], 'attack_result': result['attack_result']}
    if frame.get('rolled_attack'):
        effect['original_damage_roll'] = deepcopy(frame['rolled_attack'].get('damage_roll'))
    response = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'narration': result['narration'],
        'reaction_effect': effect, 'dice_result': {'type': 'movement_attack_cancelled', **effect},
        'turn_state': public_move_state(get_turn_state(combat, character.id))}
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=result['narration'], dice_result=response['dice_result']))
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    return response  # The movement parent commits all changes and receipts together.
