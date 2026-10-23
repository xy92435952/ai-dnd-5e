"""Persistent 2014 Mage Armor. This is an alternative AC formula, not +3 AC."""
from fastapi import HTTPException
from uuid import uuid4

from services.armor_rules_service import equipped_armor, equipped_shield


def field(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def put(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)


def wearing_armor(entity):
    from services.wild_shape_service import active_form
    return not active_form(entity) and bool(equipped_armor(field(entity, 'equipment', {})))


def active_mage_armor(entity):
    effect = (field(entity, 'condition_durations', {}) or {}).get('mage_armor')
    return effect if ('mage_armor' in (field(entity, 'conditions', []) or [])
                      and isinstance(effect, dict) and effect.get('duration_rounds', 0) > 0
                      and not wearing_armor(entity)) else None


def end_mage_armor(entity):
    durations = dict(field(entity, 'condition_durations', {}) or {})
    had_effect = 'mage_armor' in durations
    durations.pop('mage_armor', None)
    put(entity, 'condition_durations', durations)
    put(entity, 'conditions', [c for c in field(entity, 'conditions', []) or [] if c != 'mage_armor'])
    return had_effect


def end_mage_armor_on_equipment_change(entity):
    if wearing_armor(entity):
        return end_mage_armor(entity)
    return False


def mage_armor_derived(entity, derived):
    if not active_mage_armor(entity):
        return derived
    from services.wild_shape_service import active_form
    shield = 0 if active_form(entity) else 2 * int(equipped_shield(field(entity, 'equipment', {})))
    candidate = 13 + int((derived.get('ability_modifiers') or {}).get('dex', 0)) + shield
    # AC additions explicitly recorded by the calculation remain additions to
    # either formula. Shield spell and Evasive Footwork are applied downstream.
    baseline = derived.get('calculated_ac')
    if baseline is not None and not active_form(entity):
        candidate += int(derived.get('ac', baseline)) - int(baseline)
    return {**derived, 'ac': max(int(derived.get('ac', 10)), candidate),
            'mage_armor_ac': candidate}


async def validate_mage_armor(db, *, session, caster, caster_id, target_ids, positions, grid):
    from services.character_roster import CharacterRoster
    from services.combat_core_spell_service import sight_blocked
    from services.combat_grid_service import chebyshev_distance
    if session is None or isinstance(caster, dict):
        raise HTTPException(400, '魔法护甲目前支持队伍角色目标；怪物与场景 NPC 的自愿施法尚未接入。')
    ids = list(dict.fromkeys(target_ids or [str(caster_id)]))
    if len(ids) != 1:
        raise HTTPException(400, '魔法护甲只能选择一名目标。')
    party = {str(c.id): c for c in await CharacterRoster(db, session).party()}
    target = party.get(str(ids[0]))
    if target is None:
        raise HTTPException(400, '请选择队友或自己作为魔法护甲目标。')
    if 'dead' in (target.conditions or []) or int((target.death_saves or {}).get('failures', 0)) >= 3:
        raise HTTPException(400, '魔法护甲不能对已经死亡的目标施放。')
    if wearing_armor(target):
        raise HTTPException(400, '目标正在穿戴护甲，请先卸下护甲；盾牌不受此限制。')
    origin, point = positions.get(str(caster_id)), positions.get(str(ids[0]))
    if not origin or not point or chebyshev_distance(origin, point) > 1 or sight_blocked(grid, origin, point):
        raise HTTPException(400, '魔法护甲需要触及目标（5 尺内且没有实体阻隔）。')
    from services.weapon_bond_service import plane_of
    if plane_of(caster, session) != plane_of(target, session):
        raise HTTPException(400, '魔法护甲目标必须位于同一位面。')
    return [str(ids[0])]


def apply_mage_armor(target, caster_id, *, duration_rounds=4800, spell_level=1):
    # Recasting refreshes one instance; equal spell effects never stack.
    put(target, 'conditions', list(dict.fromkeys([*(field(target, 'conditions', []) or []), 'mage_armor'])))
    put(target, 'condition_durations', {**(field(target, 'condition_durations', {}) or {}),
        'mage_armor': {'source_id': str(caster_id), 'duration_rounds': duration_rounds,
                       'spell_name': 'Mage Armor', 'spell_level': spell_level, 'effect_id': str(uuid4())}})
    return mage_armor_target_state(target)


def mage_armor_target_state(target):
    from services.dnd_character_rules import get_effective_derived
    derived = get_effective_derived(target)
    return {'target_id': str(field(target, 'id')), 'target_name': field(target, 'name'),
            'hp_current': field(target, 'hp_current'), 'new_hp': field(target, 'hp_current'),
            'conditions': field(target, 'conditions'), 'condition_durations': field(target, 'condition_durations'),
            'derived': derived, 'ac': derived.get('ac')}
