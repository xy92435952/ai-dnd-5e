"""
api.combat.ai_turn_attack — AI combat attack branch.
"""
from copy import deepcopy
from types import SimpleNamespace
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog, CombatState
from api.combat._shared import (
    _get_ts, _save_ts, _ai_move_toward,
    _check_attack_range, _has_ally_adjacent_to,
    svc,
)
from api.combat.ai_turn_utils import advance_ai_turn, resolve_ai_end_of_turn
from services.combat_ai_attack_service import (
    choose_ai_attack_target,
    infer_ai_is_ranged,
    target_is_dodging,
    target_conditions,
    pack_tactics_advantage,
)
from services.combat_ai_movement_service import (
    choose_skirmisher_reposition,
)
from services.combat_damage_bonus_service import apply_sustained_damage_effects
from services.combat_defender_reaction_service import apply_defender_interception
from services.combat_guiding_bolt_service import consume_guiding_bolt_condition
from services.combat_movement_rules_service import (
    MovementRuleError,
    apply_stand_up_from_prone,
    validate_displacement_allowed,
)
from services.combat_narrator import narrate_batch
from services.combat_incoming_attack_service import (
    capture_incoming_hit, offer_incoming_reaction, settle_incoming_hit,
)
from services.combat_temporary_hp_service import (
    apply_generic_temporary_hp_to_character,
    build_character_target_state,
)
from services.state_revision_service import commit_revisioned
from services.combat_enemy_weapon_service import (
    initialize_enemy_weapons, persist_enemy_weapons, choose_enemy_action,
    enemy_action_derived, enemy_action_reach, enemy_action_in_range,
    ready_enemy_weapon, consume_enemy_weapon, _action_is_ranged,
)
from services.combat_attack_roll_service import CombatAttackRollError
from services.dnd_rules import (
    roll_dice,
    _normalize_class,
)


