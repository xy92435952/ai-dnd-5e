from services.dnd_rules import get_effective_derived
from typing import Any

from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import can_take_reaction
from services.combat_concentration_service import do_concentration_check
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_damage_bonus_service import apply_sustained_damage_effects
from services.combat_guiding_bolt_service import consume_guiding_bolt_condition
from services.combat_grid_service import chebyshev_distance
from services.combat_ammunition_service import character_melee_reach
from services.combat_service import CombatService
from services.combat_fear_service import fear_in_sight
from services.combat_temporary_hp_service import (
    apply_armor_of_agathys_retaliation_to_enemy,
    get_armor_of_agathys_retaliation_damage,
)
from services.combat_turn_state_service import (
    get_turn_state,
    mobile_blocks_opportunity_from,
    save_turn_state,
)
from services.dnd_rules import apply_character_damage
from services.eldritch_knight_service import record_eldritch_strike
from services.feat_effect_service import get_feat_list_effect_value, has_feat_effect

svc = CombatService()


async def resolve_opportunity_attacks(
    db,
    session,
    combat,
    moving_id: str,
    old_pos: dict[str, Any],
    new_pos: dict[str, Any],
    positions: dict[str, Any],
    excluded_actor_ids: list[Any] | set[Any] | tuple[Any, ...] | None = None,
    moving_turn_state_override: dict[str, Any] | None = None,
    allow_incoming_reactions: bool = False,
) -> list[dict[str, Any]]:
    """
    检查并解析因移动触发的借机攻击（Opportunity Attack，5e PHB p.195）。

    规则：
      - 移动方未脱离接战（disengaged=False）
      - 从威胁者所用近战武器的触及内移出触及（角色触及属性包括长柄武器）
      - 威胁者本轮 reaction 尚未使用
    """
    state = session.game_state or {}
    enemies = list(state.get("enemies", []))
    results = []
    is_enemy_moving = moving_id in {enemy["id"] for enemy in enemies}
    excluded = {str(actor_id) for actor_id in (excluded_actor_ids or [])}

    if not is_enemy_moving:
        moving_char = await db.get(Character, moving_id)
        if not moving_char:
            return results
        moving_turn_state = dict(moving_turn_state_override) if moving_turn_state_override is not None else get_turn_state(combat, moving_id)
        other_entities = [*enemies, *await CharacterRoster(db, session).party()]

        for enemy in enemies:
            if str(enemy.get("id")) in excluded:
                continue
            if enemy.get("hp_current", 0) <= 0:
                continue
            if not can_take_reaction(enemy):
                continue
            enemy_position = positions.get(str(enemy["id"]))
            if not enemy_position:
                continue
            from services.combat_enemy_weapon_service import initialize_enemy_weapons, persist_enemy_weapons, choose_enemy_action, enemy_action_reach, enemy_action_derived
            if initialize_enemy_weapons(enemy):
                persist_enemy_weapons(session, enemy)
            old_distance = chebyshev_distance(enemy_position, old_pos)
            enemy_action = choose_enemy_action(enemy, distance=old_distance, melee_only=True, others=other_entities)
            from services.combat_enemy_weapon_service import enemy_attack_hands_available, unarmed_action
            if not enemy_attack_hands_available(enemy, enemy_action, others=other_entities):
                enemy_action = unarmed_action(enemy)
            reach_tiles = enemy_action_reach(enemy_action) / 5
            if old_distance <= reach_tiles and chebyshev_distance(enemy_position, new_pos) > reach_tiles:
                if mobile_blocks_opportunity_from(moving_turn_state, enemy["id"]):
                    continue
                enemy_turn_state = get_turn_state(combat, enemy["id"])
                if enemy_turn_state.get("reaction_used"):
                    continue
                protection = None
                if allow_incoming_reactions:
                    from services.combat_movement_protection_service import prepare_movement_protection, protection_wait_result
                    prompt, protection = await prepare_movement_protection(db, session, combat, enemy, moving_char, source='opportunity')
                    if prompt:
                        wait = protection_wait_result(enemy, moving_char, prompt, source='opportunity')
                        results.append({'attacker': enemy['name'], 'target': moving_char.name,
                            'result': {key: value for key, value in wait.items() if key != 'reaction_prompt'},
                            'reaction_prompt': prompt})
                        break
                    enemy_turn_state = get_turn_state(combat, enemy['id'])
                moving_conditions = list(moving_char.conditions or [])
                advantage = "guiding_bolt" in moving_conditions
                if advantage:
                    await consume_guiding_bolt_condition(
                        db,
                        target_id=moving_char.id,
                        target_is_enemy=False,
                        enemies=enemies,
                        session=session,
                    )
                    moving_conditions = [
                        condition for condition in moving_conditions
                        if condition != "guiding_bolt"
                    ]
                if enemy_turn_state.get('being_helped'):
                    advantage = True
                    enemy_turn_state['being_helped'] = False
                from services.combat_distracting_service import consume_distracting
                if await consume_distracting(db, session=session, combat=combat, target_id=moving_char.id, attacker_id=enemy["id"], enemies=enemies):
                    advantage = True
                result = svc.resolve_melee_attack(
                    combat=combat,
                    attacker_derived=enemy_action_derived(enemy, enemy_action),
                    attacker_entity=enemy, target_id=moving_id,
                    fear_visible=await fear_in_sight(db, enemy, combat=combat, session=session, positions=positions),
                    target_derived=get_effective_derived(moving_char),
                    advantage=advantage,
                    disadvantage=bool(protection),
                    attacker_conditions=list(enemy.get("conditions", [])),
                    target_conditions=moving_conditions,
                    distance=chebyshev_distance(enemy_position, old_pos),
                )
                from services.combat_movement_protection_service import attach_protection
                attach_protection(result.attack_roll, protection)
                extra_damage_notes: list[str] = []
                if result.attack_roll["hit"]:
                    record_eldritch_strike(enemy, combat, moving_id)
                    sustained = apply_sustained_damage_effects(
                        damage=result.damage,
                        extra_damage_notes=extra_damage_notes,
                        attacker_concentration=enemy.get("concentration"),
                        target_conditions=moving_conditions,
                        target_id=moving_char.id,
                        target_is_enemy=False,
                        enemies=enemies,
                        weapon_damage_type=getattr(result, 'damage_type', None) or enemy_action.get('damage_type', 'bludgeoning'),
                        apply_damage_with_resistance=svc.apply_damage_with_resistance,
                    )
                    result.damage = sustained.damage
                    extra_damage_notes = sustained.extra_damage_notes
                enemy_turn_state["reaction_used"] = True
                save_turn_state(combat, enemy["id"], enemy_turn_state)

                if allow_incoming_reactions:
                    from services.combat_move_continuation_service import resolve_movement_hit
                    entry = await resolve_movement_hit(db, session, combat, moving_char,
                        attacker=enemy, result=result, damage_components=sustained.damage_components if result.attack_roll['hit'] else (),
                        movement_stop=_sentinel_movement_stop(attacker=enemy, target_name=moving_char.name,
                            old_pos=old_pos, new_pos=new_pos, attack_hit=result.attack_roll['hit']))
                    results.append(entry)
                    from services.combat_action_rules_service import incapacitating_reasons
                    if entry.get('reaction_prompt') or entry['result'].get('movement_stop') or incapacitating_reasons(moving_char):
                        break
                    continue

                if result.attack_roll["hit"]:
                    armor_retaliation_damage = get_armor_of_agathys_retaliation_damage(moving_char)
                    apply_character_damage(
                        moving_char,
                        result.damage,
                        is_critical=result.attack_roll.get("is_crit", False),
                    )
                    concentration_log = await do_concentration_check(
                        moving_char,
                        result.damage,
                        session.id,
                    )
                    if concentration_log:
                        await clear_concentration_effects_for_caster(
                            db,
                            session,
                            moving_char.id,
                            spell_name=(concentration_log.dice_result or {}).get("spell_name"),
                        )
                        db.add(concentration_log)
                    retaliation = apply_armor_of_agathys_retaliation_to_enemy(
                        defender=moving_char,
                        attacker_enemy=enemy,
                        enemies=enemies,
                        melee_hit=True,
                        retaliation_damage=armor_retaliation_damage,
                    )
                    if retaliation:
                        state["enemies"] = enemies
                        session.game_state = dict(state)
                        flag_modified(session, "game_state")

                narration = svc._build_narration(
                    enemy["name"],
                    moving_char.name,
                    result.attack_roll,
                    result.damage,
                )
                movement_stop = _sentinel_movement_stop(
                    attacker=enemy,
                    target_name=moving_char.name,
                    old_pos=old_pos,
                    new_pos=new_pos,
                    attack_hit=result.attack_roll["hit"],
                )
                result_payload = result.to_dict()
                if movement_stop:
                    result_payload["movement_stop"] = movement_stop

                results.append({
                    "attacker": enemy["name"],
                    "target": moving_char.name,
                    "log": GameLog(
                        session_id=session.id,
                        role="system",
                        content=f"⚔️ 借机攻击！{narration}",
                        log_type="combat",
                        dice_result={
                            "attack": result.attack_roll,
                            "damage": result.damage,
                            "opportunity": True,
                            "retaliation": retaliation if result.attack_roll["hit"] else None,
                            "movement_stop": movement_stop,
                        },
                    ),
                    "result": result_payload,
                    "extra_damage_notes": extra_damage_notes,
                })

    else:
        moving_enemy = next((enemy for enemy in enemies if enemy["id"] == moving_id), None)
        if not moving_enemy:
            return results
        moving_turn_state = dict(moving_turn_state_override) if moving_turn_state_override is not None else get_turn_state(combat, moving_id)

        player = await db.get(Character, session.player_character_id)
        player_attack_derived = await _available_character_attack(db, session, combat, player) if player else None
        if (
            player
            and player_attack_derived is not None
            and player.hp_current > 0
            and can_take_reaction(player)
            and not mobile_blocks_opportunity_from(moving_turn_state, session.player_character_id)
            and str(session.player_character_id) not in excluded
        ):
            player_position = positions.get(str(session.player_character_id))
            player_reach = character_melee_reach(player) // 5
            if (
                player_position
                and chebyshev_distance(player_position, old_pos) <= player_reach
                and chebyshev_distance(player_position, new_pos) > player_reach
            ):
                player_turn_state = get_turn_state(combat, session.player_character_id)
                if not player_turn_state.get("reaction_used"):
                    moving_conditions = list(moving_enemy.get("conditions", []))
                    advantage = "guiding_bolt" in moving_conditions
                    if advantage:
                        await consume_guiding_bolt_condition(
                            db,
                            target_id=moving_enemy["id"],
                            target_is_enemy=True,
                            enemies=enemies,
                            session=session,
                        )
                        moving_conditions = [
                            condition for condition in moving_conditions
                            if condition != "guiding_bolt"
                        ]
                    from services.combat_distracting_service import consume_distracting
                    if await consume_distracting(db, session=session, combat=combat, target_id=moving_enemy["id"], attacker_id=player.id, enemies=enemies):
                        advantage = True
                    result = svc.resolve_melee_attack(
                        combat=combat,
                        attacker_derived=player_attack_derived,
                        attacker_entity=player, target_id=moving_id,
                        fear_visible=await fear_in_sight(db, player, combat=combat, session=session, positions=positions),
                        target_derived=moving_enemy.get("derived", {}),
                        advantage=advantage,
                        attacker_conditions=list(player.conditions or []),
                        target_conditions=moving_conditions,
                        distance=chebyshev_distance(player_position, old_pos),
                    )
                    extra_damage_notes: list[str] = []
                    if result.attack_roll["hit"]:
                        await _add_sneak_attack(db, session, combat, player, moving_enemy, enemies,
                            {**positions, str(moving_id): old_pos}, result, extra_damage_notes)
                        record_eldritch_strike(player, combat, moving_id)
                        sustained = apply_sustained_damage_effects(
                            damage=result.damage,
                            extra_damage_notes=extra_damage_notes,
                            attacker_concentration=getattr(player, "concentration", None),
                            target_conditions=moving_conditions,
                            target_id=moving_enemy["id"],
                            target_is_enemy=True,
                            enemies=enemies,
                            weapon_damage_type=getattr(result, 'damage_type', None) or (player.derived or {}).get("damage_type", "piercing"),
                            apply_damage_with_resistance=lambda amount, *_args: amount,
                            is_crit=bool(result.attack_roll.get('is_crit')),
                        )
                        from services.combat_resistance_service import apply_typed_damage_resistance
                        result.damage = apply_typed_damage_resistance(moving_enemy, sustained.damage_components)
                        extra_damage_notes = sustained.extra_damage_notes
                    player_turn_state["reaction_used"] = True
                    save_turn_state(combat, session.player_character_id, player_turn_state)

                    if result.attack_roll["hit"]:
                        from services.combat_core_spell_service import wake_magical_sleep
                        wake_magical_sleep(moving_enemy, result.damage)
                        moving_enemy["hp_current"] = svc.apply_damage(
                            moving_enemy.get("hp_current", 0),
                            result.damage,
                            moving_enemy.get("derived", {}).get("hp_max", 10),
                        )
                        state["enemies"] = enemies
                        session.game_state = dict(state)
                        flag_modified(session, "game_state")

                    narration = svc._build_narration(
                        player.name,
                        moving_enemy["name"],
                        result.attack_roll,
                        result.damage,
                    )
                    movement_stop = _sentinel_movement_stop(
                        attacker=player,
                        target_name=moving_enemy["name"],
                        old_pos=old_pos,
                        new_pos=new_pos,
                        attack_hit=result.attack_roll["hit"],
                    )
                    result_payload = result.to_dict()
                    if movement_stop:
                        result_payload["movement_stop"] = movement_stop

                    results.append({
                        "attacker": player.name,
                        "target": moving_enemy["name"],
                        "log": GameLog(
                            session_id=session.id,
                            role="player",
                            content=f"⚔️ 借机攻击！{narration}",
                            log_type="combat",
                            dice_result={
                                "attack": result.attack_roll,
                                "damage": result.damage,
                                "opportunity": True,
                                "movement_stop": movement_stop,
                            },
                        ),
                        "result": result_payload,
                        "extra_damage_notes": extra_damage_notes,
                    })

        roster = CharacterRoster(db, session)
        for companion in await roster.companions_alive():
            companion_id = companion.id
            if str(companion_id) in excluded:
                continue
            if not can_take_reaction(companion):
                continue
            companion_attack_derived = await _available_character_attack(db, session, combat, companion)
            if companion_attack_derived is None:
                continue
            companion_position = positions.get(str(companion_id))
            if not companion_position:
                continue
            companion_reach = character_melee_reach(companion) // 5
            if (
                chebyshev_distance(companion_position, old_pos) <= companion_reach
                and chebyshev_distance(companion_position, new_pos) > companion_reach
            ):
                if mobile_blocks_opportunity_from(moving_turn_state, companion_id):
                    continue
                companion_turn_state = get_turn_state(combat, companion_id)
                if companion_turn_state.get("reaction_used"):
                    continue
                moving_conditions = list(moving_enemy.get("conditions", []))
                advantage = "guiding_bolt" in moving_conditions
                if advantage:
                    await consume_guiding_bolt_condition(
                        db,
                        target_id=moving_enemy["id"],
                        target_is_enemy=True,
                        enemies=enemies,
                        session=session,
                    )
                    moving_conditions = [
                        condition for condition in moving_conditions
                        if condition != "guiding_bolt"
                    ]
                from services.combat_distracting_service import consume_distracting
                if await consume_distracting(db, session=session, combat=combat, target_id=moving_enemy["id"], attacker_id=companion.id, enemies=enemies):
                    advantage = True
                result = svc.resolve_melee_attack(
                    combat=combat,
                    attacker_derived=companion_attack_derived,
                    attacker_entity=companion, target_id=moving_id,
                    fear_visible=await fear_in_sight(db, companion, combat=combat, session=session, positions=positions),
                    target_derived=moving_enemy.get("derived", {}),
                    advantage=advantage,
                    attacker_conditions=list(companion.conditions or []),
                    target_conditions=moving_conditions,
                    distance=chebyshev_distance(companion_position, old_pos),
                )
                extra_damage_notes: list[str] = []
                if result.attack_roll["hit"]:
                    await _add_sneak_attack(db, session, combat, companion, moving_enemy, enemies,
                        {**positions, str(moving_id): old_pos}, result, extra_damage_notes)
                    record_eldritch_strike(companion, combat, moving_id)
                    sustained = apply_sustained_damage_effects(
                        damage=result.damage,
                        extra_damage_notes=extra_damage_notes,
                        attacker_concentration=getattr(companion, "concentration", None),
                        target_conditions=moving_conditions,
                        target_id=moving_enemy["id"],
                        target_is_enemy=True,
                        enemies=enemies,
                        weapon_damage_type=getattr(result, 'damage_type', None) or (companion.derived or {}).get("damage_type", "piercing"),
                        apply_damage_with_resistance=lambda amount, *_args: amount,
                        is_crit=bool(result.attack_roll.get('is_crit')),
                    )
                    from services.combat_resistance_service import apply_typed_damage_resistance
                    result.damage = apply_typed_damage_resistance(moving_enemy, sustained.damage_components)
                    extra_damage_notes = sustained.extra_damage_notes
                companion_turn_state["reaction_used"] = True
                save_turn_state(combat, companion_id, companion_turn_state)

                if result.attack_roll["hit"]:
                    from services.combat_core_spell_service import wake_magical_sleep
                    wake_magical_sleep(moving_enemy, result.damage)
                    moving_enemy["hp_current"] = svc.apply_damage(
                        moving_enemy.get("hp_current", 0),
                        result.damage,
                        moving_enemy.get("derived", {}).get("hp_max", 10),
                    )
                    state["enemies"] = enemies
                    session.game_state = dict(state)
                    flag_modified(session, "game_state")

                narration = svc._build_narration(
                    companion.name,
                    moving_enemy["name"],
                    result.attack_roll,
                    result.damage,
                )
                movement_stop = _sentinel_movement_stop(
                    attacker=companion,
                    target_name=moving_enemy["name"],
                    old_pos=old_pos,
                    new_pos=new_pos,
                    attack_hit=result.attack_roll["hit"],
                )
                result_payload = result.to_dict()
                if movement_stop:
                    result_payload["movement_stop"] = movement_stop

                results.append({
                    "attacker": companion.name,
                    "target": moving_enemy["name"],
                    "log": GameLog(
                        session_id=session.id,
                        role=f"companion_{companion.name}",
                        content=f"⚔️ 借机攻击！{narration}",
                        log_type="combat",
                        dice_result={
                            "attack": result.attack_roll,
                            "damage": result.damage,
                            "opportunity": True,
                            "movement_stop": movement_stop,
                        },
                    ),
                    "result": result_payload,
                    "extra_damage_notes": extra_damage_notes,
                })

    return results


