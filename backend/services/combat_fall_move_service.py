"""Resolve trusted battlefield drops and resume their ordinary movement parent."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


TRIGGER = 'fall_damage'
PRIVATE = '_combat_fall_event'
GROUP = 'boss_fall_group'
STALE = '原坠落事件、位置或反应已改变，请刷新。'


def authored_drop_at(combat, point):
    """Read an authored drop only at its explicit entry height."""
    cells = (combat.grid_data or {}).get('_authored_fall_cells') or {}
    cell = cells.get(f'{point["x"]}_{point["y"]}')
    return cell if cell and point.get('z') == cell['fall_from_z_ft'] else None


def capture_fall(combat, *, target_id, position):
    """Capture the creature's actual entrance into a trusted drop cell."""
    target_id = str(target_id)
    if position is None or (combat.entity_positions or {}).get(target_id) != position:
        return None
    cell = authored_drop_at(combat, position)
    if cell is None:
        return None
    return {'id': str(uuid4()), 'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'target_id': target_id, 'position': deepcopy(position), 'landing_z_ft': cell['landing_z_ft'],
        'label': cell['label']}


def is_falling_under_protection(session, combat, target_id):
    from services.feather_fall_combat_motion_service import public_combat_feather_fall_rows

    return any(row['character_id'] == str(target_id) and row['protected']
        for row in public_combat_feather_fall_rows(session, combat))


def group_fall_snapshot(session, combat, pending, targets):
    from services.combat_feather_fall_service import prepare_combat_feather_fall_group
    from services.feather_fall_service import FeatherFallError

    private = pending.get(PRIVATE) or {}
    marker, events = pending.get('boss_fall_group'), private.get('events')
    group_id = private.get('group_id')
    wait = pending.get('pending_reaction_id')
    if (not isinstance(marker, dict) or not group_id or marker.get('id') != group_id
            or not isinstance(events, list) or not events or not isinstance(wait, str) or not wait
            or any(not isinstance(event, dict) for event in events)
            or private.get('event') != events[0]
            or marker.get('fall_ids') != [event.get('id') for event in events]
            or pending.get('target_id') != events[0].get('target_id')):
        raise FeatherFallError('原同一步坠落组已改变，请刷新。')
    snapshot = prepare_combat_feather_fall_group(session, combat, events, targets,
        group_id=group_id, cast_id=f'{group_id}:{wait}')
    for event in events:
        cell = authored_drop_at(combat, event['position'])
        if not cell or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']:
            raise FeatherFallError('原同一步坠落组的落差已改变，请刷新。')
    return snapshot


async def group_fall_targets(db, session, pending):
    from services.combat_banishment_service import is_banished
    from services.feather_fall_service import FeatherFallError

    events = (pending.get(PRIVATE) or {}).get('events')
    if (not isinstance(events, list) or not events
            or any(not isinstance(event, dict) or not event.get('target_id') for event in events)):
        raise FeatherFallError('原同一步坠落组已改变，请刷新。')
    targets = []
    for event in events:
        actor = await load_movement_actor(db, session, event['target_id'])
        if actor is None or is_banished(actor):
            raise FeatherFallError('原坠落组有参与者已经离开战场。')
        targets.append(actor)
    return targets


def _caster_options(session, combat, caster, pending, targets, others):
    from services.combat_feather_fall_service import prepare_combat_feather_fall, combat_feather_fall_options
    from services.feather_fall_service import FeatherFallError
    if not caster or not targets:
        return []
    from services.combat_reaction_spell_timing_service import reaction_spell_error
    caster_id = str(caster.id)
    if reaction_spell_error(combat, caster_id, get_turn_state(combat, caster_id)):
        return []
    try:
        snapshot = (group_fall_snapshot(session, combat, pending, targets) if pending.get('boss_fall_group')
            else prepare_combat_feather_fall(session, combat, pending[PRIVATE]['event'], targets))
        options = combat_feather_fall_options(session, combat, caster, snapshot,
            target_entities=targets, component_others=others)
    except FeatherFallError:
        return []
    for option in options:
        subtle = option.get('metamagic') == 'subtle'
        if option.get('feather_fall_source'):
            option['label'] = option['name']
            continue
        option['label'] = '精妙羽落术' if subtle else '施放羽落术'
        option['cost'] = f'反应 + {option["slot_level_number"]} 环法术位'
        if subtle:
            option['cost'] += ' + 1术法点'
    return options


