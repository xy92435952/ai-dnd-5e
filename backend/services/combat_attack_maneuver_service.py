"""Maneuvers declared as part of one weapon attack, before its effects."""
from sqlalchemy.orm.attributes import flag_modified

from services.battle_master_service import battle_master_level, known_maneuvers
from services.combat_attack_roll_service import CombatAttackRollError
from services.dnd_rules import roll_dice


def is_actor_turn(actor, combat):
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    return bool(0 <= index < len(order) and str(order[index].get('character_id')) == str(actor.id))


def validate_declared_maneuver(actor, name, *, is_ranged, combat=None):
    if name is None:
        return
    if name not in {'precision', 'lunging'} or name not in known_maneuvers(actor):
        raise CombatAttackRollError(400, '本角色未学会这项攻击战技。')
    if name == 'lunging' and is_ranged:
        raise CombatAttackRollError(400, '突刺攻击需要一次近战武器攻击。')
    if name == 'lunging' and combat is not None and not is_actor_turn(actor, combat):
        raise CombatAttackRollError(400, '突刺攻击只能在自己的回合用于一次近战武器攻击。')
    if (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        raise CombatAttackRollError(400, '没有剩余优势骰。')


def spend_declared_maneuver(actor, name):
    if name is None:
        return None
    resources = dict(actor.class_resources or {})
    resources['superiority_dice_remaining'] -= 1
    actor.class_resources = resources
    flag_modified(actor, 'class_resources')
    level = battle_master_level(actor)
    info = {'name': name, 'die': '1d8' if level < 10 else '1d10' if level < 18 else '1d12', 'spent': True}
    if name == 'precision':
        info['roll'] = roll_dice(info['die'])['total']
    return info


def add_precision_bonus(roll, maneuver):
    if not maneuver or maneuver['name'] != 'precision':
        return roll
    total = roll['attack_total'] + maneuver['roll']
    info = {**maneuver, 'original_total': roll['attack_total']}
    return {**roll, 'attack_total': total, 'precision_attack': info,
        'hit': not roll.get('is_fumble') and (bool(roll.get('is_crit')) or total >= roll['target_ac'])}


def roll_attack_maneuver_damage(pending):
    maneuver = pending.get('maneuver') or {}
    if maneuver.get('name') not in {'lunging', 'trip', 'goading', 'menacing', 'pushing', 'disarm', 'distracting', 'maneuvering', 'feinting', 'riposte', 'commanders'}:
        return None
    faces = int(maneuver['die'].split('d')[1])
    count = 2 if pending.get('is_crit') else 1
    dice = roll_dice(f'{count}d{faces}')
    label = {'lunging': '突刺攻击', 'trip': '绊摔攻击', 'goading': '挑衅攻击', 'menacing': '威吓攻击', 'pushing': '推离攻击', 'disarm': '缴械攻击', 'distracting': '扰乱攻击', 'maneuvering': '机动攻击', 'feinting': '佯攻攻击', 'riposte': '反击', 'commanders': '指挥官突击'}[maneuver['name']]
    return {'name': maneuver['name'], 'faces': faces, 'count': count, 'rolls': dice['rolls'],
        'result': dice['total'], 'total': dice['total'], 'label': f'{label}优势骰'}
