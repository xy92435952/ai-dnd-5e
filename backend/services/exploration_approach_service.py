"""Deterministic planar walking, one shared six-second interval per command.

Current private geometry is authoritative; paths, actor speed and clock come
from the server. Continuing casting spends the actor's action alongside movement.
"""
from collections import Counter
from copy import deepcopy
from heapq import heappop, heappush

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from schemas.exploration_approach import ApproachTarget
from schemas.physical_damage import TouchPosition
from schemas.physical_space import AuthoredPhysicalSpace
from services.banishment_world_service import AWAY, present_in_scene
from services.character_roster import CharacterRoster
from services.combat_grapple_rules_service import entity_size, grapple_sources
from services.combat_held_item_service import _reachable
from services.combat_movement_rules_service import (MovementRuleError, remove_condition_alias,
    validate_frightened_movement, _frightened_source_positions)
from services.combat_turn_limits_service import _character_base_speed
from services.dnd_rules import normalize_conditions
from services.dnd_character_rules import normalize_condition, get_exhaustion_level, has_speed_zero_condition
from services.exploration_ground_item_service import visible_exploration_ground
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id


def unavailable():
    raise HTTPException(409, '缺少当前场景的可靠站位，暂时不能自动靠近；请先处理场景位置。')


def _present(entity, session):
    return (not (entity.physical_part and (entity.physical_part.item_id or entity.physical_part.joined))
        and entity.location_id == current_location_id(session)
        and entity.state.get('current_plane', plane_of(None, session)) == plane_of(None, session)
        and entity.state.get('present') is not False and entity.state.get('departed') is not True
        and entity.state.get('banishment_status') not in AWAY)


def _visible(entity, actor):
    return (entity.visibility.scope == 'party' or entity.visibility.scope == 'characters'
        and str(actor.id) in entity.visibility.character_ids) and not (
        entity.state.get('hidden') is True or entity.state.get('invisible') is True
        or entity.state.get('visible') is False or entity.state.get('inaccessible') is True)


def _touch(grid, point, target):
    return abs(point['z'] - target['z']) <= 5 and _reachable(grid, point, target)


def _guard(session):
    from services.adjudication_service import assert_no_pending_adjudication
    from services.combat_boss_command_service import assert_no_pending_boss_window
    if session.combat_active:
        raise HTTPException(409, '战斗中请使用战场移动。')
    assert_no_pending_adjudication(session)
    assert_no_pending_boss_window(session)
    if any(row.phase == 'ready' or row.counter_window for row in read_gameplay_state(session).adjudication.long_castings.values()):
        raise HTTPException(409, '请先结算已完成计时的法术或反应，再推进时间。')


