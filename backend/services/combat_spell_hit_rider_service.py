"""Raw melee spell hit riders, shared by confirmed, readied and AI spells."""
from copy import deepcopy

from services.combat_absorb_elements_service import eligible_absorb_rider
from services.combat_damage_bonus_service import apply_absorb_elements_damage_rider
from services.combat_spell_roll_service import spell_attack_is_ranged, spell_requires_attack_roll


def add_spell_hit_riders(*, caster, combat, spell_name, spell, attack_roll,
                        damage, dice_detail, components, roll_dice_func=None, session=None):
    if (not caster or not (attack_roll or {}).get('hit')
            or spell.get('aoe') or not spell_requires_attack_roll(spell_name, spell)
            or spell_attack_is_ranged(spell)):
        return damage, dice_detail, components
    enemy_caster = isinstance(caster, dict)
    if enemy_caster:
        if session is None or combat is None:
            return damage, dice_detail, components
        from services.enemy_shield_service import _saved_enemy
        caster = _saved_enemy(session, combat, str(caster.get('id') or ''))
        if caster is None:
            return damage, dice_detail, components
    instance = eligible_absorb_rider(caster, combat)
    if not instance:
        return damage, dice_detail, components
    if roll_dice_func is None:
        from services.dnd_dice import roll_dice as roll_dice_func
    rolls = []
    def capture(notation):
        rolled = roll_dice_func(notation)
        rolls.append({**deepcopy(rolled), 'notation': notation, 'source': 'absorb_elements',
            'damage_type': instance['damage_type'], 'label': '吸收元素附加伤害'})
        return rolled
    rider = apply_absorb_elements_damage_rider(attacker=caster, combat=combat, damage=0,
        extra_damage_notes=[], is_ranged=False, target_id='', target_is_enemy=False, enemies=[],
        apply_damage_with_resistance=lambda amount, *_: amount, roll_dice_func=capture,
        is_crit=bool(attack_roll.get('is_crit')), consume=not enemy_caster)
    if enemy_caster:
        from services.combat_absorb_elements_service import consume_enemy_absorb_rider
        consume_enemy_absorb_rider(session, combat, caster, instance)
    total = damage + rider.damage
    base_components = components or ([{'damage': damage, 'damage_type': None}] if damage > 0 else [])
    combined = [*base_components, *rider.damage_components]
    return total, {**dice_detail, 'total': total, 'damage_components': combined,
        'hit_rider_rolls': [*(dice_detail.get('hit_rider_rolls') or []), *rolls],
        'absorb_elements': {'damage_type': instance['damage_type'], 'damage_dice': instance['damage_dice'],
            'damage': rider.damage, 'is_crit': bool(attack_roll.get('is_crit'))}}, combined
