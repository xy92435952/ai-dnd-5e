"""Finish a trusted fall in the current creature's paid Thunderwave push."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, land_fall, offer_fall_reaction,
)
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


SOURCE = 'area_push_fall'
STALE_FALL = '原雷鸣波推离的坠落、位置或反应已改变，请刷新。'


def _prompt_parent(continuation):
    return {'area_push_pending': True, 'area_push_fall': True,
        'movement_owner_id': continuation['movement_owner_id'], 'movement_depth': continuation['movement_depth']}


async def _target(db, session, target_id):
    from services.combat_banishment_service import is_banished

    target = await load_movement_actor(db, session, target_id)
    return None if target is None or is_banished(target) else target


def _save_outcome(combat, progress, event, hazard, prompt):
    position = deepcopy((combat.entity_positions or {}).get(event['target_id']))
    progress['position'] = progress['result']['to'] = position
    progress['fall_stops_route'] = True
    if prompt:
        progress['fall_event'] = deepcopy(event)
        progress['fall_wait'] = prompt['pending_reaction_id']
        progress['waiting_prompt'] = deepcopy(prompt)
    else:
        progress.pop('fall_event', None)
        progress.pop('fall_wait', None)
        progress.pop('waiting_prompt', None)
        progress['phase'] = 'ready'
        if hazard:
            progress['result']['hazards'].append(deepcopy(hazard))


async def _land(db, session, combat, target, event, continuation, progress):
    from services.combat_pushing_service import _release_separated_grapples

    identity = event['target_id']
    hazard, prompt = await land_fall(db, session, combat, target, event,
        continuation={**continuation, 'source': SOURCE, 'fall_event_id': event['id']})
    enemies = list((session.game_state or {}).get('enemies', []))
    released = await _release_separated_grapples(db, session, combat, enemies, identity, include_altitude=True)
    if released:
        progress['result']['target_results'].extend(released)
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        for entry in released:
            if entry['target_id'] == identity:
                hazard['conditions'] = deepcopy(entry['conditions'])
                if hazard.get('target_state'):
                    hazard['target_state']['conditions'] = deepcopy(entry['conditions'])
                break
    _bind_fall_save(combat, identity, continuation, hazard, prompt)
    return hazard, prompt


def _bind_fall_save(combat, target_id, continuation, hazard, prompt):
    from services.combat_hazard_control_save_service import bind_fall_save

    fields = {**_prompt_parent(continuation), '_area_push_fall_concentration': True}
    bind_fall_save(combat, target_id, prompt, fields, result=hazard)


async def start_area_push_fall(db, *, session, combat, target, position, continuation, progress, pending, cast_state):
    """Return whether this actual entry was a new fall and its waiting prompt."""
    owner = continuation['movement_owner_id']
    event = capture_fall(combat, target_id=owner, position=position)
    if not event or is_falling_under_protection(session, combat, owner):
        return False, None
    effect = None
    if isinstance(target, dict):
        from services.enemy_area_push_feather_fall_service import stage_enemy_area_fall
        effect, prompt = await stage_enemy_area_fall(db, session, combat, target, event,
            continuation, progress, pending, cast_state)
        if prompt:
            return True, prompt
        if effect and effect['outcome'] == 'resolved':
            _save_outcome(combat, progress, event, _protected_enemy_fall(event, effect), None)
            return True, None
        if effect:
            from services.combat_movement_actor_service import refresh_movement_actor
            target = refresh_movement_actor(session, target)
    prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(continuation))
    hazard = None
    if not prompt:
        hazard, prompt = await _land(db, session, combat, target, event, continuation, progress)
        if effect:
            hazard['feather_fall'] = effect
    _save_outcome(combat, progress, event, hazard, prompt)
    if hazard and not prompt:
        _log_fall(db, session, hazard)
    return True, prompt


def _protected_enemy_fall(event, effect):
    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'protected': True,
        'final_damage': 0, 'feather_fall': effect}


async def finish_enemy_area_fall(db, session, combat, event, frame, target, effect):
    from services.combat_area_push_continuation_service import area_push_origin

    owner = event['target_id']
    progress = frame['pending']['area_sequence']['push_state']['progress'][owner]
    hazard = prompt = None
    if effect['outcome'] == 'resolved':
        hazard = _protected_enemy_fall(event, effect)
    elif effect['outcome'] == 'countered':
        continuation = area_push_origin(combat, frame['pending'], frame['cast_state'], owner)
        prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(continuation))
        if not prompt:
            hazard, prompt = await _land(db, session, combat, target, event, continuation, progress)
            hazard['feather_fall'] = effect
            if not prompt:
                _log_fall(db, session, hazard)
    _save_frame_outcome(combat, frame, event, hazard, prompt)
    return hazard, prompt


def _log_fall(db, session, hazard):
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=hazard_result_to_log_text(hazard), dice_result={'hazard': deepcopy(hazard)}))


def _require_frame(combat, owner, depth, *, wait_id, allow_absent=False):
    frame = movement_frame(combat, owner, depth) if owner and type(depth) is int else None
    if (not frame or frame.get('kind') != 'area_push' or frame.get('phase') != 'hazard'
            or frame.get('turn_token') != turn_token(combat) or not wait_id):
        raise HTTPException(409, STALE_FALL)
    seq = (frame.get('pending') or {}).get('area_sequence') or {}
    state = seq.get('push_state') or {}
    source = frame.get('source') or {}
    progress = (state.get('progress') or {}).get(owner) or {}
    event = progress.get('fall_event') or {}
    targets, index = state.get('targets') or [], state.get('index', -1)
    cursor, route = progress.get('cursor'), (progress.get('route') or {}).get('path') or []
    result = progress.get('result') or {}
    live = (combat.entity_positions or {}).get(owner)
    if (seq.get('phase') != 'displacements' or not source.get('event_id') or seq.get('event_id') != source['event_id']
            or state.get('family') != source.get('family') or state.get('caster_id') != source.get('caster_id')
            or not 0 <= index < len(targets) or targets[index] != owner
            or progress.get('phase') != 'hazard' or not progress.get('fall_stops_route') or progress.get('fall_wait') != wait_id
            or not event.get('id') or event.get('combat_id') != str(combat.id) or event.get('turn_token') != frame['turn_token']
            or event.get('target_id') != owner or type(cursor) is not int or not 0 <= cursor < len(route)
            or event.get('position') != route[cursor] or result.get('path') != route[:cursor + 1]
            or result.get('distance_ft') != 5 * (cursor + 1) or progress.get('position') != frame.get('origin')
            or (live is not None or not allow_absent) and live != progress.get('position')):
        raise HTTPException(409, STALE_FALL)
    return event, frame, progress


def require_area_push_fall(combat, pending, *, wait_id=None):
    owner, depth = pending.get('movement_owner_id'), pending.get('movement_depth')
    event, frame, progress = _require_frame(combat, owner, depth,
        wait_id=wait_id or pending.get('pending_reaction_id'))
    point = event['position']
    cell = authored_drop_at(combat, point)
    if (pending.get('area_push_fall') is not True or pending.get('trigger') != TRIGGER
            or pending.get('area_push_pending') is not True
            or pending.get('combat_id') != event['combat_id'] or pending.get('target_id') != owner
            or (pending.get(PRIVATE) or {}).get('event') != event or progress['position'] != point
            or not cell or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']):
        raise HTTPException(409, STALE_FALL)
    return event, frame


def _caster_sequence_holder(state, family):
    if family == 'area':
        return state.get('pending_spell')
    if family == 'area_ai':
        return (state.get('ai_spell_continuation') or {}).get('hit_resolution')
    context = (state.get('pending_ready_spell_hit') or {}).get('context') or {}
    return (context.get('pending') or context) if family in {'area_ready', 'area_ready_ai'} else None


def set_area_push_fall_wait(combat, owner, frame, wait_id, *, prompt=None):
    """Update both copies of the paid parent before a counter changes owners."""
    source = frame['source']
    caster = source['caster_id']
    state = deepcopy(get_turn_state(combat, caster))
    saved = _caster_sequence_holder(state, source['family'])
    seq = frame['pending']['area_sequence']
    if not saved or saved.get('area_sequence') != seq:
        raise HTTPException(409, STALE_FALL)
    progress = seq['push_state']['progress'][owner]
    progress['fall_wait'] = wait_id
    if prompt is not None:
        progress['waiting_prompt'] = deepcopy(prompt)
        frame['prompt'] = deepcopy(prompt)
    saved['area_sequence'] = deepcopy(seq)
    save_turn_state(combat, caster, state)
    save_movement_frame(combat, owner, frame)


def require_area_push_fall_hazard(combat, continuation, *, wait_id=None):
    owner, depth = continuation.get('movement_owner_id'), continuation.get('movement_depth')
    result = continuation.get('completed_hazard') or {}
    if wait_id is None:
        wait_id = (get_turn_state(combat, owner).get('pending_indomitable') or {}).get('pending_reaction_id')
    event, frame, progress = _require_frame(combat, owner, depth, wait_id=wait_id, allow_absent=True)
    source = frame['source']
    landing = {**event['position'], 'z': event['landing_z_ft']}
    if (continuation.get('source') != SOURCE or not continuation.get('hazard_concentration')
            or continuation.get('event_id') != source['event_id'] or continuation.get('fall_event_id') != event['id']
            or continuation.get('caster_id') != source['caster_id'] or continuation.get('family') != source['family']
            or continuation.get('turn_token') != frame['turn_token'] or continuation.get('cursor') != progress['cursor']
            or result.get('trigger') != TRIGGER or result.get('target_id') != owner
            or continuation.get('position') != landing or progress.get('position') != landing):
        raise HTTPException(409, STALE_FALL)
    return frame


def _require_choice(combat, caster, req, pending):
    caster_id = str(caster.id)
    if (req.reaction_type not in {'feather_fall', 'decline'} or req.pending_spell_id
            or req.character_id != caster_id or pending.get('reactor_character_id') != caster_id
            or req.combat_id != str(combat.id) or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.target_id not in {None, pending.get('target_id')}):
        raise HTTPException(409, STALE_FALL)


def _save_frame_outcome(combat, frame, event, hazard, prompt):
    owner = event['target_id']
    progress = frame['pending']['area_sequence']['push_state']['progress'][owner]
    _save_outcome(combat, progress, event, hazard, prompt)
    frame.update(origin=deepcopy(progress['position']), phase=progress['phase'], prompt=deepcopy(prompt))
    save_movement_frame(combat, owner, frame)


async def _finish_choice(db, session, combat, caster, req, pending, event, frame, target, *, effect=None):
    from services.combat_area_push_continuation_service import area_push_origin
    from services.combat_hazard_control_save_service import is_hazard_control_prompt

    owner = event['target_id']
    continuation = area_push_origin(combat, frame['pending'], frame['cast_state'], owner)
    hazard = prompt = None
    protected = effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled'
    if protected:
        effect['protected'] = True
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, event, target,
            parent=_prompt_parent(continuation), declined=declined)
        if prompt:
            narration = '等待下一位可施放羽落术的角色决定。'
        else:
            progress = frame['pending']['area_sequence']['push_state']['progress'][owner]
            hazard, prompt = await _land(db, session, combat, target, event, continuation, progress)
            narration = hazard_result_to_log_text(hazard)
            if is_hazard_control_prompt(prompt):
                narration += ' 本次伤害已结算，等待持续效果的受伤豁免选择。'
            elif prompt:
                narration += ' 本次伤害已结算，等待专注豁免选择。'
            else:
                _log_fall(db, session, hazard)
        if effect is not None:
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            narration = f'{caster.name}的羽落术{reason}。{narration}'
    _save_frame_outcome(combat, frame, event, hazard, prompt)
    awaiting_feather_fall = bool(prompt and prompt.get('trigger') == TRIGGER)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': owner,
        'pending_movement': bool(prompt), 'pending_counterspell': False,
        'pending_defense': awaiting_feather_fall, 'pending_damage': awaiting_feather_fall,
        'pending_save': bool(prompt) and not awaiting_feather_fall,
        **({'pending_after_damage': True} if is_hazard_control_prompt(prompt) else {}),
        'remaining_slots': dict(caster.spell_slots or {}), 'reaction_prompt': prompt, 'narration': narration,
        'reaction_effect': effect if protected else {**(effect or {}), 'hazard': hazard},
        **({'dice_result': {'hazard': hazard}} if hazard else {})}


async def complete_paid_area_push_fall(db, *, session, combat, caster, req, window):
    from services.combat_feather_fall_service import (cancel_combat_feather_fall_payment,
        feather_fall_payment_summary, finish_combat_feather_fall)
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_window

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    _require_choice(combat, caster, req, pending)
    event, frame = require_area_push_fall(combat, pending, wait_id=window.pending_spell_id)
    target_id = event['target_id']
    target = await _target(db, session, target_id)
    if target is None:
        raise HTTPException(409, STALE_FALL)
    snapshot, payment = window.cast_state['fall_snapshot'], window.cast_state['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, event['id'], str(caster.id), snapshot, [target_id], payment)
            effect = feather_fall_payment_summary(payment)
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


async def resolve_area_push_fall(db, *, session, combat, caster, req, pending):
    """Resolve under the original area-push wrapper's transaction and receipts."""
    _require_choice(combat, caster, req, pending)
    event, frame = require_area_push_fall(combat, pending)
    caster_id, target_id = str(caster.id), event['target_id']
    state = get_turn_state(combat, caster_id)
    target = await _target(db, session, target_id)
    if target is None or state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, STALE_FALL)
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster_id, state)
        return await _finish_choice(db, session, combat, caster, req, pending, event, frame, target)

    from services.area_push_feather_fall_counterspell_service import counter_prompt, stage
    from services.combat_feather_fall_service import begin_combat_feather_fall, prepare_combat_feather_fall
    from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
    from services.feather_fall_service import FeatherFallError
    from services.spell_component_service import session_component_others

    require_reaction_spell_timing(combat, caster_id, state)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [target_id], cast_id=event['id'],
            target_entities=[target],
            component_others=await session_component_others(db, session), metamagic=getattr(req, 'metamagic', None),
            feather_fall_source=getattr(req, 'feather_fall_source', None),
            spell_slot_level=getattr(req, 'spell_slot_level', None))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = await stage(db, session=session, combat=combat, caster=caster, req=req, pending=pending,
        snapshot=snapshot, payment=payment)
    if not window.reactor_id:
        return await complete_paid_area_push_fall(db, session=session, combat=combat, caster=caster, req=req, window=window)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': target_id,
        'pending_movement': True, 'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True,
        'remaining_slots': dict(caster.spell_slots or {}), 'reaction_prompt': await counter_prompt(db, session, combat, window),
        'narration': f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。'}


async def resume_area_push_fall_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    from services.combat_hazard_decision_service import hazard_choice_response

    frame = require_area_push_fall_hazard(combat, continuation, wait_id=req.pending_reaction_id)
    owner = str(character.id)
    if owner != continuation['completed_hazard']['target_id'] or not hazard_position_matches(combat, character, continuation):
        raise HTTPException(409, STALE_FALL)
    event = frame['pending']['area_sequence']['push_state']['progress'][owner]['fall_event']
    hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    _bind_fall_save(combat, owner, continuation, hazard, prompt)
    _save_frame_outcome(combat, frame, event, hazard, prompt)
    if not prompt:
        _log_fall(db, session, hazard)
    return hazard_choice_response(character, req, hazard, save, hazard_result_to_log_text(hazard),
        prompt=prompt, concentration=True, control_damage='hazard_control_checkpoint' in continuation)
