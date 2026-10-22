"""AI companions use the same single bonus weapon attack as player knights."""
from sqlalchemy.orm.attributes import flag_modified

from services.combat_ammunition_service import choose_attack_weapon
from services.combat_attack_prepare_service import prepare_attack_roll
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_attack_damage_service import resolve_pending_attack_damage, apply_attack_damage_to_target
from services.combat_grid_service import chebyshev_distance
from services.combat_spell_roll_service import spell_action_cost
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.eldritch_knight_service import record_war_magic, war_magic_error


async def resolve_companion_war_magic(db, *, session, combat, character, spell, enemies, preferred_target_id=None):
    turn = get_turn_state(combat, character.id)
    record_war_magic(character, turn, is_cantrip=spell.get('level') == 0, action_cost=spell_action_cost(spell))
    if war_magic_error(character, turn):
        return None
    turn['action_used'] = True
    save_turn_state(combat, character.id, turn)
    positions = combat.entity_positions or {}
    origin = positions.get(str(character.id))
    if origin is None:
        return None
    targets = [enemy for enemy in enemies if enemy.get('hp_current', 0) > 0 and positions.get(str(enemy.get('id')))]
    targets.sort(key=lambda target: (str(target['id']) != str(preferred_target_id), chebyshev_distance(origin, positions[str(target['id'])])))
    prepared = None
    for target in targets:
        ranged = chebyshev_distance(origin, positions[str(target['id'])]) > 1
        weapon = choose_attack_weapon(character.equipment, is_ranged=ranged)
        if not weapon:
            continue
        try:
            prepared = await prepare_attack_roll(db, combat=combat, session=session, player=character,
                player_id=str(character.id), target_id=str(target['id']), action_type='ranged' if ranged else 'melee',
                is_offhand=False, d20_value=None, enemies=enemies, weapon_name=weapon.get('name'), use_war_magic=True)
        except CombatAttackRollError:
            continue
        break
    if prepared is None:
        return None
    if prepared.weapon_resource and prepared.weapon_resource.get('recoverable'):
        from services.combat_thrown_recovery_service import record_recoverable_thrown_weapon
        from services.weapon_bond_service import plane_of
        recovered_state = record_recoverable_thrown_weapon(session.game_state, character_id=str(character.id),
            character_name=character.name, weapon_resource=prepared.weapon_resource, source='war_magic', plane=plane_of(character, session))
        if recovered_state is not None:
            session.game_state = recovered_state
    result = {'feature': 'war_magic', 'attacker_id': str(character.id),
        'target_id': prepared.pending_attack['target_id'], 'attack': prepared.attack_roll_result,
        'damage': 0, 'weapon_resource': prepared.weapon_resource}
    if prepared.attack_roll_result['hit']:
        # This branch selects enemy stat blocks only; character defenses use
        # the active-hit confirmation phase before committing this rider.
        from services.eldritch_knight_service import record_eldritch_strike
        record_eldritch_strike(character, combat, prepared.pending_attack['target_id'])
        resolved = await resolve_pending_attack_damage(db, session=session, combat=combat, player=character,
            attacker_entity_id=str(character.id), pending=prepared.pending_attack, enemies=enemies,
            damage_values=None, has_ally_adjacent_to=lambda *_args: False)
        hp, concentration_log, target_state = await apply_attack_damage_to_target(db,
            session_id=str(session.id), enemies=enemies, target_id=resolved.target_id, target_is_enemy=True,
            damage=resolved.total_damage, session=session, is_critical=resolved.is_crit,
            attacker_id=str(character.id), is_melee=not prepared.pending_attack['is_ranged'])
        if concentration_log is not None:
            db.add(concentration_log)
        result.update(damage=resolved.total_damage, target_new_hp=hp, target_state=target_state,
            damage_roll=resolved.damage_roll_result)
    turn = get_turn_state(combat, character.id)
    turn.pop('pending_attack', None)
    save_turn_state(combat, character.id, turn)
    session.game_state = {**(session.game_state or {}), 'enemies': enemies}
    flag_modified(session, 'game_state')
    result['narration'] = (f"{character.name}以战争魔法攻击{prepared.target_name}，"
        + (f"造成{result['damage']}点伤害。" if prepared.attack_roll_result['hit'] else '未命中。'))
    return result
