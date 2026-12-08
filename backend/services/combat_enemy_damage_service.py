"""One post-resistance injury for monsters, including temporary HP and concentration."""
from copy import deepcopy
from types import SimpleNamespace

from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.dnd_rules import get_temporary_hp, get_incapacitating_reasons
from services.dnd_character_rules import set_temporary_hp
from services.world_entity_reconciliation import enemy_life_state


def enemy_target_state(enemy):
    return {'target_id': str(enemy.get('id') or ''), 'target_name': enemy.get('name') or 'Enemy',
        'hp_current': enemy.get('hp_current', 0), 'new_hp': enemy.get('hp_current', 0),
        'conditions': deepcopy(enemy.get('conditions') or []),
        'condition_durations': deepcopy(enemy.get('condition_durations') or {}),
        'temporary_hp': get_temporary_hp(enemy), 'concentration': enemy.get('concentration'),
        'life_state': enemy_life_state(enemy), 'is_enemy': True, 'surrendered': enemy.get('surrendered') is True}


def apply_enemy_hit_points(enemy, damage, *, non_lethal=False):
    """Consume the same temp-HP pool as characters; resistance has already applied."""
    from services.combat_core_spell_service import wake_magical_sleep
    damage = max(0, int(damage or 0))
    before = max(0, int(enemy.get('hp_current', 0) or 0))
    temporary = get_temporary_hp(enemy)
    absorbed = min(temporary, damage)
    if absorbed:
        set_temporary_hp(enemy, temporary - absorbed, source=(enemy.get('class_resources') or {}).get('temporary_hp_source'))
    wake_magical_sleep(enemy, damage)
    enemy['hp_current'] = max(0, before - (damage - absorbed))
    if enemy['hp_current'] == 0 and damage > absorbed:
        if non_lethal and before > 0:
            enemy.update(dead=False, life_state='unconscious', surrendered=False)
            enemy['conditions'] = list(dict.fromkeys([*(enemy.get('conditions') or []), 'unconscious', 'prone']))
        elif not non_lethal:
            enemy.update(dead=True, life_state='dead', surrendered=False)
    return {'damage': damage, 'hp_before': before, 'hp_after': enemy['hp_current'],
        'temporary_hp_before': temporary, 'temporary_hp_after': temporary - absorbed,
        'damage_to_temporary_hp': absorbed, 'damage_to_hp': damage - absorbed}


async def apply_enemy_injury(db, *, enemy, damage, session=None, session_id=None, enemies=None,
        combat=None, injury=None, defer_concentration=False, roll_damage_save_for_injury=False,
        control_damage_checkpoint=None, non_lethal=False):
    """Settle an injury once inside the caller's transaction; never commit here.

    Sync environmental/retaliation calculators can pass their HP receipt in
    injury so this phase checks concentration without applying damage twice.
    Fresh HP deductions also settle their repeat save. Only synchronous HP
    receipts that bypassed this service need that save when they are finished.
    Shared damage captures the repeat save for its later aftermath phase.
    The supplied enemies list is the caller's authoritative working snapshot.
    """
    from services.combat_condition_service import check_concentration
    from services.indomitable_service import maybe_auto_reroll_save
    from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
    from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
    if enemies is None and session is not None:
        enemies = [enemy if str(item.get('id')) == str(enemy['id']) else item
            for item in (session.game_state or {}).get('enemies') or []]
    resolve_damage_save = injury is None or roll_damage_save_for_injury
    injury = deepcopy(injury) if injury is not None else apply_enemy_hit_points(enemy, damage, non_lethal=non_lethal)
    damage = injury['damage']
    identity = str(session_id or getattr(session, 'id', '') or '')
    spell = enemy.get('concentration')
    check, log = None, None
    updates, ready_clear = [], None
    if spell and not defer_concentration:
        reasons = get_incapacitating_reasons(enemy)
        if enemy.get('hp_current', 0) <= 0 or reasons:
            check = {'type': 'concentration', 'broke': True, 'automatic': True,
                'reason': 'dead' if enemy_life_state(enemy) == 'dead' else 'incapacitated',
                'reasons': reasons, 'spell_name': spell}
        elif damage > 0:
            rolled = check_concentration(enemy, damage)
            save = maybe_auto_reroll_save(enemy, rolled['roll_result'], is_enemy=True)
            save = maybe_use_legendary_resistance(enemy, save, reason='concentration')
            check = {**save, 'type': 'concentration', 'dc': rolled['dc'],
                'broke': not save['success'], 'spell_name': spell}
        if check:
            check['target_id'] = str(enemy['id'])
            check['target_name'] = enemy.get('name', 'Enemy')
            if check['broke']:
                from services.concentration_identity_service import end_concentration_identity
                end_concentration_identity(enemy)
                if session is not None:
                    updates = await clear_concentration_effects_for_caster(db, session, str(enemy['id']),
                        spell_name=spell, enemies=enemies)
                    from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
                    cleared = await clear_ready_spell_for_lost_concentration(db, session,
                        SimpleNamespace(id=str(enemy['id']), name=enemy.get('name', 'Enemy'), concentration=None),
                        concentration_spell_name=spell, reason='concentration_lost', triggered_by='damage')
                    if cleared: ready_clear = cleared.ready_action_failed
            if identity:
                outcome = '失去' if check['broke'] else '维持'
                detail = ('（失去行动能力）' if check.get('automatic') else f"（体质豁免 {check['total']} vs DC{check['dc']}）")
                log = GameLog(session_id=identity, role='system', log_type='dice',
                    content=f"{enemy.get('name', '敌人')}{outcome}了【{spell}】的专注{detail}。", dice_result=deepcopy(check))
                db.add(log)
    damage_save = None
    if resolve_damage_save:
        from services.combat_control_damage_save_service import settle_control_damage_save
        damage_save = await settle_control_damage_save(db, session, enemy, damage, combat=combat, enemies=enemies,
            choice_checkpoint=control_damage_checkpoint, defer_automatic=control_damage_checkpoint is not None)
    if session is not None:
        current = list((session.game_state or {}).get('enemies') or []) if enemies is None else enemies
        if enemies is None:
            current = [enemy if str(item.get('id')) == str(enemy['id']) else item for item in current]
        session.game_state = {**(session.game_state or {}), 'enemies': current}
        if hasattr(session, '_sa_instance_state'): flag_modified(session, 'game_state')
    target = enemy_target_state(enemy)
    if damage_save:
        target['condition_damage_save'] = damage_save
    if injury['temporary_hp_before'] or injury['damage_to_temporary_hp']:
        target['damage_result'] = injury
    if check: target['concentration_check'] = deepcopy(check)
    if updates: target['concentration_effect_updates'] = updates
    if ready_clear: target['ready_action_failed'] = ready_clear
    return {'target_state': target, 'damage_result': injury, 'concentration_check': check, 'concentration_log': log}


async def finish_enemy_injury_result(db, session, enemies, result, *, combat=None):
    """Complete a synchronous HP receipt without a second HP deduction."""
    if not result or not result.get('damage_result'):
        return result
    enemy = next((item for item in enemies if str(item.get('id')) == str(result.get('target_id'))), None)
    if enemy is None:
        return result
    injury = await apply_enemy_injury(db, session=session, enemy=enemy, enemies=enemies,
        combat=combat, damage=result['damage_result']['damage'], injury=result['damage_result'],
        roll_damage_save_for_injury=True)
    result.update(target_state=injury['target_state'], concentration_check=injury['concentration_check'])
    if injury['target_state'].get('concentration_effect_updates'):
        result['concentration_effect_updates'] = injury['target_state']['concentration_effect_updates']
    return result
