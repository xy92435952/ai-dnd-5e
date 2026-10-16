"""Read-only objective progress from server rounds, HP and grid positions.

This first stage intentionally grants no rewards or automatic combat ending.
"""
from pydantic import ValidationError
from schemas.encounter_objective import EncounterObjective
from services.module_content import get_module_content


def authored_objective(module, game_state, character_ids):
    current = (game_state.get('location_graph') or {}).get('current_location_id')
    for index, scene in enumerate(get_module_content(module).get('scenes', [])):
        if not isinstance(scene, dict) or (scene.get('id') or f'scene_{index}') != current:
            continue
        if not scene.get('objective'):
            return None
        try:
            objective = EncounterObjective.model_validate(scene['objective'])
        except (ValidationError, TypeError):
            return None
        return {'definition': objective.model_dump(mode='json'), 'participant_ids': list(character_ids)}
    return None


def objective_progress(combat, entities):
    raw = (combat.grid_data or {}).get('_authored_objective')
    if not isinstance(raw, dict):
        return None
    try:
        objective = EncounterObjective.model_validate(raw['definition'])
        ids = raw['participant_ids']
        if not isinstance(ids, list) or not ids or any(not isinstance(i, str) or i not in entities for i in ids):
            return None
    except (KeyError, ValidationError, TypeError):
        return None
    if objective.kind == 'hold_rounds':
        target = objective.rounds
        current = min(target, max(0, (combat.round_number or 1) - 1))
        condition_met = current >= target and any(entities[i].get('hp_current', 0) > 0 for i in ids)
    else:
        cells = {(c.x, c.y) for c in objective.cells}
        positions = combat.entity_positions or {}
        target = len(ids)
        current = sum((positions.get(i, {}).get('x'), positions.get(i, {}).get('y')) in cells
                      and entities[i].get('hp_current', 0) > 0 for i in ids)
        condition_met = current == target
    return {'id': objective.id, 'title': objective.title, 'kind': objective.kind,
            'current': current, 'target': target, 'condition_met': condition_met, 'scope': 'progress_only'}
