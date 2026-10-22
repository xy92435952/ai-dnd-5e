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
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_move_continuation_service import public_move_state
    state = get_turn_state(combat, character.id)
    prompt, frame = state.get(PROMPT) or {}, deepcopy(state.get(FRAME) or {})
    context = frame.get('context') or {}
    target_id = context.get('target_id')
    positions = combat.entity_positions or {}
    if (not prompt or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.reaction_type not in {'opportunity_attack', 'decline'}
            or req.target_id not in {None, target_id}
            or context.get('turn_token') != turn_token(combat)
            or context.get('actor_position') != positions.get(str(character.id))
            or context.get('old_position') != positions.get(target_id)
            or not movement_frame(combat, target_id, context.get('movement_depth', 0))):
        raise HTTPException(409, '这次借机攻击机会已经改变，请刷新。')
    accepted = req.reaction_type == 'opportunity_attack'
    if accepted:
        target = next((enemy for enemy in (session.game_state or {}).get('enemies', []) if str(enemy['id']) == target_id), None)
        moving_state = dict(get_turn_state(combat, target_id))
        order = combat.turn_order or []
        if order and str(order[combat.current_turn_index or 0].get('character_id')) != str(target_id):
            moving_state.pop('disengaged', None)
            moving_state.pop('mobile_opportunity_safe_targets', None)
        from services.combat_ai_movement_service import actor_ignores_opportunity_attacks
        available = target is not None and not moving_state.get('disengaged') and not actor_ignores_opportunity_attacks(target)
        if available:
            available = await eligible_character_opportunity(db, session, combat, character, target,
                context['old_position'], context['new_position'], positions, moving_state) is not None
        if not available:
            raise HTTPException(409, '当前无法发动借机攻击，可以忽略这次机会。')
        from services.combat_reaction_attack_maneuver_service import validate_launch_maneuver
        validate_launch_maneuver(character, combat, target_id, req.attack_maneuver)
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
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    return result  # The movement parent resumes the attack and commits the choice atomically.