async def _context(db, session, actor, mode, *, check_pending=True):
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    if scene is None or (scene.scene, scene.location_id, scene.plane) != (
            session.current_scene, current_location_id(session), plane_of(actor, session)):
        unavailable()
    if not present_in_scene(actor, session) or str(actor.session_id) != str(session.id):
        unavailable()
    start = scene.positions.get(str(actor.id))
    if start is None or scene.width is None or scene.height is None:
        unavailable()
    try:
        AuthoredPhysicalSpace(width=scene.width, height=scene.height, plane=scene.plane,
            party_start=[start], grid_data=scene.grid_data)
    except ValidationError:
        unavailable()
    if any(p.x >= scene.width or p.y >= scene.height for p in scene.positions.values()):
        unavailable()
    party = await CharacterRoster(db, session).party()
    positions = {key: value.model_dump() for key, value in scene.positions.items()}
    start = start.model_dump()
    if str(actor.id) not in {str(member.id) for member in party}:
        unavailable()
    if {str(member.id) for member in party}.intersection(state.world.entities):
        unavailable()
    # Keep feet until spending movement: rounding to grid cells first would
    # undercharge standing up at an exhausted or otherwise odd speed.
    speed_feet = _character_base_speed(actor)
    if get_exhaustion_level(actor) >= 2:
        speed_feet //= 2
    # Incapacitated alone forbids actions/reactions, not ordinary movement.
    # Stunned/paralyzed/unconscious and explicit speed-zero conditions remain.
    mobility = {'conditions': [condition for condition in (actor.conditions or [])
        if normalize_condition(condition) != 'incapacitated'], 'condition_durations': actor.condition_durations or {}}
    if has_speed_zero_condition(mobility):
        speed_feet = 0
    speed = max(0, speed_feet) / 5
    conditions = set(normalize_conditions(actor.conditions or []))
    stands = 'prone' in conditions and mode == 'walk'
    stand_cost = speed / 2 if stands else 0
    crawl = mode == 'crawl'
    reason = None
    try:
        if check_pending:
            _guard(session)
    except HTTPException as exc:
        reason = str(exc.detail)
    if speed <= 0 or actor.hp_current <= 0:
        reason = reason or '当前速度为零或已倒下，无法靠近。'
    if stands:
        from services.combat_control_rules_service import control_prevents_standing

        if control_prevents_standing(actor.conditions, actor.condition_durations):
            reason = reason or '当前效果阻止起身，请改用匍匐移动。'
    if 'confused' in conditions or 'confusion' in conditions:
        reason = reason or '请先处理困惑状态下的行动。'
    carried = bool((actor.class_resources or {}).get('rescue_target'))
    held_durations = [member.condition_durations or {} for member in party]
    held_durations.extend(enemy.get('condition_durations') or {} for enemy in (session.game_state or {}).get('enemies', []))
    held_durations.extend(entity.state.get('condition_durations') or {} for entity in state.world.entities.values())
    if carried or any(str(actor.id) in grapple_sources(value) for value in held_durations):
        reason = reason or '正在搬运或拖拽其他角色，请先处理其位置后再自动靠近。'
    durations = actor.condition_durations or {}
    if 'frightened' in conditions:
        from services.combat_fear_service import fear_source_entries
        entries = fear_source_entries(durations)
        # Unknown legacy fear positions cannot be interpreted as unrestricted.
        try:
            sources = _frightened_source_positions(durations, positions)
        except (TypeError, AttributeError):
            sources = []
        if not entries or not sources:
            reason = reason or '恐惧来源位置尚未确认，无法自动规划靠近路线。'
        for source in sources:
            try:
                TouchPosition.model_validate({key: value for key, value in source.items() if key in {'x', 'y', 'z'}})
            except (ValidationError, AttributeError):
                reason = reason or '恐惧来源位置尚未确认，无法自动规划靠近路线。'
        for entry in entries:
            if isinstance(entry, dict):
                ids = entry.get('source_ids') or entry.get('sourceIds') or [entry.get('source_id') or entry.get('sourceId')]
                if not isinstance(ids, list): ids = [ids]
                fixed = entry.get('source_position') or entry.get('sourcePosition')
                if any(identity is not None and str(identity) not in positions for identity in ids) and not fixed:
                    reason = reason or '恐惧来源位置尚未确认，无法自动规划靠近路线。'
            elif isinstance(entry, str) and entry not in positions:
                reason = reason or '恐惧来源位置尚未确认，无法自动规划靠近路线。'
    sleepers = _sleepers(session, party, scene)
    targets, occupied = [], {}
    for member in party:
        identity = str(member.id)
        if identity == str(actor.id) or identity not in positions or not present_in_scene(member, session):
            continue
        point = positions[identity]
        if abs(point['z'] - start['z']) < 5:
            occupied.setdefault((point['x'], point['y']), []).append(True)
        if not {'hidden', 'invisible'}.intersection(normalize_conditions(member.conditions or [])):
            targets.append((ApproachTarget(kind='character', id=identity), member.name, point))
    for entity in state.world.entities.values():
        if entity.id not in positions or entity.kind not in {'object', 'npc'} or not _present(entity, session):
            continue
        point = positions[entity.id]
        if entity.kind == 'npc' and abs(point['z'] - start['z']) < 5:
            size = entity_size({'size': entity.state.get('size')})
            passable = entity.state.get('hostile') is False or abs(size - entity_size(actor)) >= 2
            occupied.setdefault((point['x'], point['y']), []).append(passable)
            if entity.state.get('hostile') is True and ('world', entity.id) not in sleepers:
                reason = reason or '当前场景需要先完成遭遇裁定，再处理移动与反应。'
        if _visible(entity, actor):
            targets.append((ApproachTarget(kind='world', id=entity.id), entity.name, point))
    ground = visible_exploration_ground(session, actor, scene, start)
    for identity, (entry, point) in ground.items():
        targets.append((ApproachTarget(kind='ground', id=identity), entry['item']['name'], point))
    distances, previous = {(start['x'], start['y']): 0}, {}
    queue = [(0, start['x'], start['y'])]
    grid = scene.grid_data
    def wall(x, y):
        return grid.get(f'{x}_{y}') in {'wall', 'total_cover'}
    while queue and not reason:
        cost, x, y = heappop(queue)
        if cost != distances[(x, y)]: continue
        for dx, dy in ((-1, 0), (0, -1), (0, 1), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            nx, ny = x + dx, y + dy
            if not (0 <= nx < scene.width and 0 <= ny < scene.height) or wall(nx, ny): continue
            if dx and dy and (wall(x, ny) or wall(nx, y)): continue
            if (nx, ny) in occupied and not all(occupied[(nx, ny)]): continue
            try:
                validate_frightened_movement(actor.conditions, durations, {'x': x, 'y': y}, {'x': nx, 'y': ny}, positions)
            except MovementRuleError:
                continue
            extra = int(bool(occupied.get((nx, ny))) or grid.get(f'{nx}_{ny}') == 'difficult')
            new_cost = cost + 1 + extra + int(crawl)
            if new_cost < distances.get((nx, ny), float('inf')):
                distances[(nx, ny)], previous[(nx, ny)] = new_cost, (x, y)
                heappush(queue, (new_cost, nx, ny))
    return {'scene': scene, 'start': start, 'targets': targets, 'party': party, 'ground': ground, 'sleepers': sleepers,
        'occupied': occupied, 'speed': speed,
        'stand_cost': stand_cost, 'stands': stands, 'crawl': crawl, 'reason': reason,
        'distances': distances, 'previous': previous, 'continuing': any(row.caster_id == str(actor.id)
            and row.phase == 'casting' and row.schedule for row in state.adjudication.long_castings.values())}


def _plan(context, target):
    match = next((row for row in context['targets'] if row[0] == target), None)
    if match is None:
        raise HTTPException(409, '目标当前不可接近，请刷新场景。')
    target, name, destination = match
    scene, start = context['scene'], context['start']
    close = _touch(scene.grid_data, start, destination)
    result = {'target': target, 'name': name, 'within_touch': close, 'reaches_this_step': close,
        'distance_feet': 0 if close else None, 'movement_cost_feet': 0 if close else None,
        'blocked_reason': context['reason'], '_path': [], '_end': start}
    if close or result['blocked_reason']:
        return result
    options = []
    for (x, y), cost in context['distances'].items():
        if (x, y) in context['occupied'] or not _touch(scene.grid_data, {'x': x, 'y': y, 'z': start['z']}, destination):
            continue
        options.append((cost, x, y))
    if not options:
        result['blocked_reason'] = '当前没有可行的平面路线；请检查障碍、恐惧或目标高度。'
        return result
    _, x, y = min(options)
    path = []
    while (x, y) != (start['x'], start['y']):
        path.append((x, y))
        x, y = context['previous'][(x, y)]
    path.reverse()
    affordable = [index for index, point in enumerate(path) if point not in context['occupied']
        and context['distances'][point] + context['stand_cost'] <= context['speed']]
    if not affordable:
        if context['stands'] and context['stand_cost'] > 0:
            result.update(distance_feet=0, movement_cost_feet=context['stand_cost'] * 5)
            return result
        result['blocked_reason'] = '这一时段的速度不足以到达可停步位置。'
        return result
    traversed = path[:max(affordable) + 1]
    end = traversed[-1]
    result.update(distance_feet=len(traversed) * 5,
        movement_cost_feet=(context['distances'][end] + context['stand_cost']) * 5,
        reaches_this_step=len(traversed) == len(path), _path=traversed,
        _end={'x': end[0], 'y': end[1], 'z': start['z']})
    return result


async def approach_view(db, session, actor, *, mode='walk', offset=0, limit=50):
    result = {'character_id': str(actor.id), 'session_revision': int(session.session_revision or 0),
        'world_tick': world_tick(session), 'available': False, 'mode': mode, 'speed_feet': 0,
        'stands_up': False, 'continuing_cast': False, 'disabled_reason': None, 'targets': [], 'next_offset': None}
    try:
        context = await _context(db, session, actor, mode)
    except HTTPException as exc:
        result['disabled_reason'] = str(exc.detail)
        return result
    candidates = sorted(context['targets'], key=lambda row: (row[1], row[0].kind, row[0].id))
    result.update(available=not session.combat_active, speed_feet=context['speed'] * 5,
        stands_up=context['stands'], continuing_cast=bool(context['continuing']), disabled_reason=context['reason'],
        targets=[{key: value for key, value in _plan(context, row[0]).items() if not key.startswith('_')}
            for row in candidates[offset:offset + limit]],
        next_offset=offset + limit if len(candidates) > offset + limit else None)
    from services.mending_part_service import pickup_error
    sleepers = context['sleepers']
    wake_reason = _wake_guard_error(session, actor) if sleepers else None
    for candidate in result['targets']:
        target = candidate['target']
        entity = read_gameplay_state(session).world.entities.get(target.id) if target.kind == 'world' else None
        if (target.kind, target.id) in sleepers:
            candidate['is_magically_asleep'] = True
            candidate['wake_disabled_reason'] = wake_reason or (
                None if candidate['within_touch'] else '先靠近目标，再花一个动作接触唤醒。')
        if target.kind == 'ground':
            candidate['collect_disabled_reason'] = (_ground_pickup_error(session, actor,
                context['ground'][target.id][0], context['party']) if candidate['within_touch']
                else '先靠近地面物品，再拾取。')
        if entity and entity.physical_part and not (entity.physical_part.item_id or entity.physical_part.joined):
            candidate['is_loose_part'] = True
            candidate['collect_disabled_reason'] = (await pickup_error(db, session, actor, target.id)
                if candidate['within_touch'] else '先靠近这块部件，再将它收进背包。')
    return result


async def execute_approach(db, session, actor, request, *, user_id):
    from api.deps import assert_can_act
    from services.combat_command_service import combat_receipt, replay_combat_response, remember_combat_response
    from services.state_revision_service import advance_revisions
    key = f'exploration-approach:{request.request_id}'
    payload = request.model_dump(exclude={'operation'} if request.operation == 'approach' else set())

    async def save_result(result):
        stamp = await advance_revisions(db, session, session_changed=True, combat_changed=False)
        result['session_revision'] = stamp.session_revision
        remember_combat_response(session, key=key, combat_id='exploration', actor_id=str(actor.id),
            payload=payload, response=result)
        return result

    old = combat_receipt(session, key)
    if old is not None:
        await assert_can_act(session, user_id, old.actor_character_id, db, require_current_turn=False, allow_incapacitated=True)
        return replay_combat_response(old, payload)
    if request.expected_world_tick != world_tick(session) or request.expected_session_revision != int(session.session_revision or 0):
        raise HTTPException(409, '场景或时间已变化，请刷新后重新选择；本次没有移动。')
    if request.operation in {'wake', 'collect_ground'}:
        execute = _execute_wake if request.operation == 'wake' else _execute_ground_pickup
        return await save_result(await execute(db, session, actor, request, key))
    if request.operation == 'collect_part':
        from services.mending_part_service import collect_part
        result = await collect_part(db, session, actor, request, key)
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=result['narration'],
            visibility={'scope':'characters','character_ids':[str(actor.id)]},
            dice_result={'type':'physical_part_pickup','request_id':request.request_id,'actor_id':str(actor.id)}))
        return await save_result(result)
    context = await _context(db, session, actor, request.mode)
    plan = _plan(context, request.target)
    if plan['blocked_reason']:
        raise HTTPException(409, plan['blocked_reason'])
    result = {'request_id': request.request_id, 'status': 'already_close', 'target_name': plan['name'],
        'reached': plan['within_touch'], 'distance_feet': 0, 'movement_cost_feet': 0, 'elapsed_seconds': 0,
        'narration': f'已经可以触及{plan["name"]}，没有推进时间。'}
    if not plan['within_touch']:
        from services.exploration_interval_service import advance_exploration_interval
        before = context['scene'].model_dump()
        original_ground = deepcopy(context['ground'].get(request.target.id)) if request.target.kind == 'ground' else None
        def still_valid():
            current = read_gameplay_state(session).world
            valid = bool(current.physical_scene and current.physical_scene.model_dump() == before
                and present_in_scene(actor, session))
            if request.target.kind == 'world':
                target = current.entities.get(request.target.id)
                valid = valid and target is not None and _present(target, session) and _visible(target, actor)
            if valid and original_ground is not None:
                live_ground = visible_exploration_ground(session, actor, current.physical_scene, context['start'])
                valid = live_ground.get(request.target.id) == original_ground
            return valid
        timing = await advance_exploration_interval(db, session, key, interval_valid=still_valid,
            defer_disguise_observation=True)
        result['elapsed_seconds'] = timing['elapsed_rounds'] * 6
        state = read_gameplay_state(session)
        scene = state.world.physical_scene
        valid = bool(timing['elapsed_rounds'] and not timing['interrupted'] and still_valid())
        if valid:
            # Time can change speed, conditions, creatures or target presence.
            # A cast becoming ready at this boundary is allowed; other changes
            # must never execute a route computed from an obsolete snapshot.
            try:
                updated = await _context(db, session, actor, request.mode, check_pending=False)
                latest = _plan(updated, request.target)
                valid = not latest['blocked_reason'] and all(latest[key] == plan[key]
                    for key in ('_path', '_end', 'movement_cost_feet', 'reaches_this_step'))
            except HTTPException:
                valid = False
        if valid:
            scene.positions[str(actor.id)] = TouchPosition.model_validate(plan['_end'])
            from services.exploration_illusion_service import discern_traversed_images
            from services.mending_contact_walk_service import walk_contacts
            saw_through_image = discern_traversed_images(session, state, str(actor.id), context['start'], plan['_path'])
            walk_contacts(session, actor_id=str(actor.id), before=before['positions'],
                after={key: point.model_dump() for key, point in scene.positions.items()}, grid=scene.grid_data,
                path=[{'x': x, 'y': y, 'z': context['start']['z']} for x, y in plan['_path']], state=state)
            if context['stands']:
                actor.conditions = remove_condition_alias(actor.conditions, 'prone')
                actor.condition_durations = {key: value for key, value in (actor.condition_durations or {}).items()
                    if normalize_condition(key) != 'prone'}
                flag_modified(actor, 'conditions')
                flag_modified(actor, 'condition_durations')
            elif context['crawl'] and 'prone' not in normalize_conditions(actor.conditions or []):
                actor.conditions = [*(actor.conditions or []), 'prone']
                flag_modified(actor, 'conditions')
            result.update(status='moved', reached=plan['reaches_this_step'], distance_feet=plan['distance_feet'],
                movement_cost_feet=plan['movement_cost_feet'], narration=(f'向{plan["name"]}靠近了{plan["distance_feet"]}尺，'
                    + ('现在可以触及。' if plan['reaches_this_step'] else '仍需继续靠近。')))
            if context['stands']:
                result['narration'] = '已经起身。' + result['narration']
            if saw_through_image:
                result['narration'] += '经过时碰到了没有实体的图像，你识破了幻象。'
        else:
            result.update(status='interrupted', reached=False, narration='途中场景已变化，本次靠近中断，已经过的时间保留。')
        if timing['elapsed_rounds']:
            from services.exploration_appearance_observer_service import observe_active_disguises
            await observe_active_disguises(db, session)
        visibility = {'scope': 'characters', 'character_ids': [str(actor.id)]}
        if valid and saw_through_image and session.is_multiplayer:
            visibility['visible_to_user_ids'] = [user_id]
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=result['narration'],
            visibility=visibility,
            dice_result={'type': 'exploration_approach', 'request_id': request.request_id, 'actor_id': str(actor.id)}))
    return await save_result(result)


