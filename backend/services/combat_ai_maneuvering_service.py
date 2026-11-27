"""AI Maneuvering Attack grants an owner's normal half-speed reaction choice."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException

from services.combat_grid_service import chebyshev_distance


def maneuvering_plans(actor, target, *, friends, positions, origin, grid_data):
    from services.combat_ai_maneuver_service import available_maneuvers
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_rally_service import can_perceive_rally
    from services.dnd_rules import has_speed_zero_condition
    from services.combat_turn_limits_service import _parse_speed
    if 'maneuvering' not in available_maneuvers(actor):
        return []
    combat = SimpleNamespace(entity_positions={**positions, str(actor['id']): origin}, grid_data=grid_data or {})
    source = SimpleNamespace(**{**actor, 'conditions': actor.get('conditions') or []})
    eligible = [friend for friend in friends if friend.get('in_combat', True)
        and friend.get('hp_current', 0) > 0 and can_take_reaction(friend)
        and not (friend.get('turn_state') or {}).get('reaction_used')
        and not has_speed_zero_condition(friend)
        and _parse_speed(friend.get('speed', (friend.get('derived') or {}).get('speed',
            (friend.get('derived') or {}).get('base_speed', 30)))) > 0
        and friend.get('current_plane', 'material') == actor.get('current_plane', 'material')
        and can_perceive_rally(source, SimpleNamespace(**{**friend, 'conditions': friend.get('conditions') or []}), combat)]
    eligible.sort(key=lambda friend: (friend['hp_current'] / max(1,
        friend.get('hp_max') or (friend.get('derived') or {}).get('hp_max', 1)), str(friend['id'])))
    return [{'attack_maneuver': 'maneuvering', 'maneuver_target_id': str(friend['id']), 'bonus': 5,
        'reason': f"机动攻击：最后一次武器攻击命中后用1枚优势骰，让{friend.get('name', '队友')}选择半速反应移动"}
        for friend in eligible[:2]]


async def choose_ai_maneuvering(db, *, session, combat, actor, pending, decision):
    from services.combat_maneuvering_service import choose_maneuvering_attack
    if not decision.get('_last_attack'):
        return False
    try:
        await choose_maneuvering_attack(db, session=session, combat=combat, character=actor,
            pending=pending, target_id=decision.get('maneuver_target_id'))
    except HTTPException:
        return False
    return True


async def automatic_movement_plan(db, *, session, combat, ally, target_id):
    """Prefer withdrawal for wounded/ranged allies, otherwise close into reach.

    Every proposed straight route is admitted by the common movement planner;
    known hazards are avoided. No future rolls or hidden enemy stats are read.
    """
    from services.combat_reaction_movement_service import plan_reaction_movement
    from services.combat_ammunition_service import character_melee_reach
    from services.combat_ai_attack_service import infer_ai_is_ranged
    from services.combat_hazard_service import _hazard_metadata_for_cell
    from services.dnd_rules import get_effective_derived
    origin, target = combat.entity_positions.get(str(ally.id)), combat.entity_positions.get(str(target_id))
    if not origin or not target:
        return None
    derived = get_effective_derived(ally)
    ranged = infer_ai_is_ranged(archer=ally, enemies=[], actor_id=ally.id)
    retreat = ranged or ally.hp_current <= derived.get('hp_max', 1) / 2
    before = chebyshev_distance(origin, target)
    reach = character_melee_reach(ally) / 5
    def score(distance):
        return min(distance, 6) if retreat else -abs(distance - reach)
    allowance = await plan_reaction_movement(db, session=session, combat=combat, actor=ally, path=[])
    if allowance['budget_ft'] <= 0:
        return None
    routes = []
    for dx, dy in ((-1, 0), (0, -1), (0, 1), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1)):
        path = []
        for length in range(1, min(12, int(allowance['budget_ft'] // 5)) + 1):
            point = {'x': origin['x'] + dx * length, 'y': origin['y'] + dy * length}
            path.append(point)
            if _hazard_metadata_for_cell(combat.grid_data or {}, f"{point['x']}_{point['y']}"):
                break
            try:
                plan = await plan_reaction_movement(db, session=session, combat=combat, actor=ally, path=path, stand_up=True)
            except HTTPException:
                break
            improvement = score(chebyshev_distance(point, target)) - score(before)
            if improvement > 0:
                routes.append((improvement, -plan['cost_ft'], deepcopy(path)))
    routes.sort(key=lambda entry: (-entry[0], -entry[1]))
    if routes:
        return {'path': routes[0][2], 'stand_up': True}
    stand = await plan_reaction_movement(db, session=session, combat=combat, actor=ally, path=[], stand_up=True)
    return {'path': [], 'stand_up': True} if stand['stand_up'] else None


async def pause_ai_maneuvering(db, *, session, combat, actor, pending, effect, summary,
        decision, reason, completed, total):
    from models import Character
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import is_ai_controlled
    from services.combat_ai_aftermath_service import save_ai_followup
    from services.combat_ai_maneuver_turn_service import automatic_maneuver_origin
    from services.combat_maneuvering_service import finish_maneuver_movement
    from services.combat_reaction_movement_service import execute_reaction_movement
    prompt = pending['maneuver_move_prompt']
    root = save_ai_followup(session, combat, actor, pending, effect, prompt, summary,
        decision=decision, reason=reason, completed=completed, total=total)
    ally = await db.get(Character, prompt['reactor_character_id'])
    if not is_ai_controlled(session, ally):
        return root
    plan = await automatic_movement_plan(db, session=session, combat=combat, ally=ally, target_id=pending['target_id'])
    request = ReactionRequest(character_id=str(ally.id), combat_id=str(combat.id), target_id=pending['target_id'],
        pending_reaction_id=prompt['pending_reaction_id'], reaction_type='maneuver_move' if plan else 'decline',
        **({'maneuver_move_path': plan['path'], 'maneuver_stand_up': plan['stand_up']} if plan else {}))
    movement = None if not plan else await execute_reaction_movement(db, session=session, combat=combat, actor=ally,
        path=plan['path'], stand_up=plan['stand_up'], protected_target_id=pending['target_id'],
        source={'kind': 'maneuver', 'request': request.model_dump(), 'prompt': deepcopy(prompt),
            'ai_maneuver_origin': automatic_maneuver_origin(combat, prompt), 'automatic_ai_maneuver': True})
    result = await finish_maneuver_movement(db, session=session, combat=combat, character=ally,
        req=request, prompt=prompt, movement=movement)
    from services.combat_command_service import combat_receipt
    updated = combat_receipt(session, f"damage:{pending['pending_attack_id']}").response
    return {**root, **deepcopy(updated), 'player_can_react': bool(result['reaction_prompt'])}


async def update_ai_maneuver_receipt(db, *, session, combat, prompt, result, response):
    from api.combat.legendary_actions import _enemy_target_state
    from services.combat_temporary_hp_service import build_character_target_state
    from models import Character
    ally = await db.get(Character, prompt['reactor_character_id'])
    actor = await db.get(Character, prompt['source_id'])
    target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == str(prompt['target_id'])), None)
    movement = result.get('reaction_effect')
    effect = {**response['maneuver_effect'], 'pending_movement': result['pending_movement'],
        'movement': deepcopy(movement), 'declined': movement is None, 'narration': result['narration'],
        'target_results': [*[entry for entry in result['target_results'] if str(entry.get('target_id')) != str(ally.id)],
            {**build_character_target_state(ally),
            'position': deepcopy(combat.entity_positions.get(str(ally.id)))}]}
    old = response['maneuver_effect']['narration']
    response['narration'] = response['narration'].removesuffix(' ' + old) + ' ' + effect['narration']
    response.update(maneuver_effect=effect, target_results=deepcopy(effect['target_results']),
        entity_positions=deepcopy(combat.entity_positions), ai_turn_resumable=not result['pending_movement'])
    response['actor_state'] = {**build_character_target_state(actor),
        'position': deepcopy(combat.entity_positions.get(str(actor.id)))}
    if target:
        response.update(target_state=_enemy_target_state(target), target_new_hp=target['hp_current'])
    result['ai_turn_resumable'] = response['ai_turn_resumable']
