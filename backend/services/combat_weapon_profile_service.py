"""Selected physical weapon statistics, independent of a class's Hit Die."""
import re

from services.combat_attack_roll_service import CombatAttackRollError
from services.weapon_grip_service import weapon_data, attack_grip, two_handed_damage
from services.combat_damage_origin_service import weapon_damage_origin, unarmed_damage_origin


def dueling_damage_bonus(derived, weapon, equipment):
    """Capture the single one-handed melee weapon before a throw removes it.

    A shield or held nonweapon does not disqualify Dueling. Stowed weapons do
    not count; natural weapons, unarmed strikes and unknown grips do not gain
    a bonus merely because the character has a cached fighting-style flag.
    """
    if not weapon or equipment is None:
        return 0
    data = weapon_data(weapon)
    kind = str(data.get('type', '')).lower()
    properties = data.get('properties') or []
    if isinstance(properties, str):
        properties = [properties]
    two_handed = any('two-handed' in str(prop).lower() or 'two handed' in str(prop).lower()
        or '双手' in str(prop) for prop in properties)
    if (data.get('natural') or ('melee' not in kind and '近战' not in kind)
            or two_handed or data.get('grip', 'one_handed') != 'one_handed'):
        return 0
    held = [item for item in equipment.get('weapons', []) if isinstance(item, dict) and item.get('equipped')]
    if len(held) != 1:
        return 0
    selected = held[0]
    quantity = selected.get('quantity', 1)
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        return 0  # An invalid legacy inventory record cannot establish a grip.
    same_weapon = (selected.get('instance_id') == weapon['instance_id'] if weapon.get('instance_id')
        else selected.get('name') == weapon.get('name'))
    return max(0, int(derived.get('melee_damage_bonus', 0))) if same_weapon else 0


def build_weapon_profile(derived, weapon, *, is_ranged=False, is_offhand=False, equipment=None, actor=None):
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
            'damage_type': 'bludgeoning', 'magical': unarmed_damage_origin(actor),
            'unarmed': True, 'sneak_attack_eligible': False}
    damage = str(data.get('damage') or '').strip().lower().replace(' ', '')
    grip = attack_grip(data, is_ranged=is_ranged, equipment=equipment,
        extra_hands=derived.get('_attack_extra_hands', 0))
    if grip == 'two_handed' and two_handed_damage(data) and not is_ranged:
        # Preserve authored magic flat modifiers while replacing the weapon die.
        damage = two_handed_damage(data)
    match = re.fullmatch(r'(\d+)d(\d+)([+-]\d+)?', damage)
    if not match or int(match.group(1)) < 1 or int(match.group(2)) < 2:
        raise CombatAttackRollError(400, '该武器缺少有效伤害数据，请先修复装备记录。')
    flat = int(match.group(3) or 0)
    if data.get('natural'):
        modifier = 0  # The form's authored damage already contains its ability.
    elif is_offhand and not derived.get('two_weapon_fighting'):
        modifier = min(0, modifier)
    from services.combat_weapon_range_service import weapon_ranges
    normal_range, maximum_range = weapon_ranges(weapon) if is_ranged else (None, None)
    base = f'{match.group(1)}d{match.group(2)}'
    return {**({'range': {'normal': normal_range, 'long': maximum_range}} if is_ranged else {}),
        'name': weapon.get('zh') or weapon.get('name'), 'dice': f'{base}{flat + modifier:+}',
        'base_dice': base, 'hit_die': int(match.group(2)), 'modifier': flat + modifier,
        'attack_bonus': attack_bonus, 'ability': ability,
        'damage_type': data.get('damage_type', 'bludgeoning'), 'unarmed': False,
        'magical': weapon_damage_origin(weapon),
        'dueling_bonus': dueling_damage_bonus(derived, {**weapon, 'grip': grip}, equipment),
        'sneak_attack_eligible': finesse or 'ranged' in weapon_type or '远程' in weapon_type,
        'grip': grip, 'two_handed': grip == 'two_handed',
        'great_weapon_fighting': bool(grip == 'two_handed' and not is_ranged and not data.get('natural')
            and ('melee' in weapon_type or '近战' in weapon_type)
            and (derived.get('style_effects') or {}).get('reroll_low'))}


def with_weapon_profile(derived, weapon, *, is_ranged=False, is_offhand=False, equipment=None, actor=None):
    profile = build_weapon_profile(derived, weapon, is_ranged=is_ranged, is_offhand=is_offhand,
        equipment=equipment, actor=actor)
    return {**derived, 'ranged_attack_bonus' if is_ranged else 'attack_bonus': profile['attack_bonus'],
        'damage_type': profile['damage_type'], '_weapon_profile': profile}


def character_attack_profile(actor, derived, *, is_ranged=False, is_offhand=False):
    """Default held weapon for AI/readied/opportunity character attacks."""
    from services.combat_ammunition_service import choose_attack_weapon
    equipment = getattr(actor, 'equipment', None) or {}
    weapon = choose_attack_weapon(equipment, is_ranged=is_ranged)
    return with_weapon_profile(derived, weapon, is_ranged=is_ranged, is_offhand=is_offhand,
        equipment=equipment, actor=actor)
