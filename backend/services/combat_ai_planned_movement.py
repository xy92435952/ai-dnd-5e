"""Execute server-planned Disengage movement through existing rule checks."""
from sqlalchemy.orm.attributes import flag_modified
from services.combat_movement_cost_service import build_movement_cost_breakdown, movement_blocked_cells
from services.combat_movement_rules_service import (
    MovementRuleError, apply_stand_up_from_prone, validate_displacement_allowed, validate_frightened_movement,
)
from services.combat_tactical_service import terrain_kind


async def move_after_disengage(*, db, session, combat, actor_id, enemy, character, decision):
    from api.combat._shared import _get_ts, _save_ts, _has_ally_adjacent_to, _resolve_opportunity_attacks, svc
    from services.combat_ready_action_service import resolve_ready_actions_for_movement
    if not decision or not decision.get('_planned') or not decision.get('_destination'):
        return {}
    positions = dict(combat.entity_positions or {})
    origin = positions.get(str(actor_id))
    dest = decision['_destination']
    if not origin or not (0 <= dest.get('x', -1) < 20 and 0 <= dest.get('y', -1) < 12):
        return {}
    conditions = list((enemy or {}).get('conditions') or []) if enemy is not None else list(character.conditions or [])
    durations = (enemy or {}).get('condition_durations') or {} if enemy is not None else character.condition_durations or {}
    grid = combat.grid_data or {}
    try:
        stand = apply_stand_up_from_prone(_get_ts(combat, actor_id), conditions, durations)
        cost = build_movement_cost_breakdown(grid, origin, dest)
        validate_displacement_allowed(stand.conditions, cost['movement_cost'], durations)
        validate_frightened_movement(stand.conditions, durations, origin, dest, positions)
        if cost['movement_cost'] > stand.turn_state['movement_max'] - stand.turn_state['movement_used']:
            return {}
    except MovementRuleError:
        return {}
    occupied = {f"{p['x']}_{p['y']}" for key, p in positions.items() if str(key) != str(actor_id)}
    if (movement_blocked_cells(grid, origin, dest) or any(step['cell'] in occupied or
            terrain_kind(grid.get(step['cell'])) == 'hazard' for step in cost['path'])):
        return {}
    if enemy is not None:
        enemy['conditions'] = stand.conditions
        state = dict(session.game_state or {})
        state['enemies'] = [enemy if str(e.get('id')) == str(actor_id) else e for e in state.get('enemies', [])]
        session.game_state = state
        flag_modified(session, 'game_state')
    else:
        character.conditions = stand.conditions
    positions[str(actor_id)] = dict(dest)
    combat.entity_positions = positions
    flag_modified(combat, 'entity_positions')
    stand.turn_state['movement_used'] += cost['movement_cost']
    _save_ts(combat, actor_id, stand.turn_state)
    # Disengage suppresses opportunity attacks, but does not suppress readied
    # actions. These can still damage or stop the moving actor.
    ready = await resolve_ready_actions_for_movement(db=db, session=session, combat=combat,
        moving_id=str(actor_id), old_pos=origin, new_pos=dest, combat_service=svc,
        has_ally_adjacent_to=_has_ally_adjacent_to, resolve_opportunity_attacks=_resolve_opportunity_attacks)
    return {'ready_action_results': ready or [], 'moved': (combat.entity_positions or {}).get(str(actor_id)) != origin}