def _sleepers(session, party, scene):
    from services.combat_sleep_wake_service import has_magical_sleep
    from services.dnd_character_rules import is_dead
    from services.world_entity_reconciliation import enemy_life_state

    targets = {('character', str(member.id)): member for member in party
        if has_magical_sleep(member) and 'unconscious' in (member.conditions or ()) and not is_dead(member)}
    from services.exploration_world_npc_service import npc_matches_scene, positioned_npc, world_npc_bindings
    groups = world_npc_bindings(session)
    world = read_gameplay_state(session).world
    counts = Counter(str(actor.get('id')) for actor in (session.game_state or {}).get('enemies') or [])
    counts.update(str(candidate.actor.get('id')) for group in groups.values() for candidate in group if candidate.offboard)
    for identity, candidates in groups.items():
        entity = world.entities.get(identity)
        if len(candidates) != 1 or entity is None or not positioned_npc(entity, scene):
            continue
        candidate, = candidates
        actor = candidate.actor
        conditions = set(normalize_conditions(actor.get('conditions') or []))
        if (counts[str(actor.get('id'))] == 1 and npc_matches_scene(candidate, entity, session)
                and has_magical_sleep(actor) and 'unconscious' in conditions
                and not conditions & {'hidden', 'invisible'} and enemy_life_state(actor) != 'dead'):
            targets['world', identity] = actor
    return targets