async def handle_ai_attack_action(
    session_id: str,
    db,
    session,
    combat,
    turn_order,
    next_index: int,
    actor_id: str,
    actor_name: str,
    is_enemy: bool,
    e,
    achar,
    actor_derived: dict,
    player,
    companions_alive: list,
    enemies: list,
    enemies_alive: list,
    all_characters: list,
    positions: dict,
    decided_target_id: str | None,
    decided_reason: str,
    decision: dict,
    resume_attack: dict | None = None,
    user_id: str | None = None,
):
    """Resolve the remaining AI turn as an attack/default action."""
    from services.combat_ai_maneuver_service import lunge_available, improve_ai_miss, prepare_ai_hit, LABELS
    decision = deepcopy(decision)
    from services.eldritch_knight_ai_service import record_ai_attack_budget, war_magic_summary
    from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
    from services.enemy_allied_ai_weapon_absorb_service import SHIELD_HIT
    bonus_attack = decision.get('action_type') == 'war_magic'
    maneuver_results = []
    inventory_changed = False
    if is_enemy and e and initialize_enemy_weapons(e):
        persist_enemy_weapons(session, e)
        inventory_changed = True
    if bonus_attack:
        from services.eldritch_knight_ai_service import legal_war_magic_target
        from services.combat_ai_perception import visible_targets
        enemies_alive = [target for target in visible_targets(
            {'id': actor_id, 'conditions': getattr(achar, 'conditions', [])}, enemies_alive, positions, combat.grid_data)
            if legal_war_magic_target(achar, target, session=session)]
        if str(decided_target_id) not in {str(target['id']) for target in enemies_alive}:
            decided_target_id = None
    target_data = choose_ai_attack_target(
        decided_target_id=decided_target_id,
        enemies_alive=enemies_alive,
        all_characters=[] if bonus_attack else all_characters,
        actor_is_enemy=is_enemy,
        player=player,
        companions_alive=companions_alive,
        combat_service=svc,
        actor=e if is_enemy else None,
        positions=positions,
    )
    protection_cancelled = ((resume_attack or {}).get('protection') or {}).get('cancelled') == 'participant_absent'
    if protection_cancelled or (((resume_attack or {}).get('protection') or (resume_attack or {}).get('movement')) and (not target_data or
            str(target_data['id']) != str(resume_attack.get('target_id')))):
        # Protection belongs to this declared target, never a fallback target.
        target_data = None

    target_id = None
    target_name = ""
    target_new_hp = None
    target_state = None
    paid_armor_retaliation = None
    total_damage = 0
    enemy_weapon_absorptions = []
    enemy_weapon_shields = []
    saved_weapon_hit = (resume_attack or {}).get(SHIELD_HIT)
    all_narrations = []
    saved_movement = ((resume_attack or {}).get('movement') or {}).get('result') or {}
    ready_action_results = deepcopy(saved_movement.get('ready_action_results') or [])
    opportunity_attacks = [{'attacker': item.get('attacker'), 'target': item.get('target'), 'result': item}
        for item in saved_movement.get('opportunity_attacks') or []]
    skirmisher_reposition = None
    state = session.game_state or {}
    concentration_checks = []
    preserved_ready_states = (resume_attack or {}).get("preserved_ready_states") or {}
    attack_offset = int(resume_attack["attacks_completed"] if resume_attack
        else 0 if bonus_attack else _get_ts(combat, actor_id).get("attacks_made", 0))
    if resume_attack:
        actor_state = _get_ts(combat, actor_id)
        actor_state.pop("ai_attack_continuation", None)
        _save_ts(combat, actor_id, actor_state)

    ai_class = ""
    ai_level = 1
    ai_class_res = {}
    if achar:
        ai_class = _normalize_class(achar.char_class)
        ai_level = achar.level
        ai_class_res = dict(achar.class_resources or {})

    from services.combat_action_rules_service import is_slowed
    slowed = is_slowed(achar or e)
    if (achar and not slowed and ai_class == "Barbarian" and not ai_class_res.get("raging", False)
            and not _get_ts(combat, actor_id).get("bonus_action_used")):
        rage_rem = ai_class_res.get("rage_remaining", svc.get_rage_uses(ai_level))
        if rage_rem > 0:
            ai_class_res["raging"] = True
            ai_class_res["rage_remaining"] = rage_rem - 1
            achar.class_resources = ai_class_res
            rage_state = _get_ts(combat, actor_id)
            rage_state["bonus_action_used"] = True
            _save_ts(combat, actor_id, rage_state)
            all_narrations.append(f"🔥 {actor_name} 进入狂暴！")

    num_attacks = 1
    if achar:
        num_attacks = svc.get_attack_count(actor_derived, ai_level, ai_class)
    elif is_enemy and e:
        actor_ts = _get_ts(combat, actor_id)
        num_attacks = max(1, int(actor_ts.get("attacks_max") or e.get("multiattack") or e.get("attacks_max") or 1))
    if bonus_attack or slowed:
        num_attacks = 1
    if resume_attack:
        num_attacks = int(resume_attack["total_attacks"])
        if slowed and not attack_offset:
            num_attacks = 1
        if attack_offset >= num_attacks:
            target_data = None
            target_id = resume_attack.get("target_id")

    from services.combat_ai_commanders_service import start_ai_command, command_result
    if not resume_attack:
        command = await start_ai_command(db, session=session, combat=combat, actor=achar,
            decision=decision, total_attacks=num_attacks, user_id=user_id)
        if command is not None:
            return command
    commanded = command_result(session, decision)
    if commanded:
        all_narrations.append(commanded['narration'])
        from services.combat_action_rules_service import action_blocking_reasons
        if achar.hp_current <= 0 or action_blocking_reasons(achar):
            target_data = None

    result_obj = None
    first_attack_roll = None
    post_attack = (resume_attack or {}).get('post_attack')
    from services.combat_banishment_return_ai_service import INCOMING, incoming_return_summary
    returned_attack = (resume_attack or {}).get('return_summary') or incoming_return_summary(combat, actor_id, resume_attack)
    if returned_attack is None and _get_ts(combat, actor_id).get('_ai_weapon_reaction_turn'):
        returned_attack = (resume_attack or {}).get('incoming_summary')
    from services.combat_ai_aftermath_service import resume_ai_followup
    resolved_attacks = resume_ai_followup(session, resume_attack) if (resume_attack or {}).get('ai_aftermath_id') else None
    if resolved_attacks:
        target_data = None  # Movement follow-up policies use the final attack.
        target_id, target_name = resolved_attacks['target_id'], resolved_attacks['target_name']
        target_new_hp, target_state = resolved_attacks['target_new_hp'], resolved_attacks['target_state']
        total_damage = resolved_attacks['damage']
        all_narrations = [resolved_attacks['narration']]
        maneuver_results = resolved_attacks['maneuver_results']
        enemy_weapon_absorptions = resolved_attacks.get('enemy_weapon_absorptions', [])
        enemy_weapon_shields = deepcopy(resolved_attacks.get('enemy_weapon_shields', []))
        ready_action_results = resolved_attacks.get('ready_action_results', [])
        opportunity_attacks = resolved_attacks.get('opportunities', [])
        concentration_checks = resolved_attacks.get('concentration_checks', [])
        first_attack_roll = SimpleNamespace(attack_roll=resolved_attacks['attack_result'])
    if post_attack:
        target_data = None
        target_id, target_name = post_attack['target_id'], post_attack['target_name']
        target_new_hp, target_state = post_attack['target_new_hp'], post_attack['target_state']
        total_damage = post_attack['damage']
        enemy_weapon_absorptions = post_attack.get('enemy_weapon_absorptions', [])
        enemy_weapon_shields = deepcopy(post_attack.get('enemy_weapon_shields', []))
        all_narrations = list(post_attack['narrations'])
        concentration_checks = post_attack['concentration_checks']
        ready_action_results = [*post_attack['ready_results'], *ready_action_results]
        opportunity_attacks = [*post_attack['opportunities'], *opportunity_attacks]
        if post_attack['attack_result']:
            first_attack_roll = SimpleNamespace(attack_roll=post_attack['attack_result'])

    if returned_attack:
        target_id, target_name = returned_attack['target_id'], returned_attack['target_name']
        target_new_hp, target_state = returned_attack['target_new_hp'], returned_attack['target_state']
        retaliation = (target_state or {}).get('retaliation') or {}
        if retaliation.get('enemy_absorption'):
            paid_armor_retaliation = deepcopy(retaliation)
        total_damage, all_narrations = returned_attack['damage'], list(returned_attack['narrations'])
        enemy_weapon_absorptions = deepcopy(returned_attack.get('enemy_weapon_absorptions', []))
        enemy_weapon_shields = deepcopy(returned_attack.get('enemy_weapon_shields', []))
        maneuver_results = deepcopy(returned_attack['maneuver_results'])
        concentration_checks = deepcopy(returned_attack['concentration_checks'])
        ready_action_results = deepcopy(returned_attack['ready_action_results'])
        opportunity_attacks = deepcopy(returned_attack['opportunities'])
        if returned_attack['attack_result']:
            first_attack_roll = SimpleNamespace(attack_roll=returned_attack['attack_result'])
        from services.combat_action_rules_service import action_blocking_reasons
        if ((resume_attack or {}).get('return_stage') == 'before_end'
                or not target_data or str(target_data['id']) != str(target_id)
                or (achar and (achar.hp_current <= 0 or action_blocking_reasons(achar)))
                or (e and (e.get('hp_current', 0) <= 0 or action_blocking_reasons(e)))):
            target_data = None

    def paid_summary():
        return {'actor_id': actor_id, 'actor_name': actor_name,
            'target_id': target_id, 'target_name': target_name, 'target_new_hp': target_new_hp,
            'target_state': deepcopy(target_state), 'damage': total_damage,
            **({'enemy_weapon_absorptions': deepcopy(enemy_weapon_absorptions)} if enemy_weapon_absorptions else {}),
            **({'enemy_weapon_shields': deepcopy(enemy_weapon_shields)} if enemy_weapon_shields else {}),
            'attack_result': deepcopy(first_attack_roll.attack_roll) if first_attack_roll else {},
            'narration': ' | '.join(all_narrations), 'narrations': list(all_narrations),
            'maneuver_results': deepcopy(maneuver_results),
            'ready_action_results': deepcopy(ready_action_results),
            'opportunities': [{key: value for key, value in item.items() if key != 'log'} for item in opportunity_attacks],
            'concentration_checks': deepcopy(concentration_checks),
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
            'entity_positions': deepcopy(combat.entity_positions), 'combat_over': False, 'outcome': None}

    def return_continuation(completed, summary, *, before_end=False):
        return {'attacks_completed': completed, 'total_attacks': num_attacks,
            'target_id': target_id, 'decision': deepcopy(decision), 'reason': decided_reason,
            'preserved_ready_states': deepcopy(preserved_ready_states),
            'return_stage': 'before_end' if before_end else 'subattack', 'return_summary': summary}

    async def return_checkpoint(completed, *, before_end=False):
        from services.combat_banishment_return_ai_service import begin_ai_return
        from services.combat_banishment_return_hazard_service import has_unfinished_returns
        if not has_unfinished_returns(combat):
            return None
        budget = _get_ts(combat, actor_id)
        record_ai_attack_budget(budget, decision, completed)
        _save_ts(combat, actor_id, budget)
        summary = paid_summary()
        waiting = await begin_ai_return(db, session=session, combat=combat, actor_id=actor_id,
            token=budget['ai_start_token'], response=summary,
            continuation=return_continuation(completed, summary, before_end=before_end))
        if waiting.get('reaction_prompt'):
            return waiting
        budget = _get_ts(combat, actor_id)
        budget.pop('ai_attack_continuation', None)
        _save_ts(combat, actor_id, budget)
        return None

    async def incoming_after_return(completed):
        budget = _get_ts(combat, actor_id)
        after = budget.pop(INCOMING, None)
        if not after:
            return None
        _save_ts(combat, actor_id, budget)
        from services.combat_incoming_attack_service import offer_after_incoming_damage
        target = await db.get(Character, after['target_id'])
        prompt = await offer_after_incoming_damage(db, session, combat, target, after['pending_hit'], after['damage']) if target else None
        if prompt:
            summary = paid_summary()
            from services.combat_banishment_return_ai_service import identity
            target_state_for_prompt = _get_ts(combat, target.id)
            target_state_for_prompt['pending_attack_reaction']['ai_return_key'] = identity(
                str(combat.id), budget['ai_start_token'])
            _save_ts(combat, target.id, target_state_for_prompt)
            budget = _get_ts(combat, actor_id)
            budget['ai_attack_continuation'] = return_continuation(completed, summary)
            _save_ts(combat, actor_id, budget)
            from services.combat_turn_start_hazard_service import turn_start_wait_fields
            return {**summary, **turn_start_wait_fields(prompt)}
        return None

    if returned_attack:
        waiting = await return_checkpoint(attack_offset)
        if waiting:
            return waiting
        waiting = await incoming_after_return(attack_offset)
        if waiting:
            return waiting
        positions = dict(combat.entity_positions or {})
        enemies = list((session.game_state or {}).get('enemies') or [])
        e = next((enemy for enemy in enemies if str(enemy.get('id')) == str(actor_id)), e)

    if target_data:
        target_id = target_data["id"]
        target_derived = target_data.get("derived", {})
        target_is_enemy = not is_enemy

        ai_grid = dict(combat.grid_data or {})
        ai_atk_pos = positions.get(str(actor_id))
        ai_tgt_pos = positions.get(str(target_id))
        ai_cover = 0
        if ai_atk_pos and ai_tgt_pos:
            ai_cover = svc.get_cover_bonus(ai_grid, ai_atk_pos, ai_tgt_pos)
        ai_target_derived = dict(target_derived)
        if ai_cover > 0:
            ai_target_derived["ac"] = target_derived.get("ac", 10) + ai_cover

        target_char_for_shield = await db.get(Character, target_id) if target_id else None

        ai_is_ranged = infer_ai_is_ranged(
            archer=achar,
            enemies=enemies,
            actor_id=actor_id,
        )

        from services.combat_ai_weapon_range_service import character_attack_range
        character_range = character_attack_range(achar, _check_attack_range(ai_atk_pos, ai_tgt_pos, False)[1],
            prefer_melee=decision.get('attack_maneuver') == 'lunging') if achar else None
        if character_range:
            ai_is_ranged = character_range['is_ranged']

        enemy_action = None
        enemy_weapon_ready = True
        if is_enemy and e:
            from services.combat_grid_service import chebyshev_distance
            enemy_action = choose_enemy_action(e, is_ranged=ai_is_ranged,
                distance=chebyshev_distance(ai_atk_pos, ai_tgt_pos), include_stowed=True,
                index=attack_offset, count=num_attacks, others=[*enemies, *all_characters])
            enemy_weapon_ready, equipment_notes = ready_enemy_weapon(session, combat, e, enemy_action,
                others=[*enemies, *all_characters])
            inventory_changed = inventory_changed or bool(equipment_notes)
            all_narrations.extend(f'{actor_name}：{note}' for note in equipment_notes)
            ai_is_ranged = _action_is_ranged(enemy_action)

        from services.combat_ammunition_service import character_melee_reach
        ai_reach = character_melee_reach(achar) if achar else enemy_action_reach(enemy_action or {})
        reach_kwargs = {'melee_reach': ai_reach} if not ai_is_ranged and ai_reach != 5 else {}
        in_range, ai_dist, _ = _check_attack_range(ai_atk_pos, ai_tgt_pos, ai_is_ranged, **reach_kwargs)
        if character_range:
            in_range = character_range['in_range']
        if enemy_action:
            in_range = enemy_action_in_range(enemy_action, ai_dist)
        if lunge_available(achar, combat, decision, target_id, is_ranged=ai_is_ranged, distance=ai_dist, reach=ai_reach):
            in_range = True
        if not in_range and ai_atk_pos and ai_tgt_pos and not ((resume_attack or {}).get('movement') or {}).get('completed'):
            actor_ts_pre = _get_ts(combat, actor_id)
            actor_conditions = (
                list(e.get("conditions", []))
                if is_enemy and e
                else list(getattr(achar, "conditions", None) or [])
            )
            try:
                stand_result = apply_stand_up_from_prone(actor_ts_pre, actor_conditions)
            except MovementRuleError:
                stand_result = None
                all_narrations.append(f"{actor_name} 倒地且移动力不足，无法起身接近目标")
            if stand_result:
                actor_ts_pre = stand_result.turn_state
                if stand_result.stood_up:
                    if is_enemy and e:
                        e["conditions"] = stand_result.conditions
                        state["enemies"] = enemies
                        session.game_state = dict(state)
                        flag_modified(session, "game_state")
                    elif achar:
                        achar.conditions = stand_result.conditions
                    all_narrations.append(f"{actor_name} 起身，消耗 {stand_result.movement_cost * 5}ft 移动力")
            move_remaining = actor_ts_pre["movement_max"] - actor_ts_pre["movement_used"]
            movement_conditions = stand_result.conditions if stand_result else actor_conditions
            desired_distance = max(
                abs(ai_atk_pos["x"] - ai_tgt_pos["x"]),
                abs(ai_atk_pos["y"] - ai_tgt_pos["y"]),
            )
            try:
                validate_displacement_allowed(movement_conditions, desired_distance)
                move_result = _ai_move_toward(ai_atk_pos, ai_tgt_pos, move_remaining, positions, actor_id, grid_data=combat.grid_data)
            except MovementRuleError:
                move_result = None
                all_narrations.append(f"{actor_name} 的速度为 0，无法接近目标")
            if move_result:
                from services.combat_ai_move_continuation_service import move_before_ai_attack, paused_ai_move
                _save_ts(combat, actor_id, actor_ts_pre)
                moved = await move_before_ai_attack(db, session=session, combat=combat, actor=achar if achar else e,
                    destination={'x': move_result['x'], 'y': move_result['y']}, user_id=user_id,
                    target_id=str(target_id), decision=decision, reason=decided_reason,
                    attacks_completed=attack_offset, total_attacks=num_attacks)
                if moved.get('pending_movement') or moved.get('combat_over'):
                    return paused_ai_move(combat, achar if achar else e, moved)
                own = _get_ts(combat, actor_id)
                own.pop('ai_attack_continuation', None)
                _save_ts(combat, actor_id, own)
                ready_action_results.extend(moved.get('ready_action_results') or [])
                opportunity_attacks.extend({'attacker': item.get('attacker'), 'target': item.get('target'), 'result': item}
                    for item in moved.get('opportunity_attacks') or [])
                positions = dict(combat.entity_positions or {})
                new_pos = positions[str(actor_id)]
                ai_tgt_pos = positions.get(str(target_id))
                in_range, ai_dist, _ = _check_attack_range(new_pos, ai_tgt_pos, ai_is_ranged, **reach_kwargs)
                if achar:
                    character_range = character_attack_range(achar, ai_dist,
                        prefer_melee=decision.get('attack_maneuver') == 'lunging')
                    ai_is_ranged = character_range['is_ranged']
                    in_range = character_range['in_range']
                if enemy_action:
                    in_range = enemy_action_in_range(enemy_action, ai_dist)
                ai_cover = svc.get_cover_bonus(ai_grid, new_pos, ai_tgt_pos)
                ai_target_derived['ac'] = target_derived.get('ac', 10) + ai_cover
                all_narrations.append(moved.get('narration') or f'{actor_name}接近目标。')

        # Movement can trigger readied damage, death, or inventory changes.
        # Equipment persistence copies JSON, so re-read the authoritative actor
        # instead of allowing the earlier turn snapshot to restore old HP.
        state = session.game_state or {}
        enemies = list(state.get('enemies', enemies))
        if is_enemy:
            e = next((entry for entry in enemies if str(entry.get('id')) == str(actor_id)), e)
            from services.combat_action_rules_service import action_blocking_reasons
            if e and (int(e.get('hp_current', 0)) <= 0 or action_blocking_reasons(e)):
                enemy_weapon_ready = False
                in_range = False

        if achar:
            from services.combat_action_rules_service import action_blocking_reasons
            if action_blocking_reasons(achar) or int(achar.hp_current or 0) <= 0:
                in_range = False
                all_narrations.append(f'{actor_name}在移动中失去行动能力，停止攻击。')

        if bonus_attack:
            current = next((target for target in enemies if str(target['id']) == str(target_id)), None)
            in_range = bool(in_range and current and current.get('hp_current', 0) > 0
                and legal_war_magic_target(achar, current, session=session)
                and visible_targets({'id': actor_id, 'conditions': achar.conditions or []},
                    [current], positions, combat.grid_data))
        if not in_range:
            all_narrations.append(f"{actor_name} 无法到达目标（距离 {ai_dist*5}ft）")
            narrate_text = await narrate_batch(
                [{"actor": actor_name, "action": "移动", "target": "", "result": "移动但无法接近目标"}]
            )
            if narrate_text and narrate_text[0]:
                all_narrations.append(narrate_text[0])

            tick_logs = await resolve_ai_end_of_turn(db, combat=combat,
                session_id=session_id,
                session=session,
                actor_name=actor_name,
                is_enemy=is_enemy,
                enemy=e,
                character=achar,
                enemies=enemies,
            )
            for log in tick_logs:
                db.add(log)

            advance_result = await advance_ai_turn(
                combat,
                session,
                db,
                turn_order,
                next_index,
                preserve_turn_states={**preserved_ready_states, **_ready_action_preserved_turn_states(ready_action_results)},
            )
            flag_modified(session, "game_state")
            flag_modified(combat, "entity_positions")
            flag_modified(combat, "turn_states")
            await commit_revisioned(db, session, session_changed=inventory_changed, combat_changed=True)
            return {
                "actor_name": actor_name,
                "actor_id": actor_id,
                "narration": "\n".join(all_narrations),
                "attack_result": {},
                "damage": 0,
                "target_id": str(target_id) if target_id else None,
                "target_new_hp": None,
                "next_turn_index": next_index,
                "round_number": combat.round_number,
                "combat_over": False,
                "outcome": None,
                "entity_positions": dict(combat.entity_positions or {}),
                "ready_action_results": ready_action_results,
                "opportunity_attacks": _flatten_opportunity_attacks(opportunity_attacks),
                **(advance_result or {}),
            }

        actor_ts = _get_ts(combat, actor_id)
        extra_adv = actor_ts.get("being_helped", False)
        target_dodging = target_is_dodging(
            combat=combat,
            target_id=target_id,
            target_data=target_data,
            target_character=target_char_for_shield,
        )
        ai_target_conditions = target_conditions(
            target_data=target_data,
            target_character=target_char_for_shield,
        )
        if "guiding_bolt" in ai_target_conditions:
            extra_adv = True
        if is_enemy and e and pack_tactics_advantage(
            attacker=e,
            target_id=target_id,
            allies=enemies,
            positions=positions,
            has_ally_adjacent_to=_has_ally_adjacent_to,
        ):
            extra_adv = True
        defender_interception = None

        attacks_attempted = attack_offset
        for atk_idx in range(attack_offset, num_attacks):
            if is_enemy:
                from services.combat_action_rules_service import action_blocking_reasons
                from services.combat_banishment_service import is_banished
                e = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                    if str(enemy.get('id')) == str(actor_id)), None)
                live_target = await db.get(Character, str(target_id))
                if (not e or e.get('hp_current', 0) <= 0 or action_blocking_reasons(e) or is_banished(e)
                        or not live_target or live_target.hp_current <= 0 or is_banished(live_target)):
                    break
            if achar:
                from services.combat_action_rules_service import action_blocking_reasons
                from services.combat_banishment_service import is_banished
                current_target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                    if str(enemy.get('id')) == str(target_id)), None)
                if (achar.hp_current <= 0 or action_blocking_reasons(achar) or not current_target
                        or current_target.get('hp_current', 0) <= 0 or is_banished(current_target)):
                    break
            if enemy_action and not enemy_weapon_ready:
                break
            shield = None
            if saved_weapon_hit and saved_weapon_hit['attack_index'] == atk_idx:
                from services.combat_attack_service import AttackResult

                attacks_attempted = atk_idx + 1
                attack_derived = saved_weapon_hit['attack_derived']
                rolled_target_derived = saved_weapon_hit['target_derived']
                ai_is_ranged = saved_weapon_hit['is_ranged']
                weapon_resource = saved_weapon_hit['weapon_resource']
                paid_maneuver = saved_weapon_hit['paid_maneuver']
                defender_interception = saved_weapon_hit['defender_interception']
                protection = {}
                shield = saved_weapon_hit['effect']
                result_obj = AttackResult(deepcopy(saved_weapon_hit['attack_roll']), 0, None, '',
                    attack_derived.get('damage_type'))
            else:
                attack_derived = actor_derived
                weapon_resource = None
                paid_maneuver = None
                if achar:
                    character_range = character_attack_range(achar, ai_dist,
                        prefer_melee=decision.get('attack_maneuver') == 'lunging')
                    ai_is_ranged, ai_reach = character_range['is_ranged'], character_range['reach']
                    if not character_range['in_range'] and not lunge_available(achar, combat, decision, target_id,
                            is_ranged=ai_is_ranged, distance=ai_dist, reach=ai_reach):
                        break
                    current_target = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                        if str(enemy.get('id')) == str(target_id)), None)
                    if current_target:
                        ai_target_conditions = target_conditions(target_data=current_target, target_character=None)
                    needs_lunge = not ai_is_ranged and ai_dist * 5 > ai_reach
                    if needs_lunge and not lunge_available(achar, combat, decision, target_id,
                            is_ranged=ai_is_ranged, distance=ai_dist, reach=ai_reach):
                        break
                if is_enemy and e:
                    enemy_action = choose_enemy_action(e, is_ranged=ai_is_ranged, distance=ai_dist,
                        include_stowed=True, index=atk_idx, count=num_attacks, others=[*enemies, *all_characters])
                    if enemy_action.get('_unavailable_multiattack'):
                        all_narrations.append(f'{actor_name} 的这一次多重攻击所需武器不可用。')
                        continue
                    if enemy_action.get('_unarmed_fallback') and atk_idx > 0:
                        break  # Losing a weapon does not grant extra unarmed attacks.
                    enemy_weapon_ready, equipment_notes = ready_enemy_weapon(session, combat, e, enemy_action,
                        others=[*enemies, *all_characters])
                    inventory_changed = inventory_changed or bool(equipment_notes)
                    all_narrations.extend(f'{actor_name}：{note}' for note in equipment_notes)
                    if not enemy_weapon_ready or not enemy_action_in_range(enemy_action, ai_dist):
                        break
                    ai_is_ranged = _action_is_ranged(enemy_action)
                    try:
                        attack_derived = enemy_action_derived(e, enemy_action)
                    except CombatAttackRollError as exc:
                        all_narrations.append(f'{actor_name}：{exc.detail}')
                        break
                    inventory_changed = True
                # Continuations resume an authored sequence slot, including slots
                # skipped because their weapon was lost. Never repeat a later hit.
                if achar:
                    from services.wild_shape_service import natural_weapon
                    natural = natural_weapon(achar, atk_idx)
                    if natural: attack_derived = {**actor_derived, 'natural_weapon_damage':natural['damage'],'damage_type':natural['damage_type']}
                    else:
                        from services.combat_weapon_profile_service import character_attack_profile
                        from services.weapon_grip_service import attack_hand_extras
                        attack_derived = {**attack_derived, '_attack_extra_hands': await attack_hand_extras(db, session, combat, achar)}
                        try:
                            attack_derived = character_attack_profile(achar, attack_derived, is_ranged=ai_is_ranged)
                        except CombatAttackRollError as exc:
                            all_narrations.append(f'{actor_name}：{exc.detail}')
                            break
                protection = {}
                if is_enemy and target_char_for_shield:
                    from services.combat_protection_service import offer_protection
                    saved = (resume_attack or {}).get('protection') or {}
                    protection = deepcopy(saved) if saved.get('attack_index') == atk_idx else {'attack_index': atk_idx}
                    prompt = await offer_protection(db, session, combat, e, target_char_for_shield, protection)
                    if prompt:
                        return await _pause_ai_protection(db, session, combat, actor_id, actor_name,
                            target_char_for_shield, prompt, protection, atk_idx, num_attacks, decision,
                            decided_reason, total_damage, all_narrations, ready_action_results,
                            opportunity_attacks, concentration_checks, preserved_ready_states)
                if is_enemy and e:
                    try:
                        weapon_resource = consume_enemy_weapon(session, e, enemy_action)
                    except CombatAttackRollError as exc:
                        all_narrations.append(f'{actor_name}：{exc.detail}')
                        break
                elif achar:
                    from services.combat_ammunition_service import consume_attack_weapon_resource
                    from services.combat_thrown_recovery_service import record_recoverable_thrown_weapon
                    try:
                        use = consume_attack_weapon_resource(achar, is_ranged=ai_is_ranged, session=session)
                    except CombatAttackRollError as exc:
                        all_narrations.append(f'{actor_name}：{exc.detail}')
                        break
                    weapon_resource = use.to_dict() or None
                    if use.consumed:
                        flag_modified(achar, 'equipment')
                        inventory_changed = True
                    recovery = record_recoverable_thrown_weapon(session.game_state, character_id=str(achar.id),
                        character_name=actor_name, weapon_resource=weapon_resource, source='ai_attack')
                    if recovery is not None:
                        session.game_state = recovery
                        flag_modified(session, 'game_state')
                from services.combat_ai_maneuver_service import prepare_ai_feint
                feint = await prepare_ai_feint(db, session=session, combat=combat, actor=achar,
                    decision=decision, target_id=target_id)
                if feint:
                    paid_maneuver = feint
                    decision['_maneuver_spent'] = True
                    actor_ts = _get_ts(combat, actor_id)
                if attacks_attempted == attack_offset:
                    if actor_ts.get('being_helped'):
                        actor_ts['being_helped'] = False
                        _save_ts(combat, actor_id, actor_ts)
                    if atk_idx == 0 and target_is_enemy and not target_dodging:
                        defender_interception = apply_defender_interception(
                            combat=combat, attacker_id=actor_id, target_id=target_id,
                            enemies=enemies, positions=positions,
                            get_turn_state_func=_get_ts, save_turn_state_func=_save_ts)
                attacks_attempted = atk_idx + 1
                if bonus_attack:
                    budget = _get_ts(combat, actor_id)
                    record_ai_attack_budget(budget, decision, attacks_attempted)
                    _save_ts(combat, actor_id, budget)
                    all_narrations.append('战争魔法：支付附赠动作进行一次武器攻击。')
                from services.combat_fear_service import fear_in_sight
                from services.combat_distracting_service import consume_distracting
                distracted = await consume_distracting(db, session=session, combat=combat, target_id=target_id, attacker_id=actor_id, enemies=enemies)
                if achar and needs_lunge:
                    from services.combat_attack_maneuver_service import spend_declared_maneuver
                    paid_maneuver = spend_declared_maneuver(achar, 'lunging')
                    decision['_maneuver_spent'] = True
                from services.combat_prop_service import consume_alarm_distraction
                alarm_distraction = consume_alarm_distraction(session, e) if is_enemy and e else False
                other_disadvantage = target_dodging or bool(protection.get('effect')) or alarm_distraction or (bool(defender_interception) and atk_idx == 0)
                result_obj = svc.resolve_melee_attack(
                    combat=combat,
                    attacker_derived=attack_derived,
                    attacker_entity=e if is_enemy else achar,
                    fear_visible=await fear_in_sight(db, e if is_enemy else achar, combat=combat, session=session),
                    target_id=target_id,
                    target_derived=ai_target_derived,
                    advantage=distracted or (extra_adv if atk_idx == 0 else False),
                    disadvantage=other_disadvantage,
                    is_ranged=ai_is_ranged,
                    attacker_conditions=(
                        list(e.get("conditions", []))
                        if is_enemy and e
                        else list(getattr(achar, "conditions", None) or [])
                    ),
                    target_conditions=ai_target_conditions,
                    distance=ai_dist,
                    defer_damage=bool(achar),
                )
                if alarm_distraction:
                    result_obj.attack_roll.setdefault('disadvantage_sources', []).append('alarm bell')
                result_obj, precision = improve_ai_miss(achar, decision, result_obj,
                    attack_derived=attack_derived, target_derived=ai_target_derived, is_ranged=ai_is_ranged,
                    defer_damage=bool(achar))
                if precision:
                    paid_maneuver = precision
                    decision['_maneuver_spent'] = True
                if atk_idx == 0 and "guiding_bolt" in ai_target_conditions:
                    await consume_guiding_bolt_condition(
                        db,
                        target_id=target_id,
                        target_is_enemy=not bool(target_char_for_shield),
                        enemies=enemies,
                        session=session,
                    )
                    ai_target_conditions = [
                        condition for condition in ai_target_conditions
                        if condition != "guiding_bolt"
                    ]
                rolled_target_derived = ai_target_derived
                if achar and target_is_enemy and result_obj.attack_roll.get('hit'):
                    from services.enemy_allied_ai_weapon_absorb_service import stage_allied_weapon_shield, apply_shielded_roll
                    from services.enemy_shield_counterspell_service import _enemy

                    enemy = _enemy(session, target_id)
                    if weapon_resource:
                        result_obj.attack_roll['weapon_resource'] = deepcopy(weapon_resource)
                    if defender_interception:
                        result_obj.attack_roll['defender_interception'] = deepcopy(defender_interception)
                    waiting, shield = await stage_allied_weapon_shield(db, session=session, combat=combat,
                        attacker=achar, enemy=enemy, continuation=return_continuation(atk_idx, paid_summary()),
                        shot={'attack_index': atk_idx, 'attack_roll': deepcopy(result_obj.attack_roll),
                            'attack_derived': attack_derived, 'target_derived': rolled_target_derived,
                            'is_ranged': ai_is_ranged, 'weapon_resource': weapon_resource, 'paid_maneuver': paid_maneuver,
                            'defender_interception': defender_interception})
                    if waiting:
                        return waiting
                    if shield:
                        apply_shielded_roll(result_obj.attack_roll, shield)
            if shield:
                from services.combat_enemy_damage_service import enemy_target_state
                from services.enemy_shield_counterspell_service import _enemy

                enemy_weapon_shields.append(deepcopy(shield))
                enemies = list((session.game_state or {}).get('enemies', enemies))
                live_defender = _enemy(session, target_id)
                if live_defender is not None:
                    target_state = enemy_target_state(live_defender)
                    target_name, target_new_hp = target_state['target_name'], target_state['hp_current']
                    if shield['hit_blocked']:
                        all_narrations.append(f'{target_name}的护盾术挡下了原攻击。')
                    elif shield['counterspelled']:
                        all_narrations.append(f'{target_name}的护盾术被反制，恢复原攻击。')
                if shield['cancelled']:
                    # This was the paid strike. No later attack may use a replacement target.
                    num_attacks = attacks_attempted
            if achar:
                from services.combat_attack_service import resolve_rolled_attack_damage

                result_obj = resolve_rolled_attack_damage(attack_derived, rolled_target_derived, result_obj.attack_roll,
                    is_ranged=ai_is_ranged)
            maneuver_pending = await prepare_ai_hit(db, session=session, combat=combat, actor=achar,
                decision={**decision, '_last_attack': atk_idx == num_attacks - 1},
                target_id=target_id, result=result_obj, is_ranged=ai_is_ranged, paid=paid_maneuver)
            if maneuver_pending:
                paid_maneuver = maneuver_pending['maneuver']
                decision['_maneuver_spent'] = True
                enemies = list((session.game_state or {}).get('enemies', enemies))
            if paid_maneuver:
                info = {**deepcopy(paid_maneuver), 'attack_index': atk_idx, 'target_id': target_id,
                    'damage_roll': deepcopy((maneuver_pending or {}).get('maneuver_damage') or
                        (getattr(result_obj, 'damage_roll', None) or {}).get('maneuver_damage'))}
                maneuver_results.append(info)
                result_obj.attack_roll['maneuver'] = info
                all_narrations.append(f"{actor_name}使用{LABELS[paid_maneuver['name']]}，消耗1枚{paid_maneuver['die']}优势骰。")
            if weapon_resource:
                result_obj.attack_roll['weapon_resource'] = deepcopy(weapon_resource)
            if protection.get('effect'):
                result_obj.attack_roll['protection'] = deepcopy(protection['effect'])
                sources = result_obj.attack_roll.get('disadvantage_sources', [])
                if not target_dodging and not defender_interception:
                    sources = [source for source in sources if source != 'external disadvantage']
                result_obj.attack_roll['disadvantage_sources'] = [*sources, 'protection fighting style']
                all_narrations.append(f"{protection['effect']['protector_name']} 举盾保护 {target_name or target_char_for_shield.name}，干扰这一次攻击。")
            if enemy_action:
                result_obj.attack_roll['enemy_action'] = {key: enemy_action[key] for key in
                    ('name', 'type', 'attack_bonus', 'damage_dice', 'damage_type') if key in enemy_action}
                if weapon_resource:
                    result_obj.attack_roll['weapon_resource'] = weapon_resource
                spent = _get_ts(combat, actor_id)
                spent.update(attacks_made=attacks_attempted, action_used=True)
                _save_ts(combat, actor_id, spent)
            if first_attack_roll is None:
                if defender_interception:
                    result_obj.attack_roll = {
                        **result_obj.attack_roll,
                        "defender_interception": defender_interception,
                    }
                first_attack_roll = result_obj

            atk_damage = result_obj.damage
            applied_damage = atk_damage
            extra_damage_notes: list[str] = []

            if result_obj.attack_roll["hit"] and achar and ai_class_res.get("raging", False):
                rage_bonus = svc.get_rage_bonus(ai_level)
                atk_damage += rage_bonus
                ai_sub_effects = actor_derived.get("subclass_effects", {})
                if ai_sub_effects.get("divine_fury") and atk_idx == 0:
                    fury_roll = roll_dice(f"1d6+{ai_level // 2}")
                    atk_damage += fury_roll["total"]

            sneak_context = sneak_result = None
            if result_obj.attack_roll["hit"] and achar and ai_class == "Rogue":
                from services.combat_sneak_attack_service import capture_sneak_context, roll_sneak_attack
                sneak_context = await capture_sneak_context(db, session=session, combat=combat, actor=achar,
                    target_id=target_id, target_is_enemy=target_is_enemy, enemies=enemies,
                    profile=attack_derived.get('_weapon_profile'), attack_roll=result_obj.attack_roll)
                sneak_result = roll_sneak_attack(achar, sneak_context,
                    is_crit=bool(result_obj.attack_roll.get('is_crit')), consume=target_is_enemy)
                if sneak_result:
                    atk_damage += sneak_result['damage']
                    extra_damage_notes.append(sneak_result['note'])

            if result_obj.attack_roll["hit"]:
                from services.eldritch_knight_service import record_eldritch_strike
                record_eldritch_strike(e if is_enemy else achar, combat, target_id)
                weapon_damage_type = getattr(result_obj, 'damage_type', None) or actor_derived.get("damage_type", "piercing")
                if target_is_enemy:
                    target_enemy_data = next((enemy for enemy in enemies if enemy["id"] == target_id), None)
                    if target_enemy_data:
                        weapon_damage_type = (
                            getattr(result_obj, 'damage_type', None) or actor_derived.get("damage_type")
                            or "piercing"
                        )
                else:
                    weapon_damage_type = getattr(result_obj, 'damage_type', None) or actor_derived.get("damage_type", "bludgeoning")
                from services.combat_sustained_source_service import capture_sustained_damage_context
                sustained_context = await capture_sustained_damage_context(
                    db, attacker=e if is_enemy else achar, attacker_id=actor_id,
                    target_id=target_id, target_is_enemy=target_is_enemy, enemies=enemies)
                sustained = apply_sustained_damage_effects(
                    damage=atk_damage,
                    extra_damage_notes=extra_damage_notes,
                    attacker_concentration=(e.get("concentration") if is_enemy and e else getattr(achar, "concentration", None)),
                    attacker_id=actor_id,
                    sustained_context=sustained_context,
                    target_conditions=ai_target_conditions,
                    target_id=target_id,
                    target_is_enemy=target_is_enemy,
                    enemies=enemies,
                    weapon_damage_type=weapon_damage_type,
                    weapon_magical=(attack_derived.get('_weapon_profile') or {}).get('magical'),
                    apply_damage_with_resistance=lambda amount, *_args: amount,
                    is_crit=bool(result_obj.attack_roll.get("is_crit")),
                )
                atk_damage = sustained.damage
                extra_damage_notes = sustained.extra_damage_notes
                components = sustained.damage_components
                deferred_effects = {'sneak_attack': sneak_context} if sneak_result else {}
                attacker = e if is_enemy else achar
                if attacker and not ai_is_ranged:
                    from services.combat_absorb_elements_service import eligible_absorb_rider
                    from services.combat_damage_bonus_service import apply_absorb_elements_damage_rider

                    if cast := eligible_absorb_rider(attacker, combat):
                        rider = apply_absorb_elements_damage_rider(attacker=attacker, combat=combat,
                            damage=atk_damage, extra_damage_notes=extra_damage_notes,
                            is_ranged=False, target_id=target_id, target_is_enemy=target_is_enemy, enemies=enemies,
                            apply_damage_with_resistance=lambda amount, *_args: amount,
                            roll_dice_func=roll_dice, is_crit=bool(result_obj.attack_roll.get('is_crit')),
                            consume=target_is_enemy)
                        components = (*components, *rider.damage_components)
                        atk_damage, extra_damage_notes = rider.damage, rider.extra_damage_notes
                        if not target_is_enemy:
                            deferred_effects['absorb_elements'] = cast

                if target_is_enemy:
                    for enemy in enemies:
                        if enemy["id"] == target_id:
                            if achar is not None and any(part['damage'] > 0
                                    and part['damage_type'] in ABSORB_ELEMENTS_DAMAGE_TYPES
                                    for part in components):
                                from services.combat_enemy_damage_service import enemy_target_state
                                from services.enemy_allied_ai_weapon_absorb_service import stage_allied_weapon_absorb

                                target_state = enemy_target_state(enemy)
                                target_name, target_new_hp = target_state['target_name'], target_state['hp_current']
                                waiting, effect = await stage_allied_weapon_absorb(db, session=session, combat=combat,
                                    attacker=achar, enemy=enemy,
                                    continuation=return_continuation(attacks_attempted, paid_summary()),
                                    subattack={'attack_result': result_obj.attack_roll, 'damage_roll': result_obj.damage_roll,
                                        'components': components, 'maneuver_pending': maneuver_pending,
                                        'extra_damage_notes': extra_damage_notes})
                                if waiting:
                                    return waiting
                                if effect:
                                    enemies = list((session.game_state or {}).get('enemies', []))
                                    enemy = next(row for row in enemies if str(row.get('id')) == str(target_id))
                                    enemy_weapon_absorptions.append(effect)
                                    result_obj.attack_roll['defender_reaction'] = deepcopy(effect)
                            atk_damage, injury, info = await _apply_allied_weapon_hit(db, session=session,
                                combat=combat, attacker=achar, enemy=enemy, enemies=enemies, result=result_obj,
                                components=components, maneuver=maneuver_pending)
                            target_new_hp = enemy["hp_current"]
                            target_state = injury['target_state']
                            if injury['concentration_check']:
                                concentration_checks.append(injury['concentration_check'])
                            if info:
                                maneuver_results[-1].update(info)
                                if (info.get('effect') or {}).get('narration'):
                                    all_narrations.append(info['effect']['narration'])
                                target_new_hp = target_state['hp_current']
                    applied_damage = atk_damage
                    session.game_state = {**(session.game_state or {}), 'enemies': enemies}
                    flag_modified(session, "game_state")
                    target_name = target_data.get("name", "敌人")
                else:
                    tchar = await db.get(Character, target_id)
                    if tchar:
                        pending_hit = capture_incoming_hit(tchar, attacker_id=actor_id,
                            attacker_name=actor_name, attack_roll=result_obj.attack_roll,
                            damage=atk_damage, damage_type=weapon_damage_type, is_ranged=ai_is_ranged,
                            damage_components=components, deferred_hit_effects=deferred_effects)
                        if pending_hit and is_enemy:
                            from services.combat_death_save_service import turn_token
                            pending_hit['ai_weapon_origin'] = {'turn_token': turn_token(combat)}
                            from services.combat_banishment_return_ai_service import identity
                            from services.combat_command_service import combat_receipt
                            ai_key = identity(str(combat.id), turn_token(combat))
                            if combat_receipt(session, ai_key):
                                pending_hit['ai_return_key'] = ai_key
                        before_prompt = await offer_incoming_reaction(db, session, combat, tchar, pending_hit)
                        if before_prompt:
                            return await _pause_ai_attack(db, session, combat, actor_id, actor_name,
                                tchar, result_obj, before_prompt, attacks_attempted, num_attacks,
                                decision, decided_reason, total_damage, all_narrations,
                                ready_action_results, opportunity_attacks, concentration_checks, preserved_ready_states)
                        if pending_hit:
                            settled = await settle_incoming_hit(db, session, combat, tchar, pending_hit)
                            if settled.get('damage_resolution_components'):
                                db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                                    content=f'{actor_name} 对 {tchar.name} 的伤害来源说明。',
                                    dice_result={'type': 'damage_origin', 'attacker_id': actor_id,
                                        'target_id': tchar.id,
                                        'damage_resolution_components': settled['damage_resolution_components']}))
                            applied_damage = settled["damage"]
                            target_state = settled["target_state"]
                            retaliation = target_state.get('retaliation') or {}
                            if retaliation.get('enemy_absorption'):
                                paid_armor_retaliation = deepcopy(retaliation)
                            if settled.get('automatic_reaction'):
                                reaction = settled['automatic_reaction']
                                result_obj.attack_roll['defender_reaction'] = deepcopy(reaction)
                                all_narrations.append(f"{tchar.name}自动招架，减免{reaction['actual_damage_prevented']}点伤害。")
                            if settled["concentration_check"]:
                                concentration_checks.append(settled["concentration_check"])
                            if settled["reaction_prompt"]:
                                all_narrations.append(svc._build_narration(actor_name, tchar.name,
                                    result_obj.attack_roll, settled["damage"]))
                                return await _pause_ai_attack(db, session, combat, actor_id, actor_name,
                                    tchar, result_obj, settled["reaction_prompt"], attacks_attempted,
                                    num_attacks, decision, decided_reason, total_damage + settled["damage"],
                                    all_narrations, ready_action_results, opportunity_attacks, concentration_checks, preserved_ready_states,
                                    paid_hit=True, settled=settled, first_attack=first_attack_roll.attack_roll)
                            # Concentration cleanup/retaliation may replace game_state.
                            state = session.game_state or {}
                            enemies = list(state.get("enemies", enemies))
                            e = next((item for item in enemies if str(item.get("id")) == str(actor_id)), e)
                        else:
                            target_state = build_character_target_state(tchar)
                        target_new_hp = tchar.hp_current
                        target_name = tchar.name

            total_damage += applied_damage
            attack_narration = svc._build_narration(actor_name, target_name or target_data.get("name", "?"), result_obj.attack_roll, applied_damage)
            if extra_damage_notes:
                attack_narration += f" ({', '.join(extra_damage_notes)})"
            if defender_interception and atk_idx == 0:
                attack_narration += f"（{defender_interception['defender_name']} 护卫干扰）"
            all_narrations.append(attack_narration)

            if maneuver_pending and maneuver_pending['maneuver']['name'] == 'sweeping':
                from services.combat_ai_sweeping_service import finish_ai_sweep

                primary_down = target_new_hp is not None and target_new_hp <= 0
                if primary_down:
                    _grant_ai_dark_ones_blessing(achar, actor_derived, all_narrations)
                continuation = return_continuation(attacks_attempted, paid_summary(), before_end=primary_down)
                waiting = await finish_ai_sweep(db, session=session, combat=combat, actor=achar,
                    pending=maneuver_pending, continuation=continuation)
                if waiting:
                    return waiting
                summary = continuation['return_summary']
                maneuver_results, all_narrations = summary['maneuver_results'], summary['narrations']
                enemy_weapon_absorptions = summary.get('enemy_weapon_absorptions', [])
                enemy_weapon_shields = summary.get('enemy_weapon_shields', [])
                concentration_checks = summary['concentration_checks']
                first_attack_roll.attack_roll = summary['attack_result']
                enemies = list((session.game_state or {}).get('enemies', []))

            effect = (maneuver_results[-1].get('effect') or {}) if maneuver_pending else {}
            if effect.get('name') in {'pushing', 'maneuvering'} and (
                    effect.get('pending_movement') or (maneuver_pending or {}).get('_ai_pushing_fall')):
                followup = await _pause_allied_weapon_movement(db, session=session, combat=combat, actor=achar,
                    pending=maneuver_pending, effect=effect, decision=decision, reason=decided_reason,
                    completed=attacks_attempted, total=num_attacks, summary={
                        'damage': total_damage, 'target_id': target_id, 'target_name': target_data.get('name', ''),
                        'target_new_hp': target_new_hp, 'target_state': deepcopy(target_state),
                        'attack_result': deepcopy(first_attack_roll.attack_roll),
                        'maneuver_results': deepcopy(maneuver_results),
                        **({'enemy_weapon_absorptions': deepcopy(enemy_weapon_absorptions)} if enemy_weapon_absorptions else {}),
                        **({'enemy_weapon_shields': deepcopy(enemy_weapon_shields)} if enemy_weapon_shields else {}),
                        'narration': ' | '.join(text for text in all_narrations if text != effect.get('narration')),
                        'ready_action_results': ready_action_results,
                        'opportunities': [{key: value for key, value in item.items() if key != 'log'}
                            for item in opportunity_attacks], 'concentration_checks': concentration_checks})
                if followup:
                    if followup['pending_movement'] or followup.get('ai_return'):
                        return followup
                    state = _get_ts(combat, actor_id)
                    saved = resume_ai_followup(session, state.pop('ai_attack_continuation'))
                    _save_ts(combat, actor_id, state)
                    maneuver_results, all_narrations = saved['maneuver_results'], [saved['narration']]
                    target_state, target_new_hp = saved['target_state'], saved['target_new_hp']
                    positions = dict(combat.entity_positions or {})
                    enemies = list((session.game_state or {}).get('enemies') or [])

            if achar or _get_ts(combat, actor_id).get(INCOMING):
                waiting = await return_checkpoint(attacks_attempted)
                if waiting:
                    return waiting
                waiting = await incoming_after_return(attacks_attempted)
                if waiting:
                    return waiting
                positions = dict(combat.entity_positions or {})
                ai_dist = _check_attack_range(positions.get(str(actor_id)), positions.get(str(target_id)), ai_is_ranged)[1]
                enemies = list((session.game_state or {}).get('enemies') or [])

            if not result_obj.attack_roll['hit'] and is_enemy and target_char_for_shield:
                from services.combat_riposte_service import offer_riposte
                prompt = await offer_riposte(db, session, combat, target_char_for_shield,
                    attacker_id=actor_id, attacker_name=actor_name, attack=result_obj.attack_roll, is_ranged=ai_is_ranged)
                if prompt:
                    return await _pause_ai_attack(db, session, combat, actor_id, actor_name,
                        target_char_for_shield, result_obj, prompt, attacks_attempted, num_attacks,
                        decision, decided_reason, total_damage, all_narrations, ready_action_results,
                        opportunity_attacks, concentration_checks, preserved_ready_states)

            if (target_new_hp is not None and target_new_hp <= 0 and not is_enemy and achar
                    and (not maneuver_pending or maneuver_pending['maneuver']['name'] != 'sweeping')):
                _grant_ai_dark_ones_blessing(achar, actor_derived, all_narrations)

            if (target_new_hp is not None and target_new_hp <= 0) or (is_enemy and e and int(e.get("hp_current", 0)) <= 0):
                break
            if (shield and shield['cancelled']) or (enemy_action and enemy_action.get('_unarmed_fallback')):
                break

        if attacks_attempted:
            actor_ts_after_attack = _get_ts(combat, actor_id)
            record_ai_attack_budget(actor_ts_after_attack, decision, attacks_attempted)
            _save_ts(combat, actor_id, actor_ts_after_attack)

    reposition = (resume_attack or {}).get('reposition')
    if not reposition and target_id and e and not post_attack and not (resume_attack or {}).get('return_stage') == 'before_end':
        from services.combat_action_rules_service import action_blocking_reasons
        if int(e.get('hp_current', 0)) > 0 and not action_blocking_reasons(e):
            reposition = choose_skirmisher_reposition(actor=e, party=all_characters,
                positions=positions, turn_state=_get_ts(combat, actor_id), target_id=target_id,
                grid_data=combat.grid_data)
    if reposition:
        from services.combat_ai_move_continuation_service import move_for_ai_action, paused_ai_move
        if post_attack:
            moved = saved_movement
        else:
            moved = await move_for_ai_action(db, session=session, combat=combat, actor=e,
                destination={key: reposition[key] for key in ('x', 'y')}, user_id=user_id,
                continuation={'target_id': target_id, 'reason': decided_reason, 'decision': decision,
                    'attacks_completed': num_attacks, 'total_attacks': num_attacks,
                    'preserved_ready_states': preserved_ready_states, 'reposition': reposition,
                    'post_attack': {'target_id': target_id, 'target_name': target_name,
                        'target_new_hp': target_new_hp, 'target_state': target_state, 'damage': total_damage,
                        'attack_result': first_attack_roll.attack_roll if first_attack_roll else {},
                        **({'enemy_weapon_absorptions': deepcopy(enemy_weapon_absorptions)} if enemy_weapon_absorptions else {}),
                        **({'enemy_weapon_shields': deepcopy(enemy_weapon_shields)} if enemy_weapon_shields else {}),
                        'narrations': all_narrations, 'concentration_checks': concentration_checks,
                        'ready_results': ready_action_results,
                        'opportunities': [{key: value for key, value in item.items() if key != 'log'}
                            for item in opportunity_attacks]}})
            if moved.get('pending_movement') or moved.get('combat_over'):
                return {**paused_ai_move(combat, e, moved), 'damage': total_damage,
                    'target_id': target_id, 'target_state': target_state, 'target_new_hp': target_new_hp,
                    'attack_result': first_attack_roll.attack_roll if first_attack_roll else {}}
            ready_action_results.extend(moved.get('ready_action_results') or [])
            opportunity_attacks.extend({'attacker': item.get('attacker'), 'target': item.get('target'), 'result': item}
                for item in moved.get('opportunity_attacks') or [])
        positions = dict(combat.entity_positions or {})
        actor_ts_after = _get_ts(combat, actor_id)
        actor_ts_after.pop('ai_attack_continuation', None)
        distance = int((moved.get('movement') or {}).get('distance_ft', 0))
        skirmisher_reposition = {'from': reposition['from'], 'to': positions[str(actor_id)],
            'steps': distance // 5}
        actor_ts_after['skirmisher_reposition'] = skirmisher_reposition
        _save_ts(combat, actor_id, actor_ts_after)
        enemies = list((session.game_state or {}).get('enemies') or [])
        e = next((enemy for enemy in enemies if str(enemy.get('id')) == str(actor_id)), e)
        all_narrations.append(f'↩ {actor_name} 游击撤步 {distance}ft。')

    from services.combat_banishment_service import LEDGER_KEY
    if achar and LEDGER_KEY in (combat.grid_data or {}):
        from services.combat_banishment_return_ai_service import check_ai_outcome
        combat_over, outcome = await check_ai_outcome(db, session, combat)
        waiting = await return_checkpoint(_get_ts(combat, actor_id).get('attacks_made', attack_offset), before_end=True)
        if waiting:
            return waiting
        if not combat_over:
            combat_over, outcome = await check_ai_outcome(db, session, combat)
        if combat_over:
            summary = paid_summary()
            db.add(GameLog(session_id=session_id, role=f'companion_{actor_name}', log_type='combat',
                content=summary['narration'], dice_result={'attack': summary['attack_result'], 'damage': total_damage}))
            return {**summary, 'combat_over': True, 'outcome': outcome, 'combat': None}

    if not all_narrations:
        all_narrations.append(f'{actor_name} 原攻击已因参与者离场而取消。' if protection_cancelled else
            f"{actor_name} 的攻击已结算。" if resume_attack else f"{actor_name} 没有找到目标，跳过回合。")

    mechanical_narration = " | ".join(all_narrations) if len(all_narrations) > 1 else all_narrations[0]
    result_obj = first_attack_roll

    ai_actor_class = ai_class if achar else (e.get("name", "怪物") if e else "")
    batch_actions = [{
        "actor_name": actor_name,
        "actor_class": ai_actor_class,
        "target_name": target_name or "目标",
        "mechanical_desc": f"{mechanical_narration}" + (f"（战术：{decided_reason}）" if decided_reason and not decision.get("_fallback") else ""),
    }]
    vivid_results = await narrate_batch(batch_actions)
    narration = vivid_results[0] if vivid_results[0] else mechanical_narration

    ai_tick_logs = await resolve_ai_end_of_turn(db, combat=combat,
        session_id=session_id,
        session=session,
        actor_name=actor_name,
        is_enemy=is_enemy,
        enemy=e,
        character=achar,
        enemies=enemies,
    )

    war_magic = war_magic_summary(decision, actor_id, result_obj.attack_roll if result_obj else None,
        total_damage, target_id, target_new_hp, target_state)
    role_key = "enemy" if is_enemy else f"companion_{actor_name}"
    sweeping_attack = next((entry['effect'] for entry in maneuver_results if entry['name'] == 'sweeping'), None)
    movement_attack = next((entry['effect'] for entry in maneuver_results if entry['name'] in {'pushing', 'maneuvering'}), None)
    db.add(GameLog(
        session_id=session_id,
        role=role_key,
        content=narration,
        log_type="combat",
        dice_result={"attack": result_obj.attack_roll, "damage": total_damage,
            **({'enemy_weapon_absorptions': deepcopy(enemy_weapon_absorptions)} if enemy_weapon_absorptions else {}),
            **({'enemy_weapon_shields': deepcopy(enemy_weapon_shields)} if enemy_weapon_shields else {}),
            **({'commanders_result': commanded} if commanded else {}),
            **({'war_magic_attack': war_magic} if war_magic else {}),
            **({'sweeping_attack': sweeping_attack} if sweeping_attack else {}),
            **({'maneuver_effect': movement_attack} if movement_attack else {})} if result_obj else
                {'commanders_result': commanded} if commanded else None,
    ))
    for tl in ai_tick_logs:
        db.add(tl)

    advance_result = await advance_ai_turn(
        combat,
        session,
        db,
        turn_order,
        next_index,
        preserve_turn_states={**preserved_ready_states, **_ready_action_preserved_turn_states(ready_action_results)},
    )

    player_check = await db.get(Character, session.player_character_id)
    party_characters = [
        await db.get(Character, str(character["id"]))
        for character in all_characters
        if character.get("id")
    ]
    alive_party = [
        character
        for character in party_characters
        if character and character.hp_current > 0
    ]
    player_hp_for_outcome = max(
        [character.hp_current for character in alive_party],
        default=player_check.hp_current if player_check else 0,
    )
    from services.encounter_objectives import automatic_objective
    combat_over, outcome = ((False, None) if automatic_objective(combat) or advance_result.get('pending_save')
                            else svc.check_combat_over(enemies, player_hp_for_outcome))
    if combat_over:
        from services.combat_banishment_service import finish_combat_banishments
        if not await finish_combat_banishments(db, session=session, combat=combat):
            combat_over, outcome = False, None
        from services.combat_banishment_return_hazard_service import has_unfinished_returns
        if has_unfinished_returns(combat):
            combat_over, outcome = False, None
    if combat_over:
        from services.combat_source_maneuver_service import expire_source_maneuvers
        await expire_source_maneuvers(db, session, combat, clear=True)
        from services.long_casting_clock_service import finish_combat_clock
        await finish_combat_clock(db, session, combat, outcome=outcome)
        try:
            _old_cs = (await db.execute(select(CombatState).where(CombatState.session_id == session_id))).scalars().first()
            if _old_cs:
                await db.delete(_old_cs)
        except Exception:
            pass

    player_targeted = bool(is_enemy and target_id and await db.get(Character, target_id))
    if (target_state and not target_state.get('retaliation') and paid_armor_retaliation
            and str(target_state.get('target_id')) == str(paid_armor_retaliation['defender_id'])):
        target_state['retaliation'] = paid_armor_retaliation
    from services.combat_source_maneuver_service import refresh_goading_snapshots
    await refresh_goading_snapshots(db, session, target_state)
    player_can_react = False
    reaction_prompt = None
    response_advance_result = dict(advance_result or {})

    await commit_revisioned(
        db,
        session,
        session_changed=bool(combat_over) or inventory_changed,
        combat_changed=True,
    )
    from services.combat_ai_sweeping_service import swept_target_states
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    return {
        'ai_return_finalize': has_unfinished_returns(combat),
        "actor_name": actor_name,
        "actor_id": actor_id,
        "narration": narration,
        "attack_result": result_obj.attack_roll if result_obj else {},
        **({'war_magic_attack': war_magic} if war_magic else {}),
        "maneuver_results": maneuver_results,
        **({'sweeping_attack': sweeping_attack} if sweeping_attack else {}),
        **({'maneuver_effect': movement_attack} if movement_attack else {}),
        "target_results": [*swept_target_states(session, maneuver_results), *(movement_attack or {}).get('target_results', [])],
        "damage": total_damage,
        **({'enemy_weapon_absorptions': deepcopy(enemy_weapon_absorptions)} if enemy_weapon_absorptions else {}),
        **({'enemy_weapon_shields': deepcopy(enemy_weapon_shields)} if enemy_weapon_shields else {}),
        "target_id": target_id,
        "target_new_hp": target_new_hp,
        "target_state": target_state,
        **({'paid_armor_retaliation': paid_armor_retaliation} if paid_armor_retaliation
            and ((target_state or {}).get('retaliation') != paid_armor_retaliation) else {}),
        "concentration_check": concentration_checks[-1] if concentration_checks else None,
        "concentration_checks": concentration_checks,
        "player_targeted": player_targeted,
        "player_can_react": player_can_react,
        "reaction_prompt": reaction_prompt,
        "skirmisher_reposition": skirmisher_reposition,
        "next_turn_index": next_index,
        "round_number": combat.round_number,
        "combat_over": combat_over,
        "outcome": outcome,
        "entity_positions": dict(combat.entity_positions or {}),
        "ready_action_results": ready_action_results,
        "opportunity_attacks": _flatten_opportunity_attacks(opportunity_attacks),
        **response_advance_result,
    }


def _grant_ai_dark_ones_blessing(attacker, derived, narrations):
    if derived.get('subclass_effects', {}).get('dark_ones_blessing'):
        temp_hp = max(1, derived.get('ability_modifiers', {}).get('cha', 0) + attacker.level)
        apply_generic_temporary_hp_to_character(attacker, amount=temp_hp, source='dark_ones_blessing')
        narrations.append(f'{attacker.name} 获得 {temp_hp} 临时HP（黑暗祝福）')


async def _apply_allied_weapon_hit(db, *, session, combat, attacker, enemy, enemies, result, components, maneuver):
    from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
    from services.combat_enemy_damage_service import apply_enemy_injury
    from services.combat_ai_maneuver_service import finish_ai_maneuver

    resolved = resolve_typed_damage_resistance(enemy, components)
    origin_fields = unknown_origin_fields(resolved)
    if origin_fields:
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=f'{attacker.name} 对 {enemy["name"]} 的伤害来源说明。',
            dice_result={'type': 'damage_origin', 'attacker_id': str(attacker.id),
                'target_id': enemy['id'], **origin_fields}))
    injury = await apply_enemy_injury(db, session=session, enemy=enemy,
        enemies=enemies, damage=resolved['damage'], combat=combat)
    info = None
    if maneuver and maneuver['maneuver']['name'] != 'sweeping':
        info = await finish_ai_maneuver(db, session=session, combat=combat, pending=maneuver,
            enemies=enemies, target_state=injury['target_state'], result=result, actor=attacker)
    return resolved['damage'], injury, info


