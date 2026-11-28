"""Use the original attack when Shield defends the secondary sweep."""


def choose_sweep_shield(session, combat, enemy, attack_roll, sweep, *, component_others):
    from services.enemy_shield_service import enemy_shield_payment_choice

    roll = {**attack_roll, 'target_ac': sweep['target_ac'], 'hit': sweep['hit']}
    return enemy_shield_payment_choice(session, combat, enemy, roll, component_others=component_others)


def sweep_shield_effect(window):
    from services.enemy_shield_counterspell_service import _effect

    return {**_effect(window, outcome=window.outcome), 'reaction_spent': True,
        'outcome': window.outcome, 'source': window.cast_state['parent_kind']}


def settle_sweep_shield(db, session, combat, enemy, window, summary):
    from services.enemy_shield_counterspell_service import _clear_defense
    from services.enemy_shield_service import apply_enemy_shield
    from services.instant_counterspell_service import record_resolution, save

    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)
    effect = sweep_shield_effect(window)
    if window.outcome == 'resolved':
        apply_enemy_shield(session, combat, enemy, window.cast_state['payment']['slot_level'])
        effect['new_ac'] = summary['target_ac'] + 5
    return apply_sweep_shield_result({**summary, **window.pending_snapshot['unblocked']}, effect)


def apply_sweep_shield_result(summary, effect):
    final = {**summary, 'awaiting_damage': False, 'enemy_shield': effect}
    if effect['hit_blocked']:
        final['target_ac'] = effect['new_ac']
    if effect['hit_blocked'] or effect['cancelled']:
        final.update(hit=False, damage_before_resistance=0, total_damage=0, resistance_applied=False)
    return final


def describe_sweep_shield(summary, enemy):
    from services.combat_enemy_damage_service import enemy_target_state

    name = summary['target_name']
    if summary['enemy_shield']['hit_blocked']:
        summary.update(target_state=enemy_target_state(enemy), narration=f"{name}施放护盾术，挡下横扫攻击。")
    else:
        summary['narration'] = f"{name}的护盾术被反制。{summary['narration']}"
