"""Bounded public battlefield input and local objective-aware enemy targeting."""
from services.encounter_objectives import objective_progress, automatic_objective
from services.combat_grid_service import chebyshev_distance
from services.combat_tactical_service import get_cover_analysis, terrain_kind


def battlefield_brief(combat, characters):
    entities = {str(c['id']): c for c in characters if c.get('id')}
    progress = objective_progress(combat, entities)
    objective = automatic_objective(combat)
    return {
        'round': combat.round_number,
        'objective': progress,
        'exit_cells': [c.model_dump() for c in objective.cells] if objective else [],
        'terrain': [{'cell': key, 'kind': terrain_kind(value)}
                    for key, value in (combat.grid_data or {}).items()
                    if not key.startswith('_') and terrain_kind(value)][:160],
    }


def objective_aware_enemy_decision(*, combat, actor, decision, characters, positions):
    """Preserve spells/support actions; choose a reachable threat to the exit."""
    objective = automatic_objective(combat)
    if not objective or not objective.cells or decision.get('action_type') not in {'attack', 'dash', ''}:
        return decision
    actor_pos = positions.get(str(actor.get('id')))
    if not actor_pos:
        return decision
    candidates = []
    for character in characters:
        target_pos = positions.get(str(character.get('id')))
        if character.get('hp_current', 0) <= 0 or not target_pos:
            continue
        cover = get_cover_analysis(combat.grid_data, actor_pos, target_pos)
        # Do not select someone entirely hidden by the battlefield's line-of-sight rules.
        if cover['blocks_target']:
            continue
        distance_to_exit = min(chebyshev_distance(target_pos, c.model_dump()) for c in objective.cells)
        distance_to_actor = chebyshev_distance(actor_pos, target_pos)
        candidates.append(((distance_to_exit, cover['bonus'], distance_to_actor, str(character['id'])), character))
    if not candidates:
        return decision
    target = min(candidates, key=lambda item: item[0])[1]
    return {**decision, 'target_id': str(target['id']), 'move_first': True,
            '_tactical_role_override': 'interceptor',
            'reason': f"拦截接近出口的 {target.get('name', '对手')}，避免向完全遮挡的目标发起攻击"}
