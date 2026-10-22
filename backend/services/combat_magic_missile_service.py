"""Magic Missile's explicit Shield trigger and immunity, without an attack roll."""
from uuid import uuid4

from services.combat_spell_roll_service import AUTO_HIT_DAMAGE_SPELLS


def is_magic_missile(name, spell=None):
    names = [name, (spell or {}).get('name'), (spell or {}).get('name_en')]
    return any(str(value or '').strip().lower().replace('_', ' ') in AUTO_HIT_DAMAGE_SPELLS for value in names)


def shield_blocks_magic_missile(name, spell, target):
    conditions = target.get('conditions') if isinstance(target, dict) else getattr(target, 'conditions', None)
    return is_magic_missile(name, spell) and 'shield_spell' in (conditions or [])


def magic_missile_trigger(caster, target, *, spell_name):
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    return {'pending_reaction_id': str(uuid4()), 'trigger': 'magic_missile',
        'is_attack': False, 'damage_source': 'magic_missile', 'spell_name': spell_name,
        'attacker_id': str(caster.id), 'attacker_name': caster.name, 'target_id': str(target.id),
        'resolution_stage': 'before_hit_confirmation', 'incoming_damage': 0,
        'events': [{}], 'target_hp_before_damage': target.hp_current,
        'target_conditions_before_damage': list(target.conditions or []),
        'target_temporary_hp_before_damage': get_temporary_hp(target),
        'target_wild_shape_hp_before_damage': get_wild_shape_hp(target)}


def blocked_missile_result(target):
    """Report unchanged life state; never apply zero damage to a dying target."""
    from services.combat_temporary_hp_service import build_character_target_state
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    if isinstance(target, dict):
        state = {'target_id': str(target['id']), 'target_name': target.get('name', ''),
            'is_enemy': True, 'hp_current': target.get('hp_current', 0),
            'new_hp': target.get('hp_current', 0), 'conditions': list(target.get('conditions') or []),
            'concentration': target.get('concentration')}
    else:
        state = {**build_character_target_state(target), 'target_name': target.name,
            'is_enemy': False, 'spell_slots': dict(target.spell_slots or {}),
            'class_resources': dict(target.class_resources or {}),
            'condition_durations': dict(target.condition_durations or {}),
            'temporary_hp': get_temporary_hp(target), 'wild_shape_hp': get_wild_shape_hp(target)}
    state.update(damage=0, spell_blocked=True, blocked_by='shield', hp_after=state['hp_current'])
    return state, {'total': 0, 'spell_blocked': True, 'blocked_by': 'shield',
        'mechanical_summary': '护盾术抵消了本次魔法飞弹，未受到伤害。'}
