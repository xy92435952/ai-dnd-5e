"""Ground reaction movement with an independent speed allowance.

The caller owns the combat lock, trigger/owner validation, receipt and commit.
This executor never borrows or replenishes the actor's ordinary movement pool.
Maneuvering Attack uses half speed; Ready movement uses full speed.
"""
from contextlib import nullcontext
from copy import deepcopy
from fractions import Fraction

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_movement_actor_service import (
    movement_value, movement_occupants, movement_actor_state, refresh_movement_actor,
)
from services.combat_action_rules_service import can_take_reaction
from services.combat_grapple_rules_service import grapple_sources, entity_size
from services.combat_grapple_drag_service import apply_grapple_drag_positions, _grid_dimensions
from services.combat_movement_rules_service import validate_frightened_movement, remove_condition_alias, MovementRuleError
from services.combat_pushing_service import _hazard_damage, _release_separated_grapples
from services.combat_tactical_service import terrain_kind, WALL_TERRAIN, TOTAL_COVER_TERRAIN
from services.combat_movement_cost_service import difficult_terrain_at
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_turn_limits_service import entity_speed
from services.dnd_rules import normalize_conditions, has_speed_zero_condition, get_exhaustion_level
from services.weapon_bond_service import plane_of
from services.combat_death_save_service import turn_token
from services.combat_evasive_service import movement_scope, validate_evasive, start_evasive, stop_evasive
from services.combat_banishment_return_reaction_move_service import reaction_return_scope, reaction_return_due
from services.combat_fall_move_service import TRIGGER as FALL_TRIGGER, authored_drop_at


def _distance(a, b):
    return max(abs(a['x'] - b['x']), abs(a['y'] - b['y']))


def _same_cell(first, second):
    return (first.get('x'), first.get('y')) == (second.get('x'), second.get('y'))


def _point(point):
    if not isinstance(point, dict) or set(point) != {'x', 'y'} or any(type(point[key]) is not int for key in ('x', 'y')):
        raise HTTPException(400, '移动路径必须由相邻格子的整数坐标组成。')
    return dict(point)


def _own_turn(combat, actor):
    order = combat.turn_order or []
    return bool(order and str(order[combat.current_turn_index or 0].get('character_id')) == str(movement_value(actor, 'id', None)))


async def _context(db, session, combat, actor, positions, speed_fraction=Fraction(1, 2)):
    occupants = await movement_occupants(db, session, combat, actor, positions)
    friends, entities = occupants['friends'], occupants['entities']
    enemies = (session.game_state or {}).get('enemies') or []
    dragged = []
    for identity, target in entities.items():
        if identity == str(movement_value(actor, 'id', None)) or identity not in positions or plane_of(actor, session) != plane_of(target, session):
            continue
        get = target.get if isinstance(target, dict) else lambda key, default=None: getattr(target, key, default)
        if str(movement_value(actor, 'id', None)) in grapple_sources(get('condition_durations', {}) or {}):
            reach = max(5, int((movement_value(actor, 'derived', {}) or {}).get('grapple_reach_ft', 5)))
            if _distance(positions[str(movement_value(actor, 'id', None))], positions[identity]) * 5 <= reach:
                dragged.append({'id': identity, 'name': get('name'), 'conditions': ['grappled'],
                    'condition_durations': {'grappled': {'source_id': str(movement_value(actor, 'id', None))}}, 'entity': target})
    from services.combat_rescue_service import valid_rescue_link
    rescued = None if isinstance(actor, dict) else entities.get(str((actor.class_resources or {}).get('rescue_target')))
    if rescued and plane_of(actor, session) == plane_of(rescued, session) and valid_rescue_link(actor, rescued, positions):
        dragged.append({'id': str(rescued.id), 'name': rescued.name, 'conditions': ['grappled'],
            'condition_durations': {'grappled': {'source_id': str(movement_value(actor, 'id', None))}}, 'rescue': True, 'entity': rescued})
    speed = Fraction(entity_speed(actor))
    if has_speed_zero_condition(actor) or get_turn_state(combat, movement_value(actor, 'id', None)).get('sentinel_stop_turn_token') == turn_token(combat):
        speed = Fraction(0)
    elif get_exhaustion_level(actor) >= 2:
        speed /= 2
    # Grappling halves speed unless every dragged creature is >= 2 sizes smaller.
    # Rescue keeps its explicit project rule (half speed, no weight simulation).
    if any(target.get('rescue') or entity_size(actor) - entity_size(target['entity']) < 2 for target in dragged):
        speed /= 2
    return {'friends': friends, 'entities': entities, 'dragged': dragged, 'speed': speed,
        'budget': speed * speed_fraction, 'enemies': enemies,
        'opponents': {key: entity for key, entity in entities.items() if key not in friends}}