def _sentinel_movement_stop(
    *,
    attacker: Any,
    target_name: str,
    old_pos: dict[str, Any],
    new_pos: dict[str, Any],
    attack_hit: bool,
) -> dict[str, Any] | None:
    if not attack_hit or not _has_sentinel(attacker):
        return None
    attacker_name = _actor_name(attacker)
    return {
        "type": "sentinel",
        "applied": True,
        "attacker": attacker_name,
        "target": target_name,
        "from": dict(old_pos),
        "attempted_to": dict(new_pos),
        "to": dict(old_pos),
        "movement_used_to_max": True,
    }


def _has_sentinel(actor: Any) -> bool:
    derived = _actor_field(actor, "derived") or {}
    if has_feat_effect(derived, "Sentinel", "sentinel"):
        return True
    if bool(get_feat_list_effect_value(_actor_field(actor, "feats"), "Sentinel", "sentinel", False)):
        return True
    return any(_is_sentinel_entry(entry) for entry in _actor_entries(actor, ("traits", "features")))


def _is_sentinel_entry(entry: Any) -> bool:
    if isinstance(entry, str):
        return entry.strip().lower() == "sentinel"
    if not isinstance(entry, dict):
        return False
    if str(entry.get("name") or "").strip().lower() != "sentinel":
        return False
    effects = entry.get("effects")
    if isinstance(effects, dict):
        return bool(effects.get("sentinel"))
    return True


