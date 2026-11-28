"""A paid bonus-action feint belongs to one creature and this turn's next roll."""
from copy import deepcopy

from services.combat_death_save_service import turn_token
from services.combat_source_maneuver_service import _get, _write, _apply_source_effect, _tick_one_effect

EFFECT = 'feinting_attack'
REASON = 'feinting attack: chosen target'


def eligible_feint(actor, target_id, combat):
    if actor is None or combat is None or target_id is None:
        return None
    mark = (_get(actor, 'condition_durations', {}) or {}).get(EFFECT) or {}
    if not mark:
        return None
    if (mark.get('combat_id') != str(combat.id) or mark.get('turn_token') != turn_token(combat)
            or str(mark.get('target_id')) != str(target_id)):
        return None
    return deepcopy(mark.get('maneuver'))


def consume_feint(actor, target_id, combat):
    maneuver = eligible_feint(actor, target_id, combat)
    if maneuver:
        _tick_one_effect(actor, effect=EFFECT, combat_id=str(combat.id), clear=True)
    return maneuver


def attach_feint(roll, maneuver):
    if maneuver:
        roll['feinting_attack'] = deepcopy(maneuver)
        sources = list(roll.get('advantage_sources', []))
        roll['advantage_sources'] = sources if REASON in sources else [*sources, REASON]
    return roll


def feint_damage(roll):
    maneuver = (roll or {}).get('feinting_attack')
    if not maneuver or not roll.get('hit'):
        return None
    from services.combat_attack_maneuver_service import roll_attack_maneuver_damage
    return roll_attack_maneuver_damage({'maneuver': maneuver, 'is_crit': bool(roll.get('is_crit'))})


async def resolve_feint(db, *, session, combat, actor, target_id):
    from services.combat_maneuver_service import CombatManeuverError, ManeuverResolution
    from services.combat_attack_targeting_service import resolve_attack_target
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_temporary_hp_service import build_character_target_state
    from services.weapon_bond_service import plane_of
    from models import Character
    from services.dnd_rules import is_dead
    state = get_turn_state(combat, actor.id)
    from services.combat_action_rules_service import slow_action_error
    if error := slow_action_error(actor, state, 'bonus'):
        raise CombatManeuverError(400, error)
    if state.get('bonus_action_used'):
        raise CombatManeuverError(400, '本回合的附赠动作已经使用。')
    positions = combat.entity_positions or {}
    origin, destination = positions.get(str(actor.id)), positions.get(str(target_id))
    if (str(actor.id) == str(target_id) or not origin or not destination
            or not any(str(entry['character_id']) == str(target_id) for entry in combat.turn_order or [])
            or max(abs(origin['x'] - destination['x']), abs(origin['y'] - destination['y'])) > 1):
        raise CombatManeuverError(400, '佯攻需要选择5尺内的另一名生物。')
    enemies = (session.game_state or {}).get('enemies') or []
    target = await resolve_attack_target(db, target_id, enemies, allow_auto_enemy=False, session=session)
    entity = next((e for e in enemies if str(e.get('id')) == str(target_id)), None)
    if entity is None:
        entity = await db.get(Character, target_id)
    dead = is_dead(entity) or (isinstance(entity, dict) and _get(entity, 'hp_current', 0) <= 0)
    if not target or entity is None or dead or plane_of(entity, session) != plane_of(actor, session):
        raise CombatManeuverError(400, '佯攻目标必须是同位面且仍存活的战斗角色。')
    maneuver = spend_declared_maneuver(actor, 'feinting')
    _apply_source_effect(actor, source_id=str(actor.id), combat=combat, effect=EFFECT)
    durations = deepcopy(actor.condition_durations or {})
    durations[EFFECT].update(target_id=str(target_id), target_name=target.name, turn_token=turn_token(combat), maneuver=maneuver)
    _write(actor, 'condition_durations', durations)
    state['bonus_action_used'] = True
    save_turn_state(combat, actor.id, state)
    narration = f'{actor.name}佯攻{target.name}：本回合对此目标的下一次攻击具有优势，命中追加优势骰伤害；未命中也会消耗机会。'
    log = {'type': 'maneuver', 'maneuver': 'feinting', 'actor_id': str(actor.id),
        'target_id': str(target_id), 'target_name': target.name, 'superiority_die': maneuver['die'],
        'expires': 'end_of_current_turn'}
    payload = {**log, 'action': 'maneuver', 'actor': actor.name, 'actor_name': actor.name,
        'actor_state': build_character_target_state(actor), 'class_resources': dict(actor.class_resources or {}),
        'turn_state': state, 'dice_remaining': actor.class_resources['superiority_dice_remaining'],
        'dice_result': log, 'special_action': log, 'narration': narration}
    return ManeuverResolution(narration=narration, payload=payload, log_dice_result=log)