def _with_fall_options(pending, options, targets):
    pending['options'] = pending['available_reactions'] = options
    if pending.get('boss_fall_group'):
        names = {str(movement_value(target, 'id')): movement_value(target, 'name', '坠落者')
            for target in targets}
        target_ids = options[0]['target_ids'] if options else []
        pending.update(falling_targets=[{'id': identity, 'name': names[identity]}
            for identity in target_ids], max_targets=5)
    return pending


async def offer_fall_reaction(db, session, combat, event, target, *, parent, declined=(), events=None, group_id=None):
    from services.character_roster import CharacterRoster
    from services.character_control_service import character_operator
    from services.feather_fall_service import FeatherFallError
    from services.spell_component_service import session_component_others

    name = movement_value(target, 'name', '坠落者')
    pending = {**parent, 'trigger': TRIGGER, 'pending_reaction_id': str(uuid4()), 'combat_id': str(combat.id),
        'target_id': event['target_id'], 'target_name': name, 'can_react': True,
        'resolution_stage': 'before_damage',
        'context': f'{name}开始坠落。施放羽落术可减缓下降，选择前尚未结算坠落伤害。',
        PRIVATE: {'event': deepcopy(event), 'declined': list(declined)}}
    targets = [target]
    if events is not None:
        marker = parent.get('boss_fall_group') or {}
        if group_id not in {None, marker.get('id')}:
            raise FeatherFallError('原同一步坠落组身份已改变。')
        pending[PRIVATE].update(events=deepcopy(events), group_id=marker.get('id'))
        targets = await group_fall_targets(db, session, pending)
        if len(events) > 1:
            pending['context'] = '多名生物在同一步坠落。可选择范围内一至五名生物施放羽落术。'
    others = await session_component_others(db, session)
    for caster in await CharacterRoster(db, session).party():
        caster_id = str(caster.id)
        if caster_id in declined or not await character_operator(db, session, caster):
            continue
        options = _caster_options(session, combat, caster, pending, targets, others)
        if not options:
            continue
        pending['reactor_character_id'] = caster_id
        _with_fall_options(pending, options, targets)
        state = get_turn_state(combat, caster_id)
        state['pending_attack_reaction'] = deepcopy(pending)
        save_turn_state(combat, caster_id, state)
        return {key: value for key, value in pending.items() if key != PRIVATE}
    return None


async def project_fall_prompt(db, session, combat, caster, pending):
    """Refresh casting choices and keep the original decline available."""
    from services.feather_fall_service import FeatherFallError
    from services.spell_component_service import session_component_others

    public = {key: deepcopy(value) for key, value in pending.items() if key != PRIVATE}
    targets = []
    options = []
    if session:
        try:
            targets = (await group_fall_targets(db, session, pending) if pending.get('boss_fall_group')
                else [await load_movement_actor(db, session, pending[PRIVATE]['event']['target_id'])])
            if all(targets):
                options = _caster_options(session, combat, caster, pending, targets,
                    await session_component_others(db, session))
        except FeatherFallError:
            pass
    return _with_fall_options(public, options, targets)