def _wake_guard_error(session, actor):
    from services.combat_action_rules_service import action_blocking_reasons

    try:
        _guard(session)
    except HTTPException as exc:
        return str(exc.detail)
    if action_blocking_reasons(actor):
        return '当前角色无法执行唤醒动作。'
    return None


async def _execute_wake(db, session, actor, request, key):
    from services.combat_sleep_wake_service import wake_sleeper
    from services.exploration_interval_service import advance_exploration_interval
    from services.long_casting_action_service import stop_casting_for_activity

    async def live_target():
        if reason := _wake_guard_error(session, actor):
            raise HTTPException(409, reason)
        context = await _context(db, session, actor, request.mode, check_pending=False)
        entry = next((row for row in context['targets'] if row[0] == request.target), None)
        target = context['sleepers'].get((request.target.kind, request.target.id))
        if entry is None or target is None:
            raise HTTPException(409, '当前没有可确认的魔法睡眠目标。')
        _, name, position = entry
        if not _touch(context['scene'].grid_data, context['start'], position):
            raise HTTPException(409, '唤醒需要触及同一位面 5 尺内的目标，且没有实体阻隔。')
        return name, target

    target_name, _ = await live_target()
    narration = None

    async def wake_at_interval_start():
        try:
            name, target = await live_target()
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            return False
        await stop_casting_for_activity(db, session, actor, activity='other_action')
        nonlocal narration
        narration, _ = wake_sleeper(actor, target, target_name=name)
        if isinstance(target, dict):
            flag_modified(session, 'game_state')
        return True

    timing = await advance_exploration_interval(db, session, key, on_interval_start=wake_at_interval_start)
    woke = bool(narration)
    if woke:
        db.add(GameLog(session_id=session.id, role='system', log_type='system', content=narration,
            visibility={'scope':'characters','character_ids':[str(actor.id)]},
            dice_result={'type':'exploration_wake','request_id':request.request_id,'actor_id':str(actor.id)}))
    return {'request_id': request.request_id, 'status': 'woken' if woke else 'interrupted',
        'target_name': target_name, 'reached': woke, 'distance_feet': 0, 'movement_cost_feet': 0,
        'elapsed_seconds': 6 * timing['elapsed_rounds'],
        'narration': narration or '唤醒前场景已经变化，本次未完成唤醒。'}