async def _pause_allied_weapon_movement(db, *, session, combat, actor, pending, effect,
        decision, reason, completed, total, summary):
    from services.combat_ai_pushing_service import pause_ai_push
    from services.combat_ai_maneuvering_service import pause_ai_maneuvering

    pause = pause_ai_push if effect['name'] == 'pushing' else pause_ai_maneuvering
    return await pause(db, session=session, combat=combat, actor=actor, pending=pending, effect=effect,
        decision=decision, reason=reason, completed=completed, total=total, summary=summary)


async def finish_saved_ai_weapon_hit(db, *, session, combat, attacker, enemy, continuation, subattack, effect,
        previous_choices=()):
    """Settle the frozen hit before permitting the original AI turn to continue."""
    summary = continuation['return_summary']
    actor_id = summary['actor_id']
    completed = continuation['attacks_completed']
    current = subattack['attack_result']
    summary.setdefault('enemy_weapon_absorptions', []).append(deepcopy(effect))
    maneuver = subattack.get('maneuver_pending')
    aftermath = {}
    if enemy is None:
        continuation['return_stage'] = 'before_end'
        summary['narrations'].append('原武器伤害因参与者离场取消，已付资源保留。')
    else:
        targets = list((session.game_state or {}).get('enemies', []))
        result = SimpleNamespace(attack_roll=deepcopy(current), damage_roll=deepcopy(subattack['damage_roll']))
        result.attack_roll['defender_reaction'] = deepcopy(effect)
        damage, injury, info = await _apply_allied_weapon_hit(db, session=session, combat=combat,
            attacker=attacker, enemy=enemy, enemies=targets, result=result, components=subattack['components'],
            maneuver=maneuver)
        summary['damage'] += damage
        summary['target_state'] = injury['target_state']
        summary['target_new_hp'] = injury['target_state']['hp_current']
        if injury['concentration_check']:
            summary['concentration_checks'].append(injury['concentration_check'])
        attack_line = svc._build_narration(attacker.name, summary['target_name'], result.attack_roll, damage)
        if notes := subattack['extra_damage_notes']:
            attack_line += f" ({', '.join(notes)})"
        if info:
            summary['maneuver_results'][-1].update(info)
            aftermath = info.get('effect') or {}
            if aftermath.get('narration'):
                summary['narrations'].append(aftermath['narration'])
        summary['narrations'].append(attack_line)
        if summary.get('attack_result') == current:
            summary['attack_result'] = deepcopy(result.attack_roll)
        if summary['target_new_hp'] <= 0:
            continuation['return_stage'] = 'before_end'
            from services.dnd_rules import get_effective_derived
            _grant_ai_dark_ones_blessing(attacker, get_effective_derived(attacker), summary['narrations'])
        if maneuver and maneuver['maneuver']['name'] == 'sweeping':
            from services.combat_ai_sweeping_service import finish_ai_sweep

            waiting = await finish_ai_sweep(db, session=session, combat=combat, actor=attacker,
                pending=maneuver, continuation=continuation, previous_choices=previous_choices)
            if waiting:
                return waiting
    summary['narration'] = ' | '.join(summary['narrations'])
    summary['entity_positions'] = deepcopy(combat.entity_positions)
    state = _get_ts(combat, actor_id)
    state['ai_attack_continuation'] = continuation
    _save_ts(combat, actor_id, state)
    if aftermath.get('name') in {'pushing', 'maneuvering'} and (
            aftermath.get('pending_movement') or (maneuver or {}).get('_ai_pushing_fall')):
        movement_summary = {**summary, 'narration': ' | '.join(
            row for row in summary['narrations'] if row != aftermath.get('narration'))}
        waiting = await _pause_allied_weapon_movement(db, session=session, combat=combat,
            actor=attacker, pending=maneuver, effect=aftermath, decision=continuation['decision'],
            reason=continuation['reason'], completed=completed, total=continuation['total_attacks'],
            summary=movement_summary)
        if waiting:
            from services.combat_ai_maneuver_turn_service import remember_maneuver_turn
            remember_maneuver_turn(session, combat, actor_id, _get_ts(combat, actor_id)['ai_start_token'], waiting)
            return waiting
    return {**summary, 'pending_save': False, 'pending_damage': False, 'reaction_prompt': None,
        'concentration_check': next(reversed(summary['concentration_checks']), None)}