def roll_fall_hazard(event, *, damage_distance_ft=None):
    from services.combat_hazard_service import resolve_described_hazard

    feet = event['position']['z'] - event['landing_z_ft']
    distance = feet if damage_distance_ft is None else damage_distance_ft
    dice = min(20, int(distance // 10))
    hazard = {'trigger': TRIGGER, 'label': event['label'], 'fall_distance_ft': feet,
        'damage_type': 'bludgeoning', 'magical': False}
    if damage_distance_ft is not None:
        hazard['fall_damage_distance_ft'] = damage_distance_ft
    if dice:
        hazard = resolve_described_hazard({**hazard, 'damage_dice': f'{dice}d6'})
    else:
        hazard.update(rolled_damage=0, damage=0, final_damage=0)
    return hazard


async def land_fall(db, session, combat, target, event, *, continuation, damage_distance_ft=None):
    """Apply the recorded fall and bind concentration to the actual landing."""
    from services.combat_hazard_service import apply_hazard_damage_to_enemy
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    from services.mending_contact_events_service import forget_displaced_contacts

    identity = event['target_id']
    landing = {**event['position'], 'z': event['landing_z_ft']}
    positions = {**combat.entity_positions, identity: landing}
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    flag_modified(combat, 'entity_positions')
    hazard = roll_fall_hazard(event, damage_distance_ft=damage_distance_ft)
    if not isinstance(target, dict):
        result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
            character=target, continuation={**continuation, 'position': landing, 'hazard': hazard}, save=None)
        return result, prompt
    from services.combat_enemy_damage_service import finish_enemy_injury_result
    result = apply_hazard_damage_to_enemy(target, hazard)
    if result['final_damage'] and not target.get('dead') and 'prone' not in (target.get('conditions') or []):
        target['conditions'] = [*(target.get('conditions') or []), 'prone']
    enemies = [target if str(row.get('id')) == identity else row
        for row in (session.game_state or {}).get('enemies', [])]
    session.game_state = {**session.game_state, 'enemies': enemies}
    flag_modified(session, 'game_state')
    await finish_enemy_injury_result(db, session, enemies, result, combat=combat)
    return result, None


async def _capture_move_fall(db, session, combat, identity, position):
    from services.combat_banishment_service import is_banished

    event = capture_fall(combat, target_id=identity, position=position)
    if not event or is_falling_under_protection(session, combat, identity):
        return None, None
    target = await load_movement_actor(db, session, identity)
    if target is None or is_banished(target):
        return None, None
    return event, target


def _ordinary_fall_origin(owner, request_id):
    return {'source': 'ordinary_move', 'movement_owner_id': owner, 'movement_request_id': request_id}


def _open_move_group(group):
    return [event for event in group['events'] if event['target_id'] not in group['protected']]


def _move_group_marker(group, events):
    return {'id': group['id'], 'fall_ids': [event['id'] for event in events]}


async def _offer_move_group(db, session, combat, owner, group):
    events = _open_move_group(group)
    if events:
        event = events[0]
        prompt = await offer_fall_reaction(db, session, combat, event,
            await _falling_target(db, session, event['target_id']), events=events,
            parent={'movement_owner_id': owner, GROUP: _move_group_marker(group, events)},
            declined=group['declined'])
        if prompt:
            return prompt
    group['phase'] = 'landing'
    return None


def open_dragged_enemy_events(combat, owner, group):
    enemies = {str(row.get('character_id')) for row in (combat.turn_order or []) if row.get('is_enemy')}
    return [event for event in group['events'] if event['target_id'] in enemies
        and event['target_id'] != owner and event['target_id'] not in group['enemy_effects']]


async def _offer_dragged_enemy_falls(db, session, combat, owner, group, drag_motion):
    from services.enemy_move_feather_fall_service import record_dragged_fall_effect, stage_enemy_fall

    candidates = []
    for event in open_dragged_enemy_events(combat, owner, group):
        target = await _falling_target(db, session, event['target_id'])
        if isinstance(target, dict):
            candidates.append((event, target))
    while candidates:
        events = [event for event, _ in candidates]
        targets = [target for _, target in candidates]
        grouped = len(events) > 1
        effect, prompt = await stage_enemy_fall(db, session, combat, targets[0], events[0],
            drag_motion['request']['request_id'], owner_id=owner, drag_motion=drag_motion,
            group_id=group['id'] if grouped else None, events=events if grouped else None,
            targets=targets if grouped else None)
        if prompt:
            return prompt
        record_dragged_fall_effect(group, events, effect)
        candidates = [(event, target) for event, target in candidates
            if event['target_id'] not in group['enemy_effects']]
    group['phase'] = 'offering'
    return await _offer_move_group(db, session, combat, owner, group)


async def _land_move_group_member(db, session, combat, event, position, group, origin):
    from services.enemy_move_feather_fall_service import protected_enemy_fall

    identity = event['target_id']
    if group['phase'] != 'landing' or event['position'] != position or not _matches_drop(combat, event):
        raise HTTPException(409, STALE)
    effect = (group.get('enemy_effects') or {}).get(identity)
    if identity in group['protected']:
        result = protected_enemy_fall(event, effect) if effect else {
            'trigger': TRIGGER, 'target_id': identity, 'protected': True}
        return True, result, None, group
    target = await _falling_target(db, session, identity)
    hazard, prompt = await land_fall(db, session, combat, target, event, continuation=origin)
    if effect:
        hazard['feather_fall'] = effect
    return True, hazard, prompt, group


async def start_move_participant_fall(db, session, combat, *, owner_id, target_id, position,
        participants, fall_group=None, request_id=None, drag_motion=None):
    """Use only actual entries from the current paid ordinary movement step."""
    origin = _ordinary_fall_origin(owner_id, request_id)
    if fall_group is not None:
        event = next((entry for entry in fall_group['events'] if entry['target_id'] == target_id), None)
        if event:
            if fall_group['phase'] == 'enemy':
                if drag_motion is None:
                    raise HTTPException(409, STALE)
                prompt = await _offer_dragged_enemy_falls(db, session, combat, owner_id, fall_group, drag_motion)
                if prompt:
                    return True, None, prompt, fall_group
            return await _land_move_group_member(db, session, combat, event,
                position, fall_group, origin)
    if participants.get(target_id) != position:
        return False, None, None, fall_group
    event, target = await _capture_move_fall(db, session, combat, target_id, position)
    if not event:
        return False, None, None, fall_group
    if fall_group is None:
        events = [event]
        for identity, point in participants.items():
            if identity != target_id:
                candidate, _ = await _capture_move_fall(db, session, combat, identity, point)
                if candidate:
                    events.append(candidate)
        if len(events) > 1:
            fall_group = {'id': str(uuid4()), 'events': events, 'protected': [], 'declined': [], 'phase': 'offering'}
            if drag_motion:
                fall_group.update(phase='enemy', enemy_effects={})
                prompt = await _offer_dragged_enemy_falls(db, session, combat, owner_id, fall_group, drag_motion)
            else:
                prompt = await _offer_move_group(db, session, combat, owner_id, fall_group)
            if prompt:
                return True, None, prompt, fall_group
            return await _land_move_group_member(db, session, combat, event,
                position, fall_group, origin)
    effect = None
    if isinstance(target, dict) and (owner_id == target_id or drag_motion is not None):
        from services.enemy_move_feather_fall_service import stage_enemy_fall, protected_enemy_fall

        effect, prompt = await stage_enemy_fall(db, session, combat, target, event, request_id,
            owner_id=owner_id, drag_motion=drag_motion)
        if prompt:
            return True, None, prompt, fall_group
        if effect and effect.get('outcome') == 'resolved':
            return True, protected_enemy_fall(event, effect), None, fall_group
    if prompt := await offer_fall_reaction(db, session, combat, event, target, parent={'movement_owner_id': owner_id}):
        return True, None, prompt, fall_group
    if effect:
        target = await _falling_target(db, session, target_id)
    hazard, prompt = await land_fall(db, session, combat, target, event, continuation=origin)
    if effect:
        hazard['feather_fall'] = effect
    return True, hazard, prompt, fall_group


async def start_move_fall(db, session, combat, *, owner_id, position):
    _, hazard, prompt, _ = await start_move_participant_fall(db, session, combat, owner_id=owner_id,
        target_id=owner_id, position=position, participants={owner_id: position})
    return hazard, prompt


def _matches_drop(combat, event):
    cell = authored_drop_at(combat, event['position'])
    return bool(cell and cell['landing_z_ft'] == event.get('landing_z_ft') and cell['label'] == event.get('label'))


def _matches_move_participant(combat, owner, frame, event):
    identity, position = event.get('target_id'), event.get('position')
    if (not isinstance(position, dict) or not {'x', 'y', 'z'} <= position.keys()
            or identity not in (frame.get('hazard_targets') or []) or identity in frame.get('hazard_results', {})
            or event.get('combat_id') != str(combat.id) or event.get('turn_token') != turn_token(combat)
            or (combat.entity_positions or {}).get(identity) != position or not _matches_drop(combat, event)):
        return False
    triggers = frame.get('ready_triggers')
    if (triggers is not None or identity != owner) and not any(
            row.get('target_id') == identity and row.get('to') == position and row.get('from') != position
            for row in (triggers or [])):
        return False
    if identity == owner:
        return position == frame['origin']
    return any(row.get('applied') and str(row.get('target_id')) == identity and row.get('to') == position
        for row in (frame.get('grapple_drag') or {}).get('targets', []))


def validate_move_fall(combat, req, pending, *, wait_id=None):
    owner = pending.get('movement_owner_id')
    private = pending.get(PRIVATE) or {}
    event = private.get('event') or {}
    frame = movement_frame(combat, owner, 0)
    if (req.reaction_type not in {'feather_fall', 'decline'} or req.pending_spell_id
            or req.pending_reaction_id != pending.get('pending_reaction_id') or req.combat_id != str(combat.id)
            or req.character_id != pending.get('reactor_character_id') or pending.get('trigger') != TRIGGER
            or pending.get('combat_id') != req.combat_id
            or not event.get('id') or pending.get('target_id') != event.get('target_id')
            or req.target_id not in {None, event.get('target_id')} or not frame or frame.get('phase') != 'hazard'
            or frame.get('fall_wait') != (wait_id or req.pending_reaction_id)
            or (frame.get('request') or {}).get('entity_id') != owner or frame.get('turn_token') != turn_token(combat)
            or frame.get('origin') != (combat.entity_positions or {}).get(owner)
            or not _matches_move_participant(combat, owner, frame, event)):
        raise HTTPException(409, STALE)
    group = frame.get(GROUP) or {}
    if bool(pending.get(GROUP)) != (group.get('phase') == 'offering'):
        raise HTTPException(409, STALE)
    if pending.get(GROUP):
        members = group.get('events')
        if (frame.get('moved_distance') != 1 or not isinstance(members, list) or len(members) < 2
                or any(not isinstance(entry, dict) or not entry.get('target_id') or not entry.get('id')
                    for entry in members)
                or not isinstance(group.get('protected'), list) or not isinstance(group.get('declined'), list)
                or not group.get('id')):
            raise HTTPException(409, STALE)
        events = _open_move_group(group)
        if (not events or event != events[0] or private.get('events') != events
                or private.get('group_id') != group['id'] or private.get('declined') != group['declined']
                or pending[GROUP] != _move_group_marker(group, events)
                or any(not _matches_move_participant(combat, owner, frame, entry) for entry in members)):
            raise HTTPException(409, STALE)
    elif getattr(req, 'feather_fall_target_ids', None) not in (None, [event['target_id']]):
        raise HTTPException(409, STALE)
    return event, frame


async def _falling_target(db, session, owner):
    from services.combat_banishment_service import is_banished
    target = await load_movement_actor(db, session, owner)
    if target is None or is_banished(target):
        raise HTTPException(409, '原坠落目标已经不在战场。')
    return target


async def _finish_move_group(db, session, combat, caster, req, pending, frame, effect):
    owner = pending['movement_owner_id']
    group = frame[GROUP]
    protected = (effect or {}).get('target_ids', []) if (effect and not effect.get('counterspelled')
        and effect.get('outcome') != 'cancelled') else []
    if set(protected) - {event['target_id'] for event in _open_move_group(group)}:
        raise HTTPException(409, STALE)
    group['protected'].extend(protected)
    group['declined'].append(str(caster.id))
    prompt = await _offer_move_group(db, session, combat, owner, group)
    frame.pop('fall_wait', None)
    if prompt:
        frame['fall_wait'] = prompt['pending_reaction_id']
    save_movement_frame(combat, owner, frame)

    if protected:
        narration = f"{caster.name}施放羽落术，{'、'.join(effect['target_names'])}开始缓慢下降。"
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
        'pending_counterspell': False, 'pending_damage': bool(prompt), 'reaction_effect': effect,
        'reaction_prompt': prompt, 'narration': narration}


