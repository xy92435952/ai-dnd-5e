"""A readied weapon hit confirms Shield before offering its saved hit maneuver."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_death_save_service import turn_token
from services.combat_movement_precision_service import FRAME, PROMPT, MovementPrecisionPending, offer_ready_precision
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def stage_ready_enemy_hit(db, session, combat, actor, ready, context, attack, *,
        enemies, precision_unavailable=None):
    if not context['target_is_enemy'] or not attack.attack_roll['hit']:
        return
    from services.ready_enemy_weapon_shield_service import stage_ready_enemy_shield
    if precision_unavailable:
        context['ready_precision_unavailable'] = precision_unavailable
    try:
        effect = await stage_ready_enemy_shield(db, session, combat, actor, ready, context, attack)
    finally:
        # A paid enemy cast can replace its roster entry even when movement pauses.
        enemies[:] = (session.game_state or {}).get('enemies') or []
    if effect:
        context['ready_enemy_shield_effect'] = effect


async def stage_ready_roll(db, session, combat, actor, ready, context, attack, precision_unavailable, *, enemies):
    context['gwf_ready'] = deepcopy(ready)
    await offer_ready_precision(session, combat, actor, ready, context, attack, precision_unavailable)
    await stage_ready_enemy_hit(db, session, combat, actor, ready, context, attack,
        enemies=enemies, precision_unavailable=precision_unavailable)
    from services.combat_movement_hit_maneuver_service import save_movement_hit_offer
    prompt = await save_movement_hit_offer(db, session, combat, actor, context, attack, ready=ready)
    if not prompt:
        return
    state = get_turn_state(combat, actor.id)
    frame = state[FRAME]
    frame['precision_unavailable'] = precision_unavailable
    frame['context']['hit_confirmed'] = True
    if not context['target_is_enemy']:
        from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
        target = await db.get(Character, context['target_id'])
        incoming = capture_incoming_hit(target, attacker_id=actor.id, attacker_name=actor.name,
            attack_roll=attack.attack_roll, damage=0, damage_type=attack.damage_type, is_ranged=context['is_ranged'])
        incoming.update(resolution_stage='before_hit_confirmation', movement_owner_id=frame['movement_owner_id'],
            movement_hit_confirmation=str(actor.id))
        defense = await offer_incoming_reaction(db, session, combat, target, incoming)
        if defense:
            frame.update(maneuver_stage='hit_confirmation', defense_id=incoming['pending_reaction_id'])
            state.pop(PROMPT, None)
            prompt = defense
    state[FRAME] = frame
    save_turn_state(combat, actor.id, state)
    raise MovementPrecisionPending({'type': 'ready_action', 'action_type': 'attack', 'applied': False,
        'actor_id': str(actor.id), 'actor_name': actor.name, 'target_id': context['target_id'],
        'target_name': context['target_name'], 'target_is_enemy': context['target_is_enemy'],
        'awaiting_attack': True, 'reaction_prompt': deepcopy(prompt), 'attack_result': deepcopy(attack.attack_roll),
        'narration': f'{actor.name}的准备攻击等待命中确认或战技选择；原骰点和反应消耗已保存。'})


async def resolve_ready_hit_confirmation(db, *, session, combat, character, req, paid_defense=None):
    from services.combat_reaction_command_service import require_reaction_trigger, reaction_command_payload
    from services.combat_reaction_prompt_service import build_reaction_prompt
    from services.combat_reaction_service import apply_paid_shield, calculate_shield_prevention
    from services.combat_command_service import remember_combat_response
    from services.combat_move_continuation_service import public_move_state
    from services.combat_movement_frame_service import movement_frame
    target_state = get_turn_state(combat, character.id)
    incoming, _ = require_reaction_trigger(combat, character.id, req, target_state)
    actor_id = incoming.get('movement_hit_confirmation')
    state = get_turn_state(combat, actor_id)
    frame = deepcopy(state.get(FRAME) or {})
    source = await db.get(Character, actor_id)
    if source is None or str(source.session_id) != str(session.id):
        raise HTTPException(409, '原准备攻击者已不存在，请刷新。')
    from services.combat_banishment_service import is_banished
    source_absent, target_absent = is_banished(source), is_banished(character)
    actor_position = (combat.entity_positions or {}).get(actor_id)
    target_position = (combat.entity_positions or {}).get(str(character.id))
    if (frame.get('source') != 'ready' or frame.get('maneuver_stage') != 'hit_confirmation'
            or frame.get('defense_id') != req.pending_reaction_id or req.pending_spell_id
            or req.reaction_type not in {'shield', 'decline'} or req.target_id not in {None, actor_id}
            or frame.get('turn_token') != turn_token(combat)
            or frame.get('context', {}).get('target_id') != str(character.id)
            or (frame.get('actor_position') != actor_position and not (source_absent and actor_position is None))
            or (frame.get('target_position') != target_position and not (target_absent and target_position is None))
            or not movement_frame(combat, frame.get('movement_owner_id'), frame.get('movement_depth', 0))):
        raise HTTPException(409, '准备攻击的命中确认已经改变，请刷新。')
    roll = frame['rolled_attack']['attack_roll']
    if source_absent or target_absent:
        from services.combat_movement_attack_absence_service import cancel_absent_movement_attack
        target_state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character.id, target_state)
        result = cancel_absent_movement_attack(combat, actor_id=actor_id, target_id=character.id,
            owner_id=frame['movement_owner_id'], source='ready', depth=frame.get('movement_depth', 0), rolled=True)
        effect = {**((paid_defense or {}).get('effect') or {}),
            'hit_blocked': True, 'cancelled': True, 'cancellation_reason': 'participant_absent'}
        response = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
            'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'reaction_effect': effect,
            'remaining_slots': dict(character.spell_slots or {}), 'narration': result['narration'],
            'dice_result': {'type': 'attack_hit_confirmation', 'attack': result['attack_result'], 'reaction_effect': effect},
            'turn_state': public_move_state(get_turn_state(combat, character.id))}
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
        db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=result['narration'],
            dice_result=response['dice_result']))
        return response  # The parent move commits cancellation and all receipts atomically.
    effect = {'hit_blocked': False}
    if req.reaction_type == 'shield' and paid_defense is None:
        from api.combat._shared import _broadcast_combat
        from services.combat_action_rules_service import can_take_reaction
        from services.ready_weapon_shield_counterspell_service import capture_parent
        from services.state_revision_service import commit_revisioned
        from services.weapon_shield_counterspell_service import stage_weapon_shield
        from services.spell_component_service import session_component_others
        component_others = await session_component_others(db, session)
        _, _, available = build_reaction_prompt(character, target_state, character.id,
            incoming['attacker_name'], actor_id, 0, SimpleNamespace(attack_roll=incoming['events'][0]),
            combat=combat, session=session, component_others=component_others)
        mode = getattr(req, 'metamagic', None)
        if not can_take_reaction(character) or not available or not any(
                option['type'] == 'shield' and option.get('metamagic') == mode
                for option in available['options']):
            raise HTTPException(409, '当前无法施放护盾术，可放弃本次选择。')
        parent = capture_parent(session, combat, actor_id, frame, character.id)
        response, event = await stage_weapon_shield(db, session, combat, character, req, incoming,
            parent_kind='ready_weapon_hit', parent_context=parent)
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
        await _broadcast_combat(session, None if response.get('combat_over') else combat, event, db=db)
        return response
    if paid_defense:
        effect.update(paid_defense['effect'])
    if paid_defense and paid_defense['resolved']:
        apply_paid_shield(character, combat, paid_defense['payment']['slot_level'])
        effect.update(calculate_shield_prevention(incoming))
        effect['hit_blocked'] = bool(effect['blocked_attacks'])
        roll['target_ac'] += 0 if 'shield_spell' in incoming.get('target_conditions_before_damage', []) else 5
        effect['new_ac'] = roll['target_ac']
        if effect['hit_blocked']:
            roll.update(hit=False, is_crit=False, forced_crit=None)
            frame['rolled_attack'].update(damage=0, damage_roll=None)
    target_state.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, target_state)
    pending = frame['hit_pending']
    pending.update(hit=roll['hit'], is_crit=bool(roll.get('is_crit')), attack_roll=deepcopy(roll))
    frame.update(maneuver_stage='hit', attack_roll=deepcopy(roll))
    # Refresh availability and held-item identities after the defender's choice.
    from services.combat_hit_maneuver_service import offer_hit_maneuver
    from services.combat_movement_hit_maneuver_service import DIRECT_HIT_MANEUVERS
    prompt = await offer_hit_maneuver(db, session=session, combat=combat, character=source,
        pending=pending, origin=pending['attack_origin'], allowed_maneuvers=DIRECT_HIT_MANEUVERS)
    state = get_turn_state(combat, actor_id)
    if prompt:
        prompt.update(movement_owner_id=frame['movement_owner_id'], attack_source='ready', maneuver_stage='hit',
            attack_result=deepcopy(roll))
        state[PROMPT] = prompt
    else:
        frame['decision'] = 'decline'
    state[FRAME] = frame
    save_turn_state(combat, actor_id, state)
    selection = ('的护盾术被反制' if effect.get('counterspelled') else '的护盾术失效' if effect.get('cancelled')
        else '施放护盾术' if req.reaction_type == 'shield' else '放弃护盾术')
    narration = f"{character.name}{selection}，" + (
        '挡下准备攻击。' if effect['hit_blocked'] else '原准备攻击仍命中。')
    response = {'action': 'reaction', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'reaction_effect': effect,
        'remaining_slots': dict(character.spell_slots or {}), 'narration': narration,
        'dice_result': {'type': 'attack_hit_confirmation', 'attack': deepcopy(roll), 'reaction_effect': effect},
        'turn_state': public_move_state(get_turn_state(combat, character.id))}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=response['dice_result']))
    return response  # The movement parent commits the defense and resumed attack together.
