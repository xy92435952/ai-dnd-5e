"""War Magic is one bonus weapon attack in the durable AI attack flow."""
from copy import deepcopy

from services.eldritch_knight_service import war_magic_error


def available_war_magic(actor, state):
    return actor is not None and not war_magic_error(actor, state)


def legal_war_magic_target(actor, target, *, session=None):
    from services.combat_charmed_service import is_charmed_by_target
    from services.weapon_bond_service import plane_of
    read = actor.get if isinstance(actor, dict) else lambda key, default=None: getattr(actor, key, default)
    if is_charmed_by_target(read('conditions', []), read('condition_durations', {}), str(target['id'])):
        return False
    own_plane = read('current_plane') or plane_of(actor, session)
    target_plane = target.get('current_plane') or (target.get('class_resources') or {}).get('current_plane')
    return own_plane == (target_plane or (plane_of(target, session) if session else own_plane))


def add_war_magic_options(options, actor, targets):
    if not available_war_magic(actor, actor.get('turn_state') or {}):
        return
    for plan in list(options):
        target = next((target for target in targets if str(target['id']) == plan.get('target_id')), None)
        if (plan['action_type'] == 'attack' and not plan.get('attack_maneuver') and not plan.get('bonus_maneuver')
                and target and legal_war_magic_target(actor, target)):
            options.append({**plan, 'action_type': 'war_magic', '_score': plan['_score'] + 4,
                'reason': '利用本回合施法触发的战争魔法，支付附赠动作进行一次武器攻击'})


def record_ai_attack_budget(state, decision, completed):
    if decision.get('action_type') == 'war_magic':
        if completed:
            state['bonus_action_used'] = True
            state['other_attack_made'] = True
            state['war_magic_ready'] = False
    else:
        state.update(action_used=True, attacks_made=completed)
    return state


def war_magic_summary(decision, actor_id, roll, damage, target_id, target_hp, target_state):
    if decision.get('action_type') != 'war_magic' or not roll:
        return None
    return {'feature': 'war_magic', 'attacker_id': str(actor_id), 'target_id': target_id,
        'attack': deepcopy(roll), 'damage': damage, 'target_new_hp': target_hp,
        'target_state': deepcopy(target_state), 'weapon_resource': deepcopy(roll.get('weapon_resource')),
        'narration': f'战争魔法：支付附赠动作进行一次武器攻击，造成{damage}点伤害。'}
