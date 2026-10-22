"""Revalidate a declared Ready intent at the actual attack, without reserving dice."""
from services.battle_master_service import known_maneuvers
from services.combat_feinting_service import eligible_feint


def ready_precision_choice(actor, combat, ready):
    from services.combat_turn_state_service import get_turn_state
    frame = get_turn_state(combat, actor.id).get('ready_trigger_decision') or {}
    choice = (frame.get('attack_maneuver') if frame.get('decision') == 'ready_attack'
        and (frame.get('context') or {}).get('ready') == ready else None)
    maneuver = choice if choice is not None else ready.get('attack_maneuver')
    if maneuver != 'precision':
        return False, None
    if 'precision' not in known_maneuvers(actor):
        return False, '当前未掌握精准攻击'
    if (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        return False, '触发时已无可用优势骰'
    if eligible_feint(actor, ready.get('target_id'), combat):
        return False, '本次攻击已受佯攻战技影响'
    return True, None