def _ground_pickup_error(session, actor, entry, party):
    from services.combat_held_item_service import prepare_exploration_ground_pickup

    others = [*party, *((session.game_state or {}).get('enemies') or [])]
    try:
        _guard(session)
        prepare_exploration_ground_pickup(session, actor, entry, others=others)
    except HTTPException as exc:
        return str(exc.detail)
    return None


async def _execute_ground_pickup(db, session, actor, request, key):
    from services.combat_held_item_service import take_exploration_ground_item
    from services.exploration_interval_service import advance_exploration_interval

    if request.target.kind != 'ground':
        raise HTTPException(409, '请选择当前场景的地面物品。')
    _guard(session)
    context = await _context(db, session, actor, request.mode, check_pending=False)
    selected = context['ground'].get(request.target.id)
    if not selected or not _touch(context['scene'].grid_data, context['start'], selected[1]):
        raise HTTPException(409, '须触及当前可见的地面物品，且没有实体阻隔。')
    original, point = deepcopy(selected)
    if error := _ground_pickup_error(session, actor, original, context['party']):
        raise HTTPException(409, error)

    taken = False
    async def pickup_at_interval_start():
        nonlocal taken
        try:
            _guard(session)
            current = await _context(db, session, actor, request.mode, check_pending=False)
            if (current['ground'].get(request.target.id) != (original, point)
                    or not _touch(current['scene'].grid_data, current['start'], point)):
                return False
            others = [*current['party'], *((session.game_state or {}).get('enemies') or [])]
            take_exploration_ground_item(session,actor,original,others=others)
        except HTTPException as exc:
            if exc.status_code not in {400,409}:
                raise
            return False
        taken = True
        return True

    timing = await advance_exploration_interval(db,session,key,on_interval_start=pickup_at_interval_start)
    name = original['item']['name']
    narration = f'{actor.name}拾起{name}。' if taken else '拾取前场景或物品已变化，本次未拾取。'
    if taken:
        db.add(GameLog(session_id=session.id, role='system',log_type='system',content=narration,
            visibility={'scope':'characters','character_ids':[str(actor.id)]},
            dice_result={'type':'ground_item_pickup','request_id':request.request_id,'actor_id':str(actor.id)}))
    return {'request_id':request.request_id,'status':'collected' if taken else 'interrupted','target_name':name,
        'reached':taken,'distance_feet':0,'movement_cost_feet':0,'elapsed_seconds':timing['elapsed_rounds']*6,
        'narration':narration}
