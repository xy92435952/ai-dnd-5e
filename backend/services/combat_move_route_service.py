"""One durable ordinary move, with ground reactions at each crossed square.

The existing executor owns each leg's attack/save continuation. This layer
retains the original request and completed legs, so child decisions never
replay terrain damage, movement costs or the paid Evasive Footwork die.
Level-ground long jumps also cross each projected square. Elevation and
fall damage require their own geometry; they are not inferred from distance.
"""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState, GameLog
from services.combat_movement_actor_service import load_movement_actor, movement_value, movement_occupants
from services.combat_movement_cost_service import build_movement_cost_breakdown, movement_blocked_cells
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


def _point(value, origin=None):
    height = value if 'z' in value else (origin or {})
    return {**{key: value[key] for key in ('x', 'y')},
        **({'z': height['z']} if 'z' in height else {})}


def _same_cell(first, second):
    return (first.get('x'), first.get('y')) == (second.get('x'), second.get('y'))


def _reached_route_point(actual, expected):
    # Older ground positions omit z. A real change in elevation still interrupts the route.
    return bool(actual and _same_cell(actual, expected) and actual.get('z', 0) == expected.get('z', 0))


async def held_ready_weapon_opening(db, combat, actor_id, frame, prompt):
    from services.battle_master_service import known_maneuvers
    from services.combat_ready_trigger_service import FRAME, held_ordinary_ready_area, shield_ready_spell

    holder = prompt.get('reactor_character_id')
    if (frame.get('kind') is not None or frame.get('phase') != 'ready'
            or prompt.get('trigger') != 'readied_attack' or prompt.get('target_id') != actor_id
            or prompt.get('movement_owner_id') != actor_id or not holder):
        return False
    trigger = get_turn_state(combat, holder).get(FRAME) or {}
    ready = (trigger.get('context') or {}).get('ready') or {}
    if (not trigger.get('pending_reaction_id') or trigger['pending_reaction_id'] != prompt.get('pending_reaction_id')
            or ready.get('action_type') != 'attack' or ready.get('target_id') != actor_id):
        return False
    if any(other_id != holder and note.get('target_id') == actor_id
            and (shield_ready_spell(note) or held_ordinary_ready_area(note))
            for other_id, state in (combat.turn_states or {}).items() if (note := state.get('ready_action'))):
        return True
    actor = await db.get(Character, holder)
    return bool(actor and 'pushing' in known_maneuvers(actor))


def held_ready_spell_trigger(combat, actor_id, prompt):
    if (prompt.get('trigger') != 'readied_spell' or prompt.get('target_id') != actor_id
            or prompt.get('movement_owner_id') != actor_id or not prompt.get('reactor_character_id')
            or not prompt.get('pending_reaction_id')):
        return False
    reactor = get_turn_state(combat, prompt['reactor_character_id'])
    held = reactor.get('ready_action') or {}
    if (held.get('action_type') != 'spell' or held.get('spell_target_id') or held.get('target_id') != actor_id
            or (reactor.get('pending_ready_trigger') or {}).get('pending_reaction_id') != prompt['pending_reaction_id']):
        return False
    spell = (held.get('single_cast_snapshot') or {}).get('spell') or {}
    if spell.get('name_en') == 'Fire Bolt':
        return True
    if not held.get('ready_declaration_origin'):
        return False
    from services.combat_ready_trigger_service import held_ordinary_ready_area, held_ordinary_ready_single_attack
    from services.combat_acid_splash_service import held_ready_acid_splash
    from services.combat_ready_spell_targets_service import is_magic_missile_ready
    if (held_ordinary_ready_single_attack(held) or held_ordinary_ready_area(held)
            or held_ready_acid_splash(held) or is_magic_missile_ready(held)):
        return True
    from services.combat_ray_spell_service import is_ray_spell
    from services.combat_spell_reference_service import saved_spell_name
    from services.spell_service import spell_service
    spell = spell_service.get(saved_spell_name(held)) or {}
    return is_ray_spell(spell) and spell.get('rules_version', '5e_2014') == '5e_2014'


