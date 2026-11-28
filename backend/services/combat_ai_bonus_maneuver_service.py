"""Bonus maneuvers compose with an AI action and survive its saved decision."""
from copy import deepcopy
from types import SimpleNamespace

from services.battle_master_service import battle_master_level, known_maneuvers


def available_bonus(actor, name):
    def value(key, default=None):
        return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)
    from services.combat_action_rules_service import is_slowed
    return bool(actor is not None and not is_slowed(actor) and battle_master_level(actor) and name in known_maneuvers(actor)
        and (value('class_resources', {}) or {}).get('superiority_dice_remaining', 0) > 0
        and not (value('turn_state', {}) or {}).get('bonus_action_used'))


def add_rally_options(options, *, actor, friends, positions, grid_data):
    if not available_bonus(actor, 'rally'):
        return
    from services.combat_rally_service import can_perceive_rally
    combat = SimpleNamespace(entity_positions=positions, grid_data=grid_data or {})
    candidates = [friend for friend in friends if str(friend['id']) != str(actor['id'])
        and 0 < friend.get('hp_current', 0) < (friend.get('hp_max') or (friend.get('derived') or {}).get('hp_max', 0))
        and not friend.get('temporary_hp')
        and can_perceive_rally(SimpleNamespace(**{**actor, 'conditions': actor.get('conditions') or []}),
            SimpleNamespace(**{**friend, 'conditions': friend.get('conditions') or []}), combat)]
    if not candidates:
        return
    target = min(candidates, key=lambda friend: friend['hp_current'] / (friend.get('hp_max') or friend['derived']['hp_max']))
    # Choose at most one companion, keeping attack/defend/withdraw alternatives.
    for plan in list(options):
        if plan['action_type'] not in {'attack', 'dodge', 'disengage', 'dash'} or plan.get('attack_maneuver'):
            continue
        options.append({**plan, 'bonus_maneuver': 'rally', 'bonus_target_id': str(target['id']),
            '_score': plan['_score'] + 12,
            'reason': f"先用附赠动作和1枚优势骰振奋{target.get('name', '负伤同伴')}，然后{plan['reason']}"})


async def apply_ai_bonus_plan(db, *, session, combat, actor, decision):
    decision = deepcopy(decision)
    if actor is None or decision.get('_bonus_maneuver_result') or decision.get('bonus_maneuver') != 'rally':
        return decision
    if decision.get('action_type') not in {'attack', 'dodge', 'disengage', 'dash'}:
        return decision
    from services.combat_maneuver_service import resolve_maneuver, CombatManeuverError
    try:
        result = await resolve_maneuver(db, session=session, combat=combat,
            maneuver_name='rally', target_id=decision.get('bonus_target_id'))
    except CombatManeuverError:
        # A no-longer-legal bonus does not cancel the independently legal action.
        return decision
    from models import GameLog
    db.add(GameLog(session_id=session.id, role='system', content=result.narration,
        dice_result=result.log_dice_result))
    decision['_bonus_maneuver_result'] = {key: deepcopy(result.payload[key]) for key in
        ('maneuver', 'actor_id', 'target_id', 'target_name', 'superiority_die',
            'superiority_die_roll', 'charisma_modifier', 'narration')}
    return decision


async def add_bonus_result(db, response, decision):
    bonus = (decision or {}).get('_bonus_maneuver_result')
    if response is None or not bonus:
        return response
    from models import Character
    from services.combat_temporary_hp_service import build_character_target_state
    result = {**response, 'bonus_maneuver_result': deepcopy(bonus),
        'narration': f"{bonus['narration']} {response.get('narration', '')}".strip()}
    target = await db.get(Character, bonus['target_id'])
    if target:
        # The main action may have caused later damage. Never replay the grant's
        # old HP snapshot over the final state received by another player.
        result['target_results'] = [entry for entry in response.get('target_results') or []
            if str(entry.get('target_id')) != str(target.id)] + [build_character_target_state(target)]
    return result
