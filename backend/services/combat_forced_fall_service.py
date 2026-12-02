"""Traverse paid damage-driven displacements and resume a saved authored fall."""
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection,
    land_fall, offer_fall_reaction, project_fall_prompt,
)
from services.combat_hazard_control_save_service import bind_fall_save
from services.combat_movement_actor_service import movement_value
from services.combat_tactical_service import terrain_kind
from services.combat_turn_state_service import get_turn_state
from services.mending_contact_events_service import forget_displaced_contacts


def _bounds(grid):
    try:
        return max(1, int(grid.get('width') or 20)), max(1, int(grid.get('height') or 12))
    except (TypeError, ValueError, OverflowError):
        return 20, 12


def _sign(value):
    return (value > 0) - (value < 0)


def _block(grid, occupied, width, height, current, point, obstacles, obstacle_reason, block_corners, cell_kind):
    x, y = point['x'], point['y']
    if not (0 <= x < width and 0 <= y < height):
        return 'out_of_bounds'
    if (x, y) in occupied:
        return 'occupied'
    if cell_kind(grid.get(f'{x}_{y}')) in obstacles:
        return obstacle_reason
    if block_corners and x != current['x'] and y != current['y'] and all(
        cell_kind(grid.get(key)) in obstacles for key in (f"{x}_{current['y']}", f"{current['x']}_{y}")
    ):
        return 'corner'
    return None


def plan_forced_displacement(combat, *, actor_id, target_id, target_name, direction, steps,
        save_detail, protected, obstacles, obstacle_reason, block_corners=True, cell_kind=terrain_kind):
    """Read actual board geometry; stop at the first unprotected mapped drop."""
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
        blocked = _block(grid, occupied, width, height, current, point, obstacles, obstacle_reason, block_corners,
            cell_kind)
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


def move_forced_target(session, combat, target_id, movement):
    positions = {**combat.entity_positions, target_id: deepcopy(movement['to'])}
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    if hasattr(combat, '_sa_instance_state'):
        flag_modified(combat, 'entity_positions')


def _marker(frame, fall, member_index=None):
    return {'id': frame['id'], 'index': frame['target_index'] if member_index is None else member_index,
        'fall_id': fall['id']}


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


def protected_fall(fall, effect):
    if (effect and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled'
            and fall['target_id'] in effect['target_ids']):
        return {'trigger': TRIGGER, 'target_id': fall['target_id'], 'position': deepcopy(fall['position']),
            'label': fall['label'], 'protected': True}
    return None


