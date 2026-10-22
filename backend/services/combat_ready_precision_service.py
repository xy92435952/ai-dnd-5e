"""Revalidate a declared Ready intent at the actual attack, without reserving dice."""
from services.battle_master_service import known_maneuvers
from services.combat_feinting_service import eligible_feint


def ready_precision_choice(actor, combat, ready):
    if ready.get('attack_maneuver') != 'precision':
        return False, None
    if 'precision' not in known_maneuvers(actor):
        return False, '当前未掌握精准攻击'
    if (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        return False, '触发时已无可用优势骰'
    if eligible_feint(actor, ready.get('target_id'), combat):
        return False, '本次攻击已受佯攻战技影响'
    return True, None