async def _plan(db, session, combat, req, actor):
    from api.combat.movement import _get_grapple_drag_candidates, _grapple_drag_error_detail
    from services.combat_grapple_drag_service import build_grapple_drag_result, apply_grapple_drag_positions
    from services.combat_movement_rules_service import apply_stand_up_from_prone, MovementRuleError, validate_displacement_allowed, validate_frightened_movement
    from services.combat_turn_limits_service import refresh_form_turn_limits
    from services.combat_reaction_movement_service import _terrain_error
    from services.combat_grapple_rules_service import entity_size
    from services.weapon_bond_service import plane_of
    from services.combat_jump_service import plan_long_jump

    positions = deepcopy(combat.entity_positions or {})
    start = positions[req.entity_id]
    end = _point({'x': req.to_x, 'y': req.to_y}, start)
    grid = combat.grid_data or {}
    if not (0 <= req.to_x < 20 and 0 <= req.to_y < 12) or movement_blocked_cells(grid, start, end):
        raise HTTPException(400, '移动路线超出地图或被障碍阻挡。')
    ts = await refresh_form_turn_limits(db, session, combat, req.entity_id, get_turn_state(combat, req.entity_id))
    try:
        stand = apply_stand_up_from_prone(ts, movement_value(actor, 'conditions', []) or [],
            movement_value(actor, 'condition_durations', {}) or {},
            allow_laughter_crawl=start!=end and not req.jump_mode)
        validate_displacement_allowed(stand.conditions, max(abs(end['x'] - start['x']), abs(end['y'] - start['y'])), movement_value(actor, 'condition_durations', {}) or {})
    except MovementRuleError as exc:
        if str(exc) == 'hideous_laughter_blocks_standing':
            raise HTTPException(400, '塔莎狂笑术期间不能起身或跳跃，可以匍匐移动。') from exc
        raise HTTPException(400, '当前状态或移动力不足以完成移动及起身。') from exc
    targets = await _get_grapple_drag_candidates(db, session, req.entity_id, positions)
    drag = build_grapple_drag_result(actor_id=req.entity_id, actor_from=start, actor_to=end, positions=positions,
        targets=targets, grid_data=grid)
    if drag and not drag.get('applied'):
        raise HTTPException(400, _grapple_drag_error_detail(drag))
    from services.dnd_rules import normalize_conditions
    crawling = 'prone' in normalize_conditions(stand.conditions)
    plan = build_movement_cost_breakdown(grid, start, end, base_cost=drag.get('movement_cost') if drag else None,
        crawling=crawling,
        ignore_difficult_terrain=bool(ts.get('mobile_ignores_difficult_terrain')))
    if req.jump_mode:
        plan = plan_long_jump(actor, req.jump_mode, start, end, grid, positions,
            ignore_difficult=bool(ts.get('mobile_ignores_difficult_terrain')), dragging=bool(drag))
    jump = plan.get('jump')
    ground_count = (2 if req.jump_mode == 'running' else 0) if jump else len(plan['path'])
    context = await movement_occupants(db, session, combat, actor, positions)
    legs, old, occupied_extra = [], start, 0
    for index, cell in enumerate(plan['path'][:ground_count]):
        point = _point(cell, start)
        error = _terrain_error(grid, old, point)
        if error:
            raise HTTPException(400, error)
        try:
            validate_frightened_movement(stand.conditions, movement_value(actor, 'condition_durations', {}) or {}, old, point, positions)
        except MovementRuleError as exc:
            raise HTTPException(400, '恐惧状态下不能主动靠近恐惧来源。') from exc
        occupied = False
        for identity, other in positions.items():
            if identity == req.entity_id or not _same_cell(other, point):
                continue
            entity = context['entities'].get(str(identity))
            if entity is not None and plane_of(actor, session) != plane_of(entity, session):
                continue
            passable = entity is not None and (str(identity) in context['friends'] or abs(entity_size(actor) - entity_size(entity)) >= 2)
            if point == end or not passable:
                raise HTTPException(400, '不能在其他实体占据的格子停步，或穿过体型相近的敌人。')
            occupied = True
        cost = build_movement_cost_breakdown(grid, old, point, ignore_difficult_terrain=bool(ts.get('mobile_ignores_difficult_terrain')))
        if occupied and not cost['difficult_terrain_extra'] and not ts.get('mobile_ignores_difficult_terrain'):
            occupied_extra += 1
        legs.append({'to': point, 'pass_through': occupied, 'occupied_difficult': occupied})
        step_drag = build_grapple_drag_result(actor_id=req.entity_id, actor_from=old, actor_to=point,
            positions=positions, targets=targets, grid_data=grid)
        if step_drag and not step_drag.get('applied'):
            raise HTTPException(400, _grapple_drag_error_detail(step_drag))
        positions = {**apply_grapple_drag_positions(positions, step_drag), req.entity_id: point}
        old = point
    if jump:
        air_path = plan['path'][ground_count:]
        before = jump['takeoff']
        for index, cell in enumerate(air_path):
            point = _point(cell, start)
            legs.append({'to': point, 'air_step': {'index': index, 'last': index == len(air_path) - 1},
                'jump_breakdown': {**build_movement_cost_breakdown({}, before, point), 'jump': deepcopy(jump)}})
            before = point
    if plan['movement_cost'] + occupied_extra > stand.turn_state['movement_max'] - stand.turn_state['movement_used']:
        raise HTTPException(400, '完整路线的消耗超出剩余移动力。')
    return {'start': start, 'legs': legs, 'cursor': 0, 'completed': [], 'jump': jump, 'evasive': None,
        'crawling': crawling}