def _terrain_error(grid, old, new):
    width, height = _grid_dimensions(grid)
    blocked = lambda p: terrain_kind(grid.get(f"{p['x']}_{p['y']}")) in WALL_TERRAIN | TOTAL_COVER_TERRAIN
    if not (0 <= new['x'] < width and 0 <= new['y'] < height):
        return '移动路径超出棋盘。'
    if blocked(new):
        return '移动路径经过无法通行的地形。'
    if new['x'] != old['x'] and new['y'] != old['y'] and any(blocked(p) for p in (
            {'x': new['x'], 'y': old['y']}, {'x': old['x'], 'y': new['y']})):
        return '不能斜穿障碍物的墙角。'
    return None


def _step(session, combat, actor, context, positions, destination, *, final, crawling):
    origin = positions[str(movement_value(actor, 'id', None))]
    if _distance(origin, destination) != 1:
        raise HTTPException(400, '请逐格规划相邻的移动路径。')
    grid = combat.grid_data or {}
    error = _terrain_error(grid, origin, destination)
    if error:
        raise HTTPException(400, error)
    try:
        validate_frightened_movement(movement_value(actor, 'conditions', []), movement_value(actor, 'condition_durations', {}), origin, destination, positions)
    except MovementRuleError as exc:
        raise HTTPException(400, '恐惧状态下不能主动靠近恐惧来源。') from exc
    occupied = False
    dragged_ids = {row['id'] for row in context['dragged']}
    for identity, point in positions.items():
        if str(identity) == str(movement_value(actor, 'id', None)) or str(identity) in dragged_ids or not _same_cell(point, destination):
            continue
        entity = context['entities'].get(str(identity))
        if entity is not None and plane_of(actor, session) != plane_of(entity, session):
            continue
        passable = entity is not None and (str(identity) in context['friends'] or abs(entity_size(actor) - entity_size(entity)) >= 2)
        if final or not passable:
            raise HTTPException(400, '不能在其他实体占据的格子停步，或穿过体型相近的敌人。')
        occupied = True
    # The existing separate-square dragging model retains relative positions.
    drag_targets = []
    for dragged in context['dragged']:
        before = positions[dragged['id']]
        after = {'x': before['x'] + destination['x'] - origin['x'],
                 'y': before['y'] + destination['y'] - origin['y'],
                 **({'z': before['z']} if 'z' in before else {})}
        if _terrain_error(grid, before, after):
            raise HTTPException(400, '被拖拽的目标不能穿过墙角。')
        if _same_cell(after, destination):
            raise HTTPException(400, '移动者与被拖拽的目标需要各自的停留位置。')
        for identity, point in positions.items():
            if str(identity) in dragged_ids | {str(movement_value(actor, 'id', None))} or not _same_cell(point, after):
                continue
            entity = context['entities'].get(str(identity))
            if entity is None or plane_of(dragged['entity'], session) == plane_of(entity, session):
                raise HTTPException(400, '被拖拽的目标没有可通行的位置。')
        drag_targets.append({'target_id': dragged['id'], 'target_name': dragged['name'], 'from': dict(before),
            'to': after, 'applied': True, 'rescue': bool(dragged.get('rescue'))})
    drag = {'applied': True, 'targets': drag_targets} if drag_targets else None
    difficult = occupied or difficult_terrain_at(grid, f"{destination['x']}_{destination['y']}",
        position={**origin, **destination})
    own_state = get_turn_state(combat, movement_value(actor, 'id', None))
    if _own_turn(combat, actor) and own_state.get('mobile_ignores_difficult_terrain'):
        difficult = False
    cost = 5 * (1 + int(difficult) + int(crawling))
    after = apply_grapple_drag_positions(positions, drag)
    reached = {**destination, **({'z': origin['z']} if 'z' in origin else {})}
    return cost, {**after, str(movement_value(actor, 'id', None)): reached}, drag


