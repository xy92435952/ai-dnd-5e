"""Resolve creatures entering separate authored drops in the same displacement step."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_command_fingerprint
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, project_fall_prompt,
)
from services.combat_forced_fall_service import (
    _marker, _release_grapples, move_forced_target, plan_forced_displacement, protected_fall,
)
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_turn_state_service import get_turn_state
from services.instant_counterspell_service import windows


# Keep the original persisted key so in-progress legendary and lair groups still load.
GROUP = 'boss_fall_group'


def _plan(board, frame, event, parent, *, direction, steps, protected):
    return plan_forced_displacement(board, actor_id=frame['source_id'], target_id=event['target_id'],
        target_name=event['result']['target_name'], direction=direction, steps=steps,
        save_detail=event['save_result'], protected=protected, obstacles=parent.obstacles,
        obstacle_reason=parent.obstacle_reason, block_corners=parent.block_corners, cell_kind=parent.cell_kind)


async def preview_group(db, session, combat, frame, parent, *, direction, steps, indexes=None):
    """Resolve movement priority in action order before offering same-step falls."""
    grid = combat.grid_data or {}
    start = frame['target_index']
    indexes = list(range(start, len(frame['targets']))) if indexes is None else indexes
    if not steps or len(indexes) < 2 or not grid.get('_authored_fall_cells'):
        return []
    live_positions = combat.entity_positions or {}
    board = SimpleNamespace(entity_positions=dict(live_positions), grid_data=grid)
    predicted, members = [], []
    for index in indexes:
        event = frame['targets'][index]
        if event.get(parent.progress) or event.get('consequences_done') or (event['save_result'] or {}).get('success'):
            if index == start:
                return []
            continue
        identity = event['target_id']
        target = await load_movement_actor(db, session, identity)
        if target is None or is_banished(target):
            if index == start:
                return []
            continue
        protected = is_falling_under_protection(session, combat, identity)
        movement = _plan(board, frame, event, parent, direction=direction, steps=steps, protected=protected)
        falling = bool(movement and movement.get('applied') and movement.get('blocked_reason') == 'fall')
        if not falling and index == start:
            return []
        if not movement or not movement.get('applied'):
            continue
        board.entity_positions[identity] = movement['to']
        predicted.append((index, movement, protected))
        if falling and (not members or movement['steps'] == members[0][1]['steps']):
            members.append((index, movement))
    if len(members) < 2:
        return []

    # A differently timed fall still happens in its own continuation. If
    # a grouped route depends on that creature having already moved away,
    # it is not yet a real same-step entry on the battle map.
    board.entity_positions = dict(live_positions)
    staged = []
    for index, movement, protected in predicted:
        if index > members[-1][0]:
            break
        if movement.get('blocked_reason') == 'fall' and (index, movement) not in members:
            continue
        event = frame['targets'][index]
        if movement != _plan(board, frame, event, parent, direction=direction, steps=steps, protected=protected):
            return []
        staged.append((index, movement))
        board.entity_positions[event['target_id']] = movement['to']
    return staged


async def prepare_group_displacement(db, session, combat, frame, parent, *, direction, steps, prepare_target):
    """Finish paid injuries before committing the confirmed common displacement step."""
    group = frame.get(GROUP)
    if group and group['stage'] != 'preparing':
        return None
    if group is None:
        plans = await preview_group(db, session, combat, frame, parent, direction=direction, steps=steps)
        if not plans:
            return None
        group = frame[GROUP] = {'stage': 'preparing',
            'indexes': list(range(frame['target_index'], plans[-1][0] + 1)), 'cursor': 0}
        parent.save_frame(combat, frame)

    # Finish each candidate's original damage consequences before its drop is
    # real. A concentration choice still points to that candidate's action index.
    while group['cursor'] < len(group['indexes']):
        frame['target_index'] = group['indexes'][group['cursor']]
        _, prompt = await prepare_target(db, session, combat, frame)
        if prompt:
            return prompt
        group['cursor'] += 1
        parent.save_frame(combat, frame)

    frame['target_index'] = group['indexes'][0]
    frame.pop(GROUP)
    parent.save_frame(combat, frame)
    plans = await preview_group(db, session, combat, frame, parent, direction=direction, steps=steps,
        indexes=group['indexes'])
    if plans:
        return await stage_group(db, session, combat, frame, parent, plans)
    return None


def _entries(frame, parent, group):
    return [(index, frame['targets'][index][parent.progress]) for index in group['indexes']]


def _stamp(frame, rows):
    # Retain the field name used in existing saved group fingerprints.
    return combat_command_fingerprint({'boss_id': frame['id'],
        'entries': [{'index': index, 'event': progress['fall_event'],
            'origin': progress['movement']['from'], 'distance_ft': progress['movement']['distance_ft']}
            for index, progress in rows]})


def _group_entries(frame, parent):
    group = frame.get(GROUP) or {}
    try:
        indexes = group['indexes']
        if (group['stage'] not in {'offering', 'landing'} or indexes[0] != frame['target_index']
                or len(indexes) < 2 or any(type(index) is not int or not 0 <= index < len(frame['targets'])
                    for index in indexes) or sorted(set(indexes)) != indexes or not group['id']):
            raise ValueError
        rows = _entries(frame, parent, group)
        if _stamp(frame, rows) != group['stamp']:
            raise ValueError
        return group, rows
    except (IndexError, KeyError, TypeError, ValueError):
        raise HTTPException(409, parent.stale) from None


def _open_members(rows):
    return [(index, progress['fall_event']) for index, progress in rows if progress['stage'] == 'group']


def _require_position(combat, fall, frame, parent):
    cell = authored_drop_at(combat, fall['position'])
    if ((combat.entity_positions or {}).get(fall['target_id']) != fall['position']
            or fall['combat_id'] != str(combat.id) or fall['turn_token'] != frame['turn_token']
            or not cell or cell['landing_z_ft'] != fall['landing_z_ft'] or cell['label'] != fall['label']):
        raise HTTPException(409, parent.stale)


def _protect_group(combat, frame, parent, members, effect):
    for index, fall in members:
        if hazard := protected_fall(fall, effect):
            event = frame['targets'][index]
            parent._store(combat, frame, event, event[parent.progress], hazard=hazard)


async def _offer_group(db, session, combat, frame, parent, group, rows):
    def save_wait(wait_id):
        group.update(wait_id=wait_id, stage='offering')
        parent.save_frame(combat, frame)

    while members := _open_members(rows):
        lead_index, lead = members[0]
        falls = [fall for _, fall in members]
        effect, prompt = await parent.offer_fall(db, session, combat, frame, lead,
            await load_movement_actor(db, session, lead['target_id']),
            markers={parent.marker: _marker(frame, lead, lead_index),
                GROUP: {'id': group['id'], 'fall_ids': [fall['id'] for fall in falls]}},
            save_wait=save_wait, declined=group['declined'], events=falls)
        if prompt:
            save_wait(prompt.get('instant_spell_id') or prompt['pending_reaction_id'])
            return prompt
        if not effect:
            break
        _protect_group(combat, frame, parent, members, effect)
        group['declined'].append(effect['caster_id'])
    group.update(wait_id=None, stage='landing')
    parent.save_frame(combat, frame)
    return None


async def stage_group(db, session, combat, frame, parent, plans):
    indexes = []
    for index, movement in plans:
        event = frame['targets'][index]
        identity = event['target_id']
        move_forced_target(session, combat, identity, movement)
        progress = event[parent.progress] = {'movement': movement, 'stage': 'done', 'wait_id': None}
        if movement.get('blocked_reason') == 'fall':
            await _release_grapples(db, session, combat, identity, movement)
            fall = capture_fall(combat, target_id=identity, position=movement['to'])
            if not fall:
                raise HTTPException(409, parent.stale)
            progress.update(fall_event=fall, stage='group')
            indexes.append(index)
        event['result']['forced_movement'] = deepcopy(movement)
        event['result']['position'] = deepcopy(movement['to'])
        event['result']['target_state']['position'] = deepcopy(movement['to'])
    group = frame[GROUP] = {'id': str(uuid4()), 'indexes': indexes, 'declined': [],
        'stage': 'offering', 'wait_id': None}
    rows = _entries(frame, parent, group)
    group['stamp'] = _stamp(frame, rows)
    return await _offer_group(db, session, combat, frame, parent, group, rows)


async def advance_group(db, session, combat, frame, parent):
    group, rows = _group_entries(frame, parent)
    wait_id = group['wait_id']
    if group['stage'] == 'offering':
        if window := windows(session).get(wait_id):
            return await parent.project_paid_prompt(db, session, combat, window)
        for caster_id, state in (combat.turn_states or {}).items():
            pending = state.get('pending_attack_reaction') or {}
            if pending.get('pending_reaction_id') != wait_id:
                continue
            req = SimpleNamespace(reaction_type='decline', pending_spell_id=None,
                pending_reaction_id=wait_id, combat_id=str(combat.id), character_id=caster_id,
                target_id=pending.get('target_id'), feather_fall_target_ids=None)
            validate_group(combat, req, pending, parent)
            caster = await db.get(Character, caster_id)
            if caster:
                return await project_fall_prompt(db, session, combat, caster, pending)
        raise HTTPException(409, parent.stale)
    for index, progress in rows:
        event = frame['targets'][index]
        if progress['stage'] == 'done':
            continue
        if progress['stage'] == 'concentration':
            return await parent._waiting_prompt(db, session, combat, event, progress)
        if progress['stage'] != 'group':
            raise HTTPException(409, parent.stale)
        fall = progress['fall_event']
        target = await load_movement_actor(db, session, fall['target_id'])
        if target is None or is_banished(target):
            hazard = {'trigger': TRIGGER, 'target_id': fall['target_id'], 'cancelled': True,
                'applied': False, 'position': deepcopy(progress['movement']['to'])}
            parent._store(combat, frame, event, progress, hazard=hazard)
            continue
        _require_position(combat, fall, frame, parent)
        hazard, prompt = await parent._land(db, session, combat, frame, target, progress, member_index=index)
        parent._store(combat, frame, event, progress, prompt=prompt, hazard=hazard)
        if prompt:
            return prompt
    frame.pop(GROUP)
    parent.save_frame(combat, frame)
    return None


def require_group_fall(combat, pending, parent, wait_id):
    frame = parent.require_frame(combat)
    group, rows = _group_entries(frame, parent)
    members = _open_members(rows)
    falls = [fall for _, fall in members]
    if (not falls or group['stage'] != 'offering' or not wait_id or group['wait_id'] != wait_id
            or pending.get(GROUP) != {'id': group['id'], 'fall_ids': [fall['id'] for fall in falls]}
            or pending.get(parent.marker) != _marker(frame, falls[0], members[0][0])
            or pending.get('target_id') != falls[0]['target_id']):
        raise HTTPException(409, parent.stale)
    for fall in falls:
        _require_position(combat, fall, frame, parent)
    return falls, frame, frame['targets'][members[0][0]]


def validate_group(combat, req, pending, parent, *, wait_id=None):
    falls, frame, event = require_group_fall(combat, pending, parent, wait_id or req.pending_reaction_id)
    group = frame[GROUP]
    private = pending.get(PRIVATE) or {}
    if (private.get('group_id') != group['id'] or private.get('events') != falls
            or private.get('event') != falls[0] or private.get('declined') != group['declined']
            or pending.get('trigger') != TRIGGER
            or req.combat_id != str(combat.id) or req.character_id != pending.get('reactor_character_id')
            or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.reaction_type not in {'decline', 'feather_fall'} or req.pending_spell_id
            or req.target_id not in {None, falls[0]['target_id']}):
        raise HTTPException(409, parent.stale)
    return falls[0], frame, event


def save_group_wait(combat, frame, parent, wait_id):
    group, _ = _group_entries(frame, parent)
    if group['stage'] != 'offering' or not group['wait_id'] or not wait_id:
        raise HTTPException(409, parent.stale)
    group['wait_id'] = wait_id
    parent.save_frame(combat, frame)


def cancel_group(combat, frame, parent, wait_id):
    group, rows = _group_entries(frame, parent)
    if group['stage'] != 'offering' or group['wait_id'] != wait_id:
        return False
    for index, fall in _open_members(rows):
        event = frame['targets'][index]
        hazard = {'trigger': TRIGGER, 'target_id': fall['target_id'], 'cancelled': True,
            'applied': False, 'position': deepcopy(fall['position'])}
        parent._store(combat, frame, event, event[parent.progress], hazard=hazard)
    frame.pop(GROUP)
    parent.save_frame(combat, frame)
    return True


async def settle_group(db, session, combat, frame, parent, caster, *, effect=None):
    group, rows = _group_entries(frame, parent)
    protected = (effect or {}).get('target_ids', []) if (effect and not effect.get('counterspelled')
        and effect.get('outcome') != 'cancelled') else []
    members = _open_members(rows)
    if not members or set(protected) - {fall['target_id'] for _, fall in members}:
        raise HTTPException(409, parent.stale)
    _protect_group(combat, frame, parent, members, effect)
    if _open_members(rows):
        group['declined'].append(str(movement_value(caster, 'id')))
        prompt = await _offer_group(db, session, combat, frame, parent, group, rows)
        if not prompt:
            await advance_group(db, session, combat, frame, parent)
    else:
        frame.pop(GROUP)
        parent.save_frame(combat, frame)
    hazards = [deepcopy(progress['movement']['fall']) for _, progress in rows if progress['movement'].get('fall')]
    return {**(effect or {}), **({'hazards': hazards} if hazards else {})}


def concentration_member_index(combat, continuation, parent):
    frame = parent.require_frame(combat)
    group = frame.get(GROUP) or {}
    if group.get('stage') != 'landing':
        return None
    _, rows = _group_entries(frame, parent)
    index = (continuation.get(parent.marker) or {}).get('index')
    if not any(member_index == index and progress['stage'] == 'concentration'
            for member_index, progress in rows):
        raise HTTPException(409, parent.stale)
    return index