def _piece(response):
    keys = ('movement', 'opportunity_attacks', 'ready_action_results', 'hazard_result', 'hazard_results', 'grapple_drag')
    return deepcopy({key: response.get(key) for key in keys})


def _merge(response, route, req):
    pieces = [*route['completed'], _piece(response)]
    movements = [p['movement'] or {} for p in pieces]
    path = [cell for move in movements for cell in move.get('movement_path', [])]
    cost = sum(move.get('movement_cost', 0) for move in movements)
    stand_cost = sum(move.get('stand_up_cost', 0) for move in movements)
    difficult = [cell for move in movements for cell in move.get('difficult_terrain_cells', [])]
    last_movement = movements[-1]
    destination = _point({'x': response['x'], 'y': response['y']}, last_movement.get('position'))
    movement = {**last_movement, 'type': 'movement',
        'from': route['start'], 'to': destination,
        'attempted_to': {'x': req.to_x, 'y': req.to_y}, 'movement_path': path,
        'steps': len(path), 'distance_ft': len(path) * 5, 'movement_steps': len(path), 'movement_cost': cost,
        'stood_up': bool(stand_cost), 'stand_up_cost': stand_cost,
        'difficult_terrain_extra': sum(m.get('difficult_terrain_extra', 0) for m in movements),
        'difficult_terrain_cells': difficult,
        'ignores_difficult_terrain': any(m.get('ignores_difficult_terrain') for m in movements)}
    if route.get('evasive'):
        movement['evasive_footwork'] = {**route['evasive'], 'ended': not response.get('pending_movement')}
    if route.get('jump'):
        movement['jump'] = {**route['jump'], 'landed': False, **movement.get('jump', {})}
        jump = movement['jump']
        jump['distance_travelled_feet'] = max(0, len(path) * 5 - jump['approach_feet'])
        authored_fall = jump.get('landing_model') == 'authored_drop'
        jump['in_flight'] = jump['distance_travelled_feet'] > 0 and not (jump['landed'] or authored_fall)
        if (response.get('movement_stop') or {}).get('reason') == 'banished' and not jump.get('landed'):
            # Removal from this battlefield has no landing square or entry
            # hazard here, even if it interrupts a projected airborne step.
            jump.update(landed=False, in_flight=False, interrupted_by='banishment')
    hazards = [hazard for piece in pieces for hazard in (piece.get('hazard_results') or
        ([piece['hazard_result']] if piece.get('hazard_result') else []))]
    merged = {**response, 'movement': movement, 'dice_result': movement, 'special_action': movement,
        'movement_cost': cost, 'movement_steps': len(path), 'movement_path': path,
        'stood_up': bool(stand_cost), 'stand_up_cost': stand_cost,
        'difficult_terrain_cells': difficult, 'difficult_terrain_extra': movement['difficult_terrain_extra'],
        'ignores_difficult_terrain': movement['ignores_difficult_terrain'], 'hazard_results': hazards,
        'hazard_result': hazards[-1] if hazards else None,
        'opportunity_attacks': [attack for p in pieces for attack in p.get('opportunity_attacks') or []],
        'ready_action_results': [ready for p in pieces for ready in p.get('ready_action_results') or []]}
    drags = [p['grapple_drag'] for p in pieces if (p.get('grapple_drag') or {}).get('applied')]
    if drags:
        targets = {}
        for drag in drags:
            for target in drag.get('targets', []):
                previous = targets.get(target['target_id'], {})
                targets[target['target_id']] = {**target, 'from': previous.get('from', target['from']),
                    'steps': previous.get('steps', 0) + target.get('steps', 0),
                    'distance_ft': previous.get('distance_ft', 0) + target.get('distance_ft', 0)}
                if target.get('hazard_result') or previous.get('hazard_result'):
                    targets[target['target_id']]['hazard_result'] = target.get('hazard_result') or previous['hazard_result']
        merged['grapple_drag'] = {**drags[-1], 'targets': list(targets.values()),
            **{key: sum(drag.get(key, 0) for drag in drags) for key in ('movement_cost', 'steps', 'distance_ft')}}
        movement['grapple_drag'] = merged['grapple_drag']
    if not response.get('pending_movement'):
        merged['narration'] = f"移动{len(path) * 5}尺，消耗{cost}格移动力。"
        if movement.get('movement_stop'):
            merged['narration'] += ' 路线已中断，停在当前位置。'
        jump = movement.get('jump') or {}
        if jump.get('landing_model') == 'authored_drop':
            merged['narration'] += (' 跳远中断后进入落差。' if jump.get('interrupted') else ' 跳远后进入落差。')
        elif jump.get('landed'):
            merged['narration'] += (f" 跳远中断，实际前进{jump['distance_travelled_feet']}尺后在当前格落地。"
                if jump.get('interrupted') else f" 跳远{jump['jump_distance_feet']}尺。")
            if jump.get('landing_check'):
                check = jump['landing_check']
                merged['narration'] += f" 落地杂技{check['total']}对DC10，{'站稳' if check['success'] else '倒地'}。"
        elif jump and movement.get('movement_stop'):
            merged['narration'] += ' 起跳取消；未消耗空中段移动力。'
    return merged


