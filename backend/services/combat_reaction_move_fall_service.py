"""Resolve an authored fall in one participant of an already paid reaction move."""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, land_fall, offer_fall_reaction,
)
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_movement_frame_service import movement_frame, movement_origin_matches, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


SOURCE = 'reaction_move_fall'
STALE_FALL = '原反应移动的坠落、目标位置或所等反应已经改变，请刷新。'


def _prompt_parent(owner_id, depth):
    return {'reaction_move_fall': True, 'movement_owner_id': owner_id, 'movement_depth': depth}


async def _target(db, session, target_id):
    from services.combat_banishment_service import is_banished

    target = await load_movement_actor(db, session, target_id)
    return None if target is None or is_banished(target) else target


async def _land(db, session, combat, target, event, *, owner_id, depth, participant):
    hazard, prompt = await land_fall(db, session, combat, target, event, continuation={
        'source': SOURCE, 'movement_owner_id': owner_id, 'movement_depth': depth,
        'participant_index': participant, 'event_id': event['id'],
    })
    if prompt:
        state = get_turn_state(combat, event['target_id'])
        parent = {'movement_owner_id': owner_id, 'movement_depth': depth, '_reaction_move_fall_concentration': True}
        state['pending_indomitable'] = {**state['pending_indomitable'], **parent}
        save_turn_state(combat, event['target_id'], state)
        prompt.update(parent)
    return hazard, prompt


async def start_reaction_move_fall(db, *, session, combat, entity_id, position, owner_id, depth, participant):
    """Capture only the creature that actually entered this authored drop."""
    event = capture_fall(combat, target_id=entity_id, position=position)
    if not event or is_falling_under_protection(session, combat, entity_id):
        return None
    target = await _target(db, session, entity_id)
    if target is None:
        return None
    prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(owner_id, depth))
    if prompt:
        return None, prompt, event
    hazard, prompt = await _land(db, session, combat, target, event,
        owner_id=owner_id, depth=depth, participant=participant)
    return hazard, prompt, event


def _require_frame(combat, owner_id, depth, *, wait_id):
    frame = movement_frame(combat, owner_id, depth) if owner_id and type(depth) is int else None
    if (not frame or frame.get('kind') != 'reaction' or frame.get('phase') != 'hazard'
            or frame.get('turn_token') != turn_token(combat) or not frame.get('fall_wait')
            or frame['fall_wait'] != wait_id or not movement_origin_matches(combat, owner_id, frame)
            or not (frame.get('step') or {}).get('fall_stops_route')):
        raise HTTPException(409, STALE_FALL)
    event = frame.get('fall_event') or {}
    participant = frame.get('ready_trigger_index')
    triggers = frame['step'].get('triggers') or []
    if (not event.get('id') or event.get('combat_id') != str(combat.id)
            or event.get('turn_token') != frame['turn_token'] or type(participant) is not int
            or not 0 <= participant < len(triggers) or triggers[participant]['target_id'] != event.get('target_id')):
        raise HTTPException(409, STALE_FALL)
    return event, frame, triggers[participant]


def require_reaction_move_fall(combat, pending, *, wait_id=None):
    """Validate the original entry, participant and wait before changing any resources."""
    owner_id, depth = pending.get('movement_owner_id'), pending.get('movement_depth')
    event, frame, trigger = _require_frame(combat, owner_id, depth,
        wait_id=wait_id or pending.get('pending_reaction_id'))
    point, target_id = event['position'], event['target_id']
    cell = authored_drop_at(combat, point)
    if (pending.get('reaction_move_fall') is not True or pending.get('trigger') != TRIGGER
            or pending.get('combat_id') != event['combat_id'] or pending.get('target_id') != target_id
            or (pending.get(PRIVATE) or {}).get('event') != event or trigger['to'] != point
            or (combat.entity_positions or {}).get(target_id) != point
            or not cell or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']):
        raise HTTPException(409, STALE_FALL)
    return event, frame


def require_reaction_move_fall_hazard(combat, continuation, *, wait_id=None):
    owner_id, depth = continuation.get('movement_owner_id'), continuation.get('movement_depth')
    result = continuation.get('completed_hazard') or {}
    target_id = result.get('target_id')
    if wait_id is None:
        pending = get_turn_state(combat, target_id).get('pending_indomitable') or {}
        wait_id = pending.get('pending_reaction_id')
    event, frame, trigger = _require_frame(combat, owner_id, depth, wait_id=wait_id)
    landing = {**event['position'], 'z': event['landing_z_ft']}
    if (continuation.get('source') != SOURCE or not continuation.get('hazard_concentration')
            or continuation.get('event_id') != event['id'] or continuation.get('turn_token') != frame['turn_token']
            or continuation.get('participant_index') != frame['ready_trigger_index']
            or result.get('trigger') != TRIGGER or target_id != event['target_id']
            or continuation.get('position') != landing or trigger['to'] != landing
            or (combat.entity_positions or {}).get(target_id) not in (None, landing)):
        raise HTTPException(409, STALE_FALL)
    return frame


def _save_outcome(combat, frame, *, owner_id, target_id, hazard, prompt):
    """The paid step stays entered, with only the falling participant's z updated."""
    landing = deepcopy((combat.entity_positions or {}).get(target_id))
    if landing is not None:
        participant = frame['ready_trigger_index']
        frame['step']['triggers'][participant]['to'] = landing
        frame['ready_triggers'] = deepcopy(frame['step']['triggers'])
        if target_id == owner_id:
            frame['origin'] = deepcopy(landing)
            frame['result']['to'] = deepcopy(landing)
    if prompt:
        frame['fall_wait'] = prompt['pending_reaction_id']
    else:
        frame.pop('fall_wait', None)
        frame.pop('fall_event', None)
        if hazard:
            frame['result']['hazards'].append(deepcopy(hazard))
    save_movement_frame(combat, owner_id, frame)


def _require_choice(combat, caster, req, pending):
    caster_id = str(caster.id)
    if (req.reaction_type not in {'feather_fall', 'decline'} or req.pending_spell_id
            or req.character_id != caster_id or pending.get('reactor_character_id') != caster_id
            or req.combat_id != str(combat.id) or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.target_id not in {None, pending.get('target_id')}):
        raise HTTPException(409, STALE_FALL)


async def _finish_choice(db, session, combat, caster, req, pending, event, frame, target, *, effect=None):
    owner_id, depth = pending['movement_owner_id'], pending['movement_depth']
    target_id = event['target_id']
    hazard = prompt = None
    protected = effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled'
    if protected:
        effect['protected'] = True
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, event, target,
            parent=_prompt_parent(owner_id, depth), declined=declined)
        if prompt:
            narration = '等待下一位可施放羽落术的角色决定。'
        else:
            hazard, prompt = await _land(db, session, combat, target, event,
                owner_id=owner_id, depth=depth, participant=frame['ready_trigger_index'])
            narration = hazard_result_to_log_text(hazard)
            if prompt:
                narration += ' 本次伤害已结算，等待专注豁免选择。'
        if effect is not None:
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            narration = f'{caster.name}的羽落术{reason}。{narration}'
    _save_outcome(combat, frame, owner_id=owner_id, target_id=target_id, hazard=hazard, prompt=prompt)
    awaiting_feather_fall = bool(prompt and prompt.get('trigger') == TRIGGER)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': target_id, 'pending_counterspell': False,
        'pending_defense': False, 'pending_damage': awaiting_feather_fall, 'pending_save': bool(prompt) and not awaiting_feather_fall,
        'remaining_slots': dict(caster.spell_slots or {}), 'reaction_prompt': prompt, 'narration': narration,
        'reaction_effect': effect if protected else {**(effect or {}), 'hazard': hazard},
        **({'dice_result': {'hazard': hazard}} if hazard else {})}


