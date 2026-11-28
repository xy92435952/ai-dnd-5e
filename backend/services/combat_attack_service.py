from __future__ import annotations

from typing import Optional

from services.combat_damage_origin_service import magical_origin
from services.combat_grid_service import distance_with_elevation
from services.dnd_rules import normalize_conditions, roll_attack, roll_dice, should_auto_crit_adjacent_target


class AttackResult:
    """单次攻击的完整结果"""

    def __init__(
        self,
        attack_roll: dict,
        damage: int,
        damage_roll: Optional[dict],
        narration: str,
        damage_type: str | None = None,
        damage_profile: tuple[dict, dict] | None = None,
        *,
        damage_magical: bool | None = None,
    ):
        self.attack_roll = attack_roll
        self.damage = damage
        self.damage_roll = damage_roll
        self.narration = narration
        self.damage_type = damage_type
        self.damage_profile = damage_profile
        self.damage_magical = damage_magical

    def to_dict(self) -> dict:
        return {
            "attack_result": self.attack_roll,
            "damage": self.damage,
            "damage_roll": self.damage_roll,
            "narration": self.narration,
        }


def resolve_melee_attack(
    attacker_derived: dict,
    target_derived: dict,
    advantage: bool = False,
    disadvantage: bool = False,
    is_ranged: bool = False,
    is_offhand: bool = False,
    attacker_conditions: list[str] | None = None,
    target_conditions: list[str] | None = None,
    distance: int = 1,
    attacker_entity=None,
    target_id: str | None = None,
    fear_visible: bool | None = None,
    combat=None,
    precision_attack=None,
    d20_roller=None,
    defer_damage=False,
    enemy_action=None,
    attack_positions=None,
) -> AttackResult:
    positions = attack_positions if attack_positions is not None else getattr(combat, 'entity_positions', None) or {}
    attacker_id = attacker_entity.get('id') if isinstance(attacker_entity, dict) else getattr(attacker_entity, 'id', None)
    proximity = distance_with_elevation(distance, positions.get(str(attacker_id)), positions.get(str(target_id)))
    if isinstance(attacker_entity, dict) and (enemy_action is not None or '_weapon_profile' not in attacker_derived):
        from services.combat_enemy_weapon_service import choose_enemy_action, enemy_action_derived
        if enemy_action is None:
            enemy_action = choose_enemy_action(attacker_entity, is_ranged=is_ranged, distance=distance, melee_only=not is_ranged)
        attacker_derived = enemy_action_derived({**attacker_entity, 'derived': attacker_derived}, enemy_action)
    if (attacker_entity is not None and not isinstance(attacker_entity, dict)
            and '_weapon_profile' not in attacker_derived and not attacker_derived.get('natural_weapon_damage')):
        from services.combat_weapon_profile_service import character_attack_profile
        attacker_derived = character_attack_profile(attacker_entity, attacker_derived,
            is_ranged=is_ranged, is_offhand=is_offhand)
    from services.combat_source_maneuver_service import goading_disadvantage
    goaded = goading_disadvantage(attacker_entity, target_id)
    feared = 'frightened' in normalize_conditions(attacker_conditions or []) and fear_visible is not False
    disadvantage = disadvantage or goaded or feared
    from services.combat_feinting_service import consume_feint, attach_feint
    feint = consume_feint(attacker_entity, target_id, combat)
    advantage = advantage or bool(feint)
    from services.combat_condition_service import get_attack_modifier_sources, get_defense_modifier_sources
    own_adv, own_dis = get_attack_modifier_sources(attacker_conditions or [], attacker_entity,
        target_id=target_id, fear_visible=fear_visible)
    from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
    if armor_roll_disadvantage(attacker_entity, (attacker_derived.get('_weapon_profile') or {}).get('ability')):
        own_dis.append(ARMOR_ROLL_REASON)
    target_adv, target_dis = get_defense_modifier_sources(target_conditions or [])
    weapon_range = None
    profile_range = (attacker_derived.get('_weapon_profile') or {}).get('range')
    if is_ranged and profile_range and not isinstance(attacker_entity, dict):
        from services.combat_weapon_range_service import weapon_range_details
        weapon_range = weapon_range_details(attacker_entity, profile_range['normal'], profile_range['long'],
            distance, derived=attacker_derived)
        if weapon_range['disadvantage']:
            own_dis.append('long range')
    # Prone grants advantage only within 5 feet, regardless of weapon type.
    if proximity > 1 and 'target prone' in target_adv:
        target_adv.remove('target prone')
        target_dis.append('target prone at range')
    advantage_sources = list(dict.fromkeys([*own_adv, *target_adv,
        *(['external advantage'] if advantage else [])]))
    disadvantage_sources = list(dict.fromkeys([*own_dis, *target_dis,
        *(['external disadvantage'] if disadvantage else [])]))
    advantage, disadvantage = bool(advantage_sources), bool(disadvantage_sources)
    crit_threshold = attacker_derived.get("crit_threshold", 20)
    attack_roll = roll_attack(
        {"derived": attacker_derived, "conditions": attacker_conditions or []},
        {"derived": target_derived, "conditions": target_conditions or []},
        is_ranged=is_ranged,
        advantage=advantage,
        disadvantage=disadvantage,
        crit_threshold=crit_threshold,
        **({'d20_roller': d20_roller} if d20_roller is not None else {}),
    )
    if precision_attack:
        from services.combat_attack_maneuver_service import add_precision_bonus
        attack_roll = add_precision_bonus(attack_roll, precision_attack)
    if enemy_action:
        attack_roll['enemy_action'] = {key: enemy_action[key] for key in
            ('name', 'type', 'attack_bonus', 'damage_dice', 'damage_type') if key in enemy_action}
    forced_crit = should_auto_crit_adjacent_target(target_conditions or [], distance=proximity)
    attack_roll.update(advantage=advantage and not disadvantage, disadvantage=disadvantage and not advantage,
        advantage_sources=advantage_sources, disadvantage_sources=disadvantage_sources)
    if weapon_range:
        attack_roll['weapon_range'] = weapon_range
    if goaded:
        attack_roll['goading_attack'] = True
    if forced_crit and attack_roll["hit"] and not attack_roll["is_crit"]:
        attack_roll = {
            **attack_roll,
            "is_crit": True,
            "forced_crit": "incapacitated_target",
        }

    attach_feint(attack_roll, feint)
    if forced_crit:
        attack_roll['critical_on_hit'] = 'incapacitated_target'
    if defer_damage:
        return AttackResult(attack_roll, 0, None, '', attacker_derived.get('damage_type'),
            damage_profile=(attacker_derived, target_derived))
    return resolve_rolled_attack_damage(attacker_derived, target_derived, attack_roll,
        is_ranged=is_ranged, is_offhand=is_offhand)


