"""2014 Protection: a shield reaction declared before a particular attack roll.

The enclosing attack owns its continuation. This service never rolls, retargets,
or executes that attack; it records one decision and leaves the parent resumable.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from services.character_control_service import character_operator, is_ai_controlled
from services.combat_action_rules_service import can_take_reaction
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_fear_service import can_see_fear_source
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_effective_derived
from services.state_revision_service import commit_revisioned, combat_revision_after_commit
from services.weapon_bond_service import plane_of

PENDING_PROTECTION = 'pending_protection'


def protection_eligible(character, attacker, target, combat, session):
    from services.combat_banishment_service import is_banished
    if any(is_banished(entity) for entity in (character, attacker, target)):
        return False
    if (str(character.id) in {str(target.id), str(attacker.get('id') if isinstance(attacker, dict) else attacker.id)}
            or not can_take_reaction(character) or get_turn_state(combat, character.id).get('reaction_used')
            or not get_effective_derived(character).get('style_effects', {}).get('reaction_protection')):
        return False
    shield = (character.equipment or {}).get('shield')
    # Merged wild-shape equipment is not a wielded shield.
    if (not isinstance(shield, dict) or not shield or shield.get('equipped') is False
            or (character.class_resources or {}).get('wild_shape_active')):
        return False
    positions = combat.entity_positions or {}
    source_id = str(attacker.get('id') if isinstance(attacker, dict) else attacker.id)
    own, protected, source = (positions.get(str(identity)) for identity in (character.id, target.id, source_id))
    if (not own or not protected or not source
            or max(abs(own['x'] - protected['x']), abs(own['y'] - protected['y'])) > 1
            or len({plane_of(entity, session) for entity in (character, attacker, target)}) != 1):
        return False
    return can_see_fear_source(character, attacker, own, source, combat.grid_data or {})


async def offer_protection(db, session, combat, attacker, target, context):
    """Ask in initiative order; after a decline try the next eligible protector.

    AI allies use their reaction automatically. One accepted Protection is enough
    for this roll; it never stacks disadvantage or protects the whole multiattack.
    """
    if context.get('resolved'):
        return None
    answered = context.setdefault('answered', [])
    for entry in combat.turn_order or []:
        identity = str(entry.get('character_id'))
        if identity in answered:
            continue
        character = await db.get(Character, identity)
        if (not character or str(character.session_id) != str(session.id)
                or not protection_eligible(character, attacker, target, combat, session)):
            continue
        operator = await character_operator(db, session, character)
        if not operator:
            continue
        if is_ai_controlled(session, character):
            state = get_turn_state(combat, identity)
            state['reaction_used'] = True
            save_turn_state(combat, identity, state)
            context.update(resolved=True, effect={'protector_id': identity, 'protector_name': character.name,
                'protected_id': str(target.id), 'protected_name': target.name, 'automatic': True})
            return None
        attacker_id = str(attacker.get('id') if isinstance(attacker, dict) else attacker.id)
        attacker_name = attacker.get('name') if isinstance(attacker, dict) else attacker.name
        prompt = {'trigger': 'ally_attack_declared', 'resolution_stage': 'before_attack',
            'parent_kind': context.get('parent_kind', 'ai'),
            **({'movement_owner_id': context['movement_owner_id']} if context.get('movement_owner_id') else {}),
            **({'commanders_owner_id': context['commanders_owner_id']} if context.get('commanders_owner_id') else {}),
            'pending_reaction_id': f'protection_{uuid4().hex}', 'combat_id': str(combat.id),
            'turn_token': turn_token(combat), 'attack_index': context['attack_index'],
            'reactor_character_id': identity, 'reactor_name': character.name,
            'attacker_id': attacker_id, 'attacker_name': attacker_name, 'target_id': attacker_id,
            'protected_id': str(target.id), 'protected_name': target.name, 'can_react': True,
            'context': f'{attacker_name} 即将攻击你身旁的 {target.name}，尚未掷攻击骰。可举盾保护，使本次攻击劣势。',
            'options': [{'type': 'protection', 'label': '护卫', 'character_id': identity,
                'target_id': attacker_id, 'cost': '消耗反应；不消耗动作',
                'effect': '只影响这一次攻击检定；优势与劣势相互抵消。'}]}
        state = get_turn_state(combat, identity)
        state[PENDING_PROTECTION] = prompt
        save_turn_state(combat, identity, state)
        context['pending_id'] = prompt['pending_reaction_id']
        return prompt
    context['resolved'] = True
    context.pop('pending_id', None)
    return None


async def resolve_protection(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    pending = state.get(PENDING_PROTECTION) or {}
    owner_id = (pending.get('commanders_owner_id') if pending.get('parent_kind') == 'commanders'
        else pending.get('attacker_id', ''))
    attacker_state = get_turn_state(combat, owner_id)
    parent_key = {'ai': 'ai_attack_continuation', 'legendary': 'pending_legendary_resolution',
        'movement': 'pending_movement_attack', 'active_attack': 'pending_attack_declaration',
        'commanders': 'pending_commanders_resolution', 'riposte': 'pending_riposte_resolution'}.get(
        pending.get('parent_kind', 'ai'))
    parent = deepcopy(attacker_state.get(parent_key) or {})
    context = parent.get('protection') or {}
    if (not pending or pending.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or pending.get('turn_token') != turn_token(combat)
            or context.get('pending_id') != req.pending_reaction_id
            or context.get('attack_index') != pending.get('attack_index')
            or parent.get('target_id') != pending.get('protected_id')
            or (pending.get('parent_kind') == 'commanders' and parent.get('actor_id') != pending.get('attacker_id'))
            or req.reaction_type not in {'protection', 'decline'}
            or (req.target_id is not None and req.target_id != pending['attacker_id'])):
        raise HTTPException(409, '护卫触发事件已改变，请刷新战斗。')
    from services.combat_incoming_attack_service import incoming_damage_source
    attacker = await incoming_damage_source(db, session, pending['attacker_id'])
    target = await db.get(Character, pending['protected_id'])
    from services.combat_banishment_service import is_banished
    attack_absent = is_banished(attacker) or is_banished(target)
    guard_absent = is_banished(character)
    used = req.reaction_type == 'protection' and not (attack_absent or guard_absent)
    if used and (not attacker or not target or not protection_eligible(character, attacker, target, combat, session)):
        raise HTTPException(409, '当前已无法护卫该目标，可以放弃本次反应。')
    state.pop(PENDING_PROTECTION)
    if used:
        state['reaction_used'] = True
    save_turn_state(combat, character.id, state)
    context.pop('pending_id', None)
    context.setdefault('answered', []).append(str(character.id))
    effect = {'protector_id': str(character.id), 'protector_name': character.name,
        'protected_id': pending['protected_id'], 'protected_name': pending['protected_name'], 'used': used}
    if used:
        context.update(resolved=True, effect=effect)
    if attack_absent:
        context.update(resolved=True, cancelled='participant_absent')
    next_prompt = await offer_protection(db, session, combat, attacker, target, context) if attacker and target else None
    if not attacker or not target:
        context['resolved'] = True
    parent['protection'] = context
    # The commander can also be the protector. Preserve their just-spent
    # reaction and cleared prompt, or the next protector's newly installed one.
    attacker_state = get_turn_state(combat, owner_id)
    attacker_state[parent_key] = parent
    save_turn_state(combat, owner_id, attacker_state)
    if attack_absent and pending.get('parent_kind') == 'movement':
        from services.combat_movement_attack_absence_service import cancel_absent_movement_attack
        cancel_absent_movement_attack(combat, actor_id=pending['attacker_id'], target_id=pending['protected_id'],
            owner_id=context.get('movement_owner_id') or pending['protected_id'], source=parent['source'])
    narration = (f'{character.name} 举盾护卫 {pending["protected_name"]}，本次攻击加入劣势。' if used
        else f'{character.name} 放弃本次护卫，保留反应。')
    if attack_absent or guard_absent:
        narration = '攻击参与者已离场，本次护卫取消，未消耗反应。' if attack_absent else '护卫者已离场，跳过本次护卫，未消耗反应。'
        effect['cancelled'] = True
    dice_result = {'type': 'reaction', 'reaction_type': req.reaction_type, 'protection': effect}
    db.add(GameLog(session_id=session.id, role='system', content=narration, log_type='combat', dice_result=dice_result))
    response = {'action': 'reaction', 'actor_id': str(character.id), 'combat_id': str(combat.id),
        'combat_revision': combat_revision_after_commit(db, session), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'reaction_prompt': next_prompt, 'narration': narration, 'reaction_effect': dice_result,
        'dice_result': dice_result, 'turn_state': get_turn_state(combat, character.id), 'combat_over': False}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        actor_name=character.name, narration=narration, reaction_type=req.reaction_type,
        reaction_effect=dice_result, dice_result=dice_result, reaction_prompt=next_prompt), db=db)
    return response