async def complete_paid_reaction_move_fall(db, *, session, combat, caster, req, window):
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment, finish_combat_feather_fall
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_window

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    _require_choice(combat, caster, req, pending)
    event, frame = require_reaction_move_fall(combat, pending, wait_id=window.pending_spell_id)
    target_id = event['target_id']
    target = await _target(db, session, target_id)
    if target is None:
        raise HTTPException(409, STALE_FALL)
    snapshot, payment = window.cast_state['fall_snapshot'], window.cast_state['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, event['id'], str(caster.id), snapshot, [target_id], payment)
            effect = {key: payment[key] for key in ('slot_level', 'slot_level_number', 'reaction_spent')}
            effect.update(outcome='cancelled', feather_fall_descents=[])
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, [target_id], cast_id=event['id'],
                target_entities=[target], payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return await _finish_choice(db, session, combat, caster, req, pending, event, frame, target, effect=effect)


async def resolve_reaction_move_fall(db, *, session, combat, req, pending, caster):
    """Resolve under the saved reaction movement's outer transaction and receipts."""
    _require_choice(combat, caster, req, pending)
    event, frame = require_reaction_move_fall(combat, pending)
    caster_id, target_id = str(caster.id), event['target_id']
    state = get_turn_state(combat, caster_id)
    target = await _target(db, session, target_id)
    if target is None or state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, STALE_FALL)
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster_id, state)
        return await _finish_choice(db, session, combat, caster, req, pending, event, frame, target)

    from services.combat_feather_fall_service import begin_combat_feather_fall, prepare_combat_feather_fall
    from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
    from services.feather_fall_service import FeatherFallError
    from services.reaction_move_feather_fall_counterspell_service import counter_prompt, stage
    from services.spell_component_service import session_component_others

    require_reaction_spell_timing(combat, caster_id, state)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [target_id], cast_id=event['id'],
            target_entities=[target], component_others=await session_component_others(db, session))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = await stage(db, session=session, combat=combat, caster=caster, req=req, pending=pending,
        snapshot=snapshot, payment=payment)
    if not window.reactor_id:
        return await complete_paid_reaction_move_fall(db, session=session, combat=combat, caster=caster, req=req, window=window)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': target_id,
        'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True,
        'remaining_slots': dict(caster.spell_slots or {}), 'reaction_prompt': await counter_prompt(db, session, combat, window),
        'narration': f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。'}


async def resume_reaction_move_fall_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_decision_service import hazard_choice_response

    frame = require_reaction_move_fall_hazard(combat, continuation, wait_id=req.pending_reaction_id)
    hazard = deepcopy(continuation['completed_hazard'])
    target_id = str(character.id)
    if target_id != hazard['target_id'] or not hazard_position_matches(combat, character, continuation):
        raise HTTPException(409, STALE_FALL)
    _save_outcome(combat, frame, owner_id=continuation['movement_owner_id'], target_id=target_id, hazard=hazard, prompt=None)
    return hazard_choice_response(character, req, hazard, save, hazard_result_to_log_text(hazard), concentration=True)