async def plan_reaction_movement(db, *, session, combat, actor, path, stand_up=False, evasive_footwork=False, speed_fraction=Fraction(1, 2)):
    """Read-only admission and total route cost; never roll or spend resources."""
    if not session.combat_active:
        raise HTTPException(409, '战斗已经结束。')
    if not isinstance(path, list) or len(path) > 240 or type(stand_up) is not bool:
        raise HTTPException(400, '移动路径无效。')
    path = [_point(point) for point in path]
    if evasive_footwork:
        if isinstance(actor, dict):
            raise HTTPException(400, '怪物没有可使用的闪避步法。')
        validate_evasive(actor)
        if not path:
            raise HTTPException(400, '闪避步法需要实际移动路线，不能仅原地起身。')
    if not can_take_reaction(actor) or int(movement_value(actor, 'hp_current', 0) or 0) <= 0:
        raise HTTPException(400, '当前状态无法使用移动反应。')
    if get_turn_state(combat, movement_value(actor, 'id', None)).get('reaction_used'):
        raise HTTPException(409, '本轮反应已经使用。')
    positions = deepcopy(combat.entity_positions or {})
    context = await _context(db, session, combat, actor, positions, speed_fraction)
    prone = 'prone' in normalize_conditions(movement_value(actor, 'conditions', []) or [])
    spent = context['speed'] / 2 if stand_up and prone else Fraction(0)
    if (path or stand_up and prone) and context['budget'] <= 0:
        raise HTTPException(400, '速度为0，不能移动或起身。')
    crawling = prone and not stand_up
    costs = []
    for index, point in enumerate(path):
        cost, positions, _ = _step(session, combat, actor, context, positions, point,
            final=index == len(path) - 1, crawling=crawling)
        spent += cost
        costs.append(cost)
    if spent > context['budget']:
        raise HTTPException(400, '移动消耗超过本次反应可用的速度额度。')
    return {'path': path, 'from': deepcopy(combat.entity_positions[str(movement_value(actor, 'id', None))]),
        'to': deepcopy(positions[str(movement_value(actor, 'id', None))]), 'budget_ft': float(context['budget']),
        'cost_ft': float(spent), 'step_costs_ft': costs, 'stand_cost_ft': float(context['speed'] / 2) if stand_up and prone else 0,
        'stand_up': bool(stand_up and prone)}


def is_active_maneuver_move(source):
    """Identify the standalone player's maneuver move with a saved attack origin."""
    source = source or {}
    prompt = source.get('prompt') or {}
    return (source.get('kind') == 'maneuver' and source.get('depth', 0) == 0
        and bool(prompt.get('pending_attack_id'))
        and bool((source.get('request') or {}).get('pending_reaction_id'))
        and not prompt.get('ai_attack_followup') and prompt.get('movement_owner_id') is None)


def _reaction_move_frame(combat, actor, *, source, plan, result, cursor, phase, step,
                         opportunity_index, trigger_index, evasive, protected_target_id, speed_fraction):
    return {'kind': 'reaction', 'depth': source.get('depth', 0), 'source': deepcopy(source), 'plan': deepcopy(plan),
        'result': deepcopy(result), 'cursor': cursor, 'phase': phase, 'step': deepcopy(step),
        'opportunity_index': opportunity_index, 'ready_trigger_index': trigger_index,
        'ready_triggers': deepcopy(step.get('triggers')) if phase in {'ready', 'hazard'} else None,
        'ready_actions': deepcopy(result['ready_action_results']),
        'opportunities': deepcopy(result['opportunity_results']),
        'origin': deepcopy((combat.entity_positions or {}).get(str(movement_value(actor, 'id', None)))
            or result.get('to') or plan['from']), 'turn_token': turn_token(combat),
        'protected_target_id': protected_target_id, 'speed_fraction': [speed_fraction.numerator, speed_fraction.denominator],
        'evasive': deepcopy(evasive)}


