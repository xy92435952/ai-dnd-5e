"""A paid Riposte or commanded attack keeps its original weapon dice and parent."""
from copy import deepcopy
import re

from fastapi import HTTPException

from models import GameLog
from services.character_control_service import is_ai_controlled
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_weapon_dice_choice_service import KEY, make_prompt, choose_dice
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

FRAMES = {'riposte': 'pending_riposte_resolution', 'commanders': 'pending_commanders_resolution'}


class ReactionWeaponDicePending(Exception):
    def __init__(self, prompt):
        self.prompt = prompt
        super().__init__('reaction weapon dice choice')


async def offer_reaction_weapon_dice(session, combat, actor, context, attack, *, kind, frame, req):
    profile = context['attack_attacker_derived'].get('_weapon_profile') or {}
    if is_ai_controlled(session, actor) or not profile.get('great_weapon_fighting') or not attack.attack_roll.get('hit'):
        return
    sides = int(re.search(r'd(\d+)', profile['base_dice']).group(1))
    prompt = make_prompt(combat, actor, context['target_id'], attack.damage_roll, sides)
    if not prompt:
        return
    owner = frame['source_id'] if kind == 'commanders' else str(actor.id)
    prompt.update(weapon_dice_parent=kind, weapon_dice_owner_id=owner)
    pending = frame.get('pending') or {}
    prompt.update({key: pending[key] for key in ('movement_owner_id', 'commanders_owner_id', 'active_miss_owner_id') if pending.get(key)})
    frame.update(phase='weapon_dice', target_id=context['target_id'], target_is_enemy=context['target_is_enemy'],
        weapon_dice={'context': deepcopy(context), 'attack': deepcopy(vars(attack)),
            'pending_reaction_id': prompt['pending_reaction_id']})
    if kind == 'commanders':
        frame.update(attack_request=req.model_dump(), reaction_key=f'reaction:{req.pending_reaction_id}',
            reaction_payload=reaction_command_payload(req))
    frame.setdefault('receipts', [])
    state = get_turn_state(combat, owner)
    state[FRAMES[kind]] = deepcopy(frame)
    save_turn_state(combat, owner, state)
    state = get_turn_state(combat, actor.id)
    state[KEY] = prompt
    save_turn_state(combat, actor.id, state)
    raise ReactionWeaponDicePending(prompt)


async def pause_reaction_weapon_dice(db, session, combat, actor, req, prompt, *, remember_parent=None):
    from services.combat_move_continuation_service import public_move_state
    narration = f'{actor.name}已掷出反应攻击的武器伤害，等待巨武器逐骰选择；原反应已支付，尚未扣除目标生命。'
    result = {'action': 'reaction', 'actor_id': str(actor.id), 'reaction_type': req.reaction_type,
        'reaction_resolved': True, 'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'pending_reaction_id': req.pending_reaction_id, 'pending_save': True, 'awaiting_attack': True,
        'reaction_prompt': prompt, 'narration': narration, 'turn_state': public_move_state(get_turn_state(combat, actor.id)),
        'class_resources': dict(actor.class_resources or {}), 'combat_over': False, 'outcome': None,
        'reaction_effect': {'type': 'reaction', 'reaction_type': req.reaction_type, 'target_id': prompt['target_id'],
            'attack_rolled': True, 'awaiting_attack': True, 'damage': None, 'resolution': 'weapon_dice'}}
    result['dice_result'] = deepcopy(result['reaction_effect'])
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(actor.id), payload=reaction_command_payload(req), response=result)
    if remember_parent:
        remember_parent(result)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=result['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(actor.id),
        reaction_type=req.reaction_type, narration=narration, reaction_prompt=prompt, pending_save=True), db=db)
    return result


async def resolve_reaction_weapon_dice(db, session, combat, actor, req):
    state = get_turn_state(combat, actor.id)
    prompt = state.get(KEY) or {}
    kind, owner = prompt.get('weapon_dice_parent'), prompt.get('weapon_dice_owner_id')
    frame = deepcopy(get_turn_state(combat, owner).get(FRAMES.get(kind)))
    if (not frame or frame.get('phase') != 'weapon_dice' or frame.get('turn_token') != turn_token(combat)
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.pending_reaction_id != prompt.get('pending_reaction_id')
            or req.pending_reaction_id != frame['weapon_dice']['pending_reaction_id']
            or str(actor.id) != (frame.get('actor_id') if kind == 'commanders' else (frame.get('request') or {}).get('character_id'))
            or frame.get('target_id') != prompt.get('target_id')
            or req.target_id not in {None, prompt['target_id']}):
        raise HTTPException(409, '原反应攻击的武器骰选择已变化，请刷新。')
    saved = frame['weapon_dice']
    attack = saved['attack']
    from services.combat_reaction_attack_absence_service import reaction_attack_absence, require_saved_reaction_positions
    absence = await reaction_attack_absence(db, session, actor, prompt['target_id'])
    if any(absence):
        from services.combat_weapon_dice_choice_service import selected_dice
        selected_dice(attack['damage_roll'], req)
        require_saved_reaction_positions(combat, actor.id, prompt['target_id'], saved['context'], absence)
        updated = deepcopy(attack['damage_roll'])
    else:
        updated = choose_dice(attack['damage_roll'], prompt['faces'], req)
    profile = saved['context']['attack_attacker_derived']['_weapon_profile']
    attack['damage_roll'] = updated
    attack['damage'] = max(0, sum(updated['rolls']) + sum(updated.get('critical_rolls', []))
        + profile['modifier'] + profile.get('dueling_bonus', 0) + (updated.get('maneuver_damage') or {}).get('total', 0))
    frame['phase'] = 'weapon_dice_resolved'
    state.pop(KEY)
    save_turn_state(combat, actor.id, state)
    owner_state = get_turn_state(combat, owner)
    owner_state[FRAMES[kind]] = frame
    save_turn_state(combat, owner, owner_state)
    return {'action': 'reaction', 'actor_id': str(actor.id), 'reaction_type': req.reaction_type,
        'reaction_resolved': True, 'pending_reaction_id': req.pending_reaction_id,
        'weapon_dice_choice': updated,
        **({'cancelled': True, 'cancellation_reason': 'participant_absent'} if any(absence) else {}),
        'narration': '攻击参与者已离场，保留原武器骰，不再重掷。' if any(absence) else f'{actor.name}完成巨武器选择，继续原反应攻击。'}


async def finish_saved_weapon_attack(db, session, combat, actor, enemies, frame):
    from services.combat_attack_service import AttackResult
    from services.combat_direct_attack_service import finish_direct_attack
    saved = frame['weapon_dice']
    return await finish_direct_attack(db, combat=combat, player=actor, player_id=str(actor.id),
        enemies=enemies, session=session, context=deepcopy(saved['context']),
        attack_result_obj=AttackResult(**deepcopy(saved['attack'])))
