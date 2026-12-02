"""Hit-bound forced movement, using the battlefield's five-foot grid."""
from contextlib import nullcontext
from copy import deepcopy
from math import floor

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_grid_service import chebyshev_distance
from services.combat_tactical_service import terrain_kind, WALL_TERRAIN, TOTAL_COVER_TERRAIN
from services.combat_hazard_service import _UNROLLED_SAVE
from services.combat_banishment_return_push_damage_service import push_return_scope


def plan_push(combat, *, source_id, target_id, distance_ft):
    if type(distance_ft) is not int or distance_ft not in (0, 5, 10, 15):
        raise HTTPException(400, '请选择推离距离：0、5、10或15尺。')
    positions = combat.entity_positions or {}
    source, origin = positions.get(str(source_id)), positions.get(str(target_id))
    if not source or not origin:
        raise HTTPException(409, '缺少推离双方的位置，请刷新战场。')
    dx, dy = origin['x'] - source['x'], origin['y'] - source['y']
    length = max(abs(dx), abs(dy))
    occupied = {(p['x'], p['y']) for identity, p in positions.items() if str(identity) != str(target_id)}
    path, reason = [], None
    previous = origin
    if not length and distance_ft:
        reason = 'no_direction'
    for step in range(1, distance_ft // 5 + 1 if length else 1):
        point = {'x': origin['x'] + floor(dx * step / length + .5),
                 'y': origin['y'] + floor(dy * step / length + .5)}
        # Horizontal displacement retains an explicit original height; old XY plans stay XY.
        if 'z' in origin:
            point['z'] = origin['z']
        if not (0 <= point['x'] < 20 and 0 <= point['y'] < 12):
            reason = 'boundary'
        elif terrain_kind((combat.grid_data or {}).get(f"{point['x']}_{point['y']}")) in WALL_TERRAIN | TOTAL_COVER_TERRAIN:
            reason = 'obstacle'
        elif (point['x'], point['y']) in occupied:
            reason = 'occupied'
        elif point['x'] != previous['x'] and point['y'] != previous['y'] and all(
            terrain_kind((combat.grid_data or {}).get(key)) in WALL_TERRAIN | TOTAL_COVER_TERRAIN
            for key in (f"{point['x']}_{previous['y']}", f"{previous['x']}_{point['y']}")):
            reason = 'corner'
        if reason:
            break
        path.append(point)
        previous = point
    return {'from': dict(origin), 'to': dict(path[-1] if path else origin), 'path': path,
        'requested_distance_ft': distance_ft, 'distance_ft': len(path) * 5, 'blocked_by': reason}


def push_options(combat, *, source_id, target_id):
    if not (combat.entity_positions or {}).get(str(source_id)) or not (combat.entity_positions or {}).get(str(target_id)):
        return []
    options = []
    for distance in (0, 5, 10, 15):
        plan = plan_push(combat, source_id=source_id, target_id=target_id, distance_ft=distance)
        label = f'推离攻击：{distance}尺' if distance else '推离攻击：只加伤害，不推开'
        cost = '消耗1枚优势骰加入伤害；大型及更小目标力量豁免失败后移动，不消耗反应'
        if plan['blocked_by']:
            cost += f"；受阻后至多{plan['distance_ft']}尺"
        if any(terrain_kind((combat.grid_data or {}).get(f"{p['x']}_{p['y']}")) == 'hazard' for p in plan['path']):
            cost += '；路线经过危险格'
        from services.combat_fall_move_service import authored_drop_at
        if any(authored_drop_at(combat, point) for point in plan['path']):
            cost += '；路线经过落差格'
        options.append({'type': 'pushing_attack', 'label': label, 'cost': cost,
            'target_id': str(target_id), 'character_id': str(source_id), 'maneuver_distance_ft': distance})
    return options


def _field(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def _write(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)
        if hasattr(entity, '_sa_instance_state'):
            flag_modified(entity, key)


async def _entity(db, session, enemies, identity):
    enemy = next((e for e in enemies if str(e.get('id')) == str(identity)), None)
    if enemy is not None:
        return enemy
    character = await db.get(Character, identity)
    if character is not None:
        from services.session_access_service import assert_character_in_session
        try:
            await assert_character_in_session(character, session, db)
        except HTTPException as error:
            if error.status_code != 403:
                raise
            return None
    return character


async def _release_separated_grapples(db, session, combat, enemies, moved_id, *, include_altitude=False):
    return await release_separated_grapples(
        db, session, combat, enemies, {str(moved_id)}, include_altitude=include_altitude)


async def release_separated_grapples(db, session, combat, enemies, moved_ids, *, include_altitude=False):
    """Reconcile the sources attached to a batch of moved creatures."""
    from services.combat_grapple_rules_service import grapple_sources, with_grapple_sources
    from services.dnd_rules import normalize_condition
    positions, updates = combat.entity_positions or {}, []
    for identity, position in positions.items():
        target = await _entity(db, session, enemies, identity)
        if target is None:
            continue
        durations = _field(target, 'condition_durations', {}) or {}
        sources = grapple_sources(durations)
        remaining = []
        for source_id in sources:
            if str(identity) not in moved_ids and source_id not in moved_ids:
                remaining.append(source_id)
                continue
            source = await _entity(db, session, enemies, source_id)
            reach = max(5, int((_field(source, 'derived', {}) or {}).get('grapple_reach_ft', 5)))
            source_pos = positions.get(str(source_id))
            distance = chebyshev_distance(source_pos, position) * 5
            if include_altitude and source_pos:
                height = abs((position.get('z') or 0) - (source_pos.get('z') or 0))
                distance = max(distance, height)
            if distance <= reach:
                remaining.append(source_id)
        if remaining == sources:
            continue
        _write(target, 'condition_durations', with_grapple_sources(durations, remaining))
        if not remaining:
            _write(target, 'conditions', [c for c in (_field(target, 'conditions', []) or []) if normalize_condition(c) != 'grappled'])
        updates.append({'target_id': str(identity), 'conditions': list(_field(target, 'conditions', []) or []),
            'condition_durations': deepcopy(_field(target, 'condition_durations', {}) or {})})
    return updates


async def _hazard_damage(db, session, combat, enemies, target_id, point, *, hazard=None, saving_throw=_UNROLLED_SAVE):
    from services.combat_hazard_service import resolve_movement_hazard, resolve_hazard_entity_save, _damage_after_hazard_save, movement_contacts_ground
    from services.combat_resistance_service import apply_character_damage_resistance, apply_enemy_damage_resistance
    from services.combat_attack_damage_service import apply_attack_damage_to_target
    if not movement_contacts_ground(combat, target_id):
        return None
    hazard = hazard if hazard is not None else resolve_movement_hazard(combat.grid_data, point)
    if not hazard:
        return None
    target = await _entity(db, session, enemies, target_id)
    if target is None:
        return None
    is_enemy = isinstance(target, dict)
    hp_before = target.get('hp_current', 0) if is_enemy else target.hp_current
    save = (resolve_hazard_entity_save(target, hazard, session=session, is_enemy=is_enemy)
        if saving_throw is _UNROLLED_SAVE else saving_throw)
    after_save = _damage_after_hazard_save(hazard['rolled_damage'], hazard, save)
    resist = apply_enemy_damage_resistance if is_enemy else apply_character_damage_resistance
    from services.combat_damage_origin_service import magical_origin
    damage, resisted = resist(target, after_save, hazard['damage_type'], magical=magical_origin(hazard))
    hp, concentration, state = await apply_attack_damage_to_target(db, session_id=session.id,
        session=session, enemies=enemies, target_id=target_id, target_is_enemy=is_enemy,
        damage=damage, is_melee=False)
    if concentration:
        db.add(concentration)
    return {**hazard, 'trigger': 'forced_movement', 'saving_throw': save,
        'target_id': str(target_id), 'target_type': 'enemy' if is_enemy else 'character', 'hp_before': hp_before,
        'damage_after_save': after_save, 'final_damage': damage, 'damage': damage,
        'resistance_applied': resisted, 'hp_after': hp, 'target_state': state,
        'concentration_check': concentration.dice_result if concentration else None}


async def apply_pushing(db, *, session, combat, pending, enemies, target_state, defer_for_control_save=False):
    maneuver, identity = pending['maneuver'], str(pending['target_id'])
    save = maneuver['save_result']
    result = {'name': 'pushing', 'save': deepcopy(save), 'condition': None,
        'distance_ft': 0, 'requested_distance_ft': maneuver['distance_ft'],
        'hazards': [], 'ready_action_results': [], 'target_results': []}
    if save['success']:
        result['narration'] = '目标未被推离；优势骰伤害仍然生效。'
        return result
    plan = plan_push(combat, source_id=maneuver['source_id'], target_id=identity, distance_ft=maneuver['distance_ft'])
    result.update({k: v for k, v in plan.items() if k != 'distance_ft'})
    result['path'] = []
    progress = {'plan': plan, 'cursor': 0, 'phase': 'enter', 'result': result,
        'position': deepcopy(plan['from'])}
    # A weapon hit can already be waiting on concentration. Never overwrite
    # that saved Indomitable prompt with the destination's environmental save.
    from services.combat_active_aftermath_service import concentration_prompts
    from services.combat_banishment_return_push_service import active_push_return_due
    if defer_for_control_save or concentration_prompts(combat, maneuver['source_id'], pending['pending_attack_id']) or (
            (pending.get('attack_origin') or {}).get('kind') != 'movement_attack' and active_push_return_due(combat, pending)):
        result['pending_movement'] = True
        await _summarize_push(db, session, combat, enemies, identity, result, target_state)
    else:
        await advance_pushing(db, session=session, combat=combat, pending=pending,
            enemies=enemies, target_state=target_state, progress=progress)
    if result.get('pending_movement'):
        pending['pushing_progress'] = progress
    return result


@push_return_scope
async def advance_pushing(db, *, session, combat, pending, enemies, target_state, progress):
    from services.combat_hazard_decision_service import hazard_with_choice
    from services.combat_banishment_return_push_service import active_push_return_due
    from services.combat_pushing_move_continuation_service import pause_pushing
    identity, result, plan = str(pending['target_id']), progress['result'], progress['plan']
    result['pending_movement'] = False
    ready_prompt = enemy_hazard_prompt = None
    origin = pending.get('attack_origin') or {}
    linked = origin.get('kind') == 'movement_attack'
    enemy_hazard_parent = bool(origin.get('kind') is None and pending.get('target_is_enemy')
        and pending.get('_pushing_maneuver_origin'))
    if linked:
        from services.combat_movement_pushing_service import sync_push_parent_positions
        from services.combat_linked_pushing_hazard_service import supports_linked_enemy_hazard
        enemy_hazard_parent = supports_linked_enemy_hazard(combat, pending)
    depth = origin['movement_depth'] + 1 if linked else 0
    if active_push_return_due(combat, pending):
        result['pending_movement'] = True
        await _summarize_push(db, session, combat, enemies, identity, result, target_state)
        if linked:
            pause_pushing(combat, pending, progress, {'trigger': 'return_checkpoint'})
        return result
    from services.combat_banishment_service import is_banished
    if is_banished(await _entity(db, session, enemies, identity)):
        from services.combat_banishment_return_ready_spell_service import finish_absent_ready_returns
        result['ready_action_results'] = await finish_absent_ready_returns(db, session, combat,
            identity, depth, result['ready_action_results'])
        positions = dict(combat.entity_positions or {})
        positions.pop(identity, None)
        from services.mending_contact_events_service import forget_displaced_contacts
        forget_displaced_contacts(session, combat.entity_positions, positions)
        combat.entity_positions = positions
        flag_modified(combat, 'entity_positions')
        result['blocked_by'] = 'banished'
        await _summarize_push(db, session, combat, enemies, identity, result, target_state)
        return result
    position = (combat.entity_positions or {}).get(identity)
    if position is None:
        raise HTTPException(409, '推离目标已不在战场，请刷新。')
    displaced = position != progress['position']
    if displaced and progress['phase'] != 'ready':
        result['blocked_by'] = 'interrupted'
        await _summarize_push(db, session, combat, enemies, identity, result, target_state)
        return result
    while progress['cursor'] < len(plan['path']):
        point = plan['path'][progress['cursor']] if progress['phase'] == 'enter' else progress['position']
        old = progress.get('old_position') if progress['phase'] != 'enter' else dict(combat.entity_positions[identity])
        if progress['phase'] == 'enter':
            from services.combat_movement_cost_service import movement_blocked_cells
            if movement_blocked_cells(combat.grid_data, old, point):
                result['blocked_by'] = 'obstacle'
                break
            if any(str(other) != identity and (pos['x'], pos['y']) == (point['x'], point['y'])
                    for other, pos in combat.entity_positions.items()):
                result['blocked_by'] = 'occupied'
                break
            from services.mending_contact_events_service import forget_displaced_contacts
            forget_displaced_contacts(session, combat.entity_positions, {**combat.entity_positions, identity: dict(point)})
            combat.entity_positions = {**combat.entity_positions, identity: dict(point)}
            flag_modified(combat, 'entity_positions')
            result['path'].append(dict(point))
            result['distance_ft'] += 5
            result['target_results'].extend(await _release_separated_grapples(db, session, combat, enemies, identity))
            if linked:
                sync_push_parent_positions(combat, pending)
            progress.update(phase='hazard', old_position=old, position=deepcopy(point))
        if progress['phase'] == 'hazard':
            from services.combat_fall_move_service import authored_drop_at
            if authored_drop_at(combat, point):
                if linked:
                    from services.combat_linked_pushing_fall_service import start_linked_pushing_fall
                    start_fall = start_linked_pushing_fall
                else:
                    from services.combat_pushing_fall_service import start_pushing_fall
                    start_fall = start_pushing_fall
                handled, hazard, prompt = await start_fall(db, session, combat, pending, progress,
                    await _entity(db, session, enemies, identity))
            else:
                handled = False
            if handled:
                point = progress['position']
                enemies[:] = (session.game_state or {}).get('enemies', enemies)
                if linked:
                    sync_push_parent_positions(combat, pending)
            else:
                async def damage_resolver(**resolved):
                    return await _hazard_damage(db, session, combat, enemies, identity, point, **resolved)
                hazard, prompt = await hazard_with_choice(db, session=session, combat=combat,
                    entity_id=identity, position=point, continuation={'source': 'pushing',
                        'owner_id': str(pending['maneuver']['source_id']),
                        'pending_attack_id': pending['pending_attack_id'], 'cursor': progress['cursor'],
                        **({'enemy_hazard_parent': True} if enemy_hazard_parent else {}),
                        **({'movement_owner_id': identity, 'movement_depth': depth} if linked else {})},
                    damage_resolver=damage_resolver)
                if enemy_hazard_parent:
                    # Casting replaces the encounter's working enemy rows. Keep its paid slot and resistance.
                    enemies[:] = (session.game_state or {}).get('enemies', enemies)
            if prompt:
                result['pending_movement'] = True
                if prompt.get('enemy_hazard_absorb_counterspell'):
                    enemy_hazard_prompt = prompt
                if linked:
                    ready_prompt = prompt
                    if enemy_hazard_prompt:
                        progress['enemy_hazard_wait'] = enemy_hazard_prompt['instant_spell_id']
                break
            if hazard:
                result['hazards'].append(hazard)
            progress['phase'] = 'ready'
            if active_push_return_due(combat, pending):
                result['pending_movement'] = True
                if linked:
                    ready_prompt = {'trigger': 'return_checkpoint'}
                break
        # Forced displacement itself never invokes opportunity attacks. Ready
        # actions still observe movement; a readied *voluntary* move can provoke.
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        from services.combat_ready_action_service import (
            matching_ready_action_actor_ids_for_movement, resolve_ready_actions_for_movement,
        )
        from services.combat_ready_trigger_service import held_ordinary_ready_area, shield_ready_spell
        from services.combat_movement_frame_service import movement_frame, take_movement_frame
        from services.combat_reaction_command_service import strip_nested_ready_prompts
        from services.ready_enemy_weapon_shield_service import resuming_ready_movement
        from api.combat._shared import svc, _has_ally_adjacent_to, _resolve_opportunity_attacks
        from services.combat_linked_pushing_ready_service import (
            linked_pushing_ready_step, provision_linked_pushing_ready_root,
        )
        # An active attack and a linked Ready weapon prove different paid parents.
        direct = origin.get('kind') is None
        linked_parent = linked and not displaced and linked_pushing_ready_step(combat, pending, progress)
        has_shield_parent = linked_parent or bool(direct and pending.get('target_is_enemy')
            and pending.get('_pushing_maneuver_origin'))
        provisional = provisional_root = None
        linked_ready = False
        if has_shield_parent and not displaced and not movement_frame(combat, identity, depth):
            matching = matching_ready_action_actor_ids_for_movement(combat, moving_id=identity, old_pos=old, new_pos=point)
            states = combat.turn_states or {}
            held_actions = ((states.get(actor_id) or {}).get('ready_action') or {} for actor_id in matching)
            if any(shield_ready_spell(held) or held_ordinary_ready_area(held) for held in held_actions):
                linked_ready = linked_parent
                # A paid defense must bind the actual entered square even during an automatic release.
                if linked_ready:
                    provisional_root = provision_linked_pushing_ready_root(combat, identity, point)
                pause_pushing(combat, pending, progress, None)
                provisional = movement_frame(combat, identity, depth)
        scope = resuming_ready_movement(session, combat, identity, depth) if direct or linked_ready else nullcontext()
        try:
            with scope:
                ready = await resolve_ready_actions_for_movement(db=db, session=session, combat=combat,
                    moving_id=identity, old_pos=old, new_pos=point, combat_service=svc,
                    released_only=displaced,
                    has_ally_adjacent_to=_has_ally_adjacent_to, resolve_opportunity_attacks=_resolve_opportunity_attacks,
                    allow_incoming_reactions=True, movement_owner_id=identity, movement_depth=depth)
        finally:
            if provisional and movement_frame(combat, identity, depth) == provisional:
                take_movement_frame(combat, identity, depth)
            if provisional_root and movement_frame(combat, identity, 0) == provisional_root:
                take_movement_frame(combat, identity, 0)
        prompt = next((entry['reaction_prompt'] for entry in ready if entry.get('reaction_prompt')), None)
        result['ready_action_results'].extend(ready)
        for reaction in ready:
            strip_nested_ready_prompts(reaction)
            result['target_results'].extend(s for s in (reaction.get('target_state'), reaction.get('actor_state')) if s)
            result['target_results'].extend(reaction.get('target_results') or [])
            if reaction.get('action_type') == 'move' and reaction.get('applied') and reaction.get('to'):
                result['target_results'].append({'target_id': reaction['actor_id'], 'position': deepcopy(reaction['to'])})
        enemies[:] = (session.game_state or {}).get('enemies', enemies)
        if prompt:
            result['pending_movement'] = True
            ready_prompt = prompt
            break
        if active_push_return_due(combat, pending):
            result['pending_movement'] = True
            if linked:
                ready_prompt = {'trigger': 'return_checkpoint'}
            break
        # A readied effect can relocate the target; do not overwrite that move.
        if combat.entity_positions.get(identity) != point:
            result['blocked_by'] = 'interrupted'
            break
        if progress.get('drop_entered') and progress['cursor'] + 1 < len(plan['path']):
            result['blocked_by'] = 'interrupted'
            break
        progress.update(cursor=progress['cursor'] + 1, phase='enter', position=deepcopy(point))
    await _summarize_push(db, session, combat, enemies, identity, result, target_state)
    if enemy_hazard_prompt and not linked:
        from services.combat_pushing_hazard_service import save_enemy_push_wait
        save_enemy_push_wait(combat, pending, progress, enemy_hazard_prompt)
    if ready_prompt:
        pause_pushing(combat, pending, progress, ready_prompt)
    return result


async def _summarize_push(db, session, combat, enemies, identity, result, target_state):
    entity = await _entity(db, session, enemies, identity)
    from services.combat_banishment_service import is_banished
    position = (combat.entity_positions or {}).get(identity)
    if position is None and is_banished(entity):
        result['blocked_by'] = 'banished'
    if target_state is not None:
        target_state.update(position=deepcopy(position),
            hp_current=_field(entity, 'hp_current'), new_hp=_field(entity, 'hp_current'),
            conditions=list(_field(entity, 'conditions', []) or []),
            condition_durations=deepcopy(_field(entity, 'condition_durations', {}) or {}))
        if not isinstance(entity, dict):
            from services.combat_temporary_hp_service import build_character_target_state
            from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
            target_state.update(build_character_target_state(entity))
            target_state.update(temporary_hp=get_temporary_hp(entity), wild_shape_hp=get_wild_shape_hp(entity),
                class_resources=deepcopy(entity.class_resources or {}))
        elif _field(entity, 'hp_current', 0) <= 0:
            target_state['life_state'] = 'dead'
    result['to'] = deepcopy(position)
    # Final state wins over intermediate grapple/ready snapshots for this target.
    if target_state:
        result['target_results'].append(deepcopy(target_state))
    result['narration'] = f"目标被推离{result['distance_ft']}尺，不消耗其移动力，不触发借机攻击。"
    if result.get('blocked_by') == 'banished':
        result['narration'] += '目标被放逐离场，剩余推离终止。'
    elif result.get('blocked_by'):
        result['narration'] += '路线受阻，停在最后可用位置。'
    if result['hazards']:
        result['narration'] += f"危险地形另造成{sum(h['final_damage'] for h in result['hazards'])}点伤害。"
    if result.get('pending_movement'):
        result['narration'] += '等待途中效果结算后继续推离。'
