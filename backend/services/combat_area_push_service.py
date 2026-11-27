"""Saved Thunderwave displacement, distinct from any paid weapon attack.

All original spell injuries and their aftermath finish before this stage. Paths
use the original caster origin and original targets; each entered square has a
durable hazard/Ready checkpoint. The caller owns the transaction and cast costs.
"""
from contextlib import nullcontext
from copy import deepcopy
from math import floor

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified


def plan_area_push(combat, *, source_position, target_id, target_origin):
    """Project ruling15: the existing five-foot push ray, from saved positions."""
    from services.combat_tactical_service import terrain_kind, WALL_TERRAIN, TOTAL_COVER_TERRAIN
    origin, source = deepcopy(target_origin), deepcopy(source_position)
    dx, dy = origin['x'] - source['x'], origin['y'] - source['y']
    length = max(abs(dx), abs(dy))
    occupied = {(point['x'], point['y']) for ident, point in (combat.entity_positions or {}).items()
        if str(ident) != str(target_id)}
    path, reason, previous = [], None if length else 'no_direction', origin
    solids = WALL_TERRAIN | TOTAL_COVER_TERRAIN
    for step in range(1, 3 if length else 1):
        point = {'x': origin['x'] + floor(dx * step / length + .5),
            'y': origin['y'] + floor(dy * step / length + .5)}
        # Horizontal displacement retains an explicit original height; old XY plans stay XY.
        if 'z' in origin:
            point['z'] = origin['z']
        if not (0 <= point['x'] < 20 and 0 <= point['y'] < 12):
            reason = 'boundary'
        elif terrain_kind((combat.grid_data or {}).get(f"{point['x']}_{point['y']}")) in solids:
            reason = 'obstacle'
        elif (point['x'], point['y']) in occupied:
            reason = 'occupied'
        elif point['x'] != previous['x'] and point['y'] != previous['y'] and all(
            terrain_kind((combat.grid_data or {}).get(key)) in solids
            for key in (f"{point['x']}_{previous['y']}", f"{previous['x']}_{point['y']}")):
            reason = 'corner'
        if reason:
            break
        path.append(point)
        previous = point
    return {'from': origin, 'to': deepcopy(path[-1] if path else origin), 'path': path,
        'requested_distance_ft': 10, 'distance_ft': 5 * len(path), 'blocked_by': reason}


def area_push_family(cast_state, family=None):
    return family or ('area_ready' if cast_state['origin'].get('ready_action') else 'area')


def current_push(pending):
    return (pending.get('area_sequence') or {}).get('push_state') or {}


async def stage_push_returns(db, *, session, combat, caster, pending, cast_state, family):
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    if not has_unfinished_returns(combat):
        return
    from services.combat_active_aftermath_service import live_target_state
    from services.combat_pushing_service import _entity
    sequence = pending['area_sequence']
    state = sequence['push_state']
    target_id = state['targets'][state['index']]
    progress = state['progress'][target_id]
    target = await _entity(db, session, list((session.game_state or {}).get('enemies', [])), target_id)
    result = {**deepcopy(progress['result']), 'to': deepcopy(combat.entity_positions.get(target_id)),
        'pending_movement': True}
    applied = sequence['checkpoints'][target_id]['application']['target_state']
    applied.update(**live_target_state(target), position=deepcopy(result['to']), forced_movement=result)
    applied['new_hp'] = applied['hp_current']
    if family in {'area_ai', 'area_ready_ai'}:
        from services.combat_core_spell_service import field
        from services.combat_banishment_return_ready_spell_service import stage_ai_ray_returns
        await stage_ai_ray_returns(db, session=session, combat=combat,
            caster_id=str(field(caster, 'id')), caster_name=field(caster, 'name'), context=pending)
    else:
        from services.combat_banishment_return_ray_service import stage_ray_returns
        await stage_ray_returns(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=cast_state['spell'], origin=cast_state['origin'])