def _pause_reaction_move(combat, actor, *, source, plan, result, cursor, phase, step,
                         opportunity_index, trigger_index, evasive, protected_target_id, speed_fraction,
                         prompt, fall_event=None):
    from services.combat_move_continuation_service import public_move_state
    from services.combat_movement_frame_service import save_movement_frame
    frame = _reaction_move_frame(combat, actor, source=source, plan=plan, result=result, cursor=cursor, phase=phase,
        step=step, opportunity_index=opportunity_index, trigger_index=trigger_index, evasive=evasive,
        protected_target_id=protected_target_id, speed_fraction=speed_fraction)
    if fall_event:
        frame.update(fall_wait=prompt.get('instant_spell_id', prompt['pending_reaction_id']), fall_event=deepcopy(fall_event))
    if prompt.get('enemy_hazard_absorb_counterspell'):
        frame['enemy_hazard_wait'] = prompt['instant_spell_id']
    state = save_movement_frame(combat, movement_value(actor, 'id', None), frame)
    stop_evasive(movement_value(actor, 'id', None))
    return {**deepcopy(result), 'pending_movement': True, 'reaction_prompt': prompt,
        'actor_state': {**movement_actor_state(actor), 'position': deepcopy(frame['origin'])},
        'turn_state': public_move_state(state),
        **({'evasive_footwork': {**evasive, 'ended': False}} if evasive else {})}


