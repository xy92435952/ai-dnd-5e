"""Confirm an active weapon hit before hit riders or the separate damage request."""
from copy import deepcopy
from types import SimpleNamespace

from services.combat_reaction_spell_timing_service import record_reaction_spell
from fastapi import HTTPException

from models import Character, GameLog
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_reaction_command_service import reaction_command_payload, require_reaction_trigger
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_reaction_service import calculate_shield_prevention
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

FRAME = 'pending_active_hit'
STAGE = 'before_hit_confirmation'


async def confirm_active_hit(db, *, session, combat, character, pending, origin):
    if not pending.get('hit'):
        return None
    from services.eldritch_knight_service import record_eldritch_strike
    from services.combat_hit_maneuver_service import offer_hit_maneuver
    record_eldritch_strike(character, combat, pending['target_id'])
    return await offer_hit_maneuver(db, session=session, combat=combat, character=character,
        pending=pending, origin=origin)


async def stage_active_hit(db, *, session, combat, character, pending, origin, receipts=()):
    """Return (defender prompt, attacker maneuver prompt), without rolling damage."""
    target = await db.get(Character, pending['target_id']) if pending.get('hit') and not pending.get('target_is_enemy') else None
    if target and str(target.session_id) == str(session.id):
        incoming = capture_incoming_hit(target, attacker_id=character.id, attacker_name=character.name,
            attack_roll=pending['attack_roll'], damage=0, damage_type=None,
            is_ranged=bool(pending.get('is_ranged')))
        incoming.update(resolution_stage=STAGE, pending_attack_id=pending['pending_attack_id'])
        prompt = await offer_incoming_reaction(db, session, combat, target, incoming)
        if prompt:
            pending['pending_save'] = pending['pending_defense'] = True
            pending[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
                'pending_attack_id': pending['pending_attack_id'], 'reactor_id': str(target.id),
                'pending_reaction_id': incoming['pending_reaction_id'], 'origin': deepcopy(origin),
                'receipts': deepcopy(list(receipts))}
            return prompt, None
    return None, await confirm_active_hit(db, session=session, combat=combat, character=character,
        pending=pending, origin=origin)


def save_active_attack(combat, actor_id, state, pending):
    # Lift the private continuation out of the public pending attack snapshot.
    state = dict(state)
    frame = pending.pop(FRAME, None)
    if frame:
        state[FRAME] = frame
    # A self-targeted attack may have installed its own defensive prompt.
    fresh = get_turn_state(combat, actor_id)
    fresh.pop('pending_attack', None)  # A miss/declined precision must stay cleared.
    save_turn_state(combat, actor_id, {**fresh, **state})
    from services.combat_move_continuation_service import public_move_state
    return public_move_state(get_turn_state(combat, actor_id))


