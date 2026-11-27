"""One original Chromatic Orb choice and typed roll, independent of live catalog.

Rules: user-provided PHB2014 Chinese translation, printed page174. Ready binds
the choice at its paid declaration under the project's saved-cast contract.
Callers own payments, checkpoints and transactions. Never manufacture this
plan for an older paid frame that did not preserve its chosen damage type.
"""
from copy import deepcopy

from fastapi import HTTPException


SPELL_ID = '5e_2014:spell:chromatic-orb'
DAMAGE_TYPES = ('acid', 'cold', 'fire', 'lightning', 'poison', 'thunder')


def is_chromatic_orb(spell_name=None, spell=None):
    spell = spell or {}
    if spell.get('rules_version', '5e_2014') != '5e_2014':
        return False
    names = (spell_name, spell.get('name'), spell.get('name_en'))
    return any(str(name or '').strip().casefold() in {'chromatic orb', '繁彩球'} for name in names)


def prepare_chromatic_orb_plan(spell, spell_level, damage_type):
    """Create a new unpaid declaration's plan; a missing choice is not a default."""
    if not is_chromatic_orb(spell=spell):
        if damage_type is not None:
            raise HTTPException(400, '只有繁彩球可以选择本次元素伤害类型。')
        return None
    if not isinstance(damage_type, str) or damage_type not in DAMAGE_TYPES:
        raise HTTPException(400, '请为繁彩球选择酸、冷、火、电、毒或雷鸣中的一种伤害类型。')
    if type(spell_level) is not int or not 1 <= spell_level <= 9:
        raise HTTPException(400, '繁彩球需要 1–9 环法术位。')
    return {'version': 1, 'spell_id': SPELL_ID, 'spell_level': spell_level,
            'damage_type': damage_type, 'damage_dice': f'{spell_level + 2}d8'}


def _saved_plan(plan):
    if (not isinstance(plan, dict) or type(plan.get('version')) is not int
            or plan.get('version') != 1 or plan.get('spell_id') != SPELL_ID
            or type(plan.get('spell_level')) is not int or not 1 <= plan['spell_level'] <= 9
            or plan.get('damage_type') not in DAMAGE_TYPES
            or plan.get('damage_dice') != f"{plan['spell_level'] + 2}d8"):
        raise HTTPException(409, '繁彩球原施法的元素或伤害计划缺失或不兼容；保留待处理记录，请核实存档。')
    return plan


def bind_chromatic_orb_plan(spell, plan):
    """Bind the saved type without interpreting six alternatives as components."""
    plan = _saved_plan(plan)
    if not is_chromatic_orb(spell=spell):
        raise HTTPException(409, '繁彩球伤害计划与原法术身份不一致。')
    bound = deepcopy(spell)
    bound.pop('damage_types', None)
    bound.pop('damage_components', None)
    bound['damage_type'] = plan['damage_type']
    return bound


def require_bound_chromatic_orb(spell, plan, spell_level):
    """Check the original typed cast before opening or resuming a defense."""
    plan = _saved_plan(plan)
    if (not is_chromatic_orb(spell=spell) or plan['spell_level'] != spell_level
            or spell.get('damage_type') != plan['damage_type']):
        raise HTTPException(409, '原繁彩球的环位或元素已改变，请刷新。')
    return plan


def resolve_chromatic_orb_damage(plan, *, roll_dice_func=None):
    """Roll once at the existing raw-damage checkpoint, never during recovery.

    SpellService.resolve_damage reads today's catalog and can pretype a choice
    incorrectly. This callback reads only the original level/type/notation.
    Critical extra dice remain the caller's existing critical-damage step.
    """
    plan = _saved_plan(plan)
    if roll_dice_func is None:
        from services.dnd_rules import roll_dice as roll_dice_func
    base = roll_dice_func(plan['damage_dice'])
    amount = int(base['total'])
    component = {'damage': amount, 'damage_type': plan['damage_type'], 'magical': True,
                 'notation': plan['damage_dice'], 'rolls': list(base.get('rolls') or [])}
    return amount, {'base_roll': deepcopy(base), 'extra_rolls': [], 'total': amount,
                    'damage_type': plan['damage_type'], 'damage_components': [component]}


async def validate_chromatic_orb_targets(db, *, spell, session, caster, caster_id,
        target_ids, enemies, positions, grid):
    """Check fresh/unpaid selections or release; paid raw facts are not reselected."""
    if not is_chromatic_orb(spell=spell):
        return list(target_ids or [])
    from services.combat_spell_target_service import validate_creature_spell_targets
    return await validate_creature_spell_targets(db, session=session, caster=caster,
        caster_id=caster_id, target_ids=target_ids, enemies=enemies, positions=positions,
        grid=grid, spell_range=18, max_targets=1, require_visible=True)
