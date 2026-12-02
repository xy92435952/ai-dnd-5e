"""Resolve authored falls from an already paid reaction movement step."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, group_fall_targets, is_falling_under_protection,
    land_fall, offer_fall_reaction,
)
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_movement_frame_service import movement_frame, movement_origin_matches, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


SOURCE = 'reaction_move_fall'
GROUP = 'boss_fall_group'  # Shared serialized key for a simultaneous combat fall prompt.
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
    _bind_fall_save(combat, event['target_id'], owner_id, depth, prompt)
    return hazard, prompt


def _bind_fall_save(combat, target_id, owner_id, depth, prompt):
    if not prompt:
        return
    from services.combat_control_damage_choice_service import KEYS
    from services.combat_hazard_control_save_service import is_hazard_control_prompt

    # The movement wrapper uses the same saved fall family for both post-impact saves.
    key = KEYS[(prompt.get('continuation') or {}).get('choice')] if is_hazard_control_prompt(prompt) else 'pending_indomitable'
    parent = {'movement_owner_id': owner_id, 'movement_depth': depth, '_reaction_move_fall_concentration': True}
    state = get_turn_state(combat, target_id)
    state[key] = {**state[key], **parent}
    save_turn_state(combat, target_id, state)
    prompt.update(parent)


async def start_reaction_move_fall(db, *, session, combat, entity_id, position, owner_id, depth, participant, movement=None):
    """Capture only the creature that actually entered this authored drop."""
    event = capture_fall(combat, target_id=entity_id, position=position)
    if not event or is_falling_under_protection(session, combat, entity_id):
        return None
    target = await _target(db, session, entity_id)
    if target is None:
        return None
    effect = None
    if movement and isinstance(target, dict):
        from services.enemy_move_feather_fall_service import protected_enemy_fall
        from services.enemy_reaction_move_feather_fall_service import stage_enemy_fall

        effect, prompt = await stage_enemy_fall(db, session, combat, target, event,
            owner=owner_id, participant=participant, movement=movement)
        if prompt:
            return None, prompt, event
        if effect and effect['outcome'] == 'resolved':
            return protected_enemy_fall(event, effect), None, event
    prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(owner_id, depth))
    if prompt:
        if effect:
            movement['step']['enemy_fall_effect'] = deepcopy(effect)
        return None, prompt, event
    hazard, prompt = await _land(db, session, combat, target, event,
        owner_id=owner_id, depth=depth, participant=participant)
    if effect:
        hazard['feather_fall'] = deepcopy(effect)
    return hazard, prompt, event


def _group_member(step, participant):
    return next((row for row in (step.get(GROUP) or {}).get('members', [])
        if row['participant'] == participant), None)


def _open_group_events(group):
    return [row['event'] for row in group['members'] if row['stage'] == 'falling']


def _group_marker(group, events):
    return {'id': group['id'], 'fall_ids': [event['id'] for event in events]}


async def _offer_group(db, session, combat, group, *, owner_id, depth):
    events = _open_group_events(group)
    if events:
        lead = events[0]
        parent = {**_prompt_parent(owner_id, depth), GROUP: _group_marker(group, events)}
        prompt = await offer_fall_reaction(db, session, combat, lead,
            await _target(db, session, lead['target_id']), parent=parent,
            declined=group['declined'], events=events)
        if prompt:
            return prompt
    group['phase'] = 'landing'
    return None


async def _capture_group(db, session, combat, step, first):
    members = []
    for index, trigger in enumerate(step['triggers'][first:], start=first):
        identity = trigger['target_id']
        event = capture_fall(combat, target_id=identity, position=trigger['to'])
        falling = (event and not is_falling_under_protection(session, combat, identity)
            and await _target(db, session, identity) is not None)
        if falling:
            members.append({'participant': index, 'event': event, 'stage': 'falling'})
        elif index == first:
            return None
    if len(members) < 2:
        return None
    return {'id': str(uuid4()), 'phase': 'offering', 'members': members, 'declined': []}


def record_enemy_group_fall(group, events, effect):
    attempted = {event['id'] for event in events}
    selected = set(effect.get('target_ids', ())) if effect else set()
    protected = bool(effect and effect.get('outcome') == 'resolved')
    if protected and (not selected or not selected <= {event['target_id'] for event in events}):
        raise HTTPException(409, STALE_FALL)
    for member in group['members']:
        event = member['event']
        if event['id'] not in attempted:
            continue
        included = event['target_id'] in selected
        if protected and not included:
            # A caster may have been in range of only a subset.
            continue
        member['enemy_fall_effect'] = deepcopy(effect) if included else None
        if protected:
            member['stage'] = 'protected'


async def _offer_enemy_group(db, session, combat, group, *, owner_id, movement):
    from services.enemy_reaction_move_feather_fall_service import stage_enemy_fall

    if movement is None:
        raise HTTPException(409, STALE_FALL)
    candidates = []
    for member in group['members']:
        event = member['event']
        if (event['target_id'] == owner_id or member['stage'] != 'falling'
                or 'enemy_fall_effect' in member):
            continue
        target = await _target(db, session, event['target_id'])
        if isinstance(target, dict):
            candidates.append((member, target))
    while candidates:
        member, lead = candidates[0]
        events = [row['event'] for row, _ in candidates]
        grouped = len(events) > 1
        effect, prompt = await stage_enemy_fall(db, session, combat, lead, events[0],
            owner=owner_id, participant=member['participant'], movement=movement,
            group_id=group['id'] if grouped else None, events=events if grouped else None,
            targets=[target for _, target in candidates] if grouped else None)
        if prompt:
            return prompt, events[0]
        record_enemy_group_fall(group, events, effect)
        candidates = [(row, target) for row, target in candidates if 'enemy_fall_effect' not in row]
    group['phase'] = 'offering'
    return None, None


async def reaction_move_group_fall(db, *, session, combat, step, participant, owner_id, depth, allow_new, movement=None):
    """Offer one choice for the actual step, then settle landings in trigger order."""
    group = step.get(GROUP)
    offer = group is None or group['phase'] == 'enemy'
    if group is None:
        if not allow_new or len(step['triggers']) - participant < 2:
            return None
        group = await _capture_group(db, session, combat, step, participant)
        if group is None:
            return None
        step[GROUP] = group
        step['fall_stops_route'] = True
        if movement:
            group['phase'] = 'enemy'
    if group['phase'] == 'enemy':
        prompt, event = await _offer_enemy_group(db, session, combat, group, owner_id=owner_id, movement=movement)
        if prompt:
            return None, prompt, event
    if offer:
        prompt = await _offer_group(db, session, combat, group, owner_id=owner_id, depth=depth)
        if prompt:
            return None, prompt, group['members'][0]['event']
    member = _group_member(step, participant)
    if not member:
        return None
    event = member['event']
    if group['phase'] != 'landing':
        raise HTTPException(409, STALE_FALL)
    enemy_fall = member.get('enemy_fall_effect')
    if member['stage'] == 'protected' and enemy_fall:
        from services.enemy_move_feather_fall_service import protected_enemy_fall

        return protected_enemy_fall(event, enemy_fall), None, event
    if member['stage'] in {'protected', 'landed'}:
        return None, None, event
    if member['stage'] != 'falling':
        raise HTTPException(409, STALE_FALL)
    target = await _target(db, session, event['target_id'])
    if target is None or (combat.entity_positions or {}).get(event['target_id']) != event['position']:
        member['stage'] = 'landed'
        return None
    if not _same_drop(combat, event):
        raise HTTPException(409, STALE_FALL)
    hazard, prompt = await _land(db, session, combat, target, event,
        owner_id=owner_id, depth=depth, participant=participant)
    if enemy_fall:
        hazard['feather_fall'] = deepcopy(enemy_fall)
    member['stage'] = 'concentration' if prompt else 'landed'
    return hazard, prompt, event


def _same_drop(combat, event):
    cell = authored_drop_at(combat, event['position'])
    return bool(cell and cell['landing_z_ft'] == event['landing_z_ft'] and cell['label'] == event['label'])


def _require_group(combat, frame, pending):
    group = frame['step'].get(GROUP)
    if not group or group.get('phase') != 'offering':
        raise HTTPException(409, STALE_FALL)
    events = _open_group_events(group)
    private = pending.get(PRIVATE) or {}
    if (not events or pending.get(GROUP) != _group_marker(group, events)
            or private.get('group_id') != group['id'] or private.get('events') != events
            or private.get('event') != events[0] or private.get('declined') != group['declined']
            or pending.get('target_id') != events[0]['target_id']):
        raise HTTPException(409, STALE_FALL)
    triggers = frame['step']['triggers']
    first = frame['ready_trigger_index']
    members = group['members']
    indices = [row.get('participant') for row in members]
    if (len(indices) < 2 or indices[0] != first
            or any(type(index) is not int or not first <= index < len(triggers) for index in indices)
            or indices != sorted(set(indices))):
        raise HTTPException(409, STALE_FALL)
    for row, index in zip(members, indices):
        event = row['event']
        if (row['stage'] not in {'falling', 'protected'}
                or event['combat_id'] != str(combat.id) or event['turn_token'] != frame['turn_token']
                or triggers[index]['target_id'] != event['target_id'] or triggers[index]['to'] != event['position']
                or (combat.entity_positions or {}).get(event['target_id']) != event['position']
                or not _same_drop(combat, event)):
            raise HTTPException(409, STALE_FALL)
    return events[0]


def _require_frame(combat, owner_id, depth, *, wait_id):
    from services.combat_confusion_fall_service import matches_confusion_fall_step

    frame = movement_frame(combat, owner_id, depth) if owner_id and type(depth) is int else None
    if (not frame or (frame.get('kind') != 'reaction' and not matches_confusion_fall_step(combat, owner_id, frame))
            or frame.get('phase') != 'hazard'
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
    if (pending.get('reaction_move_fall') is not True or pending.get('trigger') != TRIGGER
            or pending.get('combat_id') != event['combat_id']):
        raise HTTPException(409, STALE_FALL)
    if frame['step'].get(GROUP):
        return _require_group(combat, frame, pending), frame
    point, target_id = event['position'], event['target_id']
    if (pending.get(GROUP) or pending.get('target_id') != target_id
            or (pending.get(PRIVATE) or {}).get('event') != event or trigger['to'] != point
            or (combat.entity_positions or {}).get(target_id) != point
            or not _same_drop(combat, event)):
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
        member = _group_member(frame['step'], frame['ready_trigger_index']) if frame['step'].get(GROUP) else None
        if member and member['stage'] == 'concentration':
            member['stage'] = 'landed'
        frame.pop('fall_wait', None)
        frame.pop('fall_event', None)
        if hazard:
            enemy_fall = frame['step'].pop('enemy_fall_effect', None)
            if enemy_fall:
                hazard['feather_fall'] = enemy_fall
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
    if pending.get(GROUP):
        return await _finish_group_choice(db, session, combat, caster, req, pending, frame, effect=effect)
    owner_id, depth = pending['movement_owner_id'], pending['movement_depth']
    target_id = event['target_id']
    hazard = prompt = None
    protected = effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled'
    if protected:
        effect['protected'] = True
        if frame['step'].get('enemy_fall_effect'):
            hazard = {'trigger': TRIGGER, 'target_id': target_id, 'protected': True}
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
        **({'dice_result': {'hazard': hazard}} if hazard and not protected else {})}


async def _finish_group_choice(db, session, combat, caster, req, pending, frame, *, effect):
    owner_id, depth = pending['movement_owner_id'], pending['movement_depth']
    group = frame['step'][GROUP]
    protected = (effect or {}).get('target_ids', []) if (effect and not effect.get('counterspelled')
        and effect.get('outcome') != 'cancelled') else []
    if set(protected) - {event['target_id'] for event in _open_group_events(group)}:
        raise HTTPException(409, STALE_FALL)
    for member in group['members']:
        if member['event']['target_id'] in protected:
            member['stage'] = 'protected'
    group['declined'].append(str(caster.id))
    prompt = await _offer_group(db, session, combat, group, owner_id=owner_id, depth=depth)
    if prompt:
        frame['fall_wait'] = prompt['pending_reaction_id']
    else:
        frame.pop('fall_wait', None)
        frame.pop('fall_event', None)
    save_movement_frame(combat, owner_id, frame)
    if protected:
        effect['protected'] = True
        names = '、'.join(effect['target_names'])
        narration = f'{caster.name}施放羽落术，{names}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    elif effect:
        reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
        narration = f'{caster.name}的羽落术{reason}。'
    else:
        narration = '放弃本次羽落术反应。'
    if prompt:
        narration += '等待下一位可施放羽落术的角色决定。'
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': pending['target_id'],
        'pending_counterspell': False, 'pending_defense': False, 'pending_damage': bool(prompt),
        'pending_save': False, 'remaining_slots': dict(caster.spell_slots or {}),
        'reaction_prompt': prompt, 'narration': narration, 'reaction_effect': effect}


async def complete_paid_reaction_move_fall(db, *, session, combat, caster, req, window):
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_nested_fall_spell

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    _require_choice(combat, caster, req, pending)
    event, frame = require_reaction_move_fall(combat, pending, wait_id=window.pending_spell_id)
    target_id = event['target_id']
    target = await _target(db, session, target_id)
    if target is None:
        raise HTTPException(409, STALE_FALL)
    try:
        targets = await group_fall_targets(db, session, pending) if pending.get(GROUP) else None
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    effect = finish_nested_fall_spell(db, session, combat, caster, window, event, target, targets=targets)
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

    from services.reaction_move_feather_fall_counterspell_service import counter_prompt, stage

    window = await stage(db, session=session, combat=combat, caster=caster, req=req, pending=pending, target=target)
    if not window.reactor_id:
        return await complete_paid_reaction_move_fall(db, session=session, combat=combat, caster=caster, req=req, window=window)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': target_id,
        'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True,
        'remaining_slots': dict(caster.spell_slots or {}), 'reaction_prompt': await counter_prompt(db, session, combat, window),
        'narration': f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。'}


async def resume_reaction_move_fall_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    from services.combat_hazard_decision_service import hazard_choice_response

    frame = require_reaction_move_fall_hazard(combat, continuation, wait_id=req.pending_reaction_id)
    target_id, owner_id = str(character.id), continuation['movement_owner_id']
    if target_id != continuation['completed_hazard']['target_id'] or not hazard_position_matches(combat, character, continuation):
        raise HTTPException(409, STALE_FALL)
    hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    _bind_fall_save(combat, target_id, owner_id, continuation['movement_depth'], prompt)
    _save_outcome(combat, frame, owner_id=owner_id, target_id=target_id, hazard=hazard, prompt=prompt)
    return hazard_choice_response(character, req, hazard, save, hazard_result_to_log_text(hazard),
        prompt=prompt, concentration=True, control_damage='hazard_control_checkpoint' in continuation)