@dataclass(frozen=True)
class ForcedFallContinuation:
    """Bind the common displacement sequence to one action's saved parent."""

    marker: str
    source: str
    progress: str
    stale: str
    obstacles: frozenset[str]
    obstacle_reason: str
    require_frame: Callable
    save_frame: Callable
    project_paid_prompt: Callable
    block_corners: bool = True
    cell_kind: Callable = terrain_kind
    offer_automatic_fall: Callable | None = None

    async def offer_fall(self, db, session, combat, frame, fall, target, *, markers, save_wait,
                         declined=(), events=None):
        if self.offer_automatic_fall:
            effect, prompt = await self.offer_automatic_fall(db, session, combat, frame, fall, target,
                markers=markers, save_wait=save_wait, declined=declined, events=events)
            if effect or prompt:
                return effect, prompt
        return None, await offer_fall_reaction(db, session, combat, fall, target,
            parent=markers, declined=declined, events=events)

    async def _land(self, db, session, combat, frame, target, progress, *, member_index=None):
        fall = progress['fall_event']
        identity = fall['target_id']
        hazard, prompt = await land_fall(db, session, combat, target, fall,
            continuation={'source': self.source, self.marker: _marker(frame, fall, member_index)})
        hazard['position'] = _landing(fall)
        movement = progress['movement']
        movement['to'] = deepcopy(combat.entity_positions[identity])
        await _release_grapples(db, session, combat, identity, movement, hazard)
        if prompt:
            bind_fall_save(combat, identity, prompt, {}, result=hazard)
        else:
            _log_fall(db, session, hazard)
        return hazard, prompt

    def _store(self, combat, frame, event, progress, *, prompt=None, hazard=None, wait_id=None):
        progress['movement']['fall'] = hazard
        if prompt:
            wait_id = prompt.get('instant_spell_id') or prompt['pending_reaction_id']
        progress['wait_id'] = wait_id
        progress['stage'] = ('concentration' if hazard else 'fall') if wait_id else 'done'
        event[self.progress] = progress
        event['result']['forced_movement'] = deepcopy(progress['movement'])
        self.save_frame(combat, frame)

    async def _waiting_prompt(self, db, session, combat, event, progress):
        wait_id = progress['wait_id']
        if progress['stage'] == 'concentration':
            from services.combat_control_damage_choice_service import KEYS
            from services.combat_hazard_decision_service import public_hazard_choices
            from services.combat_hazard_control_save_service import is_hazard_control_prompt

            state = get_turn_state(combat, event['target_id'])
            for key in KEYS.values():
                pending = state.get(key) or {}
                if pending.get('pending_reaction_id') == wait_id:
                    return pending if is_hazard_control_prompt(pending) else public_hazard_choices(pending)
            raise HTTPException(409, self.stale)

        from services.instant_counterspell_service import windows
        window = windows(session).get(wait_id)
        if window:
            return await self.project_paid_prompt(db, session, combat, window)
        for caster_id, state in (combat.turn_states or {}).items():
            pending = state.get('pending_attack_reaction') or {}
            if pending.get('pending_reaction_id') != wait_id:
                continue
            req = SimpleNamespace(reaction_type='decline', pending_spell_id=None,
                pending_reaction_id=wait_id, combat_id=str(combat.id), character_id=caster_id, target_id=event['target_id'])
            self.validate_fall(combat, req, pending)
            caster = await db.get(Character, caster_id)
            if caster:
                return await project_fall_prompt(db, session, combat, caster, pending)
        raise HTTPException(409, self.stale)

    async def advance_displacement(self, db, session, combat, frame, event, target, *, direction, steps):
        """Stop once on the first authored entry, then resume the same paid target."""
        progress = event.get(self.progress)
        if progress:
            prompt = None if progress['stage'] == 'done' else await self._waiting_prompt(db, session, combat, event, progress)
            return deepcopy(progress['movement']), prompt

        from services.combat_banishment_service import is_banished
        target_id = event['target_id']
        if not steps or is_banished(target):
            return None, None
        grid = getattr(combat, 'grid_data', None) or {}
        protected = bool(grid.get('_authored_fall_cells')) and is_falling_under_protection(session, combat, target_id)
        movement = plan_forced_displacement(combat, actor_id=frame['source_id'], target_id=target_id,
            target_name=event['result']['target_name'], direction=direction, steps=steps,
            save_detail=event['save_result'], protected=protected, obstacles=self.obstacles,
            obstacle_reason=self.obstacle_reason, block_corners=self.block_corners, cell_kind=self.cell_kind)
        if not movement or not movement['applied']:
            return movement, None
        move_forced_target(session, combat, target_id, movement)
        if movement.get('blocked_reason') != 'fall':
            return movement, None

        await _release_grapples(db, session, combat, target_id, movement)
        fall = capture_fall(combat, target_id=target_id, position=movement['to'])
        if not fall:
            raise HTTPException(409, self.stale)
        progress = {'fall_event': fall, 'movement': movement}
        effect, prompt = await self.offer_fall(db, session, combat, frame, fall, target,
            markers={self.marker: _marker(frame, fall)},
            save_wait=lambda identity: self._store(combat, frame, event, progress, wait_id=identity))
        hazard = protected_fall(fall, effect)
        if not prompt and not hazard:
            hazard, prompt = await self._land(db, session, combat, frame, target, progress)
        self._store(combat, frame, event, progress, prompt=prompt, hazard=hazard)
        return deepcopy(movement), prompt

    def _require_fall(self, combat, marker, wait_id, *, stage, allow_absent=False, member_index=None):
        frame = self.require_frame(combat)
        index = frame['target_index'] if member_index is None else member_index
        if frame['phase'] != 'aftermath' or index >= len(frame['targets']) or not wait_id:
            raise HTTPException(409, self.stale)
        event = frame['targets'][index]
        progress = event.get(self.progress) or {}
        fall = progress.get('fall_event') or {}
        if (not fall or marker != _marker(frame, fall, member_index) or event.get('consequences_done')
                or progress.get('stage') != stage or progress.get('wait_id') != wait_id
                or fall.get('combat_id') != str(combat.id) or fall.get('turn_token') != frame['turn_token']
                or fall.get('target_id') != event['target_id']):
            raise HTTPException(409, self.stale)
        expected = _landing(fall) if stage == 'concentration' else fall['position']
        position = (combat.entity_positions or {}).get(fall['target_id'])
        cell = authored_drop_at(combat, fall['position'])
        if (progress.get('movement', {}).get('to') != expected
                or (position != expected and not (allow_absent and position is None))
                or not cell or cell['landing_z_ft'] != fall['landing_z_ft'] or cell['label'] != fall['label']):
            raise HTTPException(409, self.stale)
        return fall, frame, event

    def validate_fall(self, combat, req, pending, *, wait_id=None):
        fall, frame, event = self._require_fall(combat, pending.get(self.marker), wait_id or req.pending_reaction_id, stage='fall')
        if (pending.get('trigger') != TRIGGER
                or (pending.get(PRIVATE) or {}).get('event') != fall
                or pending.get('target_id') != fall['target_id']
                or req.combat_id != str(combat.id) or req.character_id != pending.get('reactor_character_id')
                or req.pending_reaction_id != pending.get('pending_reaction_id')
                or req.reaction_type not in {'decline', 'feather_fall'} or req.pending_spell_id
                or req.target_id not in {None, fall['target_id']}):
            raise HTTPException(409, self.stale)
        return fall, frame, event

    def save_wait(self, combat, frame, event, wait_id):
        progress = event.get(self.progress) or {}
        if not wait_id or progress.get('stage') != 'fall' or not progress.get('wait_id'):
            raise HTTPException(409, self.stale)
        progress['wait_id'] = wait_id
        self.save_frame(combat, frame)

    def cancel_wait(self, combat, frame, event, *, wait_id):
        progress = event.get(self.progress) or {}
        if progress.get('stage') != 'fall' or progress.get('wait_id') != wait_id:
            return False
        fall = progress['fall_event']
        hazard = {'trigger': TRIGGER, 'target_id': fall['target_id'], 'cancelled': True,
            'applied': False, 'position': deepcopy(progress['movement']['to'])}
        self._store(combat, frame, event, progress, hazard=hazard)
        return True

    async def settle_fall(self, db, session, combat, caster, pending, fall, frame, event, *, effect=None):
        from services.combat_banishment_service import is_banished
        from services.combat_movement_actor_service import load_movement_actor

        identity = fall['target_id']
        target = await load_movement_actor(db, session, identity)
        if not target or is_banished(target):
            raise HTTPException(409, self.stale)
        progress = event[self.progress]
        prompt = None
        hazard = protected_fall(fall, effect)
        if not hazard:
            declined = [*pending[PRIVATE]['declined'], str(movement_value(caster, 'id'))]
            rescue, prompt = await self.offer_fall(db, session, combat, frame, fall, target,
                markers={self.marker: _marker(frame, fall)}, declined=declined,
                save_wait=lambda identity: self._store(combat, frame, event, progress, wait_id=identity))
            hazard = protected_fall(fall, rescue)
            if not prompt and not hazard:
                hazard, prompt = await self._land(db, session, combat, frame, target, progress)
        self._store(combat, frame, event, progress, prompt=prompt, hazard=hazard)
        return {**(effect or {}), **({'hazard': deepcopy(hazard)} if hazard else {})}

    def require_concentration(self, combat, character, req, continuation, *, member_index=None):
        from services.combat_banishment_service import is_banished
        from services.combat_hazard_absence_service import hazard_position_matches

        fall, frame, event = self._require_fall(combat, continuation.get(self.marker), req.pending_reaction_id,
            stage='concentration', allow_absent=is_banished(character), member_index=member_index)
        if (not continuation.get('hazard_concentration') or continuation.get('source') != self.source
                or not continuation.get('completed_hazard') or str(character.id) != fall['target_id']
                or req.pending_spell_id or req.target_id not in {None, fall['target_id']}
                or continuation.get('position') != _landing(fall)
                or not hazard_position_matches(combat, character, continuation)):
            raise HTTPException(409, self.stale)
        return fall, frame, event

    async def finish_landing_save(self, db, session, combat, character, req, continuation, save, *, member_index=None):
        from services.combat_hazard_concentration_service import apply_hazard_with_concentration

        _, frame, event = self.require_concentration(combat, character, req, continuation, member_index=member_index)
        hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat, character=character,
            continuation=continuation, save=save, req=req)
        bind_fall_save(combat, character.id, prompt, {}, result=hazard)
        self._store(combat, frame, event, event[self.progress], prompt=prompt, hazard=hazard)
        if not prompt:
            _log_fall(db, session, hazard)
        return hazard


def add_fall_save_result(result, hazard, save, *, control_damage=False):
    result.update(reaction_effect={'hazard': hazard,
        'concentration_check': deepcopy(hazard.get('concentration_check'))})
    if control_damage:
        result['reaction_effect'].update(type='condition_damage_save_choice', save=save)
    if save.get('indomitable'):
        reroll = save['indomitable']
        result['dice_roll'] = {'faces': 20, 'result': reroll['rolled_result'], 'rolls': reroll['rolls'],
            'count': len(reroll['rolls']), 'label': '不屈：受伤豁免' if control_damage else '不屈：专注豁免'}
    return result