async def execute_move_route(session_id, req, db, user_id, *, continuation, execute_segment, ai_controlled=False,
                             voluntary_command=False):
    from api.deps import get_session_or_404, assert_can_act
    from api.combat._shared import _assert_expected_turn_token
    from services.combat_death_save_service import turn_token
    from services.combat_action_rules_service import incapacitating_reasons
    from services.combat_control_rules_service import control_allows_movement
    from services.dnd_rules import normalize_conditions

    session = await get_session_or_404(session_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    actor = await load_movement_actor(db, session, req.entity_id)
    if ai_controlled:
        from api.combat._shared import _assert_ai_combat_driver
        from services.character_control_service import is_ai_controlled
        from api.deps import assert_session_access
        await assert_session_access(session, user_id, db)
        await _assert_ai_combat_driver(db, session, user_id)
        current = (combat.turn_order or [])[combat.current_turn_index or 0] if combat else {}
        if not actor or (not isinstance(actor, dict) and not is_ai_controlled(session, actor)) or str(current.get('character_id')) != str(movement_value(actor, 'id', None)):
            raise HTTPException(409, 'AI移动必须属于当前AI控制的实体。')
    start = (combat.entity_positions or {}).get(req.entity_id) if combat else None
    from services.combat_banishment_service import is_banished
    if continuation and is_banished(actor):
        if (continuation['request'] != req.model_dump() or continuation['turn_token'] != turn_token(combat)
                or (start is not None and start != continuation['origin'])):
            raise HTTPException(409, '待恢复移动的请求、位置或回合已经改变，请刷新。')
        from services.combat_move_absence_service import cancel_absent_move
        from services.combat_banishment_return_ready_spell_service import finish_absent_ready_returns
        continuation['ready_actions'] = await finish_absent_ready_returns(db, session, combat,
            req.entity_id, continuation.get('depth', 0), continuation.get('ready_actions') or [])
        response = cancel_absent_move(combat, req, actor, continuation, session=session)
        if continuation.get('route'):
            response = _merge(response, continuation['route'], req)
        response['narration'] = '移动者已离场，剩余路线取消；保留已经走过的距离及消耗。'
        return await _finish_route(db, session, combat, req, response)
    from services.combat_movement_frame_service import movement_origin_matches
    absent_resume = bool(continuation and continuation.get('banished_during_ready'))
    # Legacy paused frames retain their original coarse movement interpretation.
    # No-id callers have no durable root receipt and use the existing endpoint.
    if (not req.request_id or not actor or (not start and not absent_resume) or (continuation and not continuation.get('route'))
            or (not continuation and _same_cell(start, {'x': req.to_x, 'y': req.to_y}))):
        return await execute_segment(session_id, req, db, user_id, continuation=continuation)
    if continuation:
        route = deepcopy(continuation['route'])
        if (continuation['request'] != req.model_dump() or continuation['turn_token'] != turn_token(combat)
                or not movement_origin_matches(combat, req.entity_id, continuation)):
            raise HTTPException(409, '待恢复移动的请求、位置或回合已经改变，请刷新。')
        route.setdefault('crawling', bool((continuation.get('movement_cost_breakdown') or {}).get('crawl_extra')))
        if continuation.get('terminal_move_response'):
            from services.combat_jump_hazard_service import resume_landing_response
            response = await resume_landing_response(db, session, combat, actor, continuation)
            return await _finish_route(db, session, combat, req, _merge(response, route, req))
    else:
        if not session.combat_active:
            raise HTTPException(400, '当前不在战斗中')
        if not ai_controlled:
            await assert_can_act(session, user_id, req.entity_id, db,
                allow_incapacitated=control_allows_movement(actor))
        _assert_expected_turn_token(combat, req.expected_turn_token, detail_prefix='Move')
        if get_turn_state(combat, req.entity_id).get('sentinel_stop_turn_token') == turn_token(combat):
            raise HTTPException(400, '哨兵攻击令你的速度降为0，持续至当前回合结束。')
        route = await _plan(db, session, combat, req, actor)
    authorized_resume = bool(continuation or ai_controlled)
    from contextlib import nullcontext
    from services.ready_enemy_weapon_shield_service import bind_opening_movement, resuming_ready_movement
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as ENEMY_READY_SPELL_SHIELD
    from services.ready_enemy_spell_shield_counterspell_service import bind_movement as bind_enemy_ready_spell_shield
    from services.state_revision_service import COMBAT_BATCH_KEY
    # The route and its original receipt must be saved in the same transaction
    # as a new paid shield. A legacy direct segment has no route receipt.
    opening_route = continuation is None and bool(db.sync_session.info.get(COMBAT_BATCH_KEY))
    voluntary_request = None
    if (isinstance(actor, Character) and not ai_controlled and not req.jump_mode
            and ((voluntary_command and opening_route) or (continuation or {}).get('voluntary_drag_move') is True)):
        voluntary_request = req.model_dump()
    from services.combat_ai_move_continuation_service import is_pending_ai_move

    ai_drag = (isinstance(actor, Character) and not req.jump_mode
        and ((ai_controlled and opening_route) or (continuation or {}).get('ai_drag_move') is True)
        and is_pending_ai_move(combat, req.entity_id, req.request_id))
    drag_request = req.model_dump() if ai_drag else voluntary_request
    crawling = route['crawling']
    response = None
    while route['cursor'] < len(route['legs']):
        leg = route['legs'][route['cursor']]
        segment_req = req.model_copy(update={'to_x': leg['to']['x'], 'to_y': leg['to']['y'],
            'jump_mode': req.jump_mode if leg.get('jump_breakdown') else None,
            'evasive_footwork': req.evasive_footwork if route['cursor'] == 0 else None})
        saved = None
        if continuation:
            saved = {**continuation, 'request': continuation['segment_request']}
            continuation = None
        scope = (resuming_ready_movement(session, combat, req.entity_id, 0, ordinary=True)
            if opening_route or voluntary_request is not None else nullcontext())
        drag_route = None
        if drag_request is not None:
            from services.enemy_move_feather_fall_service import drag_route_stamp

            drag_route = drag_route_stamp(route)
        with scope:
            response = await execute_segment(session_id, segment_req, db, user_id, continuation=saved,
                route_context={**leg, 'evasive': route['evasive'], 'authorized_resume': authorized_resume,
                    'voluntary_drag_request': voluntary_request, 'drag_fall_request': drag_request,
                    'continue_crawling': crawling,
                    'drag_fall_route': drag_route, 'ai_drag_move': ai_drag})
        actor = await load_movement_actor(db, session, req.entity_id)
        response['conditions'] = list(movement_value(actor, 'conditions', []) or [])
        response['movement']['conditions'] = list(movement_value(actor, 'conditions', []) or [])
        paid = (response.get('movement') or {}).get('evasive_footwork')
        if paid:
            route['evasive'] = {key: value for key, value in paid.items() if key != 'ended'}
        if response.get('pending_movement'):
            state = get_turn_state(combat, req.entity_id)
            frame = movement_frame(combat, req.entity_id, 0)
            frame.update(segment_request=frame['request'], request=req.model_dump(), route=deepcopy(route))
            if ai_drag:
                frame['ai_drag_move'] = True
            save_movement_frame(combat, req.entity_id, frame)
            # A Ready pause has already paid and entered this square. An
            # opportunity pause has paid only the initial stand-up, if any.
            from api.combat.movement import _build_movement_payload
            from services.combat_movement_rules_service import StandUpResult
            entered = frame['phase'] in {'ready', 'hazard'}
            detail = frame['movement_cost_breakdown'] if entered else {}
            response['movement'] = {**_build_movement_payload(entity_id=req.entity_id, entity_name=movement_value(actor, 'name', '未知'),
                start=frame['movement_start'], destination=_point(combat.entity_positions[req.entity_id]),
                moved_distance=frame['moved_distance'] if entered else 0,
                movement_cost=frame['movement_cost'] if entered else 0, movement_cost_breakdown=detail,
                movement_stop=None, stand_result=StandUpResult(turn_state=state, conditions=list(movement_value(actor, 'conditions', []) or []),
                    stood_up=frame['stand']['stood_up'], movement_cost=frame['stand']['movement_cost']),
                turn_state=state, grapple_drag=frame['grapple_drag']), **response['movement']}
            merged = _merge(response, route, req)
            jump = (merged.get('movement') or {}).get('jump') or {}
            state = get_turn_state(combat, req.entity_id)
            had_flight = bool(state.get('jump_in_flight'))
            if jump.get('in_flight'):
                state['jump_in_flight'] = {'distance_feet': jump['distance_travelled_feet'],
                    'position': _point(combat.entity_positions[req.entity_id])}
            else:
                state.pop('jump_in_flight', None)
            if jump.get('in_flight') or had_flight:
                save_turn_state(combat, req.entity_id, state)
                from services.combat_move_continuation_service import public_move_state
                from api.combat._shared import _build_combat_snapshot
                merged['turn_state'] = public_move_state(state)
                merged['combat'] = await _build_combat_snapshot(db, session, combat, viewer_character_id=req.entity_id)
            prompt = merged.get('reaction_prompt') or {}
            spell_shield_waiting = bool(prompt.get(ENEMY_READY_SPELL_SHIELD))
            if spell_shield_waiting and (opening_route or prompt.get('voluntary_drag_pending')):
                merged.update(pending_counterspell=True, pending_defense=True, pending_save=True, pending_damage=False)
            if prompt.get('area_push_feather_fall_counterspell'):
                from services.enemy_ready_area_feather_fall_service import bind_opening_npc_ready_ally_move

                bind_opening_npc_ready_ally_move(session, combat, prompt)
                merged.update(pending_counterspell=True, pending_defense=True, pending_damage=True)
            if prompt.get('enemy_hazard_absorb_counterspell'):
                from services.combat_command_service import remember_combat_response
                from services.combat_evasive_service import move_command_payload
                remember_combat_response(session, key=f'move:{req.request_id}', combat_id=str(combat.id),
                    actor_id=req.entity_id, payload=move_command_payload(req), response=merged)
            if opening_route:
                held_spell_trigger = ai_controlled and isinstance(actor, dict) and held_ready_spell_trigger(
                    combat, req.entity_id, prompt)
                from services.combat_move_continuation_service import ready_enemy_spell_movement_child
                spell_child = ai_controlled and isinstance(actor, dict) and ready_enemy_spell_movement_child(
                    combat, req.entity_id, frame, prompt)
                held_weapon_trigger = ai_controlled and isinstance(actor, dict) and await held_ready_weapon_opening(
                    db, combat, req.entity_id, frame, prompt)
                if spell_shield_waiting or held_spell_trigger or spell_child or held_weapon_trigger:
                    from services.combat_command_service import remember_combat_response
                    from services.combat_evasive_service import move_command_payload
                    if not spell_shield_waiting and spell_child:
                        ready = frame['ready_actions'][-1]
                        merged.update(pending_counterspell=False, pending_damage=False, pending_save=True,
                            pending_defense=bool(ready.get('pending_defense')), pending_concentration=bool(ready.get('pending_concentration')),
                            pending_after_damage=bool(ready.get('pending_after_damage')))
                    remember_combat_response(session, key=f'move:{req.request_id}', combat_id=str(combat.id),
                        actor_id=req.entity_id, payload=move_command_payload(req), response=merged)
                    if spell_shield_waiting:
                        bind_enemy_ready_spell_shield(session, combat, prompt)
                else:
                    bind_opening_movement(session, combat, req, merged)
            from services.combat_banishment_return_nested_move_service import nested_return_chain
            if frame.get('return_checkpoint') or await nested_return_chain(db, session, combat, req.entity_id):
                from services.combat_banishment_return_move_service import begin_move_return
                return await begin_move_return(db, session, combat, req.entity_id, frame, merged)
            return merged
        # A stopped segment cannot claim its untraversed planned path or cost.
        if response.get('movement_stop'):
            response['movement'].update(movement_cost=0, movement_path=[], movement_steps=0, steps=0,
                distance_ft=0, difficult_terrain_cells=[], difficult_terrain_extra=0)
            break
        at = (combat.entity_positions or {}).get(req.entity_id)
        if at:
            response.update(x=at['x'], y=at['y'])
            response['movement'].update(to=deepcopy(at), position=deepcopy(at))
        from services.combat_banishment_service import is_banished
        hazards = response.get('hazard_results') or [response.get('hazard_result') or {}]
        incapacitated = incapacitating_reasons(actor) and not (crawling and control_allows_movement(actor))
        newly_prone = not crawling and 'prone' in normalize_conditions(movement_value(actor, 'conditions', []) or [])
        stop = ('fall' if any(hazard.get('trigger') == 'fall_damage' for hazard in hazards) else
            'banished' if is_banished(actor) else 'displaced' if not _reached_route_point(at, leg['to']) else
            'incapacitated' if incapacitated or int(movement_value(actor, 'hp_current', 0) or 0) <= 0 else
            'prone' if newly_prone else None)
        if stop and (at is None or route['cursor'] < len(route['legs']) - 1):
            response['movement_stop'] = {'reason': stop, 'to': deepcopy(at)}
            response['movement']['movement_stop'] = response['movement_stop']
            break
        if response.get('combat_over') or route['cursor'] == len(route['legs']) - 1:
            break
        next_leg = route['legs'][route['cursor'] + 1]
        error = await _next_leg_error(db, session, combat, actor, next_leg, crawling=crawling)
        if error:
            response['movement_stop'] = {'reason': error, 'to': deepcopy(at)}
            response['movement']['movement_stop'] = response['movement_stop']
            break
        route['completed'].append(_piece(response))
        route['cursor'] += 1
    merged = _merge(response, route, req)
    if (merged['movement'].get('jump') or {}).get('in_flight'):
        # A completed command cannot leave the actor suspended between cells.
        # Only actual ground contact triggers the current cell's landing/hazard.
        from services.combat_jump_service import settle_interrupted_level_jump
        landed = await settle_interrupted_level_jump(db, session, combat, actor,
            merged['movement']['jump'], merged.get('movement_stop'), request_id=req.request_id)
        response['movement']['jump'] = landed['jump']
        response['hazard_result'] = landed['hazard_result']
        if landed['jump'].get('landing_model') == 'authored_drop':
            from services.combat_jump_hazard_service import sync_authored_jump_position
            sync_authored_jump_position(combat, req.entity_id, response)
            if landed['hazard_result']:
                response['hazard_results'] = [*(response.get('hazard_results') or []), landed['hazard_result']]
        response['conditions'] = list(movement_value(actor, 'conditions', []) or [])
        response['movement']['conditions'] = list(movement_value(actor, 'conditions', []) or [])
        merged = _merge(response, route, req)
        if landed.get('reaction_prompt'):
            from services.combat_jump_hazard_service import pause_landing_response
            return await pause_landing_response(db, session, combat, req, route, response, merged,
                landed['reaction_prompt'])
    return await _finish_route(db, session, combat, req, merged)


async def _finish_route(db, session, combat, req, merged, *, record_log=True):
    state = get_turn_state(combat, req.entity_id)
    state.pop('jump_in_flight', None)
    save_turn_state(combat, req.entity_id, state)
    from services.combat_move_continuation_service import public_move_state
    from api.combat._shared import _build_combat_snapshot
    merged['turn_state'] = public_move_state(state)
    merged['combat'] = await _build_combat_snapshot(db, session, combat, viewer_character_id=req.entity_id)
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from api.combat.movement import svc
    over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=str(session.id),
        enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=svc.check_combat_over)
    if over:
        merged.update(combat_over=True, outcome=outcome, combat=None)
    if record_log:
        db.add(GameLog(session_id=str(session.id), role='system', content=merged['narration'], log_type='combat', dice_result=merged['movement']))
    from services.combat_banishment_return_move_service import ordinary_return_due, begin_move_return
    if not over and ordinary_return_due(combat, req):
        return await begin_move_return(db, session, combat, req.entity_id,
            {'request': req.model_dump(mode='json'), 'terminal_return': True}, merged)
    return merged


