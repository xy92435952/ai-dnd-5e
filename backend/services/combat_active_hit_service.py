"""Confirm an active weapon hit before hit riders or the separate damage request."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from models import Character, GameLog
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_command_service import reaction_command_payload, require_reaction_trigger
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_reaction_service import calculate_shield_prevention
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

FRAME = 'pending_active_hit'
STAGE = 'before_hit_confirmation'


async def refresh_active_hit_replay(db, session, record, response):
    '''Rebuild Shield choices for the same attack, without replaying the hit.'''
    saved = response.get('reaction_prompt') or {}
    if not response.get('pending_defense') or saved.get('resolution_stage') != STAGE:
        return response

    from models import CombatState
    from services.combat_reaction_command_service import project_pending_reactions

    combat = await db.get(CombatState, record.combat_id)
    if not combat or str(combat.session_id) != str(session.id):
        return response
    frame = get_turn_state(combat, record.actor_character_id).get(FRAME) or {}
    reactor_id = frame.get('reactor_id')
    reaction_id = frame.get('pending_reaction_id')
    if (not reaction_id or reactor_id != saved.get('reactor_character_id')
            or reaction_id != saved.get('pending_reaction_id')
            or frame.get('pending_attack_id') != response.get('pending_attack_id')):
        return response

    states = await project_pending_reactions(db, combat)
    current = states.get(reactor_id, {}).get('pending_attack_reaction') or {}
    if current.get('pending_reaction_id') != reaction_id:
        return response
    prompt = {**saved, 'options': current.get('options', []),
        'available_reactions': current.get('available_reactions', []),
        'spell_slots': current.get('spell_slots', {}),
        **{key: current[key] for key in ('can_react', 'reaction_used', 'context',
            'spell_casting_block_reason', 'cancellation_reason', 'cancelled_action') if key in current}}
    return {**response, 'reaction_prompt': prompt}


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
    if pending.get('hit') and pending.get('target_is_enemy'):
        from services.enemy_shield_counterspell_service import stage_enemy_weapon_shield
        prompt = await stage_enemy_weapon_shield(db, session, combat, character, pending,
            origin=origin, receipts=receipts)
        if prompt:
            return prompt, None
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


async def resume_enemy_weapon_shield(db, session, combat, attacker, pending, origin, *, effect, cancelled=False):
    """Restore the original attack after its automatic defender finishes casting."""
    for key in ('pending_save', 'pending_defense', 'pending_counterspell'):
        pending.pop(key, None)
    roll = pending['attack_roll']
    if effect.get('new_ac') is not None:
        roll['target_ac'] = effect['new_ac']
    if cancelled or effect.get('hit_blocked'):
        pending.update(hit=False, is_crit=False)
        roll.update(hit=False, is_crit=False, forced_crit=None)
    actor_id = pending['attacker_id']
    state = get_turn_state(combat, actor_id)
    if (state.get('pending_attack') or {}).get('pending_attack_id') != pending['pending_attack_id']:
        return None
    if attacker is None or not pending.get('hit'):
        state.pop('pending_attack', None)
        save_turn_state(combat, actor_id, state)
        return None
    prompt = await confirm_active_hit(db, session=session, combat=combat, character=attacker,
        pending=pending, origin=origin)
    # Eldritch Strike and maneuver admission can update live turn state.
    state = get_turn_state(combat, attacker.id)
    state['pending_attack'] = pending
    save_turn_state(combat, attacker.id, state)
    return prompt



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
    return public_move_state(get_turn_state(combat, actor_id))


def _active_receipts(session, combat, actor_id, frame):
    for origin in [frame['origin'], *frame['receipts']]:
        record = combat_receipt(session, origin['key'])
        if (record and record.response is not None and record.combat_id == str(combat.id)
                and record.actor_character_id == actor_id
                and record.fingerprint == combat_command_fingerprint(origin['payload'])
                and record.response.get('pending_attack_id') == frame['pending_attack_id']):
            yield origin, record


def require_active_weapon_shield_origin(session, combat, actor_id, frame):
    records = list(_active_receipts(session, combat, actor_id, frame))
    if len(records) != 1 + len(frame['receipts']):
        raise HTTPException(409, '原攻击或精准攻击回执不符，请刷新后恢复原选择。')
    return records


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
    cancelled = (not source or str(source.session_id) != str(session.id)
        or not present_in_scene(source, session) or not present_in_scene(character, session))
    if req.reaction_type == 'shield' and not cancelled:
        from services.combat_action_rules_service import can_take_reaction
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
        require_active_weapon_shield_origin(session, combat, actor_id, frame)
        from services.weapon_shield_counterspell_service import stage_weapon_shield
        response, event = await stage_weapon_shield(db, session, combat, character, req, incoming,
            parent_kind='active_weapon_hit', parent_context={
                'parent_id': actor_id, 'parent_frame': frame, 'parent_pending': pending})
        await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    else:
        response, event = await _finish_active_hit(db, session, combat, character, source,
            actor_id=actor_id, frame=frame, pending=pending, incoming=incoming, reaction_type=req.reaction_type,
            character_id=str(character.id), character_name=character.name, cancelled=cancelled)
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    await _broadcast_combat(session, combat, event, db=db)
    return response


async def wait_active_weapon_shield(db, session, combat, window, *, prompt, effect):
    context = window.cast_state
    actor_id, frame = context['parent_id'], context['parent_frame']
    character = await db.get(Character, window.caster_id)
    narration = f"{context['actor_name']}已施放护盾术，等待反制。原攻击尚未结算。"
    revision = combat_revision_after_commit(db, session)
    state = public_move_state(get_turn_state(combat, actor_id))
    for origin, record in require_active_weapon_shield_origin(session, combat, actor_id, frame):
        root = {**deepcopy(record.response), 'combat_revision': revision, 'pending_counterspell': True,
            'pending_save': True, 'pending_defense': True, 'reaction_prompt': prompt, 'turn_state': state,
            'narration': narration}
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=actor_id, payload=origin['payload'], response=root)
    return _active_response(db, session, combat, character, window.caster_id, context['actor_name'],
        incoming=window.pending_snapshot, reaction_type='shield', roll=context['parent_pending']['attack_roll'],
        effect=effect, narration=narration, prompt=prompt, waiting=True, paid=True)


async def continue_active_weapon_shield(db, session, combat, window, *, paid_defense, valid):
    context = window.cast_state
    actor_id, frame = context['parent_id'], context['parent_frame']
    pending = deepcopy(context['parent_pending'])
    state = get_turn_state(combat, actor_id)
    character = await db.get(Character, window.caster_id)
    if character is not None and str(character.session_id) != str(session.id):
        character = None
    # An invalid window may coexist with a newer attack in the same turn.
    if state.get(FRAME) != frame or state.get('pending_attack') != pending:
        return _active_response(db, session, combat, character, window.caster_id, context['actor_name'],
            incoming=window.pending_snapshot, reaction_type='shield', roll=pending['attack_roll'],
            effect={**paid_defense['effect'], 'cancelled': True},
            narration='原攻击等待已失效，已付反应和护盾术费用保留。', cancelled=True, paid=True,
            closing_combat=bool(context.get('closing_combat')))
    source = await db.get(Character, actor_id)
    cancelled = (not valid or not source or str(source.session_id) != str(session.id)
        or character is None or not present_in_scene(source, session) or not present_in_scene(character, session))
    return await _finish_active_hit(db, session, combat, character, source,
        actor_id=actor_id, frame=frame, pending=pending, incoming=window.pending_snapshot, reaction_type='shield',
        character_id=window.caster_id, character_name=context['actor_name'], cancelled=cancelled,
        paid_defense=paid_defense, closing_combat=bool(context.get('closing_combat')))


async def _finish_active_hit(db, session, combat, character, source, *, actor_id, frame, pending, incoming,
        reaction_type, character_id, character_name, cancelled, paid_defense=None, closing_combat=False):
    effect = {**(paid_defense['effect'] if paid_defense else {}), 'hit_blocked': False}
    if paid_defense and cancelled:
        effect['cancelled'] = True
    if paid_defense and paid_defense['resolved'] and not cancelled:
        from services.combat_reaction_service import apply_paid_shield
        apply_paid_shield(character, combat, paid_defense['payment']['slot_level'])
        effect.update(calculate_shield_prevention(incoming))
        effect['hit_blocked'] = bool(effect['blocked_attacks'])
        roll = pending['attack_roll']
        roll['target_ac'] += 0 if 'shield_spell' in incoming.get('target_conditions_before_damage', []) else 5
        effect['new_ac'] = roll['target_ac']
        if effect['hit_blocked']:
            pending.update(hit=False, is_crit=False)
            roll.update(hit=False, is_crit=False, forced_crit=None)
    target_state = get_turn_state(combat, character_id)
    if (target_state.get('pending_attack_reaction') or {}).get('pending_reaction_id') == incoming['pending_reaction_id']:
        target_state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character_id, target_state)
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
    if cancelled:
        narration = ('原攻击已取消，已付反应和护盾术费用保留。' if paid_defense
            else '原攻击者或目标已离场，本次攻击取消，未新增消耗。')
    else:
        shield = '的护盾术被反制' if effect.get('counterspelled') else (
            '施放护盾术' if reaction_type == 'shield' else '放弃护盾术')
        narration = f'{character_name}{shield}，' + (
            '挡下本次攻击。' if effect['hit_blocked'] else '原攻击仍命中，等待攻击者继续结算。')
    roll = pending['attack_roll']
    revision = combat_revision_after_commit(db, session)
    for origin, record in _active_receipts(session, combat, actor_id, frame):
        root = {**deepcopy(record.response), **deepcopy(roll), 'combat_revision': revision,
            'pending_save': False, 'pending_defense': False, 'pending_maneuver': bool(prompt),
            'pending_attack': deepcopy(pending) if state.get('pending_attack') else None,
            'reaction_prompt': prompt, 'turn_state': deepcopy(state), 'narration': narration,
            'attacks_made': state.get('attacks_made', 0), 'attacks_max': state.get('attacks_max', 1),
            'resolution': 'interrupted' if cancelled else 'hit_confirmed',
            'dice_result': {'type': 'attack_hit_confirmation', 'attack': deepcopy(roll),
                'reaction_type': reaction_type, 'reaction_effect': deepcopy(effect)}}
        if paid_defense:
            root['pending_counterspell'] = False
        if isinstance(root.get('special_action'), dict):
            root['special_action'].update(attack=deepcopy(roll), hit=bool(roll.get('hit')),
                is_crit=bool(roll.get('is_crit')))
        if cancelled:
            root.update(hit=False, pending_damage=False, pending_attack_id=None)
            if isinstance(root.get('special_action'), dict):
                root['special_action'].update(hit=False, resolution='interrupted')
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=actor_id,
            payload=origin['payload'], response=root)
    response, event = _active_response(db, session, combat, character, character_id, character_name,
        incoming=incoming, reaction_type=reaction_type, roll=roll, effect=effect, narration=narration, prompt=prompt,
        cancelled=cancelled, paid=paid_defense is not None, closing_combat=closing_combat)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration,
        dice_result=response['dice_result']))
    return response, event


def _active_response(db, session, combat, character, character_id, character_name, *, incoming, reaction_type,
        roll, effect, narration, prompt=None, waiting=False, cancelled=False, paid=False, closing_combat=False):
    response = {'action': 'reaction', 'actor_id': character_id, 'actor_name': character_name,
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'reaction_type': reaction_type, 'pending_reaction_id': incoming['pending_reaction_id'],
        'reaction_resolved': not waiting, 'attack_roll_resumed': not waiting, 'reaction_prompt': prompt,
        'pending_save': waiting, 'reaction_effect': effect, 'narration': narration,
        'remaining_slots': dict(character.spell_slots or {}) if character else {},
        'turn_state': public_move_state(get_turn_state(combat, character_id)),
        'dice_result': {'type': 'attack_hit_confirmation', 'attack': deepcopy(roll), 'reaction_effect': effect}}
    if paid:
        from services.concentration_identity_service import public_class_resources
        response.update(pending_counterspell=waiting, class_resources=public_class_resources(character))
    if cancelled:
        response.update(resolution='interrupted', pending_damage=False)
    if closing_combat:
        response['combat_over'] = True
    return response, CombatUpdate(**response)
