"""Server-owned AI choices dispatched through the ordinary durable commands."""
from fastapi import HTTPException


async def automatic_riposte_choice(db, session, combat, actor, pending):
    from services.character_control_service import is_ai_controlled
    from services.combat_riposte_service import riposte_option
    from services.combat_incoming_attack_service import incoming_damage_source
    from services.weapon_bond_service import plane_of
    if not actor or not session or not is_ai_controlled(session, actor):
        return None
    target = await incoming_damage_source(db, session, pending['attacker_id'])
    from services.combat_banishment_service import is_banished
    if is_banished(actor) or is_banished(target):
        return 'decline'
    hp = target.get('hp_current', 0) if isinstance(target, dict) else getattr(target, 'hp_current', 0)
    return ('riposte' if target and hp > 0 and riposte_option(actor, combat, pending)
        and plane_of(actor, session) == plane_of(target, session) else 'decline')


async def require_automatic_riposte(db, session, combat, actor, req, pending):
    choice = await automatic_riposte_choice(db, session, combat, actor, pending) if pending else None
    if choice != req.reaction_type:
        raise HTTPException(409, 'AI反应或角色控制权已改变，请刷新当前选择。')


def use_evasive_for_ai_route(session, combat, actor, route):
    from services.character_control_service import is_ai_controlled
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_evasive_service import validate_evasive
    from services.combat_opportunity_attack_service import movement_prevents_opportunity
    from services.combat_enemy_weapon_service import choose_enemy_action, enemy_action_reach
    from services.combat_turn_state_service import get_turn_state
    from services.combat_grid_service import chebyshev_distance
    from services.weapon_bond_service import plane_of
    if isinstance(actor, dict):
        return False
    try:
        validate_evasive(actor)
    except HTTPException:
        return False
    from services.dnd_rules import normalize_conditions
    if not is_ai_controlled(session, actor) or 'blinded' in normalize_conditions(actor.conditions or []):
        return False
    moving_state = get_turn_state(combat, actor.id)
    # React only to visible, currently available opportunity threats along the
    # validated route. Do not inspect hidden Ready conditions to predict attacks.
    from services.combat_core_spell_service import sight_blocked
    for enemy in (session.game_state or {}).get('enemies', []):
        position = (combat.entity_positions or {}).get(str(enemy.get('id')))
        if (not position or enemy.get('hp_current', 0) <= 0 or not can_take_reaction(enemy)
                or get_turn_state(combat, enemy['id']).get('reaction_used')
                or movement_prevents_opportunity(enemy, actor, moving_state)
                or plane_of(actor, session) != plane_of(enemy, session)
                or sight_blocked(combat.grid_data or {}, route['start'], position)
                or set(normalize_conditions(enemy.get('conditions') or [])) & {'hidden', 'invisible'}):
            continue
        old = route['start']
        for leg in route['legs']:
            action = choose_enemy_action(enemy, distance=chebyshev_distance(old, position), melee_only=True)
            reach = enemy_action_reach(action) / 5
            new = leg['to']
            if chebyshev_distance(old, position) <= reach < chebyshev_distance(new, position):
                return True
            old = new
    return False