async def _finish_fall(db, session, combat, caster, req, pending, event, frame, target, *, effect=None):
    if pending.get(GROUP):
        return await _finish_move_group(db, session, combat, caster, req, pending, frame, effect)
    owner, target_id = pending['movement_owner_id'], event['target_id']
    prompt = result = None
    protected = effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled'
    if protected:
        result = {'trigger': TRIGGER, 'target_id': target_id, 'protected': True}
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, event, target,
            parent={'movement_owner_id': owner}, declined=declined)
        if prompt:
            narration = '等待下一位可施放羽落术的角色决定。'
        else:
            result, prompt = await land_fall(db, session, combat, target, event,
                continuation=_ordinary_fall_origin(owner, frame['request'].get('request_id')))
            from services.combat_hazard_service import hazard_result_to_log_text
            narration = hazard_result_to_log_text(result)
            if not prompt:
                db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                    content=narration, dice_result={'hazard': result}))
        if effect is not None:
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            narration = f'{caster.name}的羽落术{reason}。{narration}'
    frame['origin'] = deepcopy(combat.entity_positions[owner])
    frame.pop('fall_wait', None)
    if prompt and prompt.get('trigger') == TRIGGER:
        frame['fall_wait'] = prompt['pending_reaction_id']
    elif not prompt:
        frame['hazard_results'] = {**frame['hazard_results'], target_id: result}
    save_movement_frame(combat, owner, frame)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': target_id,
        'pending_counterspell': False,
        'pending_damage': bool(prompt and prompt.get('trigger') == TRIGGER),
        'reaction_effect': effect if protected else {**(effect or {}), 'hazard': result}, 'reaction_prompt': prompt,
        'narration': narration, **({'dice_result': {'hazard': result}} if result and not protected else {})}


