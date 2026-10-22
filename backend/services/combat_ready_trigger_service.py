"""A human may ignore one Ready trigger while keeping the held action and reaction."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.character_control_service import is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

PROMPT = 'pending_ready_trigger'
FRAME = 'ready_trigger_decision'


class ReadyTriggerPending(Exception):
    def __init__(self, result):
        self.result = result
        super().__init__('Ready trigger choice')


def clear_ready_trigger(combat, actor_id):
    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    state.pop(PROMPT, None)
    save_turn_state(combat, actor_id, state)


async def ready_attack_before_roll(db, session, combat, actor, target, ready, old_pos):
    """Runs after weapon validation, before Protection, spending or either roll."""
    state = get_turn_state(combat, actor.id)
    frame = deepcopy(state.get(FRAME) or {})
    context = {'turn_token': turn_token(combat), 'ready': deepcopy(ready),
        'actor_position': deepcopy((combat.entity_positions or {}).get(str(actor.id))),
        'target_position': deepcopy((combat.entity_positions or {}).get(str(target.id))),
        'old_position': deepcopy(old_pos)}
    if frame and frame['context'] != context:
        if state.get(PROMPT):
            raise HTTPException(409, '准备攻击的触发位置或条件已经改变，请刷新。')
        clear_ready_trigger(combat, actor.id)
        frame = {}
    if frame.get('decision') == 'decline':
        result = None
        if not frame.get('reported'):
            frame['reported'] = True
            state = get_turn_state(combat, actor.id)
            state[FRAME] = frame
            save_turn_state(combat, actor.id, state)
            result = {'type': 'ready_action', 'action_type': 'attack', 'applied': False,
                'actor_id': str(actor.id), 'actor_name': actor.name, 'target_id': str(target.id),
                'target_name': target.name, 'reason': 'declined_trigger', 'reaction_used': False,
                'narration': f'{actor.name}放弃这次准备攻击机会，保留准备动作与反应。'}
        raise ReadyTriggerPending(result)
    if frame.get('decision') != 'ready_attack' and not is_ai_controlled(session, actor):
        prompt = state.get(PROMPT)
        if not prompt:
            identity = f'ready-trigger:{uuid4()}'
            prompt = {'pending_reaction_id': identity, 'combat_id': str(combat.id),
                'reactor_character_id': str(actor.id), 'reactor_name': actor.name,
                'target_id': str(target.id), 'target_name': target.name,
                'movement_owner_id': ready['_movement_owner_id'], 'trigger': 'readied_attack',
                'resolution_stage': 'before_attack', 'can_react': True,
                'context': f'{target.name}的移动满足准备条件。发动攻击，或保留反应等待下一次机会？',
                'options': [{'type': 'ready_attack', 'label': '发动准备攻击', 'character_id': str(actor.id),
                    'target_id': str(target.id), 'cost': '消耗反应；按已准备的攻击方式结算'}]}
            state[PROMPT] = prompt
            state[FRAME] = {'context': context, 'pending_reaction_id': identity}
            save_turn_state(combat, actor.id, state)
        raise ReadyTriggerPending({'type': 'ready_action', 'action_type': 'attack', 'applied': False,
            'actor_id': str(actor.id), 'actor_name': actor.name, 'target_id': str(target.id),
            'target_name': target.name, 'target_is_enemy': target.is_enemy,
            'resolution': 'before_attack', 'awaiting_attack': True, 'reaction_prompt': deepcopy(prompt),
            'narration': f'{actor.name}的准备攻击条件满足，等待选择；尚未消耗反应或掷骰。'})
    from services.combat_movement_protection_service import ready_character_protection
    return await ready_character_protection(db, session, combat, actor, target,
        movement_owner_id=ready['_movement_owner_id'])


async def resolve_ready_trigger(db, *, session, combat, character, req):
    from services.combat_movement_frame_service import movement_frame
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_move_continuation_service import public_move_state
    state = get_turn_state(combat, character.id)
    prompt, frame = state.get(PROMPT) or {}, deepcopy(state.get(FRAME) or {})
    context = frame.get('context') or {}
    ready = context.get('ready') or {}
    if (prompt.get('pending_reaction_id') != req.pending_reaction_id or not prompt
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.reaction_type not in {'ready_attack', 'decline'}
            or req.target_id not in {None, ready.get('target_id')}
            or context.get('turn_token') != turn_token(combat)
            or context.get('actor_position') != (combat.entity_positions or {}).get(str(character.id))
            or context.get('target_position') != (combat.entity_positions or {}).get(str(ready.get('target_id')))
            or not movement_frame(combat, ready.get('_movement_owner_id'), ready.get('_movement_depth', 0))):
        raise HTTPException(409, '这次准备攻击机会已经改变，请刷新。')
    if req.reaction_type == 'ready_attack':
        held = {key: value for key, value in ready.items() if not key.startswith('_')}
        if not can_take_reaction(character) or state.get('reaction_used') or state.get('ready_action') != held:
            raise HTTPException(409, '当前无法发动准备攻击，可以放弃这次机会。')
    frame['decision'] = req.reaction_type
    state[FRAME] = frame
    state.pop(PROMPT)
    save_turn_state(combat, character.id, state)
    narration = (f'{character.name}决定发动准备攻击。' if req.reaction_type == 'ready_attack'
        else f'{character.name}放弃这次机会，保留反应。')
    effect = {'type': 'ready_trigger', 'accepted': req.reaction_type == 'ready_attack',
        'target_id': ready['target_id']}
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'narration': narration, 'dice_result': effect, 'reaction_effect': effect,
        'turn_state': public_move_state(state)}
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=effect))
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    return result  # The movement parent owns continuation, receipts and the atomic commit.
