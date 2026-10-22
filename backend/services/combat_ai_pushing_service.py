"""AI's last weapon attack can hand its paid push to the shared aftermath."""
from copy import deepcopy
from types import SimpleNamespace


def pushing_plans(actor, target, *, positions, origin, grid_data):
    from services.combat_ai_maneuver_service import available_maneuvers
    from services.combat_grapple_rules_service import entity_size
    from services.combat_pushing_service import plan_push
    if 'pushing' not in available_maneuvers(actor) or entity_size(target) > 3:
        return []
    combat = SimpleNamespace(entity_positions={**positions, str(actor['id']): origin}, grid_data=grid_data or {})
    plan = plan_push(combat, source_id=actor['id'], target_id=target['id'], distance_ft=15)
    if not plan['distance_ft']:
        return []
    return [{'attack_maneuver': 'pushing', 'maneuver_distance_ft': 15, 'bonus': 4,
        'reason': f"推离攻击：最后一次武器攻击命中时使用1枚优势骰，力量豁免失败后至多推离{plan['distance_ft']}尺"}]


def can_prepare_push(actor, combat, decision, target_id):
    from fastapi import HTTPException
    from services.combat_pushing_service import plan_push
    if not decision.get('_last_attack'):
        return False
    try:
        plan = plan_push(combat, source_id=actor.id, target_id=target_id,
            distance_ft=decision.get('maneuver_distance_ft'))
    except HTTPException:
        return False
    return bool(plan['distance_ft'])


async def pause_ai_push(db, *, session, combat, actor, pending, effect, summary,
        decision, reason, completed, total):
    from services.combat_active_aftermath_service import stage_active_aftermath, public_state
    from services.combat_command_service import remember_combat_response
    from services.combat_temporary_hp_service import build_character_target_state
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    pending['target_is_enemy'] = True
    prompt = await stage_active_aftermath(db, combat, actor, pending, session=session,
        damage=summary['damage'], retaliation=None, hp_before={})
    if not prompt:
        return None
    # This is the receipt of a real AI subattack, with the same identity used by
    # the shared push/Ready/defense continuations. No weapon hit is executed again.
    root = {**deepcopy(summary), 'actor_id': str(actor.id),
        'pending_attack_id': pending['pending_attack_id'], 'target_id': pending['target_id'],
        'target_state': deepcopy(summary['target_state']), 'actor_state': build_character_target_state(actor),
        'maneuver_effect': deepcopy(effect), 'combat_over': False, 'outcome': None,
        'pending_movement': True, 'pending_pushing': True, 'reaction_prompt': deepcopy(prompt)}
    root['narration'] = f"{summary['narration']} {effect['narration']}".strip()
    remember_combat_response(session, key=f"damage:{pending['pending_attack_id']}",
        combat_id=str(combat.id), actor_id=str(actor.id),
        payload={'pending_attack_id': pending['pending_attack_id']}, response=root)
    state = get_turn_state(combat, actor.id)
    state.update(action_used=True, attacks_made=completed, ai_attack_continuation={
        'attacks_completed': completed, 'total_attacks': total, 'target_id': pending['target_id'],
        'decision': deepcopy(decision), 'reason': reason, 'ai_aftermath_id': pending['pending_attack_id'],
        'resolved_attacks': deepcopy(summary)})
    save_turn_state(combat, actor.id, state)
    return {**root, 'actor_name': actor.name, 'player_targeted': True, 'player_can_react': True,
        'turn_state': public_state(combat, actor.id), 'next_turn_index': combat.current_turn_index,
        'round_number': combat.round_number, 'entity_positions': deepcopy(combat.entity_positions)}


def resume_ai_push(session, saved):
    from services.combat_command_service import combat_receipt
    summary = deepcopy(saved.get('resolved_attacks') or {})
    if not summary:
        return None
    record = combat_receipt(session, f"damage:{saved['ai_aftermath_id']}")
    if record and record.response:
        result = record.response
        for field in ('target_state', 'target_new_hp', 'maneuver_effect', 'target_results', 'narration'):
            if field in result:
                summary[field] = deepcopy(result[field])
        for maneuver in summary.get('maneuver_results', []):
            if maneuver['name'] == 'pushing':
                maneuver['effect'] = deepcopy(result['maneuver_effect'])
    return summary
