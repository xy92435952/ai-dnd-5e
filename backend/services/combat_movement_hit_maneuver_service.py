"""Ready and opportunity hit choices preserve their original weapon dice."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.battle_master_service import known_maneuvers
from services.character_control_service import is_ai_controlled
from services.combat_death_save_service import turn_token
from services.combat_movement_precision_service import FRAME, PROMPT
from services.combat_turn_state_service import get_turn_state, save_turn_state

# Each effect has a durable continuation under the original movement parent.
DIRECT_HIT_MANEUVERS = {'trip', 'goading', 'menacing', 'disarm', 'distracting', 'sweeping', 'pushing', 'maneuvering'}


async def save_movement_hit_offer(db, session, combat, actor, context, attack, *, ready=None):
    if is_ai_controlled(session, actor):
        return None
    frame = _capture_movement_hit(combat, actor, context, attack, ready)
    return await _offer_movement_hit(db, session, combat, actor, frame)


def capture_ready_enemy_hit(combat, actor, context, attack, ready):
    """Freeze a readied hit even when the attacker has no hit maneuver."""
    frame = _capture_movement_hit(combat, actor, context, attack, ready)
    frame['precision_unavailable'] = context.get('ready_precision_unavailable')
    return frame


def capture_opportunity_enemy_hit(combat, actor, context, attack):
    return _capture_movement_hit(combat, actor, context, attack, ready=None)


async def offer_saved_movement_hit_maneuver(db, session, combat, actor, frame):
    if is_ai_controlled(session, actor):
        return None
    return await _offer_movement_hit(db, session, combat, actor, frame)


offer_saved_ready_hit_maneuver = offer_saved_movement_hit_maneuver


def _capture_movement_hit(combat, actor, context, attack, ready):
    roll = attack.attack_roll
    source = 'ready' if ready is not None else 'opportunity'
    owner_id = ready['_movement_owner_id'] if ready is not None else context['target_id']
    depth = ready.get('_movement_depth', 0) if ready is not None else context.get('movement_depth', 0)
    pending = {'pending_attack_id': str(uuid4()), 'turn_token': turn_token(combat),
        'target_id': context['target_id'], 'target_name': context['target_name'], 'target_is_enemy': context['target_is_enemy'],
        'hit': roll['hit'], 'is_crit': bool(roll.get('is_crit')), 'is_ranged': context['is_ranged'],
        'attack_roll': deepcopy(roll), 'damage_type': attack.damage_type,
        'weapon_profile': deepcopy((context.get('attack_attacker_derived') or {}).get('_weapon_profile')),
        'maneuver': context.get('attack_maneuver') or roll.get('precision_attack') or roll.get('feinting_attack')}
    # Damage dice are saved while movement still owns all HP and hit effects.
    return {'source': source, 'movement_owner_id': owner_id, 'movement_depth': depth, 'maneuver_stage': 'hit',
        'turn_token': turn_token(combat), 'context': deepcopy(context), 'attack_roll': deepcopy(roll),
        'actor_position': deepcopy((combat.entity_positions or {}).get(str(actor.id))),
        'target_position': deepcopy((combat.entity_positions or {}).get(context['target_id'])),
        'hit_pending': pending, 'rolled_attack': {'attack_roll': deepcopy(roll), 'damage': attack.damage,
            'damage_roll': deepcopy(attack.damage_roll), 'damage_type': attack.damage_type, 'narration': attack.narration},
        **({'ready': deepcopy(ready)} if ready is not None else {})}


async def _offer_movement_hit(db, session, combat, actor, frame):
    from services.combat_hit_maneuver_service import offer_hit_maneuver
    owner_id, depth = frame['movement_owner_id'], frame['movement_depth']
    source, pending = frame['source'], frame['hit_pending']
    prompt = await offer_hit_maneuver(db, session=session, combat=combat, character=actor,
        pending=pending, origin={'kind': 'movement_attack', 'movement_owner_id': owner_id, 'movement_depth': depth},
        allowed_maneuvers=DIRECT_HIT_MANEUVERS)
    if not prompt:
        return None
    label = '准备攻击' if source == 'ready' else '借机攻击'
    prompt.update(movement_owner_id=owner_id, attack_source=source, maneuver_stage='hit',
        attack_result=deepcopy(frame['attack_roll']), context=f"{label}已命中{pending['target_name']}。选择战技或继续原伤害；原反应已消耗。")
    state = get_turn_state(combat, actor.id)
    frame.update(pending_reaction_id=prompt['pending_reaction_id'], maneuver_stage='hit')
    frame.pop('decision', None)
    state[PROMPT] = deepcopy(prompt)
    state['reaction_used'] = True
    state[FRAME] = frame
    save_turn_state(combat, actor.id, state)
    return prompt


def project_movement_hit_options(actor, prompt):
    learned = set(known_maneuvers(actor)) if actor else set()
    if not actor or (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        learned.clear()
    prompt['options'] = [opt for opt in prompt.get('options', []) if opt['type'].removesuffix('_attack') in learned]
    if not prompt['options']:
        prompt['context'] = '当前没有可用命中战技。可以不使用战技，按已保存的原攻击与伤害骰继续结算。'


async def resolve_movement_hit_maneuver(db, *, session, combat, character, req):
    from services.combat_movement_frame_service import movement_frame
    from services.combat_move_continuation_service import public_move_state
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_hit_maneuver_service import choose_distracting_attack, choose_saving_maneuver
    from services.combat_attack_maneuver_service import roll_attack_maneuver_damage
    state = get_turn_state(combat, character.id)
    frame, prompt = deepcopy(state.get(FRAME) or {}), state.get(PROMPT) or {}
    context, pending = frame.get('context') or {}, frame.get('hit_pending') or {}
    # Older pending offers still retain the original attack context. Never use
    # the actor's current equipment to classify an already rolled attack.
    pending.setdefault('weapon_profile', deepcopy((context.get('attack_attacker_derived') or {}).get('_weapon_profile')))
    offered = any(opt.get('type') == req.reaction_type and opt.get('target_id') == req.target_id
        and opt.get('maneuver_item_key') == req.maneuver_item_key
        and opt.get('maneuver_distance_ft') == req.maneuver_distance_ft for opt in prompt.get('options', []))
    declining = req.reaction_type == 'decline' and req.target_id in {None, context.get('target_id')}
    if (not prompt or frame.get('maneuver_stage') != 'hit'
            or not pending.get('hit') or pending.get('maneuver') or frame.get('source') not in {'ready', 'opportunity'}
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or req.pending_spell_id
            or (req.reaction_type != 'pushing_attack' and req.maneuver_distance_ft is not None)
            or req.attack_maneuver is not None or not (offered or declining)
            or frame.get('turn_token') != turn_token(combat)
            or frame.get('actor_position') != (combat.entity_positions or {}).get(str(character.id))
            or frame.get('target_position') != (combat.entity_positions or {}).get(context.get('target_id'))
            or not movement_frame(combat, frame.get('movement_owner_id'), frame.get('movement_depth', 0))):
        raise HTTPException(409, '本次反应攻击的命中战技选择已经改变，请刷新。')
    name = req.reaction_type.removesuffix('_attack')
    next_prompt = None
    if not declining:
        if name not in DIRECT_HIT_MANEUVERS or name not in known_maneuvers(character) or (character.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
            raise HTTPException(409, '当前无法使用这项战技，可以不使用战技并完成原攻击。')
        if name == 'distracting':
            choose_distracting_attack(character, pending)
        elif name == 'maneuvering':
            from services.combat_maneuvering_service import choose_maneuvering_attack
            await choose_maneuvering_attack(db, session=session, combat=combat, character=character,
                pending=pending, target_id=req.target_id)
        elif name == 'sweeping':
            from services.combat_hit_maneuver_service import choose_sweeping_attack
            from services.dnd_rules import roll_dice
            await choose_sweeping_attack(db, session=session, combat=combat, character=character,
                pending=pending, target_id=req.target_id)
            pending['sweeping_damage_roll'] = roll_dice(pending['maneuver']['die'])
            pending['attack_origin']['_movement_sweep_choice'] = {
                'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
                'payload': reaction_command_payload(req),
            }
            evidence = frame.get('ready') or {}
            declaration = evidence.get('ready_declaration_origin')
            pending['attack_origin']['_movement_sweep_source'] = {
                'source': frame['source'], 'context': {
                    key: deepcopy(context[key]) for key in ('opportunity_origin', 'opportunity_automatic')
                    if key in context},
                'declaration': {**deepcopy(declaration), 'actor_id': str(character.id)} if declaration else None,
            }
        else:
            if name == 'pushing':
                pending['attack_origin']['_paid_pushing_reaction_id'] = req.pending_reaction_id
                pending['attack_origin']['pushing_weapon_source'] = frame['source']
                pending['attack_origin']['pushing_choice_origin'] = {
                    'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
                    'payload': reaction_command_payload(req),
                }
                if frame['source'] == 'ready':
                    declaration = (frame.get('ready') or {}).get('ready_declaration_origin')
                    if declaration:
                        pending['attack_origin']['weapon_declaration_origin'] = {
                            **deepcopy(declaration), 'actor_id': str(character.id),
                        }
            next_prompt = await choose_saving_maneuver(db, session=session, combat=combat, character=character,
                pending=pending, name=name, item_key=req.maneuver_item_key, distance_ft=req.maneuver_distance_ft)
        pending['maneuver_damage'] = roll_attack_maneuver_damage(pending)
    frame.update(decision=req.reaction_type, hit_pending=pending)
    state = get_turn_state(combat, character.id)
    state[FRAME] = frame
    state.pop(PROMPT, None)
    save_turn_state(combat, character.id, state)
    label = '准备攻击' if frame['source'] == 'ready' else '借机攻击'
    narration = f"{character.name}{'不使用命中战技' if declining else '已选择命中战技'}，{'等待目标豁免' if next_prompt else '继续结算原' + label}。"
    dice = pending.get('maneuver_damage')
    if pending.get('sweeping_damage_roll'):
        sweep = pending['sweeping_damage_roll']
        dice = {'faces': int(pending['maneuver']['die'][2:]), 'count': 1, 'rolls': sweep['rolls'],
            'result': sweep['total'], 'total': sweep['total'], 'label': '横扫攻击优势骰'}
    effect = {'type': 'hit_maneuver', 'accepted': not declining, 'target_id': context['target_id'],
        'maneuver': deepcopy(pending.get('maneuver')), 'class_resources': dict(character.class_resources or {})}
    result = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'narration': narration,
        'dice_roll': dice, 'dice_result': effect, 'reaction_effect': effect, 'turn_state': public_move_state(state)}
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=effect))
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=result)
    return result  # The original movement owns the atomic choice, damage and continuation.
