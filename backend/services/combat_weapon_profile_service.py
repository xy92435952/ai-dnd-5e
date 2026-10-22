"""Selected physical weapon statistics, independent of a class's Hit Die."""
import re

from services.dnd_data import WEAPONS
from services.combat_attack_roll_service import CombatAttackRollError


def weapon_data(weapon):
    if not weapon:
        return {}
    name = weapon.get('name')
    catalog = WEAPONS.get(name) or next((row for row in WEAPONS.values() if row.get('zh') == name), {})
    return {**catalog, **weapon}


def build_weapon_profile(derived, weapon, *, is_ranged=False, is_offhand=False):
    """Snapshot dice, flat damage, damage type and ability for the chosen attack.

    Missing melee equipment is a normal unarmed strike (1 + Strength), never
    the class Hit Die. Natural-form damage already includes its own modifier.
    """
    data = weapon_data(weapon)
    mods = derived.get('ability_modifiers') or {}
    strength, dexterity = int(mods.get('str', 0)), int(mods.get('dex', 0))
    properties = data.get('properties') or []
    if isinstance(properties, str):
        properties = [properties]
    properties = [str(prop).lower() for prop in properties]
    finesse = any('finesse' in prop or '灵巧' in prop for prop in properties)
    weapon_type = str(data.get('type', '')).lower()
    melee_thrown = is_ranged and ('melee' in weapon_type or '近战' in weapon_type)
    ability = 'dex' if is_ranged and not melee_thrown else 'str'
    if finesse:
        ability = 'dex' if dexterity > strength else 'str'
    modifier = dexterity if ability == 'dex' else strength
    key = 'ranged_attack_bonus' if is_ranged else 'attack_bonus'
    baseline = dexterity if is_ranged else strength
    attack_bonus = int(derived.get(key, int(derived.get('proficiency_bonus', 2)) + baseline)) + modifier - baseline
    if melee_thrown:
        # Archery applies to ranged weapons, not a melee weapon being thrown.
        attack_bonus -= int((derived.get('style_effects') or {}).get('ranged_attack_bonus', 0))
    if not weapon:
        if is_ranged:
            raise CombatAttackRollError(400, '请先拿出远程或投掷武器。')
        value = max(0, 1 + strength)
        return {'name': '徒手攻击', 'dice': str(value), 'base_dice': None, 'hit_die': 0,
            'modifier': value, 'attack_bonus': attack_bonus, 'ability': 'str',
            'damage_type': 'bludgeoning', 'unarmed': True, 'sneak_attack_eligible': False}
    damage = str(data.get('damage') or '').strip().lower().replace(' ', '')
    match = re.fullmatch(r'(\d+)d(\d+)([+-]\d+)?', damage)
    if not match or int(match.group(1)) < 1 or int(match.group(2)) < 2:
        raise CombatAttackRollError(400, '该武器缺少有效伤害数据，请先修复装备记录。')
    flat = int(match.group(3) or 0)
    if data.get('natural'):
        modifier = 0  # The form's authored damage already contains its ability.
    elif is_offhand and not derived.get('two_weapon_fighting'):
        modifier = min(0, modifier)
    base = f'{match.group(1)}d{match.group(2)}'
    return {'name': weapon.get('zh') or weapon.get('name'), 'dice': f'{base}{flat + modifier:+}',
        'base_dice': base, 'hit_die': int(match.group(2)), 'modifier': flat + modifier,
        'attack_bonus': attack_bonus, 'ability': ability,
        'damage_type': data.get('damage_type', 'bludgeoning'), 'unarmed': False,
        'sneak_attack_eligible': finesse or 'ranged' in weapon_type or '远程' in weapon_type,
        'two_handed': any('two-handed' in prop or '双手' in prop for prop in properties)}


def with_weapon_profile(derived, weapon, *, is_ranged=False, is_offhand=False):
    profile = build_weapon_profile(derived, weapon, is_ranged=is_ranged, is_offhand=is_offhand)
    return {**derived, 'ranged_attack_bonus' if is_ranged else 'attack_bonus': profile['attack_bonus'],
        'damage_type': profile['damage_type'], '_weapon_profile': profile}


def character_attack_profile(actor, derived, *, is_ranged=False, is_offhand=False):
    """Default held weapon for AI/readied/opportunity character attacks."""
    from services.combat_ammunition_service import choose_attack_weapon
    equipment = getattr(actor, 'equipment', None) or {}
    weapon = choose_attack_weapon(equipment, is_ranged=is_ranged)
    return with_weapon_profile(derived, weapon, is_ranged=is_ranged, is_offhand=is_offhand)
