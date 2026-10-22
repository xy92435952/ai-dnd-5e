"""AI Sweeping Attack binds a visible second enemy to a server-authored plan."""
from copy import deepcopy

from services.combat_grid_service import chebyshev_distance
from services.combat_tactical_service import get_cover_analysis


def sweeping_plans(actor, target, *, candidates, positions, origin, grid_data, is_ranged):
    from services.combat_ai_maneuver_service import available_maneuvers
    from services.combat_ammunition_service import character_melee_reach
    from services.weapon_bond_service import plane_of
    if is_ranged or not origin or 'sweeping' not in available_maneuvers(actor):
        return []
    primary = positions.get(str(target['id']))
    reach = character_melee_reach(actor)
    eligible = [other for other in candidates if str(other['id']) != str(target['id'])
        and plane_of(actor) == plane_of(other)
        and chebyshev_distance(primary, positions[str(other['id'])]) <= 1
        and chebyshev_distance(origin, positions[str(other['id'])]) * 5 <= reach
        and not get_cover_analysis(grid_data or {}, origin, positions[str(other['id'])])['blocks_target']]
    # Candidate observations are visible enemies. Stable ordering avoids using
    # hidden AC or future dice to choose the beneficiary of a single hit.
    return [{'attack_maneuver': 'sweeping', 'maneuver_target_id': str(other['id']), 'bonus': 5,
        'reason': f"横扫攻击：命中后用1枚优势骰扫向{other.get('name', '相邻敌人')}；第二目标使用原攻击检定"}
        for other in sorted(eligible, key=lambda enemy: str(enemy['id']))[:2]]


async def choose_ai_sweep(db, *, session, combat, actor, pending, decision):
    from services.combat_hit_maneuver_service import sweeping_targets, choose_sweeping_attack
    from services.weapon_bond_service import plane_of
    identity = str(decision.get('maneuver_target_id') or '')
    target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == identity), None)
    if not target or plane_of(actor, session) != plane_of(target, session):
        return False
    targets = await sweeping_targets(db, session=session, combat=combat, character=actor, pending=pending)
    if not any(entry.is_enemy and str(entry.id) == identity for entry in targets):
        return False
    await choose_sweeping_attack(db, session=session, combat=combat, character=actor,
        pending=pending, target_id=identity)
    return True


async def finish_ai_sweep(db, *, session, combat, actor, pending, enemies):
    from services.combat_hit_maneuver_service import apply_sweeping_damage
    summary = await apply_sweeping_damage(db, session=session, combat=combat,
        character=actor, pending=pending, enemies=enemies)
    return {'name': 'sweeping', 'die': pending['maneuver']['die'],
        'damage_roll': deepcopy(summary['damage_roll']), 'effect': {'name': 'sweeping', **summary}}


def swept_target_states(session, maneuvers):
    from api.combat.legendary_actions import _enemy_target_state
    identities = {str((entry.get('effect') or {}).get('target_id'))
        for entry in maneuvers if entry.get('name') == 'sweeping'}
    return [_enemy_target_state(enemy) for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) in identities]