async def resolve_active_hit(db, *, session, combat, character, req):
    target_state = get_turn_state(combat, character.id)
    incoming, _ = require_reaction_trigger(combat, character.id, req, target_state)
    frames = [(actor_id, state[FRAME]) for actor_id, state in (combat.turn_states or {}).items()
        if state.get(FRAME) and state[FRAME]['pending_reaction_id'] == req.pending_reaction_id]
    if not frames:
        raise HTTPException(409, '原攻击的命中确认已变化，请刷新。')
    actor_id, frame = frames[0]
    state = get_turn_state(combat, actor_id)
    pending = deepcopy(state.get('pending_attack') or {})
    if (frame['combat_id'] != str(combat.id) or frame['turn_token'] != turn_token(combat)
            or frame['reactor_id'] != str(character.id) or req.pending_spell_id
            or frame['pending_attack_id'] != pending.get('pending_attack_id')
            or str(pending.get('target_id')) != str(character.id)):
        raise HTTPException(409, '原攻击的命中确认已变化，请刷新。')
    if req.reaction_type not in {'shield', 'decline'}:
        raise HTTPException(409, '请先完成本次攻击的护盾术选择。')
    source = await db.get(Character, actor_id)
    from services.combat_banishment_service import is_banished
    cancelled = (not source or str(source.session_id) != str(session.id)
        or is_banished(source) or is_banished(character))
    effect = {'hit_blocked': False}
    if req.reaction_type == 'shield' and not cancelled:
        from services.combat_action_rules_service import can_take_reaction
        from services.metamagic_service import tune_spell
        from services.spell_component_service import session_component_others
        component_others = await session_component_others(db, session)
        _, _, available = build_reaction_prompt(character, target_state, character.id,
            incoming['attacker_name'], actor_id, 0, SimpleNamespace(attack_roll=incoming['events'][0]),
            combat=combat, component_others=component_others)
        if not can_take_reaction(character) or not available or not any(
                option['type'] == 'shield' for option in available['options']):
            raise HTTPException(409, '当前无法施放护盾术，可放弃本次选择。')
        tune_spell(character, {})
        from services.combat_reaction_service import apply_shield_spell
        shield_slot = apply_shield_spell(character, combat, slot_level=req.spell_slot_level,
            shield_source=req.shield_source, component_others=component_others)
        record_reaction_spell(combat, character.id, target_state)
        effect = {**calculate_shield_prevention(incoming), **shield_slot}
        effect['hit_blocked'] = bool(effect['blocked_attacks'])
        roll = pending['attack_roll']
        roll['target_ac'] += 0 if 'shield_spell' in incoming.get('target_conditions_before_damage', []) else 5
        effect['new_ac'] = roll['target_ac']
        if effect['hit_blocked']:
            pending.update(hit=False, is_crit=False)
            roll.update(hit=False, is_crit=False, forced_crit=None)
    target_state.pop('pending_attack_reaction', None)
    save_turn_state(combat, character.id, target_state)
    pending.pop('pending_save', None)
    pending.pop('pending_defense', None)
    prompt = None
    if pending.get('hit') and not cancelled:
        prompt = await confirm_active_hit(db, session=session, combat=combat, character=source,
            pending=pending, origin=frame['origin'])
    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    if pending.get('hit') and not cancelled:
        state['pending_attack'] = pending
    else:
        state.pop('pending_attack', None)
    save_turn_state(combat, actor_id, state)
    if cancelled and source and str(source.session_id) == str(session.id):
        from services.combat_attack_absence_service import cancel_unavailable_attack
        cancel_unavailable_attack(db, session, combat, source, pending)
    narration = ('原攻击者或目标已离场，本次攻击取消，未新增消耗。' if cancelled else
        f"{character.name}{'施放护盾术' if req.reaction_type == 'shield' else '放弃护盾术'}，"
        + ('挡下本次攻击。' if effect['hit_blocked'] else '原攻击仍命中，等待攻击者继续结算。'))
    roll = pending['attack_roll']
    revision = combat_revision_after_commit(db, session)
    for origin in [frame['origin'], *frame['receipts']]:
        record = combat_receipt(session, origin['key'])
        if not record or record.response is None:
            continue
        root = {**deepcopy(record.response), **deepcopy(roll), 'combat_revision': revision,
            'pending_save': False, 'pending_defense': False, 'pending_maneuver': bool(prompt),
            'pending_attack': deepcopy(pending) if state.get('pending_attack') else None,
            'reaction_prompt': prompt, 'turn_state': deepcopy(state), 'narration': narration,
            'attacks_made': state.get('attacks_made', 0), 'attacks_max': state.get('attacks_max', 1),
            'resolution': 'interrupted' if cancelled else 'hit_confirmed',
            'dice_result': {'type': 'attack_hit_confirmation', 'attack': deepcopy(roll),
                'reaction_type': req.reaction_type, 'reaction_effect': deepcopy(effect)}}
        if isinstance(root.get('special_action'), dict):
            root['special_action'].update(attack=deepcopy(roll), hit=bool(roll.get('hit')),
                is_crit=bool(roll.get('is_crit')))
        if cancelled:
            root.update(hit=False, pending_damage=False, pending_attack_id=None)
            if isinstance(root.get('special_action'), dict):
                root['special_action'].update(hit=False, resolution='interrupted')
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=actor_id,
            payload=origin['payload'], response=root)
    response = {'action': 'reaction', 'actor_id': str(character.id), 'actor_name': character.name,
        'combat_id': str(combat.id), 'combat_revision': revision, 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'attack_roll_resumed': True,
        'reaction_prompt': prompt, 'pending_save': False, 'reaction_effect': effect, 'narration': narration,
        'remaining_slots': dict(character.spell_slots or {}), 'turn_state': get_turn_state(combat, character.id),
        'dice_result': {'type': 'attack_hit_confirmation', 'attack': deepcopy(roll), 'reaction_effect': effect}}
    if cancelled:
        response.update(resolution='interrupted', pending_damage=False)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration,
        dice_result=response['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        actor_name=character.name, narration=narration, reaction_type=req.reaction_type,
        reaction_prompt=prompt, reaction_effect=effect, dice_result=response['dice_result']), db=db)
    return response
