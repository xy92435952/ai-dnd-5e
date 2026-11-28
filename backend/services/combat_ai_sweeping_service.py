"""AI Sweeping Attack binds a visible second enemy to a server-authored plan."""
from copy import deepcopy

from services.combat_grid_service import chebyshev_distance
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_tactical_service import get_cover_analysis
from services.enemy_sweep_shield_service import apply_sweep_shield_result, describe_sweep_shield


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


def attach_sweep(summary, index, sweep, *, waiting=False):
    entry = next(move for move in summary['maneuver_results']
        if move['name'] == 'sweeping' and move['attack_index'] == index)
    effect = {'name': 'sweeping', **deepcopy(sweep)}
    entry.update(damage_roll=deepcopy(sweep['damage_roll']), effect=effect)
    summary['sweeping_attack'] = deepcopy(effect)
    if waiting:
        return
    first = summary['attack_result'].get('maneuver') or {}
    if first.get('name') == 'sweeping' and first.get('attack_index') == index:
        summary['attack_result']['maneuver'] = deepcopy(entry)
    if absorption := sweep.get('enemy_absorption'):
        summary.setdefault('enemy_weapon_absorptions', []).append(deepcopy(absorption))
    if shield := sweep.get('enemy_shield'):
        summary.setdefault('enemy_weapon_shields', []).append(deepcopy(shield))
    if check := (sweep.get('target_state') or {}).get('concentration_check'):
        summary['concentration_checks'].append(deepcopy(check))
    if sweep.get('narration'):
        summary['narrations'].append(sweep['narration'])


async def _settle_ai_sweep(db, session, combat, actor, pending, prepared, defense):
    from services.combat_hit_maneuver_service import apply_sweeping_damage
    from services.enemy_shield_counterspell_service import _enemy

    shield = defense is not None and defense['type'] == 'shield'
    if shield:
        prepared = apply_sweep_shield_result(prepared, defense)
    if defense and defense['outcome'] == 'cancelled':
        return {**prepared, 'total_damage': 0, 'awaiting_damage': False, 'cancelled': True,
            'target_state': None, 'enemy_shield' if shield else 'enemy_absorption': defense,
            'narration': '原横扫伤害已取消，保留已付资源。'}
    if defense and not shield:
        resolved = defense['damage_resolution_components']
        prepared = {**prepared, 'total_damage': defense['reduced_damage'], 'awaiting_damage': False,
            'enemy_absorption': defense, 'damage_resolution_components': resolved,
            'resistance_applied': any(part['resistance_applied'] for part in resolved)}
    settled = await apply_sweeping_damage(db, session=session, combat=combat, character=actor,
        pending=pending, enemies=list((session.game_state or {}).get('enemies', [])), prepared=prepared)
    if shield:
        describe_sweep_shield(settled, _enemy(session, settled['target_id']))
    return settled


async def finish_ai_sweep(db, *, session, combat, actor, pending, continuation, previous_choices=()):
    from services.combat_damage_service import normalize_damage_type
    from services.combat_hit_maneuver_service import prepare_sweeping_damage
    from services.enemy_allied_ai_weapon_absorb_service import stage_allied_sweep_shield, stage_allied_weapon_absorb
    from services.enemy_shield_counterspell_service import _enemy

    enemies = list((session.game_state or {}).get('enemies', []))
    sweep = await prepare_sweeping_damage(db, session=session, combat=combat, character=actor,
        pending=pending, enemies=enemies)
    enemy = _enemy(session, sweep['target_id']) if sweep['target_is_enemy'] else None
    defense = None
    if enemy is not None and sweep['hit']:
        components = [{'damage': sweep['damage_before_resistance'],
            'damage_type': normalize_damage_type(sweep['damage_type']), 'magical': sweep.get('magical')}]
        subattack = {'sweep': sweep, 'damage_roll': sweep['damage_roll'],
            'components': components, 'maneuver_pending': deepcopy(pending)}
        waiting, defense = await stage_allied_sweep_shield(db, session=session, combat=combat, attacker=actor,
            enemy=enemy, continuation=continuation, subattack=subattack, previous_choices=previous_choices)
        if waiting is None and defense is None:
            waiting, defense = await stage_allied_weapon_absorb(db, session=session, combat=combat, attacker=actor,
                enemy=enemy, continuation=continuation, subattack=subattack, previous_choices=previous_choices)
        if waiting:
            return waiting
    settled = await _settle_ai_sweep(db, session, combat, actor, pending, sweep, defense)
    attach_sweep(continuation['return_summary'], continuation['attacks_completed'] - 1, settled)
    return None


async def finish_saved_ai_sweep(db, *, session, combat, actor, continuation, subattack, effect):
    summary = continuation['return_summary']
    settled = await _settle_ai_sweep(db, session, combat, actor, subattack['maneuver_pending'], subattack['sweep'], effect)
    attach_sweep(summary, continuation['attacks_completed'] - 1, settled)
    summary['narration'] = ' | '.join(summary['narrations'])
    summary['entity_positions'] = deepcopy(combat.entity_positions)
    if settled['target_state']:
        summary['target_results'] = [deepcopy(settled['target_state'])]
    state = get_turn_state(combat, actor.id)
    state['ai_attack_continuation'] = continuation
    save_turn_state(combat, actor.id, state)
    return {**summary, 'pending_save': False, 'pending_damage': False, 'pending_defense': False,
        'player_can_react': False, 'reaction_prompt': None,
        'concentration_check': next(reversed(summary['concentration_checks']), None)}


def swept_target_states(session, maneuvers):
    from api.combat.legendary_actions import _enemy_target_state
    identities = {str((entry.get('effect') or {}).get('target_id'))
        for entry in maneuvers if entry.get('name') == 'sweeping'}
    return [_enemy_target_state(enemy) for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) in identities]
