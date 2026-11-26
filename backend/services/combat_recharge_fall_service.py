"""Bind a monster's charged displacement and authored fall to its paid AI action."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection,
    land_fall, offer_fall_reaction, project_fall_prompt,
)
from services.combat_recharge_sequence_service import require_recharge_frame, save_recharge_frame
from services.combat_tactical_service import TOTAL_COVER_TERRAIN, WALL_TERRAIN, terrain_kind
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.mending_contact_events_service import forget_displaced_contacts


MARKER = 'recharge_fall'
SOURCE = 'ai_recharge_fall'
PROGRESS = 'recharge_displacement'
STALE = '原充能位移、坠落或反应已改变，请刷新。'


def _tiles(ability, direction):
    try:
        feet = int(ability.get(f'{direction}_distance_ft') or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(1, feet // 5) if feet > 0 else 0


def _bounds(grid):
    try:
        return max(1, int(grid.get('width') or 20)), max(1, int(grid.get('height') or 12))
    except (TypeError, ValueError, OverflowError):
        return 20, 12


def _sign(value):
    return (value > 0) - (value < 0)


def _block(grid, occupied, width, height, current, point):
    x, y = point['x'], point['y']
    if not (0 <= x < width and 0 <= y < height):
        return 'out_of_bounds'
    if (x, y) in occupied:
        return 'occupied'
    solids = WALL_TERRAIN | TOTAL_COVER_TERRAIN
    if terrain_kind(grid.get(f'{x}_{y}')) in solids:
        return 'obstacle'
    if x != current['x'] and y != current['y'] and all(
        terrain_kind(grid.get(key)) in solids for key in (f"{x}_{current['y']}", f"{current['x']}_{y}")
    ):
        return 'corner'
    return None


def plan_recharge_displacement(combat, *, actor_id, target_id, target_name, ability, save_detail,
        protected=False):
    """Keep the original signed push/pull direction and stop on the first real drop."""
    direction = 'push'
    steps = _tiles(ability, direction)
    if not steps:
        direction = 'pull'
        steps = _tiles(ability, direction)
    if not steps:
        return None
    result = {'type': direction, 'applied': False, 'target_id': target_id, 'target_name': target_name,
        'requested_distance_ft': steps * 5, 'distance_ft': steps * 5, 'steps': 0}
    if save_detail and save_detail.get('success'):
        return {**result, 'reason': 'save_success'}

    positions = combat.entity_positions or {}
    actor, origin = positions.get(actor_id), positions.get(target_id)
    if not actor or not origin:
        return {**result, 'reason': 'missing_position'}
    origin = {**origin, 'x': int(origin.get('x', 0)), 'y': int(origin.get('y', 0))}
    multiplier = -1 if direction == 'pull' else 1
    dx = multiplier * _sign(origin['x'] - int(actor.get('x', 0)))
    dy = multiplier * _sign(origin['y'] - int(actor.get('y', 0)))
    if not dx and not dy:
        return {**result, 'reason': 'same_position'}

    occupied = {(int(point.get('x', -999)), int(point.get('y', -999)))
        for identity, point in positions.items() if str(identity) != target_id and isinstance(point, dict)}
    grid = getattr(combat, 'grid_data', None) or {}
    has_drops = bool(grid.get('_authored_fall_cells')) and not protected
    width, height = _bounds(grid)
    current = dict(origin)
    for _ in range(steps):
        point = {**current, 'x': current['x'] + dx, 'y': current['y'] + dy}
        blocked = _block(grid, occupied, width, height, current, point)
        if blocked:
            result['blocked_reason'] = blocked
            break
        current = point
        result['steps'] += 1
        if has_drops and authored_drop_at(combat, current):
            result['blocked_reason'] = 'fall'
            break
    return {**result, 'applied': result['steps'] > 0, 'distance_ft': result['steps'] * 5,
        'from': dict(origin), 'to': current}


def _marker(frame, fall):
    return {'id': frame['id'], 'index': frame['target_index'], 'fall_id': fall['id']}


def _landing(fall):
    return {**fall['position'], 'z': fall['landing_z_ft']}


def _log_fall(db, session, hazard):
    from services.combat_hazard_service import hazard_result_to_log_text
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=hazard_result_to_log_text(hazard), dice_result={'hazard': deepcopy(hazard)}))


async def _release_grapples(db, session, combat, target_id, movement, hazard=None):
    from services.combat_pushing_service import _release_separated_grapples

    enemies = list((session.game_state or {}).get('enemies', []))
    released = await _release_separated_grapples(db, session, combat, enemies, target_id, include_altitude=True)
    if released:
        movement.setdefault('grapple_updates', []).extend(released)
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        update = next((item for item in released if item['target_id'] == target_id), None)
        if hazard and update:
            hazard['conditions'] = deepcopy(update['conditions'])
            if hazard.get('target_state'):
                hazard['target_state'].update({key: deepcopy(update[key])
                    for key in ('conditions', 'condition_durations')})


async def _land(db, session, combat, frame, target, progress):
    fall = progress['fall_event']
    identity = fall['target_id']
    hazard, prompt = await land_fall(db, session, combat, target, fall,
        continuation={'source': SOURCE, MARKER: _marker(frame, fall)})
    hazard['position'] = _landing(fall)
    movement = progress['movement']
    movement['to'] = deepcopy(combat.entity_positions[identity])
    await _release_grapples(db, session, combat, identity, movement, hazard)
    if prompt:
        state = get_turn_state(combat, identity)
        saved = state['pending_indomitable']
        saved['continuation']['completed_hazard'] = deepcopy(hazard)
        save_turn_state(combat, identity, state)
    else:
        _log_fall(db, session, hazard)
    return hazard, prompt


def _store(combat, frame, event, progress, *, prompt=None, hazard=None):
    progress['movement']['fall'] = hazard
    progress['wait_id'] = prompt['pending_reaction_id'] if prompt else None
    progress['stage'] = ('concentration' if hazard else 'fall') if prompt else 'done'
    event[PROGRESS] = progress
    event['result']['forced_movement'] = deepcopy(progress['movement'])
    save_recharge_frame(combat, frame)


async def _waiting_prompt(db, session, combat, event, progress):
    wait_id = progress['wait_id']
    if progress['stage'] == 'concentration':
        from services.combat_hazard_decision_service import public_hazard_choices
        pending = get_turn_state(combat, event['target_id']).get('pending_indomitable') or {}
        if pending.get('pending_reaction_id') != wait_id:
            raise HTTPException(409, STALE)
        return public_hazard_choices(pending)

    from services.instant_counterspell_service import windows
    window = windows(session).get(wait_id)
    if window:
        from services.combat_recharge_feather_fall_counterspell_service import counter_prompt, parent_matches
        if not window.reactor_id or not parent_matches(combat, window):
            raise HTTPException(409, STALE)
        return await counter_prompt(db, session, combat, window)
    for caster_id, state in (combat.turn_states or {}).items():
        pending = state.get('pending_attack_reaction') or {}
        if pending.get('pending_reaction_id') != wait_id:
            continue
        req = SimpleNamespace(reaction_type='decline', pending_spell_id=None,
            pending_reaction_id=wait_id, combat_id=str(combat.id), character_id=caster_id, target_id=event['target_id'])
        validate_recharge_fall(combat, req, pending)
        caster = await db.get(Character, caster_id)
        if caster:
            return await project_fall_prompt(db, session, combat, caster, pending)
    raise HTTPException(409, STALE)


async def advance_recharge_displacement(db, session, combat, frame, event, target):
    """Stop once on the first authored entry, then resume the same paid target."""
    progress = event.get(PROGRESS)
    if progress:
        prompt = None if progress['stage'] == 'done' else await _waiting_prompt(db, session, combat, event, progress)
        return deepcopy(progress['movement']), prompt

    from services.combat_banishment_service import is_banished
    target_id = event['target_id']
    if is_banished(target):
        return None, None
    grid = getattr(combat, 'grid_data', None) or {}
    protected = bool(grid.get('_authored_fall_cells')) and is_falling_under_protection(session, combat, target_id)
    movement = plan_recharge_displacement(combat, actor_id=frame['source_id'], target_id=target_id,
        target_name=event['result']['target_name'], ability=frame['ability'], save_detail=event['save_result'],
        protected=protected)
    if not movement or not movement['applied']:
        return movement, None
    positions = {**combat.entity_positions, target_id: deepcopy(movement['to'])}
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    if hasattr(combat, '_sa_instance_state'):
        flag_modified(combat, 'entity_positions')
    if movement.get('blocked_reason') != 'fall':
        return movement, None

    await _release_grapples(db, session, combat, target_id, movement)
    fall = capture_fall(combat, target_id=target_id, position=movement['to'])
    if not fall:
        raise HTTPException(409, STALE)
    progress = {'fall_event': fall, 'movement': movement}
    prompt = await offer_fall_reaction(db, session, combat, fall, target, parent={MARKER: _marker(frame, fall)})
    hazard = None
    if not prompt:
        hazard, prompt = await _land(db, session, combat, frame, target, progress)
    _store(combat, frame, event, progress, prompt=prompt, hazard=hazard)
    return deepcopy(movement), prompt


def _require_fall(combat, marker, wait_id, *, stage, allow_absent=False):
    frame = require_recharge_frame(combat)
    index = frame['target_index']
    if frame['phase'] != 'aftermath' or index >= len(frame['targets']) or not wait_id:
        raise HTTPException(409, STALE)
    event = frame['targets'][index]
    progress = event.get(PROGRESS) or {}
    fall = progress.get('fall_event') or {}
    if (not fall or marker != _marker(frame, fall) or event.get('consequences_done')
            or progress.get('stage') != stage or progress.get('wait_id') != wait_id
            or fall.get('combat_id') != str(combat.id) or fall.get('turn_token') != frame['turn_token']
            or fall.get('target_id') != event['target_id']):
        raise HTTPException(409, STALE)
    expected = _landing(fall) if stage == 'concentration' else fall['position']
    position = (combat.entity_positions or {}).get(fall['target_id'])
    cell = authored_drop_at(combat, fall['position'])
    if (progress.get('movement', {}).get('to') != expected
            or (position != expected and not (allow_absent and position is None))
            or not cell or cell['landing_z_ft'] != fall['landing_z_ft'] or cell['label'] != fall['label']):
        raise HTTPException(409, STALE)
    return fall, frame, event


def validate_recharge_fall(combat, req, pending, *, wait_id=None):
    fall, frame, event = _require_fall(combat, pending.get(MARKER), wait_id or req.pending_reaction_id, stage='fall')
    if (pending.get('trigger') != TRIGGER
            or (pending.get(PRIVATE) or {}).get('event') != fall
            or pending.get('target_id') != fall['target_id']
            or req.combat_id != str(combat.id) or req.character_id != pending.get('reactor_character_id')
            or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.reaction_type not in {'decline', 'feather_fall'} or req.pending_spell_id
            or req.target_id not in {None, fall['target_id']}):
        raise HTTPException(409, STALE)
    return fall, frame, event


def save_recharge_fall_wait(combat, frame, event, wait_id):
    progress = event.get(PROGRESS) or {}
    if not wait_id or progress.get('stage') != 'fall' or not progress.get('wait_id'):
        raise HTTPException(409, STALE)
    progress['wait_id'] = wait_id
    save_recharge_frame(combat, frame)


def cancel_recharge_fall(combat, frame, event, *, wait_id):
    progress = event.get(PROGRESS) or {}
    if progress.get('stage') != 'fall' or progress.get('wait_id') != wait_id:
        return False
    fall = progress['fall_event']
    hazard = {'trigger': TRIGGER, 'target_id': fall['target_id'], 'cancelled': True,
        'applied': False, 'position': deepcopy(progress['movement']['to'])}
    _store(combat, frame, event, progress, hazard=hazard)
    return True


async def settle_recharge_fall(db, session, combat, caster, req, pending, fall, frame, event, *, effect=None):
    from api.combat.ai_turn_special import resume
    from services.combat_banishment_service import is_banished
    from services.combat_movement_actor_service import load_movement_actor

    identity = fall['target_id']
    target = await load_movement_actor(db, session, identity)
    if not target or is_banished(target):
        raise HTTPException(409, STALE)
    progress = event[PROGRESS]
    prompt = hazard = None
    if effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled':
        hazard = {'trigger': TRIGGER, 'target_id': identity, 'position': deepcopy(fall['position']),
            'label': fall['label'], 'protected': True}
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, fall, target,
            parent={MARKER: _marker(frame, fall)}, declined=declined)
        if not prompt:
            hazard, prompt = await _land(db, session, combat, frame, target, progress)
    _store(combat, frame, event, progress, prompt=prompt, hazard=hazard)
    result = await resume(db, session, combat)
    result['reaction_effect'] = {**(effect or {}), **({'hazard': deepcopy(hazard)} if hazard else {})}
    return result


def require_recharge_fall_concentration(combat, character, req, continuation):
    from services.combat_banishment_service import is_banished
    from services.combat_hazard_absence_service import hazard_position_matches

    fall, frame, event = _require_fall(combat, continuation.get(MARKER), req.pending_reaction_id,
        stage='concentration', allow_absent=is_banished(character))
    if (not continuation.get('hazard_concentration') or continuation.get('source') != SOURCE
            or not continuation.get('completed_hazard') or str(character.id) != fall['target_id']
            or req.pending_spell_id or req.target_id not in {None, fall['target_id']}
            or continuation.get('position') != _landing(fall)
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, STALE)
    return fall, frame, event


async def resume_recharge_fall_concentration(db, *, session, combat, character, req, continuation, save):
    from api.combat.ai_turn_special import resume

    _, frame, event = require_recharge_fall_concentration(combat, character, req, continuation)
    hazard = deepcopy(continuation['completed_hazard'])
    _store(combat, frame, event, event[PROGRESS], hazard=hazard)
    _log_fall(db, session, hazard)
    result = await resume(db, session, combat)
    result.update(reaction_effect={'hazard': hazard,
        'concentration_check': deepcopy(hazard.get('concentration_check'))})
    if save.get('indomitable'):
        reroll = save['indomitable']
        result['dice_roll'] = {'faces': 20, 'result': reroll['rolled_result'], 'rolls': reroll['rolls'],
            'count': len(reroll['rolls']), 'label': '不屈：专注豁免'}
    return result
