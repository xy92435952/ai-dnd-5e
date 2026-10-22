"""Choose pre-roll Precision when releasing a Ready or opportunity attack."""
from fastapi import HTTPException

from services.battle_master_service import known_maneuvers
from services.combat_feinting_service import eligible_feint


def precision_unavailable(actor, combat, target_id):
    if not actor or 'precision' not in known_maneuvers(actor):
        return '当前未掌握精准攻击'
    if (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        return '当前没有可用优势骰'
    if eligible_feint(actor, target_id, combat):
        return '本次攻击已受佯攻战技影响'
    return None


def launch_options(actor, combat, *, reaction_type, target_id, default_maneuver=None):
    label = '借机攻击' if reaction_type == 'opportunity_attack' else '准备攻击'
    base = {'type': reaction_type, 'character_id': str(actor.id), 'target_id': str(target_id)}
    plain = {**base, 'attack_maneuver': 'none', 'label': f'发动{label}',
        'cost': '消耗反应；不预先使用战技，掷骰后仍可选择可用战技'}
    if precision_unavailable(actor, combat, target_id):
        return [plain]
    precision = {**base, 'attack_maneuver': 'precision', 'label': f'{label} · 预先精准',
        'cost': '实际攻击时消耗反应与1枚优势骰；加到命中检定，未命中也消耗'}
    return [precision, plain] if default_maneuver == 'precision' else [plain, precision]


def validate_launch_maneuver(actor, combat, target_id, maneuver):
    if maneuver == 'precision':
        reason = precision_unavailable(actor, combat, target_id)
        if reason:
            raise HTTPException(409, f'{reason}，可改选普通攻击或忽略这次机会。')


def project_launch_options(actor, combat, prompt):
    reaction_type = {'readied_attack': 'ready_attack', 'opportunity_attack_offer': 'opportunity_attack'}.get(prompt.get('trigger'))
    if reaction_type and actor:
        default = prompt.get('default_attack_maneuver')
        if reaction_type == 'ready_attack' and 'default_attack_maneuver' not in prompt:
            from services.combat_turn_state_service import get_turn_state
            state = get_turn_state(combat, actor.id)
            ready = ((state.get('ready_trigger_decision') or {}).get('context') or {}).get('ready') or state.get('ready_action') or {}
            default = ready.get('attack_maneuver')
        prompt['options'] = launch_options(actor, combat, reaction_type=reaction_type,
            target_id=prompt['target_id'], default_maneuver=default)
