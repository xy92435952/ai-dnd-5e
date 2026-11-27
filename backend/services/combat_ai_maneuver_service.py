"""Executable Battle Master attack plans for AI-controlled party characters.

The planner selects a resource policy. Existing rules resolve its first eligible
attack, with at most one superiority die for the whole selected plan.
"""
from copy import deepcopy
from uuid import uuid4

from services.battle_master_service import battle_master_level, known_maneuvers
from services.combat_attack_maneuver_service import (
    add_precision_bonus, spend_declared_maneuver, roll_attack_maneuver_damage,
)
from services.dnd_rules import normalize_conditions

HIT_MANEUVERS = {'trip', 'goading', 'menacing', 'disarm', 'distracting', 'sweeping', 'pushing', 'maneuvering'}
LABELS = {'precision': '精准攻击', 'lunging': '突刺攻击', 'trip': '绊摔攻击',
    'goading': '挑衅攻击', 'menacing': '威吓攻击', 'disarm': '缴械攻击', 'distracting': '扰乱攻击',
    'feinting': '佯攻攻击', 'sweeping': '横扫攻击', 'pushing': '推离攻击', 'maneuvering': '机动攻击'}


def available_maneuvers(actor):
    resources = actor.get('class_resources', {}) if isinstance(actor, dict) else getattr(actor, 'class_resources', {})
    if not battle_master_level(actor) or (resources or {}).get('superiority_dice_remaining', 0) <= 0:
        return set()
    return set(known_maneuvers(actor)) & set(LABELS)


def attack_plan_options(actor, target, *, is_ranged, distance=0):
    """Visible circumstances influence priorities; no rolls or resource writes."""
    from services.combat_grapple_rules_service import entity_size
    from services.combat_held_item_service import held_items
    conditions = set(normalize_conditions(target.get('conditions', [])))
    options = []
    for name in sorted(available_maneuvers(actor) - {'lunging', 'sweeping', 'pushing', 'maneuvering'}):
        if name == 'feinting':
            from services.combat_ai_bonus_maneuver_service import available_bonus
            if distance > 1 or not available_bonus(actor, 'feinting'):
                continue
        if name == 'trip' and (is_ranged or entity_size(target) > 3 or 'prone' in conditions):
            continue
        if (name == 'goading' and 'goaded' in conditions or name == 'menacing' and 'frightened' in conditions
                or name == 'distracting' and 'distracted' in conditions):
            continue
        if name == 'disarm' and not held_items(target):
            continue
        options.append({'attack_maneuver': name,
            'bonus': 3 if name == 'precision' else 6 if name == 'trip' else 4,
            'reason': f'{LABELS[name]}：本轮首个符合条件的攻击至多使用1枚优势骰；' +
                ('先支付附赠动作，下一次对此目标攻击具有优势；未中也消耗' if name == 'feinting' else
                 '未中且优势骰可能补足差值时使用' if name == 'precision' else '确认命中后使用，豁免与伤害由规则结算')})
    return options


async def prepare_ai_feint(db, *, session, combat, actor, decision, target_id):
    if actor is None or decision.get('_maneuver_spent') or decision.get('attack_maneuver') != 'feinting':
        return None
    from services.combat_maneuver_service import resolve_maneuver, CombatManeuverError
    from services.combat_feinting_service import eligible_feint
    try:
        await resolve_maneuver(db, session=session, combat=combat,
            maneuver_name='feinting', target_id=target_id)
    except CombatManeuverError:
        return None
    return eligible_feint(actor, target_id, combat)


def lunge_available(actor, combat, decision, target_id, *, is_ranged, distance, reach):
    if (actor is None or decision.get('_maneuver_spent') or decision.get('attack_maneuver') != 'lunging'
            or 'lunging' not in available_maneuvers(actor) or not reach < distance * 5 <= reach + 5):
        return False
    from services.combat_reaction_attack_maneuver_service import lunging_unavailable
    return not lunging_unavailable(actor, combat, target_id, is_ranged=is_ranged)


def improve_ai_miss(actor, decision, result, *, attack_derived, target_derived, is_ranged):
    """Keep the actual d20; roll weapon damage only if Precision creates a hit."""
    roll = result.attack_roll
    if (actor is None or decision.get('_maneuver_spent') or decision.get('attack_maneuver') != 'precision'
            or 'precision' not in available_maneuvers(actor) or roll.get('hit') or roll.get('is_fumble')
            or roll.get('precision_attack') or roll.get('feinting_attack')):
        return result, None
    level = battle_master_level(actor)
    faces = 8 if level < 10 else 10 if level < 18 else 12
    if not 0 < roll.get('target_ac', 0) - roll.get('attack_total', 0) <= faces:
        return result, None
    paid = spend_declared_maneuver(actor, 'precision')
    adjusted = add_precision_bonus(roll, paid)
    if adjusted['hit'] and adjusted.get('critical_on_hit'):
        adjusted.update(is_crit=True, forced_crit=adjusted['critical_on_hit'])
    from services.combat_attack_service import resolve_rolled_attack_damage
    return resolve_rolled_attack_damage(attack_derived, target_derived, adjusted, is_ranged=is_ranged), paid


