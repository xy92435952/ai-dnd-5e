from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.dnd_rules import get_effective_derived
from services.combat_attack_damage_service import apply_attack_damage_to_target
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_damage_bonus_service import (
    apply_absorb_elements_damage_rider,
    apply_sustained_damage_effects,
)
from services.combat_grid_service import chebyshev_distance
from services.combat_guiding_bolt_service import consume_guiding_bolt_condition
from services.combat_service import CombatService
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_two_weapon_service import validate_two_weapon_fighting_equipment
from services.session_access_service import assert_character_in_session

svc = CombatService()


@dataclass
class OffhandAttackResult:
    narration: str
    attack_result: dict[str, Any]
    damage: int
    damage_roll: dict[str, Any] | None
    target_id: str
    target_new_hp: int | None
    target_state: dict[str, Any] | None
    concentration_log: Any | None
    turn_state: dict[str, Any]
    extra_damage_notes: list[str]
    combat_over: bool
    outcome: str | None
    damage_evidence: dict[str, Any] = field(default_factory=dict)


async def resolve_offhand_attack(
    db,
    *,
    session_id: str,
    session,
    combat,
    player,
    player_id: str,
    player_name: str,
    target_id: str | None,
    state: dict[str, Any],
    enemies: list[dict[str, Any]],
    combat_service: CombatService = svc,
    flag_modified_func: Callable[[Any, str], None] = flag_modified,
    save_turn_state_func: Callable[[Any, str, dict[str, Any]], None] = save_turn_state,
) -> OffhandAttackResult:
    turn_state = get_turn_state(combat, player_id)
    from services.combat_turn_state_service import attacks_this_turn
    if attacks_this_turn(turn_state) <= 0:
        raise CombatAttackRollError(400, "副手攻击需要先完成本回合的主手攻击")
    if turn_state.get("bonus_action_used"):
        raise CombatAttackRollError(400, "本回合附赠行动已用尽")
    validate_two_weapon_fighting_equipment(player)

    target = await _resolve_offhand_target(db, session=session, target_id=target_id, enemies=enemies)
    if not target:
        raise CombatAttackRollError(400, "没有可攻击的目标")

    advantage = False
    if "guiding_bolt" in target["conditions"]:
        advantage = True
        await consume_guiding_bolt_condition(
            db,
            target_id=target["id"],
            target_is_enemy=target["is_enemy"],
            enemies=enemies,
            session=session,
        )
        target["conditions"] = [
            condition for condition in target["conditions"]
            if condition != "guiding_bolt"
        ]

    from services.combat_fear_service import fear_in_sight
    from services.combat_two_weapon_service import select_offhand_weapon
    from services.combat_weapon_profile_service import with_weapon_profile
    attack_derived = with_weapon_profile(get_effective_derived(player), select_offhand_weapon(player, turn_state),
        is_offhand=True, equipment=player.equipment or {}, actor=player)
    from services.combat_distracting_service import consume_distracting
    if await consume_distracting(db, session=session, combat=combat, target_id=target['id'], attacker_id=player_id, enemies=enemies):
        advantage = True
    attack = combat_service.resolve_melee_attack(
        combat=combat,
        attacker_derived=attack_derived,
        attacker_entity=player, target_id=target['id'],
        fear_visible=await fear_in_sight(db, player, combat=combat, session=session),
        target_derived=target["derived"],
        advantage=advantage,
        is_offhand=True,
        attacker_conditions=list(getattr(player, "conditions", None) or []) if player else [],
        target_conditions=target["conditions"],
        distance=chebyshev_distance(
            (getattr(combat, "entity_positions", None) or {}).get(str(player_id), {}),
            (getattr(combat, "entity_positions", None) or {}).get(str(target["id"]), {}),
        ),
    )

    concentration_log = None
    target_new_hp = None
    target_state = None
    extra_damage_notes: list[str] = []
    damage = attack.damage
    if attack.attack_roll["hit"]:
        player_derived = player.derived or {} if player else {}
        damage_type = attack_derived['damage_type']
        def resistance_func(amount, *_args):
            return amount  # Defend the complete typed hit once, after riders.
        from services.combat_sustained_source_service import capture_sustained_damage_context
        sustained_context = await capture_sustained_damage_context(
            db, attacker=player, attacker_id=player_id, target_id=target['id'],
            target_is_enemy=target['is_enemy'], enemies=enemies)
        sustained = apply_sustained_damage_effects(
            damage=damage,
            extra_damage_notes=extra_damage_notes,
            attacker_concentration=getattr(player, "concentration", None) if player else None,
            attacker_id=player_id,
            sustained_context=sustained_context,
            target_conditions=target["conditions"],
            target_id=target["id"],
            target_is_enemy=target["is_enemy"],
            enemies=enemies,
            weapon_damage_type=damage_type,
            weapon_magical=(attack_derived.get('_weapon_profile') or {}).get('magical'),
            apply_damage_with_resistance=resistance_func,
            is_crit=bool(attack.attack_roll.get("is_crit")),
        )
        damage = sustained.damage
        extra_damage_notes = sustained.extra_damage_notes
        absorb = apply_absorb_elements_damage_rider(
            combat=combat,
            attacker=player,
            damage=damage,
            extra_damage_notes=extra_damage_notes,
            is_ranged=False,
            target_id=target["id"],
            target_is_enemy=target["is_enemy"],
            enemies=enemies,
            apply_damage_with_resistance=resistance_func,
            is_crit=bool(attack.attack_roll.get("is_crit")),
        )
        damage = absorb.damage
        extra_damage_notes = absorb.extra_damage_notes
        from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
        defender = (next((enemy for enemy in enemies if enemy['id'] == target['id']), None)
            if target['is_enemy'] else await db.get(Character, target['id']))
        resolution = resolve_typed_damage_resistance(defender, sustained.damage_components + absorb.damage_components)
        damage = resolution['damage']
        target_new_hp, concentration_log, target_state = await apply_attack_damage_to_target(
            db,
            session_id=session_id,
            enemies=enemies,
            target_id=target["id"],
            target_is_enemy=target["is_enemy"],
            damage=damage,
            session=session,
            is_critical=attack.attack_roll.get("is_crit", False),
            attacker_id=str(player_id),
            attacker_is_enemy=False,
            is_melee=True,
        )
        if target["is_enemy"]:
            state["enemies"] = enemies
            session.game_state = {**(session.game_state or state), 'enemies': enemies}
            flag_modified_func(session, "game_state")

    turn_state["bonus_action_used"] = True
    save_turn_state_func(combat, player_id, turn_state)

    narration = (
        f"【副手攻击】"
        + combat_service._build_narration(
            player_name,
            target["name"],
            attack.attack_roll,
            damage,
        )
    )

    player_check = await db.get(Character, session.player_character_id) if session.player_character_id else None
    combat_over, outcome = combat_service.check_combat_over(
        enemies,
        player_check.hp_current if player_check else 0,
    )
    if combat_over:
        from services.long_casting_clock_service import leave_combat_clock
        await leave_combat_clock(db, session, combat)
        session.combat_active = False

    return OffhandAttackResult(
        narration=narration,
        attack_result=attack.attack_roll,
        damage=damage,
        damage_roll=attack.damage_roll,
        target_id=target["id"],
        target_new_hp=target_new_hp,
        target_state=target_state,
        concentration_log=concentration_log,
        turn_state=turn_state,
        extra_damage_notes=extra_damage_notes,
        combat_over=combat_over,
        outcome=outcome,
        damage_evidence=unknown_origin_fields(resolution) if attack.attack_roll['hit'] else {},
    )


async def _resolve_offhand_target(
    db,
    *,
    session,
    target_id: str | None,
    enemies: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if target_id:
        target_character = await db.get(Character, target_id)
        if target_character:
            await assert_character_in_session(target_character, session, db)
            return {
                "id": target_character.id,
                "name": target_character.name,
                "derived": target_character.derived or {},
                "conditions": list(target_character.conditions or []),
                "is_enemy": False,
            }

        enemy = next((item for item in enemies if item["id"] == target_id), None)
        if enemy:
            return {
                "id": enemy["id"],
                "name": enemy.get("name", "敌人"),
                "derived": enemy.get("derived", {}),
                "conditions": list(enemy.get("conditions", [])),
                "is_enemy": True,
            }

    alive = [enemy for enemy in enemies if enemy.get("hp_current", 0) > 0]
    if not alive:
        return None

    enemy = alive[0]
    return {
        "id": enemy["id"],
        "name": enemy.get("name", "敌人"),
            "derived": enemy.get("derived", {}),
            "conditions": list(enemy.get("conditions", [])),
            "is_enemy": True,
        }
