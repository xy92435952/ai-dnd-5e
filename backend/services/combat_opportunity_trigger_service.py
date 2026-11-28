"""Voluntary human opportunity attacks, owned by the original movement transaction."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.character_control_service import is_ai_controlled
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

PROMPT = 'pending_opportunity_trigger'
FRAME = 'opportunity_trigger_decision'
AI_ORIGIN = 'opportunity_ai_origin'


def ordinary_enemy_opportunity_offer(session, combat, owner_id, prompt):
    """Identify the live choice at an ordinary NPC route's unentered edge."""
    from services.combat_movement_frame_service import movement_frame

    owner_id = str(owner_id)
    if (prompt.get('trigger') != 'opportunity_attack_offer' or prompt.get('movement_owner_id') != owner_id
            or prompt.get('target_id') != owner_id or prompt.get('combat_id') != str(combat.id)):
        return False
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (not 0 <= index < len(order) or str(order[index].get('character_id')) != owner_id
            or not order[index].get('is_enemy') or not any(str(enemy.get('id')) == owner_id
                for enemy in (session.game_state or {}).get('enemies', []))):
        return False
    frame = movement_frame(combat, owner_id, 0) or {}
    move = frame.get('request') or {}
    ai_move = (get_turn_state(combat, owner_id).get('ai_attack_continuation') or {}).get('movement') or {}
    if (frame.get('kind') is not None or frame.get('phase') != 'opportunity'
            or frame.get('turn_token') != turn_token(combat) or not frame.get('route')
            or not ai_move.get('request_id') or ai_move.get('completed')
            or move.get('request_id') != ai_move['request_id'] or move.get('entity_id') != owner_id
            or move.get('combat_id') != str(combat.id) or move.get('expected_turn_token') != frame['turn_token']):
        return False
    positions = combat.entity_positions or {}
    reactor_id = prompt.get('reactor_character_id')
    state = get_turn_state(combat, reactor_id)
    pending, trigger = state.get(PROMPT) or {}, state.get(FRAME) or {}
    context = trigger.get('context') or {}
    identity = prompt.get('pending_reaction_id')
    return bool(identity and pending.get('pending_reaction_id') == identity
        and trigger.get('pending_reaction_id') == identity and not trigger.get('decision')
        and context.get('turn_token') == frame['turn_token'] and not context.get('movement_depth')
        and context.get('target_id') == owner_id and context.get('actor_position') == positions.get(reactor_id)
        and context.get('old_position') == frame.get('origin') == positions.get(owner_id))


def require_opportunity_move_receipt(session, combat, owner_id, frame, prompt):
    from api.combat.schemas import MoveRequest
    from services.combat_command_service import combat_receipt, combat_command_fingerprint
    from services.combat_evasive_service import move_command_payload

    move = MoveRequest(**frame['request'])
    receipt = combat_receipt(session, f'move:{move.request_id}')
    if (not receipt or not receipt.response or receipt.combat_id != str(combat.id)
            or receipt.actor_character_id != str(owner_id) or not receipt.response.get('pending_movement')
            or receipt.fingerprint != combat_command_fingerprint(move_command_payload(move))
            or (receipt.response.get('reaction_prompt') or {}).get('pending_reaction_id') != prompt.get('pending_reaction_id')):
        raise HTTPException(409, '借机攻击的原移动回执已改变，请刷新。')
    return receipt


def require_opportunity_opening_receipts(session, combat, owner_id, frame, prompt):
    from services.combat_command_service import combat_receipt, combat_command_fingerprint
    from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin

    if not ordinary_enemy_opportunity_offer(session, combat, owner_id, prompt):
        raise HTTPException(409, '借机攻击的原移动机会已改变，请刷新。')
    movement = require_opportunity_move_receipt(session, combat, owner_id, frame, prompt)
    origin = opportunity_ai_origin(combat, owner_id)
    marker = frame.get(AI_ORIGIN) or {}
    receipt = combat_receipt(session, origin['key'])
    if (marker.get('key') != origin['key'] or not receipt or not receipt.response
            or receipt.combat_id != str(combat.id) or receipt.actor_character_id != str(owner_id)
            or receipt.fingerprint != combat_command_fingerprint(origin['payload'])
            or (receipt.response.get('reaction_prompt') or {}).get('pending_reaction_id') != marker.get('prompt_id')):
        raise HTTPException(409, '借机攻击的原AI回合回执已改变，请刷新。')
    return receipt, movement


def clear_opportunity_trigger(combat, actor_id):
    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    state.pop(PROMPT, None)
    save_turn_state(combat, actor_id, state)


def clear_completed_opportunity_triggers(combat, owner_id):
    from services.combat_move_continuation_service import movement_waiting_prompt
    if movement_waiting_prompt(combat.turn_states or {}, str(owner_id)):
        return
    for actor_id, state in list((combat.turn_states or {}).items()):
        frame = state.get(FRAME) or {}
        if (frame.get('context') or {}).get('target_id') == str(owner_id) and not state.get(PROMPT):
            clear_opportunity_trigger(combat, actor_id)