async def _pause_ai_protection(db, session, combat, actor_id, actor_name, target, prompt,
                               protection, index, total, decision, reason, damage, narrations,
                               ready_results, opportunities, concentration_checks, preserved_ready_states):
    state = _get_ts(combat, actor_id)
    from services.eldritch_knight_ai_service import record_ai_attack_budget
    record_ai_attack_budget(state, decision, index)
    state.update(ai_attack_continuation={
        'attacks_completed': index, 'total_attacks': total, 'target_id': str(target.id),
        'decision': deepcopy(decision), 'reason': reason, 'protection': deepcopy(protection),
        'preserved_ready_states': {**preserved_ready_states, **_ready_action_preserved_turn_states(ready_results)}})
    _save_ts(combat, actor_id, state)
    text = ' | '.join([*narrations, f'{actor_name} 的第 {index + 1} 次攻击等待护卫选择，尚未掷骰。'])
    db.add(GameLog(session_id=session.id, role='enemy', content=text, log_type='combat',
        dice_result={'damage': damage, 'awaiting_reaction': True, 'resolution_stage': 'before_attack'}))
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    return {'actor_id': actor_id, 'actor_name': actor_name, 'narration': text, 'attack_result': {},
        'damage': damage, 'target_id': str(target.id), 'target_new_hp': target.hp_current,
        'target_state': build_character_target_state(target), 'player_targeted': True,
        'player_can_react': True, 'reaction_prompt': prompt, 'next_turn_index': combat.current_turn_index,
        'round_number': combat.round_number, 'combat_over': False,
        'entity_positions': dict(combat.entity_positions or {}), 'ready_action_results': ready_results,
        'opportunity_attacks': _flatten_opportunity_attacks(opportunities), 'concentration_checks': concentration_checks}


