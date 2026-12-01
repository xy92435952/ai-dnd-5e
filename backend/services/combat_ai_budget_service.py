"""AI inherits the authoritative turn budget, including partially spent actions."""
from copy import deepcopy

from services.combat_turn_state_service import DEFAULT_TURN_STATE, get_turn_state, save_turn_state


def initialize_ai_budget(combat, actor_id, *, attacks_max, movement_max, token):
    existing = (combat.turn_states or {}).get(str(actor_id)) or {}
    state = {**DEFAULT_TURN_STATE, **existing}
    state['attacks_max'] = attacks_max
    # Match form-limit refresh: update base speed while retaining distance paid
    # and any existing Dash allowance, including the first-turn bookkeeping default.
    if existing and 'speed_allowances' not in existing:
        state.pop('speed_allowances', None)
    from services.combat_turn_limits_service import reconcile_speed_budget
    if not existing:
        state['base_movement_max'] = state['movement_max'] = movement_max
    reconcile_speed_budget(state, movement_max)
    first = state.get('ai_start_token') != token
    state['ai_start_token'] = token
    state.pop('ai_continue_turn', None)
    save_turn_state(combat, actor_id, state)
    return first


def action_allowed(state, action, spell=None, *, actor=None):
    from services.combat_action_rules_service import slow_action_error
    if action == 'end_turn':
        return True
    if action == 'spell':
        if spell is None:
            return False
        from services.combat_spell_roll_service import spell_action_cost, spell_requires_attack_roll, spell_timing_error
        cost = spell_action_cost(spell)
        if cost == 'reaction' or spell_timing_error(state, is_cantrip=not spell.get('level'), action_cost=cost,
                actor=actor, makes_attack=spell_requires_attack_roll(spell.get('name'), spell)):
            return False
        if cost == 'bonus':
            return not state.get('bonus_action_used')
    if state.get('action_used') or slow_action_error(actor, state, 'action', makes_attack=action == 'attack'):
        return False
    made = int(state.get('attacks_made', 0))
    if action == 'attack':
        return made < max(1, int(state.get('attacks_max', 1)))
    # An unfinished Attack action cannot be exchanged for another action.
    return made == 0


def decision_allowed(state, decision, *, actor=None):
    from services.combat_action_rules_service import can_take_reaction, is_slowed
    if is_slowed(actor) and (decision.get('bonus_maneuver') or decision.get('attack_maneuver') == 'commanders'):
        return False
    if decision.get('action_type') == 'war_magic':
        from services.eldritch_knight_ai_service import available_war_magic
        from services.combat_action_rules_service import slow_action_error
        return (not slow_action_error(actor, state, 'bonus', makes_attack=True)
            and available_war_magic(actor, state))
    spell = None
    kind = decision.get('action_type', 'attack')
    if kind == 'ready_spell' and (state.get('reaction_used') or not can_take_reaction(actor)):
        return False
    if kind in {'spell','ready_spell'}:
        from services.combat_ai_role_decision_service import _resolve_spell_name
        resolved = _resolve_spell_name(decision.get('action_name') or '', actor)
        spell = resolved[1] if resolved else None
        if spell is not None and decision.get('_disguise_metamagic'):
            from fastapi import HTTPException
            from services.combat_ai_illusion_service import ai_disguise_metamagic
            try:
                metamagic = ai_disguise_metamagic(spell, decision)
            except HTTPException:
                return False
            if metamagic == 'quickened':
                spell = {**spell, 'casting_time': 'bonus_action'}
    return action_allowed(state, 'spell' if kind == 'ready_spell' else kind, spell, actor=actor)


def begin_ai_action(combat, actor_id, *, kind=None):
    state = get_turn_state(combat, actor_id)
    state.setdefault('ai_action_in_progress', {
        'kind': kind,
        'actions_completed': int(state.get('actions_completed', 0)),
        'bonus_action_used': bool(state.get('bonus_action_used')),
    })
    save_turn_state(combat, actor_id, state)


def finish_ai_action(combat, actor):
    """Promote a paid Surge only after every attack/reaction of this action settles."""
    if combat is None or actor is None:
        return False
    actor_id = actor.get('id') if isinstance(actor, dict) else actor.id
    state = get_turn_state(combat, actor_id)
    before = state.pop('ai_action_in_progress', None)
    if before is None:
        return False
    save_turn_state(combat, actor_id, state)
    from services.combat_action_rules_service import action_blocking_reasons, slow_action_error
    hp = actor.get('hp_current', 0) if isinstance(actor, dict) else actor.hp_current
    promoted = int(state.get('actions_completed', 0)) > before['actions_completed']
    bonus_spent = not before['bonus_action_used'] and state.get('bonus_action_used')
    from services.eldritch_knight_ai_service import available_war_magic
    bonus_attack = (before.get('kind') not in {'end_turn', 'war_magic'}
        and not slow_action_error(actor, state, 'bonus', makes_attack=True) and available_war_magic(actor, state))
    again = bool(hp > 0 and not action_blocking_reasons(actor) and (bonus_attack
        or (not state.get('action_used') and not slow_action_error(actor, state, 'action') and (promoted or bonus_spent))))
    if again:
        state['ai_continue_turn'] = True
        save_turn_state(combat, actor_id, state)
    return again


def merge_action_results(results):
    result = deepcopy(results[-1])
    result.pop('ai_turn_continues', None)
    if len(results) == 1:
        return result
    result['narration'] = '\n'.join(row.get('narration', '') for row in results if row.get('narration'))
    result['damage'] = sum(row.get('damage', 0) or 0 for row in results)
    for key in ('commanders_result', 'bonus_maneuver_result', 'war_magic_attack'):
        value = next((row[key] for row in reversed(results) if row.get(key)), None)
        if value:
            result[key] = deepcopy(value)
    for key in ('concentration_checks', 'maneuver_results', 'ready_action_results', 'opportunity_attacks'):
        result[key] = [deepcopy(item) for row in results for item in row.get(key, []) or []]
    for key in ('enemy_weapon_absorptions', 'enemy_weapon_shields'):
        effects = [deepcopy(item) for row in results for item in row.get(key) or []]
        if effects:
            result[key] = effects
    # Keep the newest snapshot of each affected entity, including an earlier action's target.
    targets = {}
    for row in results:
        for target in [*(row.get('aoe_results') or []), *(row.get('target_results') or []), row.get('target_state')]:
            if isinstance(target, dict) and (target.get('id') or target.get('target_id')):
                targets[str(target.get('id') or target['target_id'])] = deepcopy(target)
    result['target_results'] = list(targets.values())
    return result