@movement_scope
@reaction_return_scope
async def execute_reaction_movement(db, *, session, combat, actor, path, protected_target_id,
        stand_up=False, evasive_footwork=False, speed_fraction=Fraction(1, 2), source=None, continuation=None):
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks, _has_sentinel
    from services.combat_ready_action_service import (
        matching_ready_action_actor_ids_for_movement, resolve_ready_actions_for_movement,
    )
    from services.combat_ready_trigger_service import held_ordinary_ready_area, shield_ready_spell
    from services.combat_reaction_command_service import strip_nested_ready_prompts
    from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
    from services.combat_fear_service import can_see_fear_source
    from services.combat_core_spell_service import sight_blocked
    from services.combat_service import CombatService
    from services.combat_movement_protection_service import clear_unavailable_movement_attacks
    from services.combat_reaction_move_fall_service import reaction_move_group_fall, start_reaction_move_fall
    from services.ready_enemy_weapon_shield_service import FLAG, resuming_ready_movement
    from api.combat._shared import _has_ally_adjacent_to
    speed_fraction = Fraction(speed_fraction)
    if continuation:
        plan, result = deepcopy(continuation['plan']), deepcopy(continuation['result'])
        source = deepcopy(continuation['source'])
        protected_target_id = continuation['protected_target_id']
        speed_fraction = Fraction(*continuation['speed_fraction'])
        result['ready_action_results'] = [entry for entry in deepcopy(continuation['ready_actions']) if not entry.get('awaiting_attack') and not entry.get('awaiting_return')]
        result['opportunity_results'] = [entry for entry in deepcopy(continuation['opportunities']) if not (entry.get('result') or {}).get('awaiting_attack')]
        for entry in [*result['ready_action_results'], *result['opportunity_results']]:
            entry.pop('reaction_prompt', None)
        evasive = deepcopy(continuation['evasive'])
        from services.combat_evasive_service import restore_evasive
        restore_evasive(movement_value(actor, 'id', None), evasive)
    else:
        plan = await plan_reaction_movement(db, session=session, combat=combat, actor=actor, path=path,
            stand_up=stand_up, evasive_footwork=evasive_footwork, speed_fraction=speed_fraction)
        state = get_turn_state(combat, movement_value(actor, 'id', None))
        state['reaction_used'] = True
        save_turn_state(combat, movement_value(actor, 'id', None), state)
        if plan['stand_up']:
            conditions = remove_condition_alias(movement_value(actor, 'conditions', []), 'prone')
            if isinstance(actor, dict):
                actor = {**actor, 'conditions': conditions}
                enemies = [actor if str(enemy.get('id')) == str(actor['id']) else enemy
                    for enemy in (session.game_state or {}).get('enemies', [])]
                session.game_state = {**session.game_state, 'enemies': enemies}
                flag_modified(session, 'game_state')
            else:
                actor.conditions = conditions
                flag_modified(actor, 'conditions')
        result = {**plan, 'type': 'reaction_movement', 'actor_id': str(movement_value(actor, 'id', None)), 'path': [],
            'requested_path': plan['path'], 'to': plan['from'], 'cost_ft': plan['stand_cost_ft'],
            'distance_ft': 0, 'stop_reason': None, 'opportunity_results': [], 'hazards': [], 'ready_action_results': [], 'target_results': []}
        evasive = start_evasive(actor) if evasive_footwork else None
    cursor = continuation['cursor'] if continuation else 0
    owner_id = str(movement_value(actor, 'id', None))
    movement_depth = (source or {}).get('depth', 0)
    active_maneuver = is_active_maneuver_move(source)
    paid_drag = active_maneuver or bool((source or {}).get('ready_move_origin')
        or (source or {}).get('ai_maneuver_origin'))
    def pause_return(index, phase, step, opportunity_index=0, trigger_index=0):
        paused = _pause_reaction_move(combat, actor, source=source, plan=plan, result=result,
            cursor=index, phase=phase, step=step, opportunity_index=opportunity_index, trigger_index=trigger_index,
            evasive=evasive, protected_target_id=protected_target_id, speed_fraction=speed_fraction,
            prompt={'trigger': 'return_checkpoint'})
        parent = movement_frame(combat, movement_value(actor, 'id', None), source.get('depth', 0))
        parent['return_checkpoint'] = True
        save_movement_frame(combat, movement_value(actor, 'id', None), parent)
        return paused
    if continuation and reaction_return_due(combat, source):
        return pause_return(cursor, continuation['phase'], continuation['step'],
            continuation['opportunity_index'], continuation['ready_trigger_index'])
    for index in range(cursor, len(plan['path'])):
        actor = refresh_movement_actor(session, actor)
        from services.combat_banishment_service import is_banished
        if is_banished(actor):
            from services.combat_banishment_return_ready_spell_service import finish_absent_ready_returns
            result['ready_action_results'] = await finish_absent_ready_returns(db, session, combat,
                str(movement_value(actor, 'id', None)), source.get('depth', 0), result['ready_action_results'])
            result['stop_reason'] = 'banished'
            positions = dict(combat.entity_positions or {})
            positions.pop(str(movement_value(actor, 'id', None)), None)
            from services.mending_contact_events_service import forget_displaced_contacts
            forget_displaced_contacts(session, combat.entity_positions, positions)
            combat.entity_positions = positions
            flag_modified(combat, 'entity_positions')
            break
        point = plan['path'][index]
        resuming = continuation if index == cursor else None
        resume_entered = resuming and resuming['phase'] in {'ready', 'hazard'}
        if resume_entered:
            step = deepcopy(resuming['step'])
        else:
            positions = deepcopy(combat.entity_positions or {})
            if positions.get(str(movement_value(actor, 'id', None))) != result['to']:
                result['stop_reason'] = 'displaced'
                break
            if not can_take_reaction(actor) or int(movement_value(actor, 'hp_current', 0) or 0) <= 0:
                result['stop_reason'] = 'incapacitated'
                break
            context = await _context(db, session, combat, actor, positions, speed_fraction)
            try:
                cost, after, drag = _step(session, combat, actor, context, positions, point,
                    final=index == len(plan['path']) - 1, crawling='prone' in normalize_conditions(movement_value(actor, 'conditions', []) or []))
            except HTTPException as exc:
                result.update(stop_reason='route_changed', stop_detail=exc.detail)
                break
            if result['cost_ft'] + cost > min(plan['budget_ft'], context['budget']):
                result['stop_reason'] = 'speed_reduced'
                break
            old = positions[str(movement_value(actor, 'id', None))]
            step = {'old': deepcopy(old), 'point': deepcopy(point)}
            enemy_ids = list(context['opponents'])
            order = [str(entry['character_id']) for entry in combat.turn_order or []]
            enemy_ids.sort(key=lambda key: order.index(key) if key in order else len(order))
            first_enemy = resuming.get('opportunity_index', 0) if resuming else 0
            for enemy_index in range(first_enemy, len(enemy_ids)):
                enemy_id = enemy_ids[enemy_index]
                enemy = context['opponents'][enemy_id]
                origin = positions.get(enemy_id)
                if enemy_id == str(protected_target_id) or not origin or plane_of(enemy, session) != plane_of(actor, session):
                    continue
                if not can_see_fear_source(enemy, actor, origin, old, combat.grid_data or {}) or sight_blocked(combat.grid_data or {}, origin, old):
                    continue
                moving_state = dict(get_turn_state(combat, movement_value(actor, 'id', None)))
                if not _own_turn(combat, actor):
                    moving_state.pop('mobile_opportunity_safe_targets', None)
                    moving_state.pop('disengaged', None)
                if _own_turn(combat, actor) and moving_state.get('disengaged') and not _has_sentinel(enemy):
                    continue
                attacks = await resolve_opportunity_attacks(db, session, combat, str(movement_value(actor, 'id', None)), old, point, positions,
                    excluded_actor_ids=[key for key in enemy_ids if key != enemy_id], moving_turn_state_override=moving_state,
                    allow_incoming_reactions=bool(source), movement_depth=(source or {}).get('depth', 0))
                actor = refresh_movement_actor(session, actor)
                for attack in attacks:
                    if attack.get('log'):
                        db.add(attack['log'])
                    result['opportunity_results'].append({**{k: v for k, v in attack.items() if k not in {'log', 'reaction_prompt'}}, 'attacker_id': enemy_id})
                    if source and attack.get('reaction_prompt'):
                        return _pause_reaction_move(combat, actor, source=source, plan=plan, result=result,
                            cursor=index, phase='opportunity', step=step, opportunity_index=enemy_index, trigger_index=0,
                            evasive=evasive, protected_target_id=protected_target_id, speed_fraction=speed_fraction,
                            prompt=attack['reaction_prompt'])
                if reaction_return_due(combat, source):
                    return pause_return(index, 'opportunity', step, enemy_index)
                stop = next(((entry.get('result') or {}).get('movement_stop') for entry in result['opportunity_results']
                    if (entry.get('result') or {}).get('movement_stop')), None)
                if stop:
                    result['stop_reason'] = 'sentinel' if stop.get('type') == 'sentinel' else stop.get('reason', 'interrupted')
                    if stop.get('type') == 'sentinel':
                        stopped = get_turn_state(combat, movement_value(actor, 'id', None))
                        stopped['sentinel_stop_turn_token'] = turn_token(combat)
                        save_turn_state(combat, movement_value(actor, 'id', None), stopped)
                if not can_take_reaction(actor) or int(movement_value(actor, 'hp_current', 0) or 0) <= 0:
                    result['stop_reason'] = 'incapacitated'
                if result['stop_reason']:
                    break
            clear_unavailable_movement_attacks(db, session, combat, movement_value(actor, 'id', None), source='opportunity')
            # The attacker may have died to retaliation while the child save
            # was open. Its already resolved Sentinel hit still stops movement.
            stop = next(((entry.get('result') or {}).get('movement_stop') for entry in result['opportunity_results']
                if (entry.get('result') or {}).get('movement_stop')), None)
            if not result['stop_reason'] and stop:
                result['stop_reason'] = 'sentinel' if stop.get('type') == 'sentinel' else stop.get('reason', 'interrupted')
                if stop.get('type') == 'sentinel':
                    stopped = get_turn_state(combat, movement_value(actor, 'id', None))
                    stopped['sentinel_stop_turn_token'] = turn_token(combat)
                    save_turn_state(combat, movement_value(actor, 'id', None), stopped)
            if result['stop_reason']:
                break
            # Re-read after the opportunity choices; never restore old positions
            # or spend a step that the current speed/grapple state no longer allows.
            if (combat.entity_positions or {}).get(str(movement_value(actor, 'id', None))) != old:
                result['stop_reason'] = 'displaced'
                break
            context = await _context(db, session, combat, actor, combat.entity_positions, speed_fraction)
            try:
                cost, after, drag = _step(session, combat, actor, context, combat.entity_positions, point,
                    final=index == len(plan['path']) - 1, crawling='prone' in normalize_conditions(movement_value(actor, 'conditions', []) or []))
            except HTTPException as exc:
                result.update(stop_reason='route_changed', stop_detail=exc.detail)
                break
            if result['cost_ft'] + cost > min(plan['budget_ft'], context['budget']):
                result['stop_reason'] = 'speed_reduced'
                break
            from services.mending_contact_walk_service import walk_contacts
            walk_contacts(session, actor_id=str(movement_value(actor, 'id', None)),
                before=combat.entity_positions, after=after, grid=combat.grid_data or {}, path=[point])
            combat.entity_positions = after
            flag_modified(combat, 'entity_positions')
            result['path'].append(dict(point))
            reached = deepcopy(after[owner_id])
            result.update(to=reached, distance_ft=len(result['path']) * 5, cost_ft=result['cost_ft'] + cost)
            if paid_drag:
                step['grapple_targets'] = [row['target_id'] for row in (drag or {}).get('targets', [])
                    if row.get('applied') and not row.get('rescue')]
            step['triggers'] = [{'target_id': owner_id, 'from': old, 'to': reached},
                *[{'target_id': t['target_id'], 'from': t['from'], 'to': t['to']}
                    for t in (drag or {}).get('targets', []) if t.get('applied')]]
            from services.exploration_illusion_service import mark_combat_image_contacts
            mark_combat_image_contacts(session, combat, step['triggers'])
        trigger_index = resuming['ready_trigger_index'] if resume_entered else 0
        for participant in range(trigger_index, len(step['triggers'])):
            trigger = step['triggers'][participant]
            identity, before, destination = trigger['target_id'], trigger['from'], trigger['to']
            displaced = (combat.entity_positions or {}).get(identity) != destination
            fresh_hazard = not displaced and not (resume_entered and participant == trigger_index)
            paid_step = {'source': source, 'plan': plan, 'cursor': index, 'step': step, 'result': result,
                'ready_trigger_index': participant} if paid_drag and step.get('grapple_targets') else None
            fall = await reaction_move_group_fall(db, session=session, combat=combat, step=step,
                participant=participant, owner_id=owner_id, depth=movement_depth,
                allow_new=fresh_hazard and bool(authored_drop_at(combat, destination)), movement=paid_step) if source else None
            if fresh_hazard or fall is not None:
                fall_event = None
                if source:
                    from services.combat_reaction_hazard_service import reaction_hazard_with_choice
                    if fall is None and authored_drop_at(combat, destination):
                        fall = await start_reaction_move_fall(db, session=session, combat=combat,
                            entity_id=identity, position=destination, owner_id=owner_id,
                            depth=movement_depth, participant=participant, movement=paid_step)
                    if fall is None:
                        hazard, prompt = await reaction_hazard_with_choice(db, session=session, combat=combat,
                            entity_id=identity, position=destination, owner_id=owner_id,
                            depth=movement_depth, participant=participant, cursor=index,
                            enemy_hazard_parent=active_maneuver and identity != owner_id)
                    else:
                        hazard, prompt, fall_event = fall
                        step['fall_stops_route'] = True
                        current = (combat.entity_positions or {}).get(identity)
                        if current is None:
                            displaced = True
                        else:
                            destination = trigger['to'] = deepcopy(current)
                            if identity == owner_id:
                                result['to'] = deepcopy(current)
                    actor = refresh_movement_actor(session, actor)
                    if prompt:
                        return _pause_reaction_move(combat, actor, source=source, plan=plan, result=result,
                            cursor=index, phase='hazard', step=step, opportunity_index=0, trigger_index=participant,
                            evasive=evasive, protected_target_id=protected_target_id, speed_fraction=speed_fraction,
                            prompt=prompt, fall_event=fall_event)
                else:
                    enemies = list((session.game_state or {}).get('enemies') or [])
                    hazard = await _hazard_damage(db, session, combat, enemies, identity, destination)
                if hazard:
                    result['hazards'].append({**hazard,
                        'trigger': FALL_TRIGGER if fall_event else 'reaction_movement', 'target_id': identity})
                if reaction_return_due(combat, source):
                    return pause_return(index, 'hazard', step, trigger_index=participant)
            # The dragged creature triggers Ready. The reaction mover still owns the route.
            dragging = active_maneuver and identity != owner_id
            provisional = None
            if dragging and not displaced and not movement_frame(combat, owner_id, movement_depth):
                from services.combat_grapple_rules_service import grapple_sources
                dragged_enemy = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                    if str(enemy.get('id')) == identity and owner_id in grapple_sources(enemy.get('condition_durations'))), None)
                matches = matching_ready_action_actor_ids_for_movement(combat, moving_id=identity,
                    old_pos=before, new_pos=destination) if dragged_enemy else ()
                held_spells = (get_turn_state(combat, actor_id).get('ready_action') or {} for actor_id in matches)
                if any(shield_ready_spell(held) or held_ordinary_ready_area(held) for held in held_spells):
                    # Make this paid step available inside the original automatic release transaction.
                    provisional = _reaction_move_frame(combat, actor, source=source, plan=plan, result=result,
                        cursor=index, phase='ready', step=step, opportunity_index=0, trigger_index=participant,
                        evasive=evasive, protected_target_id=protected_target_id, speed_fraction=speed_fraction)
                    save_movement_frame(combat, owner_id, provisional)
            scope = resuming_ready_movement(session, combat, owner_id, movement_depth) if dragging else nullcontext()
            try:
                with scope:
                    ready = await resolve_ready_actions_for_movement(db=db, session=session, combat=combat,
                        moving_id=identity, old_pos=before, new_pos=destination, combat_service=CombatService(),
                        released_only=displaced,
                        has_ally_adjacent_to=_has_ally_adjacent_to, resolve_opportunity_attacks=resolve_opportunity_attacks,
                        allow_incoming_reactions=bool(source), movement_owner_id=owner_id, movement_depth=movement_depth)
            finally:
                if provisional and movement_frame(combat, owner_id, movement_depth) == provisional:
                    take_movement_frame(combat, owner_id, movement_depth)
            actor = refresh_movement_actor(session, actor)
            prompt = next((entry['reaction_prompt'] for entry in ready if entry.get('reaction_prompt')), None)
            if dragging:
                for entry in ready:
                    strip_nested_ready_prompts(entry)
            elif (prompt or {}).get(FLAG):
                for entry in ready:
                    if entry.get('reaction_prompt') is prompt:
                        entry.pop('reaction_prompt')
                        break
            result['ready_action_results'].extend(ready)
            clear_unavailable_movement_attacks(db, session, combat, movement_value(actor, 'id', None), source='ready')
            if source and prompt:
                return _pause_reaction_move(combat, actor, source=source, plan=plan, result=result,
                    cursor=index, phase='ready', step=step, opportunity_index=0, trigger_index=participant,
                    evasive=evasive, protected_target_id=protected_target_id, speed_fraction=speed_fraction, prompt=prompt)
            if reaction_return_due(combat, source):
                return pause_return(index, 'ready', step, trigger_index=participant)
        current_enemies = list((session.game_state or {}).get('enemies') or [])
        released = await _release_separated_grapples(db, session, combat, current_enemies,
            owner_id, include_altitude=bool(step.get('fall_stops_route')))
        result['target_results'].extend(released)
        if released:
            if step.get('fall_stops_route'):
                by_target = {entry['target_id']: entry for entry in released}
                for hazard in result['hazards']:
                    if hazard.get('trigger') == FALL_TRIGGER and hazard['target_id'] in by_target:
                        conditions = by_target[hazard['target_id']]['conditions']
                        hazard['conditions'] = deepcopy(conditions)
                        if hazard.get('target_state'):
                            hazard['target_state']['conditions'] = deepcopy(conditions)
            session.game_state = {**session.game_state, 'enemies': current_enemies}
            flag_modified(session, 'game_state')
        actor = refresh_movement_actor(session, actor)
        if (combat.entity_positions or {}).get(owner_id) != step['triggers'][0]['to']:
            from services.combat_banishment_service import is_banished
            result['stop_reason'] = 'banished' if is_banished(actor) else 'displaced'
            break
        if not can_take_reaction(actor) or int(movement_value(actor, 'hp_current', 0) or 0) <= 0:
            result['stop_reason'] = 'incapacitated'
            break
        if step.get('fall_stops_route'):
            result['stop_reason'] = 'fall'
            break
    stop_evasive(movement_value(actor, 'id', None))
    if evasive:
        result['evasive_footwork'] = {**evasive, 'ended': True}
    result['to'] = deepcopy((combat.entity_positions or {}).get(str(movement_value(actor, 'id', None))))
    actor = refresh_movement_actor(session, actor)
    result['actor_state'] = {**movement_actor_state(actor), 'position': result['to']}
    result['turn_state'] = deepcopy(get_turn_state(combat, movement_value(actor, 'id', None)))
    if source:
        result.update(pending_movement=False, reaction_prompt=None)
    return result