def offer_opportunity_trigger(session, combat, actor, target, old_pos, new_pos, *, movement_depth=0):
    state = get_turn_state(combat, actor.id)
    frame = deepcopy(state.get(FRAME) or {})
    context = {'turn_token': turn_token(combat), 'target_id': str(target['id']), 'movement_depth': movement_depth,
        'actor_position': deepcopy((combat.entity_positions or {}).get(str(actor.id))),
        'old_position': deepcopy(old_pos), 'new_position': deepcopy(new_pos)}
    saved_context = frame.get('context') or {}
    if frame and {**saved_context, 'movement_depth': saved_context.get('movement_depth', 0)} != context:
        if state.get(PROMPT):
            raise HTTPException(409, '借机攻击的触发位置或回合已经改变，请刷新。')
        clear_opportunity_trigger(combat, actor.id)
        state, frame = get_turn_state(combat, actor.id), {}
    if frame.get('decision') == 'decline':
        return False, None  # A different attacker may have paused this same step.
    if frame.get('decision') == 'opportunity_attack':
        return True, None
    if not frame and is_ai_controlled(session, actor):
        return True, None
    prompt = state.get(PROMPT)
    if not prompt:
        identity = f'opportunity-trigger:{uuid4()}'
        prompt = {'pending_reaction_id': identity, 'combat_id': str(combat.id),
            'reactor_character_id': str(actor.id), 'reactor_name': actor.name,
            'target_id': str(target['id']), 'target_name': target['name'],
            'movement_owner_id': str(target['id']), 'trigger': 'opportunity_attack_offer',
            'resolution_stage': 'before_attack', 'can_react': True,
            'context': f"{target['name']}即将离开你的近战触及。是否发动借机攻击，或保留反应？",
            'options': []}
        from services.combat_reaction_attack_maneuver_service import project_launch_options
        project_launch_options(actor, combat, prompt)
        state[PROMPT] = prompt
        state[FRAME] = {'context': context, 'pending_reaction_id': identity}
        save_turn_state(combat, actor.id, state)
    return False, {'attacker': actor.name, 'target': target['name'], 'reaction_prompt': deepcopy(prompt),
        'result': {'actor_id': str(actor.id), 'target_id': str(target['id']), 'awaiting_attack': True,
            'reaction_used': False, 'damage': 0,
            'narration': f"{actor.name}可以借机攻击{target['name']}，等待选择；尚未掷骰或消耗反应。"}}


async def resolve_opportunity_trigger(db, *, session, combat, character, req):
    from services.combat_movement_frame_service import movement_frame
    from services.combat_opportunity_attack_service import eligible_character_opportunity
    from services.combat_confusion_opportunity_service import KIND as CONFUSION_OPPORTUNITY
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_move_continuation_service import public_move_state
    state = get_turn_state(combat, character.id)
    prompt, frame = state.get(PROMPT) or {}, deepcopy(state.get(FRAME) or {})
    context = frame.get('context') or {}
    target_id = context.get('target_id')
    positions = combat.entity_positions or {}
    move_frame = movement_frame(combat, target_id, context.get('movement_depth', 0))
    if (not prompt or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.reaction_type not in {'opportunity_attack', 'decline'}
            or req.target_id not in {None, target_id}
            or context.get('turn_token') != turn_token(combat)
            or context.get('actor_position') != positions.get(str(character.id))
            or context.get('old_position') != positions.get(target_id)
            or not move_frame):
        raise HTTPException(409, '这次借机攻击机会已经改变，请刷新。')
    accepted = req.reaction_type == 'opportunity_attack'
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    if accepted:
        if move_frame.get(AI_ORIGIN):
            require_opportunity_opening_receipts(session, combat, target_id, move_frame, prompt)
        target = next((enemy for enemy in (session.game_state or {}).get('enemies', []) if str(enemy['id']) == target_id), None)
        moving_state = dict(get_turn_state(combat, target_id))
        order = combat.turn_order or []
        if order and str(order[combat.current_turn_index or 0].get('character_id')) != str(target_id):
            moving_state.pop('disengaged', None)
            moving_state.pop('mobile_opportunity_safe_targets', None)
        available = target is not None
        if available:
            available = await eligible_character_opportunity(db, session, combat, character, target,
                context['old_position'], context['new_position'], positions, moving_state,
                include_elevation=move_frame.get('kind') == CONFUSION_OPPORTUNITY) is not None
        if not available:
            raise HTTPException(409, '当前无法发动借机攻击，可以忽略这次机会。')
        from services.combat_reaction_attack_maneuver_service import validate_launch_maneuver
        validate_launch_maneuver(character, combat, target_id, req.attack_maneuver)
        frame['reaction_origin'] = {'key': key, 'actor_id': str(character.id), 'payload': payload}
    frame['decision'] = req.reaction_type
    frame['attack_maneuver'] = req.attack_maneuver
    state[FRAME] = frame
    state.pop(PROMPT)
    save_turn_state(combat, character.id, state)
    narration = (f'{character.name}决定发动借机攻击。' if accepted else f'{character.name}忽略这次借机机会，保留反应。')
    effect = {'type': 'opportunity_trigger', 'accepted': accepted, 'target_id': target_id,
        'attack_maneuver': req.attack_maneuver}
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'narration': narration,
        'dice_result': effect, 'reaction_effect': effect, 'turn_state': public_move_state(state)}
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=effect))
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(character.id),
        payload=payload, response=result)
    return result  # The movement parent resumes the attack and commits the choice atomically.
