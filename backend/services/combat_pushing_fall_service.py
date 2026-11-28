"""Settle a mapped drop inside its original paid weapon push."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException
from models import Character, GameLog
from schemas.ws_events import CombatUpdate
from services.combat_active_aftermath_service import FRAME, live_target_state, refresh_aftermath
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import PRIVATE, TRIGGER
from services.combat_movement_actor_service import load_movement_actor, movement_value, refresh_movement_actor
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned


def _prompt_parent(pending):
    return {'active_aftermath_owner_id': str(pending['maneuver']['source_id']),
        'pending_attack_id': pending['pending_attack_id'], 'pending_pushing': True}


def _set_wait(progress, event, reaction_id):
    progress['fall_wait'] = {'event_id': event['id'], 'reaction_id': reaction_id, 'cursor': progress['cursor']}


def _protected_enemy_fall(event, effect):
    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'protected': True,
        'final_damage': 0, 'feather_fall': effect}


async def _land_pushed_creature(db, session, combat, pending, progress, target, event):
    from services.combat_fall_move_service import land_fall

    result, prompt = await land_fall(db, session, combat, target, event, continuation={
        'source': 'pushing', 'owner_id': str(pending['maneuver']['source_id']),
        'pending_attack_id': pending['pending_attack_id'], 'cursor': progress['cursor']})
    progress['position'] = deepcopy(combat.entity_positions[event['target_id']])
    if not prompt:
        from services.combat_hazard_service import hazard_result_to_log_text
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=hazard_result_to_log_text(result), dice_result={'hazard': result}))
    return result, prompt


async def _fall_fallback(db, session, combat, pending, progress, target, event, *, declined=()):
    from services.combat_fall_move_service import offer_fall_reaction

    prompt = await offer_fall_reaction(db, session, combat, event, target,
        parent=_prompt_parent(pending), declined=declined)
    if prompt:
        _set_wait(progress, event, prompt['pending_reaction_id'])
        return None, prompt
    return await _land_pushed_creature(db, session, combat, pending, progress, target, event)


async def start_pushing_fall(db, session, combat, pending, progress, target):
    """Called only after the original weapon push enters its saved step."""
    from services.combat_banishment_service import is_banished
    from services.combat_fall_move_service import capture_fall, is_falling_under_protection

    identity = str(pending['target_id'])
    if (is_banished(target) or str(movement_value(target, 'id', '')) != identity
            or is_falling_under_protection(session, combat, identity)):
        return False, None, None
    event = capture_fall(combat, target_id=identity, position=progress['position'])
    if not event:
        return False, None, None
    progress['drop_entered'] = True
    effect = None
    if isinstance(target, dict) and (pending.get('attack_origin') or {}).get('kind') in {None, 'ai_attack'}:
        from services.pushing_feather_fall_counterspell_service import stage_enemy_pushing_fall

        effect, prompt = await stage_enemy_pushing_fall(db, session, combat, pending, progress, target, event)
        if prompt:
            _save_enemy_fall_wait(combat, pending, progress, event, prompt['instant_spell_id'])
            return True, None, prompt
        if effect and effect.get('outcome') == 'resolved':
            return True, _protected_enemy_fall(event, effect), None
        if effect:
            target = refresh_movement_actor(session, target)
    result, prompt = await _fall_fallback(db, session, combat, pending, progress, target, event)
    if result and effect:
        result['feather_fall'] = effect
    return True, result, prompt


def _require_pushing_fall_frame(combat, owner, attack_id, event, expected_wait):
    from services.combat_fall_move_service import authored_drop_at

    state = get_turn_state(combat, owner)
    frame = deepcopy(state.get(FRAME) or {})
    attack, progress = frame.get('pending') or {}, frame.get('pushing') or {}
    origin_kind = (attack.get('attack_origin') or {}).get('kind')
    maneuver, wait = attack.get('maneuver') or {}, progress.get('fall_wait') or {}
    position, target_id = event.get('position'), event.get('target_id')
    path, cursor = (progress.get('plan') or {}).get('path') or [], progress.get('cursor')
    cell = authored_drop_at(combat, position) if isinstance(position, dict) and {'x', 'y', 'z'} <= position.keys() else None
    if (not attack_id or not owner or not target_id or not event.get('id') or not expected_wait
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or event.get('combat_id') != str(combat.id) or event.get('turn_token') != frame.get('turn_token')
            or attack.get('pending_attack_id') != attack_id or str(attack.get('target_id')) != target_id
            or origin_kind == 'movement_attack'
            or maneuver.get('name') != 'pushing' or str(maneuver.get('source_id')) != owner
            or progress.get('phase') != 'hazard' or not progress.get('drop_entered')
            or type(cursor) is not int or not 0 <= cursor < len(path) or path[cursor] != position
            or wait != {'event_id': event['id'], 'reaction_id': expected_wait, 'cursor': cursor}
            or progress.get('position') != position or (combat.entity_positions or {}).get(target_id) != position
            or not cell or cell['landing_z_ft'] != event.get('landing_z_ft') or cell['label'] != event.get('label')):
        raise HTTPException(409, '原推离坠落的攻击、位置或反应已改变，请刷新。')
    if origin_kind == 'ai_attack':
        saved = state.get('ai_attack_continuation') or {}
        count = saved.get('attacks_completed')
        index = combat.current_turn_index or 0
        order = combat.turn_order or []
        if (not 0 <= index < len(order) or str(order[index].get('character_id')) != owner
                or saved.get('ai_aftermath_id') != attack_id or str(saved.get('target_id')) != target_id
                or not state.get('action_used') or type(count) is not int or count < 1
                or count != saved.get('total_attacks') or count != state.get('attacks_made')):
            raise HTTPException(409, '原托管推离攻击的回合或已支付攻击记录已改变，请刷新。')
    return frame


def require_pushing_fall(combat, caster_id, req, pending, *, wait_id=None):
    owner, attack_id = pending.get('active_aftermath_owner_id'), pending.get('pending_attack_id')
    event = (pending.get(PRIVATE) or {}).get('event') or {}
    target_id = event.get('target_id')
    frame = _require_pushing_fall_frame(combat, owner, attack_id, event, wait_id or req.pending_reaction_id)
    if (pending.get('trigger') != TRIGGER or pending.get('combat_id') != str(combat.id)
            or pending.get('target_id') != target_id or pending.get('reactor_character_id') != str(caster_id)
            or req.character_id != str(caster_id) or req.combat_id != str(combat.id)
            or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.pending_spell_id or req.target_id not in {None, target_id}
            or req.reaction_type not in {'feather_fall', 'decline'}
            or (wait_id is None and get_turn_state(combat, caster_id).get('pending_attack_reaction') != pending)):
        raise HTTPException(409, '原推离坠落的攻击、位置或反应已改变，请刷新。')
    return event, frame


def require_enemy_pushing_fall(combat, owner, attack_id, event, wait_id):
    frame = _require_pushing_fall_frame(combat, owner, attack_id, event, wait_id)
    attack, push = frame['pending'], frame['pushing']
    result, cursor = push['result'], push['cursor']
    kind = (attack.get('attack_origin') or {}).get('kind')
    origin = attack.get('_ai_pushing_fall') if kind == 'ai_attack' else attack.get('_pushing_maneuver_origin')
    if (kind not in {None, 'ai_attack'} or attack.get('target_is_enemy') is not True or not origin
            or (attack['maneuver'].get('save_result') or {}).get('success') is not False
            or result.get('pending_movement') is not True or result.get('path') != push['plan']['path'][:cursor + 1]
            or result.get('distance_ft') != (cursor + 1) * 5):
        raise HTTPException(409, '原推离攻击或已进入路线已改变，请刷新。')
    return frame


def _save_frame(combat, owner_id, frame):
    state = get_turn_state(combat, owner_id)
    state[FRAME] = frame
    save_turn_state(combat, owner_id, state)


def _save_enemy_fall_wait(combat, pending, progress, event, spell_id):
    # The first projection checks the window's parent before the damage
    # handler has attached its full aftermath and original damage receipt.
    owner = str(pending['maneuver']['source_id'])
    _set_wait(progress, event, spell_id)
    progress['result']['pending_movement'] = True
    frame = get_turn_state(combat, owner).get(FRAME) or {}
    if (frame.get('pending') or {}).get('pending_attack_id') != pending['pending_attack_id']:
        frame = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
            'pending': deepcopy(pending), 'receipts': []}
    _save_frame(combat, owner, {**frame, 'pushing': deepcopy(progress)})


def set_pushing_fall_wait(combat, owner_id, frame, wait_id):
    frame['pushing']['fall_wait']['reaction_id'] = wait_id
    _save_frame(combat, owner_id, frame)


def pushing_fall_receipt(session, combat, owner, attack_id):
    record = combat_receipt(session, f'damage:{attack_id}')
    if (not record or record.combat_id != str(combat.id) or record.actor_character_id != owner
            or record.fingerprint != combat_command_fingerprint({'pending_attack_id': attack_id})
            or not record.response or not record.response.get('pending_pushing')):
        raise HTTPException(409, '原推离伤害回执已失效，请刷新。')
    return record


async def _participants(db, session, combat, pending, event):
    from services.combat_banishment_service import is_banished

    owner = pending['active_aftermath_owner_id']
    source = await db.get(Character, owner)
    target = await load_movement_actor(db, session, event['target_id'])
    if (not source or str(source.session_id) != str(session.id) or target is None or is_banished(target)):
        raise HTTPException(409, '原推离攻击的参与者已改变，请刷新。')
    return source, target


def _response(combat, caster, req, target, effect, narration):
    return {'action': 'reaction', 'actor_id': str(caster.id), 'actor_name': caster.name,
        'combat_id': str(combat.id), 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': str(movement_value(target, 'id')),
        'target_state': live_target_state(target), 'reaction_effect': effect, 'narration': narration,
        'pending_counterspell': False, 'attack_roll_resumed': True,
        'remaining_slots': dict(caster.spell_slots or {})}


async def _finish(db, session, combat, caster, req, pending, event, frame, source, target, root, *, effect=None):
    from services.combat_hazard_service import hazard_result_to_log_text

    progress = frame['pushing']
    progress.pop('fall_wait', None)
    hazard = prompt = None
    if effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled':
        effect['protected'] = True
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        hazard, prompt = await _fall_fallback(db, session, combat, frame['pending'], progress, target, event,
            declined=declined)
        narration = hazard_result_to_log_text(hazard) if hazard else '等待下一位可施放羽落术的角色决定。'
        if effect is not None:
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            narration = f'{caster.name}的羽落术{reason}。{narration}'

    if not prompt:
        if hazard:
            progress['result']['hazards'].append(hazard)
        progress['phase'] = 'ready'
    _save_frame(combat, source.id, frame)
    response = _response(combat, caster, req, target, {**(effect or {}), 'hazard': hazard}, narration)
    if hazard:
        response['dice_result'] = {'hazard': hazard}
    response = await refresh_aftermath(db, session=session, combat=combat, character=caster, req=req,
        source=source, target=target, frame=frame, root=root, response=response)
    return root, response


async def finish_enemy_pushing_fall(db, session, combat, window, event, frame, *, caster, effect, prompt=None):
    from services.combat_hazard_service import hazard_result_to_log_text

    pending, progress = frame['pending'], frame['pushing']
    source, target = await _participants(db, session, combat, _prompt_parent(pending), event)
    if not isinstance(target, dict):
        raise HTTPException(409, '原推离施法目标已改变，请刷新。')
    name = movement_value(caster, 'name', '施法者')
    root = deepcopy(pushing_fall_receipt(session, combat, str(source.id), pending['pending_attack_id']).response)
    hazard = None
    if effect is None:
        narration = f'{name}已支付羽落术费用，等待反制。坠落伤害尚未结算。'
    else:
        progress.pop('fall_wait', None)
        if effect.get('outcome') == 'resolved':
            effect = {**effect, 'protected': True}
        settled_effect = effect
        if effect.get('counterspelled'):
            from services.pushing_feather_fall_counterspell_service import stage_enemy_pushing_fall

            previous = (*window.cast_state.get('countered_casters', ()), window.caster_id)
            backup_effect, prompt = await stage_enemy_pushing_fall(
                db, session, combat, pending, progress, target, event, countered_casters=previous)
            settled_effect = backup_effect or effect
            target = refresh_movement_actor(session, target)
        if prompt:
            _set_wait(progress, event, prompt['instant_spell_id'])
            narration = f'{name}的羽落术被反制。等待结算下一次羽落术。'
        elif settled_effect.get('outcome') == 'resolved':
            hazard = _protected_enemy_fall(event, {**settled_effect, 'protected': True})
            target_name = movement_value(target, 'name', '坠落者')
            narration = (f'{name}施放羽落术，{target_name}开始缓慢下降。' if settled_effect is effect
                else f'{name}的羽落术被反制。{target_name}在后续羽落术保护下缓慢下降。')
        else:
            hazard, prompt = await _fall_fallback(db, session, combat, pending, progress, target, event)
            if hazard:
                hazard['feather_fall'] = settled_effect
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            continuation = hazard_result_to_log_text(hazard) if hazard else '等待下一位可施放羽落术的角色决定。'
            narration = f'{name}的羽落术{reason}。{continuation}'
        if not prompt:
            if hazard:
                progress['result']['hazards'].append(hazard)
            progress['phase'] = 'ready'

    _save_frame(combat, str(source.id), frame)
    response = {'action': 'reaction', 'actor_id': window.caster_id, 'actor_name': name,
        'combat_id': str(combat.id), 'target_id': event['target_id'], 'target_state': live_target_state(target),
        'reaction_effect': {**effect, 'hazard': hazard} if effect else None, 'narration': narration,
        'reaction_prompt': prompt, 'attack_roll_resumed': True}
    if hazard:
        response['dice_result'] = {'hazard': hazard}
    receipts = [{'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'],
        'payload': choice['payload']} for choice in window.choices] if effect else ()
    return await refresh_aftermath(db, session=session, combat=combat, character=caster, req=None,
        source=source, target=target, frame=frame, root=root, response=response, continuation_receipts=receipts)


async def refresh_waiting_pushing_fall(db, session, combat, caster, req, window):
    pending = window.pending_snapshot
    event, frame = require_pushing_fall(combat, caster.id, req, pending, wait_id=window.pending_spell_id)
    source, target = await _participants(db, session, combat, pending, event)
    root = deepcopy(pushing_fall_receipt(session, combat, str(source.id), pending['pending_attack_id']).response)
    response = _response(combat, caster, req, target, {},
        f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。')
    response = await refresh_aftermath(db, session=session, combat=combat, character=caster, req=req,
        source=source, target=target, frame=frame, root=root, response=response)
    return root, response


async def complete_paid_pushing_fall(db, session, combat, caster, req, window):
    from services.combat_feather_fall_service import (cancel_combat_feather_fall_payment,
        feather_fall_payment_summary, finish_combat_feather_fall)
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_window

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    event, frame = require_pushing_fall(combat, caster.id, req, pending, wait_id=window.pending_spell_id)
    source, target = await _participants(db, session, combat, pending, event)
    root = deepcopy(pushing_fall_receipt(session, combat, str(source.id), pending['pending_attack_id']).response)
    target_id, snapshot, payment = event['target_id'], window.cast_state['fall_snapshot'], window.cast_state['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, event['id'], str(caster.id), snapshot, [target_id], payment)
            effect = feather_fall_payment_summary(payment)
            effect.update(outcome='cancelled', feather_fall_descents=[])
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, [target_id],
                cast_id=event['id'], target_entities=[target], payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return await _finish(db, session, combat, caster, req, pending, event, frame, source, target, root, effect=effect)


async def resolve_pushing_fall(db, session, combat, caster, req, pending):
    from api.combat._shared import _broadcast_combat

    event, frame = require_pushing_fall(combat, caster.id, req, pending)
    source, target = await _participants(db, session, combat, pending, event)
    root = deepcopy(pushing_fall_receipt(session, combat, str(source.id), pending['pending_attack_id']).response)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if req.reaction_type == 'decline':
            state = get_turn_state(combat, caster.id)
            state.pop('pending_attack_reaction', None)
            save_turn_state(combat, caster.id, state)
            root, response = await _finish(db, session, combat, caster, req, pending, event, frame, source, target, root)
        else:
            root, response = await _cast_pushing_fall(db, session, combat, caster, req, pending, event, target)
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, None if root.get('combat_over') else combat, CombatUpdate(**response), db=db)
    return response


async def _cast_pushing_fall(db, session, combat, caster, req, pending, event, target):
    from services.combat_feather_fall_service import prepare_combat_feather_fall, begin_combat_feather_fall
    from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
    from services.feather_fall_service import FeatherFallError
    from services.pushing_feather_fall_counterspell_service import stage_pushing_fall_counter
    from services.spell_component_service import session_component_others

    caster_id = str(caster.id)
    require_reaction_spell_timing(combat, caster_id, get_turn_state(combat, caster_id))
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [event['target_id']],
            cast_id=event['id'], target_entities=[target],
            component_others=await session_component_others(db, session), metamagic=getattr(req, 'metamagic', None),
            feather_fall_source=getattr(req, 'feather_fall_source', None),
            spell_slot_level=getattr(req, 'spell_slot_level', None))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = await stage_pushing_fall_counter(db, session=session, combat=combat, caster=caster, req=req,
        pending=pending, snapshot=snapshot, payment=payment)
    if window.reactor_id:
        return await refresh_waiting_pushing_fall(db, session, combat, caster, req, window)
    return await complete_paid_pushing_fall(db, session, combat, caster, req, window)
