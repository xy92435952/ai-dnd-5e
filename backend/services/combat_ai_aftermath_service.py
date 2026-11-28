"""Persist the actual paid AI subattack while its movement follow-up settles."""
from copy import deepcopy


def settled_weapon_reaction(combat, character, pending, settled):
    """Attach a paid defender's hit to the NPC action that was waiting for it."""
    origin = pending.get('ai_weapon_origin') or {}
    if not origin or combat is None or not combat.turn_order:
        return
    from services.combat_death_save_service import turn_token
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    token = turn_token(combat)
    actor_id = str(pending['attacker_id'])
    current = combat.turn_order[combat.current_turn_index or 0]
    if (not current.get('is_enemy') or str(current['character_id']) != actor_id
            or origin.get('turn_token') != token):
        return
    state = get_turn_state(combat, actor_id)
    continuation = state.get('ai_attack_continuation') or {}
    retaliation = settled['target_state'].get('retaliation') or {}
    if continuation.get('return_summary') or retaliation.get('enemy_absorption'):
        return  # Each paid follow-up owns its own summary and receipt.
    summary = continuation.get('incoming_summary') or {}
    if (state.get('ai_start_token') != token or not summary or summary.get('paid_hit')
            or str(summary.get('actor_id')) != actor_id
            or str(continuation.get('target_id')) != str(character.id)
            or str(summary.get('target_id')) != str(character.id)):
        return

    damage = settled['damage']
    summary['paid_hit'] = True
    summary['damage'] += damage
    summary['target_new_hp'] = character.hp_current
    summary['target_state'] = deepcopy(settled['target_state'])
    attack = None
    if summary.get('attack_result') and settled.get('attack_result'):
        attack = {**summary['attack_result'], **settled['attack_result']}
        summary['attack_result'] = deepcopy(attack)
    if settled.get('cancelled'):
        summary['narrations'].append(f"{summary['actor_name']} 的原攻击已因参与者离场取消。")
    elif attack and settled.get('hit_blocked'):
        summary['narrations'].append(f"{character.name}的护盾术挡下原攻击（{attack['attack_total']} 对 AC {attack['target_ac']}）。")
    else:
        summary['narrations'].append(f"{summary['actor_name']} 对 {character.name} 造成 {damage} 点伤害。")
    if settled.get('concentration_check'):
        summary['concentration_checks'].append(deepcopy(settled['concentration_check']))
    state['_ai_weapon_reaction_turn'] = token
    save_turn_state(combat, actor_id, state)
    return attack


def remember_weapon_reaction_exit(session, combat, outcome):
    """A defender's reaction can settle the encounter before AI has another request."""
    if combat is None or not combat.turn_order:
        return
    from services.combat_ai_exit_receipt_service import remember_ai_exit
    from services.combat_death_save_service import turn_token
    from services.combat_turn_state_service import get_turn_state
    from services.rebuke_counterspell_service import _public_attack

    actor_id = combat.turn_order[combat.current_turn_index or 0]['character_id']
    token = turn_token(combat)
    state = get_turn_state(combat, actor_id)
    summary = (state.get('ai_attack_continuation') or {}).get('incoming_summary') or {}
    if state.get('_ai_weapon_reaction_turn') != token or not summary.get('paid_hit'):
        return
    result = {**_public_attack(combat, summary), 'combat_over': True, 'outcome': outcome, 'combat': None,
        'player_can_react': False, 'reaction_prompt': None,
        'concentration_check': next(reversed(summary['concentration_checks']), None)}
    remember_ai_exit(session, combat, actor_id, token, result)


def save_ai_followup(session, combat, actor, pending, effect, prompt, summary,
        *, decision, reason, completed, total, pending_movement=True):
    from services.combat_active_aftermath_service import public_state, waiting_flags
    from services.combat_command_service import remember_combat_response
    from services.combat_temporary_hp_service import build_character_target_state
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    root = {**deepcopy(summary), 'actor_id': str(actor.id),
        'pending_attack_id': pending['pending_attack_id'], 'target_id': pending['target_id'],
        'actor_state': build_character_target_state(actor), 'maneuver_effect': deepcopy(effect),
        'combat_over': False, 'outcome': None, 'pending_movement': pending_movement,
        'reaction_prompt': deepcopy(prompt)}
    if effect['name'] == 'pushing':
        root['pending_pushing'] = pending_movement
        if (prompt or {}).get('pushing_feather_fall_counterspell'):
            root.update(waiting_flags([prompt]), ai_turn_resumable=False)
        if (prompt or {}).get('trigger') == 'fall_damage':
            root.update(pending_damage=True, ai_turn_resumable=False)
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
    return {**root, 'actor_name': actor.name, 'player_targeted': True, 'player_can_react': bool(prompt) or pending_movement,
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
        synchronize_maneuver_effect(summary)
        saved_maneuver = (summary.get('attack_result') or {}).get('maneuver')
        resolved_maneuver = (result.get('attack_result') or {}).get('maneuver')
        if (saved_maneuver and resolved_maneuver and 'effect' in resolved_maneuver
                and saved_maneuver.get('name') == resolved_maneuver.get('name')):
            saved_maneuver['effect'] = deepcopy(resolved_maneuver['effect'])
    return summary


def synchronize_maneuver_effect(result, *, include_attack_result=False):
    effect = result.get('maneuver_effect') or {}
    if not effect:
        return
    maneuvers = list(result.get('maneuver_results', []))
    if include_attack_result:
        attack_maneuver = (result.get('attack_result') or {}).get('maneuver')
        if attack_maneuver:
            maneuvers.append(attack_maneuver)
    for maneuver in maneuvers:
        if maneuver.get('name') == effect.get('name'):
            maneuver['effect'] = deepcopy(effect)
