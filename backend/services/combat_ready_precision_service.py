"""Revalidate a declared Ready intent at the actual attack, without reserving dice."""
from services.battle_master_service import known_maneuvers
from services.combat_feinting_service import eligible_feint


def ready_maneuver_choice(actor, combat, ready):
    from services.combat_turn_state_service import get_turn_state
    frame = get_turn_state(combat, actor.id).get('ready_trigger_decision') or {}
    choice = (frame.get('attack_maneuver') if frame.get('decision') == 'ready_attack'
        and (frame.get('context') or {}).get('ready') == ready else None)
    maneuver = choice if choice is not None else ready.get('attack_maneuver')
    if maneuver == 'lunging':
        from services.combat_reaction_attack_maneuver_service import lunging_unavailable
        reason = lunging_unavailable(actor, combat, ready.get('target_id'), is_ranged=bool(ready.get('is_ranged')))
        return (None, reason) if reason else ('lunging', None)
    if maneuver != 'precision':
        return None, None
    if 'precision' not in known_maneuvers(actor):
        return None, '当前未掌握精准攻击'
    if (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        return None, '触发时已无可用优势骰'
    if eligible_feint(actor, ready.get('target_id'), combat):
        return None, '本次攻击已受佯攻战技影响'
    return 'precision', None


def ready_precision_choice(actor, combat, ready):
    maneuver, reason = ready_maneuver_choice(actor, combat, ready)
    return maneuver == 'precision', reason