def _actor_entries(actor: Any, keys: tuple[str, ...]) -> list[Any]:
    entries: list[Any] = []
    for key in keys:
        value = _actor_field(actor, key)
        if isinstance(value, dict):
            entries.extend(value.values())
        elif isinstance(value, (list, tuple, set)):
            entries.extend(value)
    return entries


def _actor_field(actor: Any, key: str) -> Any:
    if isinstance(actor, dict):
        return actor.get(key)
    return getattr(actor, key, None)


def _actor_name(actor: Any) -> str:
    return str(_actor_field(actor, "name") or "Sentinel")


async def _available_character_attack(db, session, combat, actor):
    from services.weapon_grip_service import attack_hand_extras
    from services.combat_weapon_profile_service import character_attack_profile
    from services.combat_attack_roll_service import CombatAttackRollError
    derived = {**get_effective_derived(actor), '_attack_extra_hands': await attack_hand_extras(db, session, combat, actor)}
    if derived.get('natural_weapon_damage'):
        return derived
    try:
        return character_attack_profile(actor, derived)
    except CombatAttackRollError:
        return None  # No illegal attack or spent reaction when the second hand is occupied.


async def _add_sneak_attack(db, session, combat, actor, target, enemies, positions, result, notes):
    from services.dnd_rules import _normalize_class
    if _normalize_class(getattr(actor, 'char_class', '')) != 'Rogue':
        return
    from services.combat_sneak_attack_service import capture_sneak_context, roll_sneak_attack
    from services.combat_weapon_profile_service import character_attack_profile
    derived = character_attack_profile(actor, get_effective_derived(actor))
    context = await capture_sneak_context(db, session=session, combat=combat, actor=actor,
        target_id=target['id'], target_is_enemy=True, enemies=enemies, positions=positions,
        profile=derived['_weapon_profile'], attack_roll=result.attack_roll)
    sneak = roll_sneak_attack(actor, context, is_crit=bool(result.attack_roll.get('is_crit')))
    if sneak:
        result.damage += sneak['damage']
        notes.append(sneak['note'])