async def complete_paid_fall(db, session, combat, caster, req, window):
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_nested_fall_spell

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    event, frame = validate_move_fall(combat, req, pending, wait_id=window.pending_spell_id)
    target = await _falling_target(db, session, event['target_id'])
    try:
        targets = await group_fall_targets(db, session, pending) if pending.get(GROUP) else None
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    effect = finish_nested_fall_spell(db, session, combat, caster, window, event, target, targets=targets)
    return await _finish_fall(db, session, combat, caster, req, pending, event, frame, target, effect=effect)


async def resolve_move_fall(db, session, combat, caster, req, pending):
    """Run under the existing reaction wrapper for a paused movement frame."""
    event, frame = validate_move_fall(combat, req, pending)
    target_id = event['target_id']
    target = await _falling_target(db, session, target_id)
    caster_id = str(caster.id)
    state = get_turn_state(combat, caster_id)
    if state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, STALE)
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, caster_id, state)
        return await _finish_fall(db, session, combat, caster, req, pending, event, frame, target)

    from services.move_feather_fall_counterspell_service import stage, counter_prompt

    window = await stage(db, session=session, combat=combat, caster=caster, req=req, pending=pending,
        target=target)
    if not window.reactor_id:
        return await complete_paid_fall(db, session, combat, caster, req, window)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': target_id,
        'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True,
        'remaining_slots': dict(caster.spell_slots or {}),
        'reaction_prompt': await counter_prompt(db, session, combat, window),
        'narration': f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。'}
