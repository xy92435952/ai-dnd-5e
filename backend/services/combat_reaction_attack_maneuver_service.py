"""Choose one legal maneuver before releasing a Ready or opportunity attack."""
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


def lunging_unavailable(actor, combat, target_id, *, is_ranged=False):
    from services.combat_attack_maneuver_service import validate_declared_maneuver
    from services.combat_attack_roll_service import CombatAttackRollError
    if actor is None:
        return '攻击者不存在'
    try:
        validate_declared_maneuver(actor, 'lunging', is_ranged=is_ranged, combat=combat)
    except CombatAttackRollError as exc:
        return exc.detail
    if eligible_feint(actor, target_id, combat):
        return '本次攻击已受佯攻战技影响'
    return None


def launch_options(actor, combat, *, reaction_type, target_id, default_maneuver=None, is_ranged=False):
    label = '借机攻击' if reaction_type == 'opportunity_attack' else '准备攻击'
    base = {'type': reaction_type, 'character_id': str(actor.id), 'target_id': str(target_id)}
    plain = {**base, 'attack_maneuver': 'none', 'label': f'发动{label}',
        'cost': '消耗反应；不预先使用战技，掷骰后仍可选择可用战技'}
    options = [plain]
    precision = {**base, 'attack_maneuver': 'precision', 'label': f'{label} · 预先精准',
        'cost': '实际攻击时消耗反应与1枚优势骰；加到命中检定，未命中也消耗'}
    if not precision_unavailable(actor, combat, target_id):
        options.append(precision)
    if not lunging_unavailable(actor, combat, target_id, is_ranged=is_ranged):
        options.append({**base, 'attack_maneuver': 'lunging', 'label': f'{label} · 突刺',
            'cost': '限自己回合；本次近战触及增加5尺，命中加优势骰伤害，未命中也消耗1枚'})
    from services.combat_ammunition_service import character_melee_reach, choose_attack_weapon
    from services.combat_weapon_range_service import check_weapon_range
    positions = combat.entity_positions or {}
    options = [option for option in options if check_weapon_range(positions.get(str(actor.id)),
        positions.get(str(target_id)), is_ranged,
        weapon=choose_attack_weapon(actor.equipment, is_ranged=is_ranged), melee_reach=character_melee_reach(actor) + (5 if option['attack_maneuver'] == 'lunging' else 0))[0]]
    return sorted(options, key=lambda option: option['attack_maneuver'] != default_maneuver)


def validate_launch_maneuver(actor, combat, target_id, maneuver, *, is_ranged=False):
    if maneuver == 'precision':
        reason = precision_unavailable(actor, combat, target_id)
        if reason:
            raise HTTPException(409, f'{reason}，可改选普通攻击或忽略这次机会。')
    if maneuver == 'lunging':
        reason = lunging_unavailable(actor, combat, target_id, is_ranged=is_ranged)
        if reason:
            raise HTTPException(409, f'{reason}，可改选普通攻击或忽略这次机会。')


def project_launch_options(actor, combat, prompt):
    reaction_type = {'readied_attack': 'ready_attack', 'opportunity_attack_offer': 'opportunity_attack'}.get(prompt.get('trigger'))
    if reaction_type and actor:
        default = prompt.get('default_attack_maneuver')
        ready = {}
        if reaction_type == 'ready_attack':
            from services.combat_turn_state_service import get_turn_state
            state = get_turn_state(combat, actor.id)
            ready = ((state.get('ready_trigger_decision') or {}).get('context') or {}).get('ready') or state.get('ready_action') or {}
            if 'default_attack_maneuver' not in prompt:
                default = ready.get('attack_maneuver')
        prompt['options'] = launch_options(actor, combat, reaction_type=reaction_type,
            target_id=prompt['target_id'], default_maneuver=default, is_ranged=bool(ready.get('is_ranged')))