async def prepare_ai_hit(db, *, session, combat, actor, decision, target_id, result, is_ranged, paid=None):
    name = decision.get('attack_maneuver')
    lunging = paid and paid['name'] == 'lunging'
    if not lunging and (actor is None or decision.get('_maneuver_spent') or name not in HIT_MANEUVERS
            or name not in available_maneuvers(actor) or result.attack_roll.get('precision_attack')
            or result.attack_roll.get('feinting_attack')):
        return None
    target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == str(target_id)), None)
    if actor is None or target is None or not result.attack_roll.get('hit'):
        return None
    if name == 'pushing':
        from services.combat_ai_pushing_service import can_prepare_push
        if not can_prepare_push(actor, combat, decision, target_id):
            return None
    pending = {'pending_attack_id': str(uuid4()), 'target_id': str(target_id), 'target_name': target['name'],
        'hit': True, 'is_crit': bool(result.attack_roll.get('is_crit')), 'is_ranged': is_ranged,
        'attack_roll': deepcopy(result.attack_roll), 'attack_origin': {'kind': 'ai_attack'},
        'damage_type': result.damage_type}
    if name == 'sweeping':
        from services.combat_ai_sweeping_service import choose_ai_sweep
        if not await choose_ai_sweep(db, session=session, combat=combat, actor=actor,
                pending=pending, decision=decision):
            return None
        return pending  # The superiority die damages only the second target.
    if name == 'maneuvering':
        from services.combat_ai_maneuvering_service import choose_ai_maneuvering
        if not await choose_ai_maneuvering(db, session=session, combat=combat, actor=actor,
                pending=pending, decision=decision):
            return None
    elif lunging:
        pending['maneuver'] = paid
    else:
        from services.combat_hit_maneuver_service import choose_saving_maneuver, choose_distracting_attack
        if name == 'distracting':
            choose_distracting_attack(actor, pending)
        else:
            item_key = None
            if name == 'disarm':
                from services.combat_disarm_service import disarm_choices
                choices = await disarm_choices(db, session=session, combat=combat, character=actor, target_id=target_id)
                if not choices:
                    return None
                item_key = choices[0]['key']
            await choose_saving_maneuver(db, session=session, combat=combat, character=actor,
                pending=pending, name=name, item_key=item_key, distance_ft=decision.get('maneuver_distance_ft'))
    pending['maneuver_damage'] = roll_attack_maneuver_damage(pending)
    result.damage += pending['maneuver_damage']['total']
    return pending


async def finish_ai_maneuver(db, *, session, combat, pending, enemies, target_state, result, actor=None):
    if pending['maneuver']['name'] == 'sweeping':
        from services.combat_ai_sweeping_service import finish_ai_sweep
        info = await finish_ai_sweep(db, session=session, combat=combat, actor=actor,
            pending=pending, enemies=enemies)
        result.attack_roll['maneuver'] = info
        return info
    if pending['maneuver']['name'] == 'maneuvering':
        from services.combat_maneuvering_service import offer_maneuver_movement
        prompt = await offer_maneuver_movement(db, session=session, combat=combat, character=actor, pending=pending)
        pending['maneuver_move_prompt'] = prompt
        effect = {'name': 'maneuvering', 'pending_movement': bool(prompt),
            'beneficiary_id': pending['maneuver']['beneficiary_id'],
            'beneficiary_name': pending['maneuver']['beneficiary_name'],
            'narration': prompt['context'] if prompt else '机动攻击伤害已结算，受益角色已无法移动。'}
    else:
        if pending['maneuver']['name'] == 'pushing':
            from services.combat_ai_pushing_service import capture_paid_push
            capture_paid_push(combat, pending, result)
        from services.combat_maneuver_save_service import apply_maneuver_condition
        effect = await apply_maneuver_condition(db, session=session, combat=combat, pending=pending,
            enemies=enemies, target_state=target_state)
    info = {'name': pending['maneuver']['name'], 'die': pending['maneuver']['die'],
        'damage_roll': deepcopy(pending['maneuver_damage']), 'effect': deepcopy(effect)}
    result.attack_roll['maneuver'] = info
    return info
