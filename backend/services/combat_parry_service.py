"""Battle Master Parry belongs to one unapplied incoming melee hit."""
from fastapi import HTTPException

from services.battle_master_service import battle_master_level, known_maneuvers
from services.combat_action_rules_service import can_take_reaction
from services.combat_resistance_service import resolve_incoming_damage
from services.dnd_rules import get_effective_derived, roll_dice


def parry_option(actor, pending):
    if pending.get('is_attack') is False:
        return None
    level = battle_master_level(actor)
    if not level or 'parry' not in known_maneuvers(actor) or not can_take_reaction(actor):
        return None
    remaining = (actor.class_resources or {}).get('superiority_dice_remaining', 0)
    if (remaining <= 0 or pending.get('resolution_stage') != 'before_damage'
            or pending.get('damage_basis') != 'raw_v1' or pending.get('is_ranged') is not False):
        return None
    if str(pending.get('attacker_id')) == str(actor.id) or len(pending.get('events') or []) != 1:
        return None
    event = pending['events'][0]
    if not event.get('hit') or resolve_incoming_damage(actor, pending) <= 0:
        return None
    derived = get_effective_derived(actor)
    dex = derived.get('ability_modifiers', {}).get('dex', (int((actor.ability_scores or {}).get('dex', 10)) - 10) // 2)
    faces = 8 if level < 10 else 10 if level < 18 else 12
    return {'id': 'parry', 'type': 'parry', 'name': '招架', 'cost': '反应 + 1枚优势骰',
        'die': f'1d{faces}', 'faces': faces, 'dex_modifier': int(dex), 'remaining': remaining,
        'effect': f'掷1d{faces}{int(dex):+d}降低本次近战攻击伤害（最低减伤0），随后计算抗性；不改变命中。'}


def resolve_parry(actor, pending):
    option = parry_option(actor, pending)
    if not option:
        raise HTTPException(409, '本次触发不能使用招架，请刷新待处理反应。')
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    maneuver = spend_declared_maneuver(actor, 'parry')
    die = roll_dice(maneuver['die'])
    reduction = max(0, die['total'] + option['dex_modifier'])
    before = resolve_incoming_damage(actor, pending)
    after = resolve_incoming_damage(actor, pending, damage_prevented=reduction, reaction_type='parry')
    return {'damage_prevented': reduction, 'damage_before_reaction': before, 'damage_after_reaction': after,
        'actual_damage_prevented': before - after,
        'parry': {**maneuver, 'faces': option['faces'], 'rolls': die['rolls'], 'total': die['total'],
            'dex_modifier': option['dex_modifier'], 'reduction': reduction,
            'superiority_dice_remaining': actor.class_resources['superiority_dice_remaining']}}


def automatic_parry_option(session, combat, actor, pending):
    from services.character_control_service import is_ai_controlled
    from services.combat_turn_state_service import get_turn_state
    from services.dnd_rules import get_temporary_hp
    option = parry_option(actor, pending)
    if not option or not is_ai_controlled(session, actor):
        return None
    state = get_turn_state(combat, actor.id)
    if state.get('reaction_used'):
        return None
    if option['faces'] + option['dex_modifier'] <= 0:
        return None
    damage = resolve_incoming_damage(actor, pending)
    # Conserve dice on scratches; protect concentration or a potentially lethal
    # hit even when its absolute damage is small. The actual die remains random.
    if (damage < max(3, option['faces'] // 2 + option['dex_modifier'])
            and damage < actor.hp_current + get_temporary_hp(actor) and not actor.concentration):
        return None
    return option


def automatic_parry(session, combat, actor, pending):
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    if not automatic_parry_option(session, combat, actor, pending):
        return None
    effect = resolve_parry(actor, pending)
    state = get_turn_state(combat, actor.id)
    state['reaction_used'] = True
    save_turn_state(combat, actor.id, state)
    return effect
