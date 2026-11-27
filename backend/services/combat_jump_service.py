"""2014 level-ground long jumps, with an explicit ten-foot approach in this move."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.armor_proficiency_service import armor_roll_context
from services.combat_movement_cost_service import build_movement_path_cells, build_movement_cost_breakdown, difficult_terrain_at
from services.dnd_rules import get_effective_derived, roll_skill_check, normalize_conditions
from services.wild_shape_service import active_form


def jump_profile(actor, derived=None):
    read = actor.get if isinstance(actor, dict) else lambda key, default=None: getattr(actor, key, default)
    derived = derived if derived is not None else get_effective_derived(actor)
    form = active_form(actor)
    score = (form or read('ability_scores', {}) or {}).get('str')
    if isinstance(score, bool) or not isinstance(score, int) or score < 1:
        return None
    modifier = (score - 10) // 2
    bonus = int((derived.get('subclass_effects') or {}).get('running_long_jump_bonus_feet', 0))
    return {'strength': score, 'running_long_jump_feet': max(0, score + bonus),
        'standing_long_jump_feet': score / 2, 'champion_running_bonus_feet': bonus,
        'running_high_jump_feet': max(0, 3 + modifier), 'standing_high_jump_feet': max(0, 3 + modifier) / 2,
        'run_up_feet': 10, 'grid_feet': 5}


def plan_long_jump(actor, mode, start, destination, grid, positions, *, ignore_difficult=False, dragging=False):
    profile = jump_profile(actor)
    if not profile or not start:
        raise HTTPException(400, '缺少角色力量或起点，无法计算跳远。')
    if dragging:
        raise HTTPException(400, '当前跳远入口暂不支持拖拽或救援同行，请先解除拖拽。')
    path = build_movement_path_cells(start, destination)
    approach_steps = 2 if mode == 'running' else 0
    if len(path) <= approach_steps:
        raise HTTPException(400, '助跑跳远需要先前进10尺再起跳。' if approach_steps else '请选择不同的落点。')
    distance = (len(path) - approach_steps) * 5
    maximum = profile[f'{mode}_long_jump_feet']
    if distance > maximum:
        raise HTTPException(400, f'本次跳远{distance}尺，超过{maximum:g}尺上限；跳远仍消耗移动力。')
    takeoff = {k: path[approach_steps - 1][k] for k in ('x', 'y')} if approach_steps else dict(start)
    # No invented clearance over creatures in a 2D map. Run-up hazards are
    # resolved by the ordinary ground movement route before takeoff.
    airborne = {(cell['x'], cell['y']) for cell in path[approach_steps:]}
    if any(str(identity) != str(actor.id) and (pos.get('x'), pos.get('y')) in airborne for identity, pos in positions.items()):
        raise HTTPException(400, '跳跃路线有其他生物，当前地图无法确认跨越高度。')
    approach = build_movement_cost_breakdown(grid, start, takeoff, ignore_difficult_terrain=ignore_difficult)
    landing_difficult = difficult_terrain_at(grid, path[-1]['cell'], position={**start, **destination})
    # Landing does not add a second foot of walking; it calls for Acrobatics.
    return {**approach, 'steps': len(path), 'path': path, 'base_cost': len(path),
        'movement_cost': len(path) + approach['difficult_terrain_extra'],
        'jump': {**profile, 'mode': mode, 'takeoff': takeoff, 'landing': dict(destination),
            'jump_distance_feet': distance, 'approach_feet': approach_steps * 5,
            'landing_difficult': landing_difficult}}


def settle_unconscious_landing(actor, jump):
    conditions = normalize_conditions(actor.conditions or [])
    if 'unconscious' in conditions:
        if 'prone' not in conditions:
            actor.conditions = [*(actor.conditions or []), 'prone']
            flag_modified(actor, 'conditions')
        jump['landing_state'] = 'unconscious_prone'
        return True
    return False


async def settle_jump_landing(db, session, combat, actor, jump):
    if settle_unconscious_landing(actor, jump):
        return None
    conditions = normalize_conditions(actor.conditions or [])
    if 'prone' in conditions:
        return None
    position = (combat.entity_positions or {}).get(str(actor.id))
    if position:
        jump['landing_difficult'] = difficult_terrain_at(combat.grid_data,
            f"{position['x']}_{position['y']}", position=position)
    if not jump.get('landing_difficult'):
        return None
    from services.combat_fear_service import fear_in_sight
    derived = get_effective_derived(actor)
    check = roll_skill_check({**armor_roll_context(actor), 'derived': derived, 'char_class': actor.char_class, 'subclass': actor.subclass,
        'level': actor.level, 'class_resources': actor.class_resources or {}, 'fighting_style': actor.fighting_style,
        'equipment': actor.equipment or {}, 'ability_scores': actor.ability_scores,
        'proficient_skills': actor.proficient_skills or [], 'conditions': actor.conditions or [],
        'condition_durations': actor.condition_durations or {},
        '_fear_visible': await fear_in_sight(db, actor, combat=combat, session=session)}, 'Acrobatics', 10)
    if not check['success'] and 'prone' not in normalize_conditions(actor.conditions or []):
        actor.conditions = [*(actor.conditions or []), 'prone']
        flag_modified(actor, 'conditions')
    jump['landing_check'] = deepcopy(check)
    return check


async def finish_interrupted_jump_impact(db, session, combat, actor, jump, hazard):
    """Project and reconcile an actual landing after an interrupted authored fall."""
    if hazard.get('protected'):
        return
    from services.combat_pushing_service import release_separated_grapples
    from services.combat_rescue_service import release_separated_rescues

    identity = str(actor.id)
    jump.update(landed=True, actual_landing=deepcopy(combat.entity_positions[identity]))
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    updates = await release_separated_grapples(db, session, combat, enemies, {identity}, include_altitude=True)
    enemy_ids = {str(enemy['id']) for enemy in enemies if enemy.get('id')}
    if any(update['target_id'] in enemy_ids for update in updates):
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
    for update in updates:
        if update['target_id'] == identity:
            hazard['conditions'] = deepcopy(update['conditions'])
            if hazard.get('target_state'):
                hazard['target_state']['conditions'] = deepcopy(update['conditions'])
    await release_separated_rescues(db, session, combat, {identity})


async def settle_interrupted_level_jump(db, session, combat, actor, jump, stop, *, request_id):
    """Only an authored drop at the actual contact point changes the jump's height.

    The actor is already at the last traversed square. No additional movement,
    opportunity attack or Ready-movement event occurs on this vertical contact.
    """
    from models import GameLog
    from services.combat_fall_move_service import start_move_participant_fall
    from services.combat_hazard_service import hazard_result_to_log_text
    from services.combat_hazard_decision_service import movement_hazard_with_choice
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    position = dict(combat.entity_positions[str(actor.id)])
    state = get_turn_state(combat, actor.id)
    state.pop('jump_in_flight', None)
    save_turn_state(combat, actor.id, state)
    result = {**deepcopy(jump), 'landed': True, 'in_flight': False, 'interrupted': True,
        'actual_landing': position, 'interruption_reason': (stop or {}).get('reason') or (stop or {}).get('type'),
        'landing_difficult': difficult_terrain_at(combat.grid_data, f"{position['x']}_{position['y']}", position=position),
        'landing_model': 'level_ground'}
    result.pop('landing_check', None)
    identity = str(actor.id)
    handled, hazard, prompt, _ = await start_move_participant_fall(db, session, combat,
        owner_id=identity, target_id=identity, position=position,
        participants={identity: position}, request_id=request_id)
    if handled:
        result.update(landed=False, landing_model='authored_drop', landing_difficult=False,
            fall_entry=deepcopy(position))
        result.pop('actual_landing')
        if hazard and not prompt:
            await finish_interrupted_jump_impact(db, session, combat, actor, result, hazard)
            if not hazard.get('protected'):
                db.add(GameLog(session_id=str(session.id), role='system', content=hazard_result_to_log_text(hazard),
                    log_type='combat', dice_result={'hazard': hazard}))
        return {'jump': result, 'hazard_result': hazard if not prompt else None, 'reaction_prompt': prompt}
    if 'prone' not in normalize_conditions(actor.conditions or []):
        await settle_jump_landing(db, session, combat, actor, result)
    hazard, prompt = await movement_hazard_with_choice(db, session=session, combat=combat,
        entity_id=identity, position=position, owner_id=identity)
    if settle_unconscious_landing(actor, result) and hazard:
        hazard['conditions'] = list(actor.conditions or [])
    if hazard:
        db.add(GameLog(session_id=str(session.id), role='system', content=hazard_result_to_log_text(hazard),
            log_type='combat', dice_result={'hazard': hazard}))
    return {'jump': result, 'hazard_result': hazard, 'reaction_prompt': prompt}