async def _next_leg_error(db, session, combat, actor, leg, *, crawling):
    """A prior reaction may invalidate the remainder; retain completed effects."""
    from api.combat.movement import _get_grapple_drag_candidates
    from services.combat_grapple_drag_service import build_grapple_drag_result
    from services.combat_movement_rules_service import MovementRuleError, validate_displacement_allowed, validate_frightened_movement
    from services.combat_turn_limits_service import refresh_form_turn_limits
    from services.combat_jump_service import jump_profile
    from services.combat_reaction_movement_service import _terrain_error
    positions = combat.entity_positions or {}
    old, point = positions[str(movement_value(actor, 'id', None))], leg['to']
    ts = await refresh_form_turn_limits(db, session, combat, movement_value(actor, 'id', None), get_turn_state(combat, movement_value(actor, 'id', None)))
    try:
        validate_displacement_allowed(movement_value(actor, 'conditions', []) or [], 1, movement_value(actor, 'condition_durations', {}) or {})
        validate_frightened_movement(movement_value(actor, 'conditions', []) or [], movement_value(actor, 'condition_durations', {}) or {}, old, point, positions)
    except MovementRuleError:
        return 'conditions_changed'
    if movement_blocked_cells(combat.grid_data, old, point):
        return 'route_changed'
    if not leg.get('jump_breakdown') and _terrain_error(combat.grid_data or {}, old, point):
        return 'route_changed'
    if leg.get('pass_through'):
        from services.combat_grapple_rules_service import entity_size
        from services.weapon_bond_service import plane_of
        context = await movement_occupants(db, session, combat, actor, positions)
        occupied = False
        for identity, pos in positions.items():
            if identity == str(movement_value(actor, 'id', None)) or not _same_cell(pos, point):
                continue
            entity = context['entities'].get(str(identity))
            if entity is not None and plane_of(actor, session) != plane_of(entity, session):
                continue
            if entity is None or (str(identity) not in context['friends'] and abs(entity_size(actor) - entity_size(entity)) < 2):
                return 'route_changed'
            occupied = True
        leg.update(pass_through=occupied, occupied_difficult=occupied)
    if not leg.get('pass_through') and any(identity != str(movement_value(actor, 'id', None)) and _same_cell(pos, point) for identity, pos in positions.items()):
        return 'route_changed'
    drag = build_grapple_drag_result(actor_id=str(movement_value(actor, 'id', None)), actor_from=old, actor_to=point, positions=positions,
        targets=await _get_grapple_drag_candidates(db, session, movement_value(actor, 'id', None), positions), grid_data=combat.grid_data or {})
    if drag and not drag.get('applied'):
        return 'route_changed'
    from services.combat_control_rules_service import control_allows_movement
    from services.combat_movement_rules_service import has_condition_alias
    detail = leg.get('jump_breakdown') or build_movement_cost_breakdown(combat.grid_data, old, point,
        base_cost=drag.get('movement_cost') if drag else None,
        crawling=(crawling or control_allows_movement(actor)) and has_condition_alias(movement_value(actor, 'conditions', []), 'prone'),
        ignore_difficult_terrain=bool(ts.get('mobile_ignores_difficult_terrain')))
    if detail.get('jump') and not (leg.get('air_step') or {}).get('index'):
        jump, profile = detail['jump'], jump_profile(actor)
        if drag or not profile or jump['jump_distance_feet'] > profile[f"{jump['mode']}_long_jump_feet"]:
            return 'jump_capacity_changed'
    cost = detail['movement_cost']
    if leg.get('occupied_difficult') and not detail['difficult_terrain_extra'] and not ts.get('mobile_ignores_difficult_terrain'):
        cost += 1
    if cost > ts['movement_max'] - ts['movement_used']:
        return 'speed_changed'
    return None