async def advance_area_pushes(db, *, session, combat, caster, pending, cast_state, family=None):
    from services.combat_area_spell_service import require_area_plan
    from services.combat_core_spell_service import field
    from services.combat_pushing_service import _entity, _release_separated_grapples
    from services.combat_banishment_service import is_banished
    from services.combat_hazard_decision_service import hazard_with_choice
    from services.combat_movement_cost_service import movement_blocked_cells
    from services.mending_contact_events_service import forget_displaced_contacts
    plan = require_area_plan(pending)
    sequence = pending['area_sequence']
    if plan.get('kind') != 'thunderwave' or sequence.get('phase') != 'displacements':
        raise HTTPException(409, '雷鸣波的原位移阶段已改变，请刷新。')
    family = area_push_family(cast_state, family)
    caster_id = str(field(caster, 'id'))
    failed = [ident for ident in sequence['targets']
        if not sequence['checkpoints'][ident].get('enemy_absorb_target_absent')
        and not sequence['checkpoints'][ident]['save_result']['success']]
    state = sequence.setdefault('push_state', {'version': 1, 'family': family,
        'caster_id': caster_id, 'targets': failed, 'index': 0, 'progress': {}, 'object_index': 0})
    if state['targets'] != failed or state['family'] != family or state['caster_id'] != caster_id:
        raise HTTPException(409, '雷鸣波原推离参与者或父链已改变，请刷新。')
    if not state.get('objects_staged'):
        if plan['objects']:
            from services.combat_thunderwave_object_service import stage_thunderwave_object_push
            for snapshot in plan['objects']:
                stage_thunderwave_object_push(session, combat, snapshot,
                    application_id=f"area-push:{sequence['event_id']}:{snapshot['id']}")
        state['objects_staged'] = True
    while state['index'] < len(state['targets']):
        ident = state['targets'][state['index']]
        target = await _entity(db, session, list((session.game_state or {}).get('enemies', [])), ident)
        if target is None:
            raise HTTPException(409, '雷鸣波原推离目标记录已缺失，请刷新。')
        checkpoint = sequence['checkpoints'][ident]
        progress = state['progress'].get(ident)
        if progress is None:
            original = plan['push_origins'][ident]
            route = plan_area_push(combat, source_position=plan['center'], target_id=ident, target_origin=original)
            result = {'effect': 'forced_movement', **deepcopy(route), 'path': [], 'distance_ft': 0,
                'hazards': [], 'ready_action_results': [], 'target_results': [], 'pending_movement': False}
            progress = {'route': route, 'cursor': 0, 'phase': 'enter', 'position': deepcopy(original), 'result': result}
            state['progress'][ident] = progress
        result, route = progress['result'], progress['route']
        if progress.get('waiting_prompt'):
            from services.combat_area_push_continuation_service import pause_area_push
            await pause_area_push(db, session=session, combat=combat, caster=caster,
                pending=pending, cast_state=cast_state, prompt=progress['waiting_prompt'])
        result['pending_movement'] = False
        live = (combat.entity_positions or {}).get(ident)
        if is_banished(target) or live is None or live != progress['position']:
            result.update(blocked_by='participant_absent' if live is None or is_banished(target) else 'interrupted', to=deepcopy(live))
            progress['complete'] = True
        while not progress.get('complete') and progress['cursor'] < len(route['path']):
            point = route['path'][progress['cursor']]
            old = progress.get('old_position') if progress['phase'] != 'enter' else deepcopy(combat.entity_positions[ident])
            if progress['phase'] == 'enter':
                if movement_blocked_cells(combat.grid_data, old, point):
                    result['blocked_by'] = 'obstacle'
                    break
                if any(str(other) != ident and (position['x'], position['y']) == (point['x'], point['y'])
                        for other, position in (combat.entity_positions or {}).items()):
                    result['blocked_by'] = 'occupied'
                    break
                positions = {**combat.entity_positions, ident: deepcopy(point)}
                forget_displaced_contacts(session, combat.entity_positions, positions)
                combat.entity_positions = positions
                flag_modified(combat, 'entity_positions')
                result['path'].append(deepcopy(point))
                result['distance_ft'] += 5
                result['target_results'].extend(await _release_separated_grapples(db, session, combat,
                    list((session.game_state or {}).get('enemies', [])), ident))
                progress.update(phase='hazard', position=deepcopy(point), old_position=deepcopy(old))
            if progress['phase'] == 'hazard':
                from services.combat_area_push_continuation_service import (
                    area_push_origin, pause_area_push, supports_area_enemy_hazard,
                )
                continuation = area_push_origin(combat, pending, cast_state, ident)
                from services.combat_area_push_fall_service import start_area_push_fall
                falling, prompt = await start_area_push_fall(db, session=session, combat=combat, target=target,
                    position=point, continuation=continuation, progress=progress, pending=pending, cast_state=cast_state)
                if not falling:
                    if supports_area_enemy_hazard(session, combat, pending, cast_state, continuation):
                        continuation['enemy_hazard_parent'] = True
                    hazard, prompt = await hazard_with_choice(db, session=session, combat=combat,
                        entity_id=ident, position=point, continuation=continuation)
                    if hazard and not prompt:
                        result['hazards'].append(deepcopy(hazard))
                if prompt:
                    result['pending_movement'] = True
                    await pause_area_push(db, session=session, combat=combat, caster=caster,
                        pending=pending, cast_state=cast_state, prompt=prompt)
                progress['phase'] = 'ready'
            if progress.get('fall_stops_route'):
                point = progress['position']
                if point is None:
                    result['blocked_by'] = 'participant_absent'
                    break
            await stage_push_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, cast_state=cast_state, family=family)
            from services.combat_ready_action_service import resolve_ready_actions_for_movement
            from api.combat._shared import svc, _has_ally_adjacent_to, _resolve_opportunity_attacks
            from services.combat_area_push_continuation_service import (
                is_area_weapon_parent, push_depth, pause_area_push, save_area_push_frame,
            )
            from services.combat_movement_frame_service import take_movement_frame
            from services.combat_reaction_command_service import strip_nested_ready_prompts
            from services.ready_enemy_weapon_shield_service import resuming_ready_movement
            ready = []
            if progress['phase'] == 'ready':
                # A child Ready may create an arrival before its first human
                # prompt. Its genuine movement parent must already exist.
                frame = save_area_push_frame(combat, pending, cast_state)
                depth = frame['depth']
                scope = (resuming_ready_movement(session, combat, ident, depth)
                    if is_area_weapon_parent(frame) else nullcontext())
                with scope:
                    ready = await resolve_ready_actions_for_movement(db=db, session=session, combat=combat,
                        moving_id=ident, old_pos=old, new_pos=point, combat_service=svc,
                        has_ally_adjacent_to=_has_ally_adjacent_to, resolve_opportunity_attacks=_resolve_opportunity_attacks,
                        allow_incoming_reactions=True, movement_owner_id=ident, movement_depth=depth,
                        excluded_actor_id=caster_id if family in {'area_ready', 'area_ready_ai'} else None)
            prompt = next((row['reaction_prompt'] for row in ready if row.get('reaction_prompt')), None)
            entries = result['ready_action_results']
            for entry in ready:
                strip_nested_ready_prompts(entry)
                previous = next((index for index in range(len(entries) - 1, -1, -1)
                    if entries[index].get('actor_id') == entry.get('actor_id')
                    and (entries[index].get('awaiting_return') or entries[index].get('awaiting_attack')
                        or entries[index].get('awaiting_damage'))), None)
                if previous is None:
                    entries.append(entry)
                else:
                    entries[previous] = entry
            if prompt:
                result['pending_movement'] = True
                await pause_area_push(db, session=session, combat=combat, caster=caster,
                    pending=pending, cast_state=cast_state, prompt=prompt)
            if progress['phase'] == 'ready':
                take_movement_frame(combat, ident, push_depth(cast_state))
            progress['phase'] = 'ready' if any(row.get('awaiting_return') for row in ready) else 'advance'
            await stage_push_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, cast_state=cast_state, family=family)
            if (combat.entity_positions or {}).get(ident) != point:
                result['blocked_by'] = 'interrupted'
                break
            if progress.get('fall_stops_route'):
                result['blocked_by'] = 'fall'
                break
            progress.update(cursor=progress['cursor'] + 1, phase='enter', position=deepcopy(point))
        result.update(to=deepcopy((combat.entity_positions or {}).get(ident)), pending_movement=False)
        from services.combat_active_aftermath_service import live_target_state
        current = await _entity(db, session, list((session.game_state or {}).get('enemies', [])), ident)
        checkpoint['application']['target_state'].update(**live_target_state(current),
            position=deepcopy(result['to']), forced_movement=deepcopy(result))
        checkpoint['application']['target_state']['new_hp'] = checkpoint['application']['target_state']['hp_current']
        progress['complete'] = True
        state['index'] += 1
    sequence.setdefault('object_results', [])
    if plan['objects']:
        from services.combat_thunderwave_object_service import apply_thunderwave_object_push, plan_thunderwave_object_push
        while state['object_index'] < len(plan['objects']):
            snapshot = plan['objects'][state['object_index']]
            routes = state.setdefault('object_plans', {})
            if snapshot['id'] not in routes:
                base = plan_area_push(combat, source_position=plan['center'],
                    target_id=snapshot['id'], target_origin=snapshot['position'])
                routes[snapshot['id']] = plan_thunderwave_object_push(combat, snapshot, base)
            movement = routes[snapshot['id']]
            result = apply_thunderwave_object_push(session, combat, snapshot,
                application_id=f"area-push:{sequence['event_id']}:{snapshot['id']}", movement_plan=movement)
            sequence['object_results'].append(deepcopy(result))
            state['object_index'] += 1
    state['complete'] = True
