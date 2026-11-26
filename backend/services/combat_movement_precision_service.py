"""Movement-triggered weapon attacks may adjust a saved miss before effects."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.character_control_service import is_ai_controlled
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

PROMPT = 'pending_movement_maneuver'
FRAME = 'movement_attack_continuation'


class MovementPrecisionPending(Exception):
    def __init__(self, result):
        self.result = result
        super().__init__('Readied attack maneuver choice')


async def offer_ready_precision(session, combat, actor, ready, context, attack_result, precision_unavailable):
    prompt = save_precision_offer(session, combat, actor, context, attack_result,
        source='ready', movement_owner_id=ready['_movement_owner_id'], movement_depth=ready.get('_movement_depth', 0),
        extra={'ready': deepcopy(ready), 'precision_unavailable': precision_unavailable})
    if not prompt:
        return
    raise MovementPrecisionPending({'type': 'ready_action', 'action_type': 'attack', 'applied': False,
        'actor_id': str(actor.id), 'actor_name': actor.name, 'target_id': context['target_id'],
        'target_name': context['target_name'], 'target_is_enemy': context['target_is_enemy'],
        'resolution': 'before_attack_effect', 'awaiting_attack': True, 'reaction_used': True,
        'attack_result': deepcopy(attack_result.attack_roll), 'reaction_prompt': deepcopy(prompt),
        'narration': f'{actor.name}已发动准备攻击，等待精准攻击选择；原攻击骰和反应消耗已保存。'})


def save_precision_offer(session, combat, actor, context, attack_result, *, source, movement_owner_id,
        movement_depth=0, extra=None):
    """Save only the missed roll and its frozen context; the parent owns continuation."""
    if is_ai_controlled(session, actor):
        return
    from services.combat_precision_attack_service import offer_precision_attack
    roll = attack_result.attack_roll
    pending = {'pending_attack_id': str(uuid4()), 'target_id': context['target_id'], 'attack_roll': roll,
        'maneuver': context.get('attack_maneuver') or roll.get('precision_attack') or roll.get('feinting_attack')}
    prompt = offer_precision_attack(actor, combat, pending, origin={})
    if not prompt:
        return
    prompt = {**prompt, 'movement_owner_id': movement_owner_id, 'attack_source': source,
        'target_name': context['target_name'], 'attack_result': deepcopy(roll)}
    label = '借机攻击' if source == 'opportunity' else '准备攻击'
    prompt['context'] = f"{label}：{prompt['context']}原反应已消耗；不使用战技也会完成这次攻击。"
    prompt.pop('pending_attack_id', None)
    state = get_turn_state(combat, actor.id)
    # The attack has happened: ammo/help/advantage and this reaction are already spent.
    state['reaction_used'] = True
    state[PROMPT] = prompt
    state[FRAME] = {'pending_reaction_id': prompt['pending_reaction_id'], 'source': source,
        'movement_owner_id': movement_owner_id, 'movement_depth': movement_depth,
        'turn_token': turn_token(combat), 'context': deepcopy(context), 'attack_roll': deepcopy(roll),
        'actor_position': deepcopy((combat.entity_positions or {}).get(str(actor.id))),
        'target_position': deepcopy((combat.entity_positions or {}).get(str(context['target_id']))),
        **deepcopy(extra or {})}
    save_turn_state(combat, actor.id, state)
    return prompt


def saved_ready_attack(combat, actor_id, ready, target_id):
    frame = deepcopy(get_turn_state(combat, actor_id).get(FRAME))
    if frame and frame.get('source', 'ready') != 'ready':
        return None
    if frame and (frame['ready'] != ready or frame['context']['target_id'] != target_id
            or frame['turn_token'] != turn_token(combat)):
        raise HTTPException(409, '已掷骰的准备攻击与当前触发不一致，请刷新。')
    return frame


async def resume_ready_attack(db, *, session, combat, actor, enemies, frame, combat_service):
    from services.combat_attack_service import resolve_rolled_attack_damage, AttackResult
    from services.combat_direct_attack_service import finish_direct_attack
    if not frame.get('decision'):
        raise HTTPException(409, '请先完成本次准备攻击的选择。')
    context = deepcopy(frame['context'])
    if frame.get('maneuver_stage') == 'gwf':
        result = AttackResult(**deepcopy(frame['rolled_attack']))
    elif frame.get('maneuver_stage') == 'hit':
        pending = frame['hit_pending']
        if (pending.get('maneuver') or {}).get('save_pending'):
            raise HTTPException(409, '请先完成准备攻击的战技豁免。')
        result = AttackResult(**deepcopy(frame['rolled_attack']))
        if pending.get('maneuver') and 'maneuver_damage' in pending:
            context.update(attack_maneuver=deepcopy(pending['maneuver']),
                maneuver_damage=deepcopy(pending['maneuver_damage']), movement_hit_maneuver=deepcopy(pending))
    else:
        result = resolve_rolled_attack_damage(context['attack_attacker_derived'], context['attack_target_derived'],
            frame['attack_roll'], is_ranged=context['is_ranged'])
        from services.combat_ready_hit_maneuver_service import stage_ready_enemy_hit
        await stage_ready_enemy_hit(db, session, combat, actor, frame['ready'], context, result,
            enemies=enemies, precision_unavailable=frame.get('precision_unavailable'))
    state = get_turn_state(combat, actor.id)
    state.pop(FRAME, None)
    save_turn_state(combat, actor.id, state)
    return await finish_direct_attack(db, combat=combat, player=actor, player_id=str(actor.id),
        enemies=enemies, session=session, context=context, attack_result_obj=result, combat_service=combat_service)


async def resolve_movement_precision(db, *, session, combat, character, req):
    from services.combat_movement_attack_absence_service import cancel_absent_movement_choice
    cancelled = await cancel_absent_movement_choice(db, session=session, combat=combat, character=character, req=req)
    if cancelled is not None:
        return cancelled
    if (get_turn_state(combat, character.id).get(FRAME) or {}).get('maneuver_stage') == 'gwf':
        from services.combat_weapon_dice_choice_service import resolve_movement_choice
        return await resolve_movement_choice(db, session=session, combat=combat, character=character, req=req)
    if (get_turn_state(combat, character.id).get(FRAME) or {}).get('maneuver_stage') == 'hit':
        from services.combat_movement_hit_maneuver_service import resolve_movement_hit_maneuver
        return await resolve_movement_hit_maneuver(db, session=session, combat=combat, character=character, req=req)
    from services.battle_master_service import known_maneuvers
    from services.combat_attack_maneuver_service import add_precision_bonus, spend_declared_maneuver
    from services.combat_movement_frame_service import movement_frame
    from services.combat_move_continuation_service import public_move_state
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    state = get_turn_state(combat, character.id)
    frame, prompt = deepcopy(state.get(FRAME) or {}), state.get(PROMPT) or {}
    ready, context = frame.get('ready') or {}, frame.get('context') or {}
    owner_id = frame.get('movement_owner_id') or ready.get('_movement_owner_id')
    depth = frame.get('movement_depth', ready.get('_movement_depth', 0))
    if (not prompt or frame.get('pending_reaction_id') != req.pending_reaction_id
            or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.reaction_type not in {'precision_attack', 'decline'}
            or req.target_id not in {None, context.get('target_id')}
            or req.maneuver_distance_ft is not None or req.maneuver_item_key is not None
            or frame.get('turn_token') != turn_token(combat)
            or frame.get('actor_position') != (combat.entity_positions or {}).get(str(character.id))
            or frame.get('target_position') != (combat.entity_positions or {}).get(str(context.get('target_id')))
            or not movement_frame(combat, owner_id, depth)):
        raise HTTPException(409, '本次攻击的战技选择已经改变，请刷新。')
    roll = frame['attack_roll']
    if req.reaction_type == 'precision_attack':
        if ('precision' not in known_maneuvers(character) or context.get('attack_maneuver')
                or roll.get('precision_attack') or roll.get('feinting_attack') or roll.get('is_fumble')):
            raise HTTPException(409, '本次攻击不能使用精准攻击，可以放弃战技。')
        if (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
            raise HTTPException(409, '没有剩余优势骰，可以放弃战技并完成原攻击。')
        roll = add_precision_bonus(roll, spend_declared_maneuver(character, 'precision'))
        if roll['hit'] and roll.get('critical_on_hit'):
            roll.update(is_crit=True, forced_crit=roll['critical_on_hit'])
    frame.update(decision=req.reaction_type, attack_roll=roll)
    state[FRAME] = frame
    state.pop(PROMPT)
    save_turn_state(combat, character.id, state)
    label = '借机攻击' if frame.get('source') == 'opportunity' else '准备攻击'
    narration = f"{character.name}的{label}{'命中' if roll['hit'] else '未命中'}（{roll['attack_total']} vs AC{roll['target_ac']}）。"
    precision = roll.get('precision_attack')
    dice = None
    if precision:
        narration += f" 精准攻击：{precision['original_total']}＋{precision['roll']}＝{roll['attack_total']}。"
        dice = {'faces': int(precision['die'][2:]), 'count': 1, 'rolls': [precision['roll']],
            'result': precision['roll'], 'label': '精准攻击优势骰'}
    effect = {'type': 'precision_attack', 'accepted': req.reaction_type == 'precision_attack',
        'target_id': context['target_id'], 'attack_result': deepcopy(roll)}
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'narration': narration, 'dice_roll': dice,
        'dice_result': {'type': 'attack_maneuver', 'attack': deepcopy(roll), 'maneuver': precision},
        'reaction_effect': effect,
        'turn_state': public_move_state(state)}
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=result['dice_result']))
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    return result  # The movement parent resumes the attack and commits all receipts together.
