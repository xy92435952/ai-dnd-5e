"""Pre-roll Protection owned by an interrupted ordinary move."""
from copy import deepcopy

from models import Character, GameLog
from services.combat_death_save_service import turn_token
from services.combat_protection_service import offer_protection
from services.combat_turn_state_service import get_turn_state, save_turn_state

FRAME = 'pending_movement_attack'


class MovementProtectionPending(Exception):
    def __init__(self, result):
        self.result = result
        super().__init__('Movement attack awaits Protection')


async def prepare_movement_protection(db, session, combat, attacker, target, *, source, movement_owner_id=None):
    """Return a prompt or the decided effect, without spending the attacker's reaction."""
    actor_id = str(attacker.get('id') if isinstance(attacker, dict) else attacker.id)
    state = get_turn_state(combat, actor_id)
    frame = deepcopy(state.get(FRAME) or {})
    if frame and (frame['target_id'] != str(target.id) or frame['source'] != source
            or frame['turn_token'] != turn_token(combat)
            or (frame.get('protection') or {}).get('movement_owner_id', str(target.id)) != str(movement_owner_id or target.id)):
        from fastapi import HTTPException
        raise HTTPException(409, '护卫所属的移动攻击已经改变，请刷新。')
    context = frame.get('protection') or {'parent_kind': 'movement', 'attack_index': 0,
        'movement_owner_id': str(movement_owner_id or target.id)}
    prompt = await offer_protection(db, session, combat, attacker, target, context)
    state = get_turn_state(combat, actor_id)
    if prompt:
        state[FRAME] = {'target_id': str(target.id), 'source': source,
            'turn_token': turn_token(combat), 'protection': context}
    else:
        state.pop(FRAME, None)
    save_turn_state(combat, actor_id, state)
    return prompt, context.get('effect')


def attach_protection(attack, effect):
    if effect:
        attack['protection'] = deepcopy(effect)
        attack['disadvantage_sources'] = list(dict.fromkeys([
            *(attack.get('disadvantage_sources') or []), 'protection fighting style']))


def protection_wait_result(attacker, target, prompt, *, source):
    enemy = isinstance(attacker, dict)
    actor_id, actor_name = (str(attacker['id']), attacker['name']) if enemy else (str(attacker.id), attacker.name)
    return {'type': 'ready_action' if source == 'ready' else 'opportunity', 'action_type': 'attack',
        'actor_id': actor_id, 'actor_name': actor_name, 'actor_is_enemy': enemy,
        'target_id': str(target.id), 'target_name': target.name, 'target_is_enemy': False,
        'resolution': 'before_attack', 'awaiting_attack': True, 'applied': False,
        'narration': f'{actor_name} 即将发动{"准备" if source == "ready" else "借机"}攻击，等待护卫选择，尚未掷骰。',
        'reaction_prompt': prompt}


async def ready_character_protection(db, session, combat, attacker, target, *, movement_owner_id=None):
    if target.is_enemy:
        return None
    character = await db.get(Character, target.id)
    prompt, effect = await prepare_movement_protection(db, session, combat, attacker, character,
        source='ready', movement_owner_id=movement_owner_id)
    if prompt:
        raise MovementProtectionPending(protection_wait_result(attacker, character, prompt, source='ready'))
    return effect


def clear_unavailable_movement_attacks(db, session, combat, owner_id, *, source):
    """A legacy edit can invalidate a saved trigger; never leave its move locked."""
    if source == 'opportunity':
        from services.combat_opportunity_trigger_service import clear_completed_opportunity_triggers
        clear_completed_opportunity_triggers(combat, owner_id)
    for actor_id, stored in list((combat.turn_states or {}).items()):
        frame = stored.get(FRAME) or {}
        if ((frame.get('protection') or {}).get('movement_owner_id', frame.get('target_id')) == str(owner_id) and frame.get('source') == source
                and (frame.get('protection') or {}).get('resolved')):
            state = get_turn_state(combat, actor_id)
            state.pop(FRAME, None)
            save_turn_state(combat, actor_id, state)
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content='原移动攻击已无法发动，继续处理剩余移动。',
                dice_result={'type': 'movement_attack_cancelled', 'actor_id': actor_id, 'target_id': owner_id,
                    'source': source, 'reason': 'trigger_unavailable', 'attack_rolled': False}))
