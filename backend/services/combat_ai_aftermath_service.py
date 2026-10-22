"""Persist the actual paid AI subattack while its movement follow-up settles."""
from copy import deepcopy


def save_ai_followup(session, combat, actor, pending, effect, prompt, summary,
        *, decision, reason, completed, total):
    from services.combat_active_aftermath_service import public_state
    from services.combat_command_service import remember_combat_response
    from services.combat_temporary_hp_service import build_character_target_state
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    root = {**deepcopy(summary), 'actor_id': str(actor.id),
        'pending_attack_id': pending['pending_attack_id'], 'target_id': pending['target_id'],
        'actor_state': build_character_target_state(actor), 'maneuver_effect': deepcopy(effect),
        'combat_over': False, 'outcome': None, 'pending_movement': True,
        'reaction_prompt': deepcopy(prompt)}
    if effect['name'] == 'pushing':
        root['pending_pushing'] = True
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


def resume_ai_followup(session, saved):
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
            if maneuver['name'] == (result.get('maneuver_effect') or {}).get('name'):
                maneuver['effect'] = deepcopy(result['maneuver_effect'])
    return summary