def resolve_rolled_attack_damage(attacker_derived, target_derived, attack_roll, *,
        is_ranged=False, is_offhand=False) -> AttackResult:
    """Resolve damage using a saved roll and weapon profile; never consume an attack again."""
    from services.combat_feinting_service import feint_damage
    damage = 0
    damage_roll = None

    if attack_roll["hit"]:
        hit_die = attacker_derived.get("hit_die", 8)
        mods = attacker_derived.get("ability_modifiers", {})
        raw_mod = mods.get("dex", 0) if is_ranged else mods.get("str", 0)
        dmg_mod = 0 if is_offhand and not attacker_derived.get("two_weapon_fighting", False) else raw_mod
        natural_damage = attacker_derived.get('natural_weapon_damage')
        profile = attacker_derived.get('_weapon_profile')
        use_gwf = bool((profile or {}).get('great_weapon_fighting')) and not attacker_derived.get('_manual_gwf')
        if profile:
            if use_gwf:
                from services.dnd_rules import roll_dice_gwf
                damage_roll = roll_dice_gwf(profile['dice'])
            elif profile.get('unarmed') or profile.get('static'):
                value = int(profile['dice'])
                damage_roll = {'rolls': [], 'bonus': value, 'total': value, 'notation': str(value)}
            else:
                damage_roll = roll_dice(profile['dice'])
        elif natural_damage:
            damage_roll = roll_dice(natural_damage)
        else:
            damage_roll = roll_dice(f"1d{hit_die}+{dmg_mod}")
        damage = damage_roll["total"]
        if profile and damage_roll.get('rolls'):
            # Combine weapon, critical and flat modifiers before the zero minimum.
            damage = sum(damage_roll['rolls']) + profile['modifier']
        if attack_roll["is_crit"]:
            if profile:
                extra = {'total': 0}
                if profile['base_dice']:
                    if use_gwf:
                        from services.dnd_rules import roll_dice_gwf
                        extra = roll_dice_gwf(profile['base_dice'])
                    else:
                        extra = roll_dice(profile['base_dice'])
                    damage_roll['critical_rolls'] = extra.get('rolls', [])
                    if use_gwf:
                        damage_roll['critical_gwf_rerolls'] = extra.get('gwf_rerolls', [])
                        damage_roll['critical_gwf_original_rolls'] = extra.get('gwf_original_rolls', extra.get('rolls', []))
            elif natural_damage:
                import re
                extra = roll_dice(re.match(r'\d+d\d+', natural_damage).group())
            else:
                extra = roll_dice(f"1d{hit_die}")
            damage += extra["total"]
        dueling_bonus = (profile or {}).get('dueling_bonus', 0)
        if dueling_bonus:
            damage += dueling_bonus
            damage_roll['dueling_bonus'] = dueling_bonus
        maneuver_damage = feint_damage(attack_roll)
        if maneuver_damage:
            damage += maneuver_damage['total']
            damage_roll['maneuver_damage'] = maneuver_damage
        damage = max(0, damage)

    narration = build_attack_narration(
        attacker_derived.get("name", "施动者"),
        target_derived.get("name", "目标"),
        attack_roll,
        damage,
    )
    return AttackResult(attack_roll, damage, damage_roll, narration, attacker_derived.get('damage_type'),
        damage_magical=magical_origin(attacker_derived.get('_weapon_profile')))


def build_attack_narration(
    actor_name: str,
    target_name: str,
    attack_roll: dict,
    damage: int,
) -> str:
    atk = attack_roll["attack_total"]
    ac = attack_roll["target_ac"]
    if attack_roll["is_crit"]:
        return f"💥 暴击！{actor_name} 对 {target_name} 造成 {damage} 点伤害！"
    if attack_roll["hit"]:
        return f"{actor_name} 攻击 {target_name}，命中！造成 {damage} 点伤害。（{atk} vs AC{ac}）"
    if attack_roll["is_fumble"]:
        return f"💀 {actor_name} 攻击 {target_name} 时大失手！武器差点脱手。"

    diff = ac - atk
    if diff <= 2:
        return f"{actor_name} 攻击 {target_name}，险些命中！{target_name} 勉强格挡住了攻击。（{atk} vs AC{ac}）"
    if diff <= 5:
        return f"{actor_name} 的攻击被 {target_name} 闪避。（{atk} vs AC{ac}）"
    return f"{actor_name} 的攻击完全没有威胁，{target_name} 轻松躲开。（{atk} vs AC{ac}）"