async def _pause_ai_attack(db, session, combat, actor_id, actor_name, target, result,
                          prompt, completed, total, decision, reason, damage, narrations,
                          ready_results, opportunities, concentration_checks, preserved_ready_states, *,
                          paid_hit=False, settled=None, first_attack=None):
    from services.combat_ai_weapon_control_save_service import is_weapon_control_prompt
    weapon_save_wait = is_weapon_control_prompt(prompt)
    agathys_wait = bool(prompt.get('enemy_agathys_absorb_counterspell'))
    settled_state = (settled or {}).get('target_state') or {}
    absorption = (settled_state.get('retaliation') or {}).get('enemy_absorption')
    target_state = settled_state if agathys_wait or absorption or weapon_save_wait else build_character_target_state(target)
    actor_state = _get_ts(combat, actor_id)
    from services.eldritch_knight_ai_service import record_ai_attack_budget
    record_ai_attack_budget(actor_state, decision, completed)
    actor_state.update({"ai_attack_continuation": {"attacks_completed": completed, "total_attacks": total,
            "target_id": target.id, "decision": decision, "reason": reason,
            'incoming_summary': {'actor_id': actor_id, 'actor_name': actor_name,
                'target_id': target.id, 'target_name': target.name, 'target_new_hp': target.hp_current,
                'target_state': deepcopy(target_state), 'damage': damage, 'paid_hit': paid_hit,
                'attack_result': deepcopy(first_attack if weapon_save_wait and first_attack else result.attack_roll),
                'narrations': list(narrations),
                'maneuver_results': [], 'concentration_checks': deepcopy(concentration_checks),
                'ready_action_results': deepcopy(ready_results),
                'opportunities': [{key: value for key, value in item.items() if key != 'log'} for item in opportunities]},
            "preserved_ready_states": {**preserved_ready_states, **_ready_action_preserved_turn_states(ready_results)}}})
    from services.combat_banishment_return_ai_service import identity
    from services.combat_command_service import combat_receipt
    if combat_receipt(session, identity(str(combat.id), actor_state.get('ai_start_token'))):
        actor_state['ai_attack_continuation']['return_summary'] = deepcopy(actor_state['ai_attack_continuation']['incoming_summary'])
    if prompt.get('trigger') == 'melee_attack_missed':
        from services.enemy_riposte_weapon_absorb_service import MISS

        actor_state['ai_attack_continuation'][MISS] = prompt['pending_reaction_id']
    _save_ts(combat, actor_id, actor_state)
    text = " | ".join([*narrations, f"{actor_name} 的第 {completed} 次攻击等待 {target.name} 的反应选择。"])
    db.add(GameLog(session_id=session.id, role="enemy", content=text, log_type="combat",
        dice_result={"attack": result.attack_roll, "damage": damage, "awaiting_reaction": True}))
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    return {"actor_id": actor_id, "actor_name": actor_name, "narration": text,
        "pending_save": weapon_save_wait or prompt.get('trigger') == 'failed_saving_throw',
        **({'pending_after_damage': True} if weapon_save_wait else {}),
        **({'pending_counterspell': True, 'pending_defense': True, 'pending_damage': True} if agathys_wait else {}),
        "attack_result": result.attack_roll, "damage": damage, "target_id": target.id,
        "target_new_hp": target.hp_current, "target_state": target_state,
        "player_targeted": True, "player_can_react": True, "reaction_prompt": prompt,
        "next_turn_index": combat.current_turn_index, "round_number": combat.round_number,
        "combat_over": False, "outcome": None, "entity_positions": dict(combat.entity_positions or {}),
        "ready_action_results": ready_results, "opportunity_attacks": _flatten_opportunity_attacks(opportunities),
        "concentration_checks": concentration_checks,
        "concentration_check": concentration_checks[-1] if concentration_checks else None}


def _ready_action_preserved_turn_states(ready_action_results: list[dict]) -> dict[str, dict]:
    preserved: dict[str, dict] = {}
    for result in ready_action_results or []:
        if not isinstance(result, dict):
            continue
        actor_id = result.get("actor_id")
        turn_state = result.get("turn_state")
        if actor_id is None or not isinstance(turn_state, dict):
            continue
        preserved[str(actor_id)] = dict(turn_state)
    return preserved


def _flatten_opportunity_attacks(opportunity_attacks: list[dict]) -> list[dict]:
    return [
        {"attacker": opportunity["attacker"], "target": opportunity["target"], **opportunity["result"]}
        for opportunity in opportunity_attacks
    ]
