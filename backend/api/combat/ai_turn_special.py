"""AI special action branch for monster Recharge abilities."""

from __future__ import annotations

import math
from copy import deepcopy
from uuid import uuid4
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from api.combat._shared import _get_ts, svc
from api.combat.ai_turn_utils import advance_ai_turn, resolve_ai_end_of_turn
from models import Character, CombatState, GameLog
from services.armor_proficiency_service import armor_roll_context
from services.combat_condition_immunity_service import is_condition_immune, normalize_condition
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_concentration_service import break_concentration_if_incapacitated
from services.combat_grid_service import chebyshev_distance
from services.combat_recharge_service import (
    choose_recharge_ability, is_displacement_only_recharge, mark_recharge_ability_used,
    recharge_displacement_save,
)
from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
from services.combat_damage_origin_service import magical_origin, damage_origin_fields
from services.combat_temporary_hp_service import build_character_target_state
from services.dnd_rules import apply_character_damage, get_life_state, roll_dice, roll_saving_throw
from services.state_revision_service import commit_revisioned
from services.combat_recharge_sequence_service import (
    save_recharge_frame, clear_recharge_frame,
    require_recharge_frame, recharge_fingerprint, advance_recharge_concentration,
)


async def handle_ai_special_action(
    session_id: str,
    db,
    session,
    combat,
    turn_order,
    next_index: int,
    actor_id: str,
    actor_name: str,
    is_enemy: bool,
    enemy,
    enemies: list[dict[str, Any]],
    all_characters: list[dict[str, Any]],
    positions: dict[str, Any] | None,
    decided_target_id: str | None,
    decided_reason: str,
    decision: dict[str, Any],
):
    """Resolve enemy Recharge abilities before falling back to attack/spell."""
    if not is_enemy or not enemy:
        return None
    from services.combat_banishment_service import is_banished
    if is_banished(enemy):
        return None

    action_type = str(decision.get("action_type") or "").lower()
    action_name = decision.get("action_name")
    if action_type != "special" and not action_name:
        return None

    ability = choose_recharge_ability(enemy, action_name=action_name)
    if not ability:
        return None
    if action_name and _normalize_name(ability.get("name")) != _normalize_name(action_name):
        return None
    damage_dice = ability.get("damage_dice")
    displacement_only = action_type == 'special' and is_displacement_only_recharge(ability)
    if not damage_dice and not displacement_only:
        return None

    if displacement_only:
        targets = _choose_pure_recharge_targets(decided_target_id, all_characters, ability,
            actor_id=actor_id, positions=positions or {}, grid_data=combat.grid_data or {})
    else:
        targets = _choose_special_targets(decided_target_id, all_characters, ability,
            actor_id=actor_id, positions=positions or {})
    if not displacement_only and decision.get('_planned'):
        from services.combat_tactical_service import get_cover_analysis
        origin = (positions or {}).get(str(actor_id))
        targets = [target for target in targets
                   if (positions or {}).get(str(target['id'])) and origin
                   and not get_cover_analysis(combat.grid_data or {}, origin, positions[str(target['id'])])['blocks_target']]
    if not targets:
        return None

    damage_roll = roll_dice(str(damage_dice)) if damage_dice else None
    base_damage = int((damage_roll or {}).get("total") or 0)
    damage_type = None if displacement_only else ability.get("damage_type") or "bludgeoning"
    pure_save = recharge_displacement_save(ability) if displacement_only else None
    from services.combat_core_spell_service import resolve_target

    events = []
    for target in targets:
        current = await resolve_target(db, enemies, str(target['id']))
        if current is None or is_banished(current):
            continue
        roll_target = {**target, **armor_roll_context(current)}
        save = roll_saving_throw(roll_target, *pure_save) if pure_save else _roll_recharge_save(roll_target, ability)
        succeeded = bool(save and save.get('success'))
        amount = (base_damage // 2 if _half_on_save(ability) else 0) if succeeded else base_damage
        event = {'target_id': str(target['id']),
            'target_type': 'enemy' if isinstance(current, dict) else 'character',
            'target_snapshot': deepcopy(target), 'damage_type': damage_type,
            'damage': amount, 'save_result': deepcopy(save), 'defense_resolved': displacement_only}
        if displacement_only:
            live = _recharge_target_state(current)
            event['result'] = {**live, 'target_id': event['target_id'], 'target_name': target.get('name'),
                'target_state': live, 'target_new_hp': live['new_hp'], 'damage': 0, 'damage_type': None,
                'save': deepcopy(save), 'forced_movement': None, 'is_enemy': isinstance(current, dict)}
        events.append(event)
    if not events:
        return None
    mark_recharge_ability_used(enemy, str(ability.get("id")))
    state = session.game_state or {}
    state["enemies"] = enemies
    session.game_state = dict(state)
    _safe_flag_modified(session, "game_state")

    actor_ts = _get_ts(combat, actor_id)
    actor_ts["action_used"] = True
    _save_turn_state(combat, actor_id, actor_ts)
    from services.combat_death_save_service import turn_token
    frame = {'version': 1, 'id': str(uuid4()), 'combat_id': str(combat.id),
        'turn_token': turn_token(combat), 'source_id': str(actor_id), 'source_name': actor_name,
        'source_snapshot': deepcopy(enemy), 'ability': deepcopy(ability),
        'damage_roll': deepcopy(damage_roll), 'base_damage': base_damage,
        'damage_type': damage_type, 'targets': events, 'target_index': 0,
        'phase': 'aftermath' if displacement_only else 'defenses',
        'turn_order': deepcopy(turn_order), 'next_index': next_index,
        'all_characters': deepcopy(all_characters), 'reason': decided_reason}
    frame['fingerprint'] = recharge_fingerprint(frame)
    save_recharge_frame(combat, frame)
    result = await resume(db, session, combat)
    await commit_revisioned(db, session, session_changed=bool(result.get('combat_over')), combat_changed=True)
    return result


async def _recharge_waiting(db, session, combat, frame, prompt, *, concentration=False, falling=False):
    from services.combat_hazard_control_save_service import is_hazard_control_prompt

    control = is_hazard_control_prompt(prompt)
    concentration = concentration and not control
    """Publish present HP; frozen target facts remain in the private source frame."""
    if falling:
        from services.combat_movement_actor_service import load_movement_actor
        from services.combat_recharge_fall_service import recharge_group_landing_targets

        for event in recharge_group_landing_targets(frame):
            target = await load_movement_actor(db, session, event['target_id'])
            if target is not None:
                _record_displaced_target(combat, event, target)
    rows = []
    for event in frame['targets']:
        if event.get('result'):
            rows.append(deepcopy(event['result']))
            continue
        target = await db.get(Character, event['target_id'])
        state = (build_character_target_state(target) if target else
            _enemy_target_state(next((e for e in (session.game_state or {}).get('enemies', [])
                if str(e.get('id')) == event['target_id']), event['target_snapshot'])))
        rows.append({**state, 'target_id': event['target_id'],
            'target_name': event['target_snapshot'].get('name'), 'target_state': state,
            'target_new_hp': state.get('new_hp'), 'damage': 0, 'save': deepcopy(event['save_result'])})
    frame['waiting_prompt'] = deepcopy(prompt)
    save_recharge_frame(combat, frame)
    displacement_only = frame['damage_roll'] is None
    if control:
        narration = '坠落伤害已结算，等待受伤豁免选择。'
    elif concentration:
        narration = '伤害已结算，等待专注豁免选择。'
    elif falling:
        narration = '原充能位移已触发坠落，等待反应。' if displacement_only else '原充能伤害已结算，等待坠落反应。'
    else:
        narration = '原豁免与伤害骰已保存，等待伤害防御选择。'
    return {'actor_id': frame['source_id'], 'actor_name': frame['source_name'],
        'narration': narration,
        'attack_result': {}, 'damage': sum(row.get('damage', 0) for row in rows),
        'damage_roll': deepcopy(frame['damage_roll']), 'damage_type': frame['damage_type'],
        'save': deepcopy(frame['targets'][0]['save_result']), 'target_results': rows,
        'aoe_results': rows, 'target_id': rows[0]['target_id'],
        'target_state': rows[0]['target_state'], 'target_new_hp': rows[0]['target_new_hp'],
        'special_action': {**_public_recharge_ability_payload(frame['ability'],
            displacement_only=displacement_only), 'available': False},
        'pending_damage': not (concentration or control), 'pending_defense': not (concentration or control),
        'pending_concentration': concentration, 'pending_save': concentration or control,
        'pending_after_damage': control,
        'pending_counterspell': prompt.get('trigger') == 'spell_cast',
        'player_can_react': True, 'reaction_prompt': prompt, 'combat_over': False,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'entity_positions': deepcopy(combat.entity_positions or {})}


async def _prepare_recharge_target_aftermath(db, session, combat, frame):
    from services.combat_core_spell_service import resolve_target

    event = frame['targets'][frame['target_index']]
    result = event['result']
    displacement_only = frame['damage_roll'] is None
    target = None
    if not event.get('consequences_done'):
        enemies = list((session.game_state or {}).get('enemies') or [])
        target = await resolve_target(db, enemies, event['target_id'])
        if target is None:
            raise HTTPException(409, '原充能伤害受术者缺失，请恢复原存档。')
        if not event.get('initial_consequences_done'):
            condition = await _apply_recharge_condition_to_target(db, session_id=str(session.id),
                session=session, target=target, ability=frame['ability'], save_detail=event['save_result'])
            result['condition_result'] = condition
            if condition and condition.get('concentration_check'):
                concentration_fields = {'concentration_check': condition['concentration_check'],
                    'concentration_effect_updates': condition.get('concentration_effect_updates') or []}
                result.update(concentration_fields)
                result['target_state'].update(deepcopy(concentration_fields))
            if isinstance(target, dict) and not displacement_only:
                from services.combat_enemy_damage_service import apply_enemy_injury
                injury = await apply_enemy_injury(db, session=session, enemy=target, enemies=enemies,
                    damage=result['damage'], injury=event['enemy_injury'], combat=combat)
                result.update(target_state=injury['target_state'], **injury['target_state'])
            if displacement_only and condition and condition.get('applied'):
                live = {**result['target_state'], **_recharge_target_state(target)}
                result.update(live, target_state=live, target_new_hp=live['new_hp'])
            event['initial_consequences_done'] = True
            save_recharge_frame(combat, frame)
    # The hit and the fall are separate injuries even when both cause concentration checks.
    prompt = None if displacement_only else await advance_recharge_concentration(db, session, combat, frame, event)
    return target, prompt


def _record_displaced_target(combat, event, target):
    result = event['result']
    live = {**result['target_state'], 'temporary_hp': 0, 'wild_shape_hp': 0,
        'condition_durations': {}, 'class_resources': {}, **_recharge_target_state(target),
        'position': deepcopy((combat.entity_positions or {}).get(event['target_id']))}
    result.update(live, target_state=live, target_new_hp=live['new_hp'])


async def resume(db, session, combat):
    """Resume the original paid recharge in order; never choose targets or roll anew."""
    frame = require_recharge_frame(combat)
    displacement_only = frame['damage_roll'] is None
    from services.combat_recharge_absorb_service import offer_recharge_absorb
    if frame['phase'] == 'defenses':
        while frame['target_index'] < len(frame['targets']):
            event = frame['targets'][frame['target_index']]
            if not event.get('defense_resolved'):
                save_recharge_frame(combat, frame)
                prompt = await offer_recharge_absorb(db, session, combat, frame, event)
                if prompt:
                    return await _recharge_waiting(db, session, combat, frame, prompt)
                event['defense_resolved'] = True
            frame['target_index'] += 1
        frame.update(phase='injuries', target_index=0)
        frame.pop('waiting_prompt', None)
        save_recharge_frame(combat, frame)
    if frame['phase'] == 'injuries':
        for event in frame['targets']:
            if event.get('result') is None:
                event['result'] = await _apply_recharge_damage_to_target(db, session_id=str(session.id),
                    session=session, combat=combat, target=event['target_snapshot'],
                    enemies=list((session.game_state or {}).get('enemies') or []),
                    ability=frame['ability'], base_damage=frame['base_damage'], damage_type=event['damage_type'],
                    saved_event=event, defer_consequences=True)
                if event['result'] is None:
                    raise HTTPException(409, '原充能伤害受术者缺失，请恢复原存档。')
                if event.get('absorb_elements'):
                    event['result']['absorb_elements'] = deepcopy(event['absorb_elements'])
                save_recharge_frame(combat, frame)
        frame.update(phase='aftermath', target_index=0)
        save_recharge_frame(combat, frame)
    if frame['phase'] == 'aftermath':
        from services.combat_recharge_fall_service import (
            advance_recharge_displacement, prepare_recharge_group_displacement,
        )

        while frame['target_index'] < len(frame['targets']):
            prompt = await prepare_recharge_group_displacement(db, session, combat, frame,
                prepare_target=_prepare_recharge_target_aftermath)
            if prompt:
                concentration = prompt.get('trigger') == 'failed_saving_throw'
                return await _recharge_waiting(db, session, combat, frame, prompt,
                    concentration=concentration, falling=not concentration)
            event = frame['targets'][frame['target_index']]
            target, prompt = await _prepare_recharge_target_aftermath(db, session, combat, frame)
            if prompt:
                return await _recharge_waiting(db, session, combat, frame, prompt, concentration=True)
            # In older saved frames this flag already includes the displacement.
            if not event.get('consequences_done'):
                movement, prompt = await advance_recharge_displacement(db, session, combat, frame, event, target)
                event['result']['forced_movement'] = movement
                if movement and movement.get('applied'):
                    _record_displaced_target(combat, event, target)
                if prompt:
                    return await _recharge_waiting(db, session, combat, frame, prompt,
                        concentration=prompt.get('trigger') == 'failed_saving_throw', falling=True)
                event['consequences_done'] = True
            frame['target_index'] += 1
            save_recharge_frame(combat, frame)
        frame['phase'] = 'finish'
    frame.pop('waiting_prompt', None)
    clear_recharge_frame(combat, frame)
    return await _finish_recharge(db, session, combat, frame)


async def _finish_recharge(db, session, combat, frame):
    session_id, actor_id, actor_name = str(session.id), frame['source_id'], frame['source_name']
    ability, damage_roll, damage_type = frame['ability'], frame['damage_roll'], frame['damage_type']
    displacement_only = damage_roll is None
    target_results = [event['result'] for event in frame['targets']]
    enemies = list((session.game_state or {}).get('enemies') or [])
    enemy = next((e for e in enemies if str(e.get('id')) == actor_id), frame['source_snapshot'])
    turn_order, next_index, all_characters = frame['turn_order'], frame['next_index'], frame['all_characters']
    decided_reason = frame['reason']
    primary_result = target_results[0]
    target_state = primary_result.get('target_state')
    target_new_hp = primary_result.get('target_new_hp')
    applied_damage = sum(result.get('damage', 0) for result in target_results)
    save_detail = primary_result.get('save')
    target_summary = _target_summary(target_results)

    narration = _special_narration(
        actor_name=actor_name,
        ability=ability,
        target_name=target_summary,
        damage=applied_damage,
        damage_type=damage_type,
        save_detail=save_detail,
        target_results=target_results,
        reason=decided_reason,
    )
    db.add(GameLog(
        session_id=session_id,
        role="enemy",
        content=narration,
        log_type="combat",
        dice_result={
            "special": {
                "ability": ability.get("name"),
                "damage": damage_roll,
                "save": save_detail,
                "targets": target_results,
                **({"displacement_only": True} if displacement_only else {}),
            },
        },
    ))
    for log in await resolve_ai_end_of_turn(db, combat=combat,
        session_id=session_id,
        session=session,
        actor_name=actor_name,
        is_enemy=True,
        enemy=enemy,
        character=None,
        enemies=enemies,
    ):
        db.add(log)

    advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index) or {}

    from services.encounter_objectives import automatic_objective
    waiting = advance_result.get('pending_save') or advance_result.get('reaction_prompt')
    combat_over, outcome = ((False, None) if automatic_objective(combat) or waiting
                            else await _check_party_combat_outcome(db, session, enemies, all_characters))
    if combat_over:
        from services.combat_banishment_service import finish_combat_banishments
        if not await finish_combat_banishments(db, session=session, combat=combat):
            combat_over, outcome = False, None
    if combat_over:
        from services.combat_source_maneuver_service import expire_source_maneuvers
        await expire_source_maneuvers(db, session, combat, clear=True)
        from services.long_casting_clock_service import finish_combat_clock
        await finish_combat_clock(db, session, combat, outcome=outcome)
        old_combat = (
            await db.execute(select(CombatState).where(CombatState.session_id == session_id))
        ).scalars().first()
        if old_combat:
            await db.delete(old_combat)

    from services.combat_source_maneuver_service import refresh_goading_snapshots
    await refresh_goading_snapshots(db, session, target_state, target_results)
    concentration_check = next(
        (
            result.get("concentration_check")
            for result in target_results
            if isinstance(result.get("concentration_check"), dict)
        ),
        None,
    )
    concentration_effect_updates = next(
        (
            result.get("concentration_effect_updates")
            for result in target_results
            if isinstance(result.get("concentration_effect_updates"), list)
        ),
        None,
    )
    special_action = _public_recharge_ability_payload(ability, displacement_only=displacement_only)
    special_action["available"] = False
    from services.combat_banishment_return_hazard_service import has_unfinished_returns

    return {
        'pending_damage': False, 'pending_defense': False, 'pending_concentration': False,
        'pending_counterspell': False, 'pending_save': False, 'reaction_prompt': None,
        "actor_name": actor_name,
        "actor_id": actor_id,
        "narration": narration,
        "attack_result": {},
        "damage": applied_damage,
        "damage_roll": damage_roll,
        "damage_type": damage_type,
        "save": save_detail,
        "target_results": target_results,
        "aoe_results": target_results,
        "special_action": special_action,
        **advance_result,
        "concentration_check": concentration_check,
        "concentration_effect_updates": concentration_effect_updates or [],
        "target_id": primary_result.get("target_id"),
        "target_new_hp": target_new_hp,
        "target_state": target_state,
        "next_turn_index": next_index,
        "round_number": combat.round_number,
        "combat_over": combat_over,
        "outcome": outcome,
        "entity_positions": dict(combat.entity_positions or {}),
        'concentration_checks': deepcopy(frame.get('concentration_checks') or []),
        **({'ai_return_finalize': True} if has_unfinished_returns(combat) else {}),
    }


async def _apply_recharge_damage_to_target(
    db,
    *,
    session_id: str,
    session,
    combat,
    target: dict[str, Any],
    enemies: list[dict[str, Any]],
    ability: dict[str, Any],
    base_damage: int,
    damage_type: str,
    saved_event=None,
    defer_consequences=False,
) -> dict[str, Any] | None:
    from services.combat_core_spell_service import resolve_target
    from services.combat_banishment_service import is_banished
    current = await resolve_target(db, enemies, str(target.get('id')))
    if saved_event is None and is_banished(current):
        return None
    save_detail = (deepcopy(saved_event['save_result']) if saved_event is not None else
        _roll_recharge_save({**target, **armor_roll_context(current)}, ability))
    saved = bool(save_detail and save_detail.get("success"))
    damage_after_save = (saved_event['damage'] if saved_event is not None else
        (base_damage // 2 if _half_on_save(ability) else 0) if saved else base_damage)
    target_character = await db.get(Character, str(target.get("id")))
    target_name = target.get("name", "target")
    applied_damage = damage_after_save

    if target_character:
        target_name = target_character.name
        resolution = resolve_typed_damage_resistance(target_character, [{'damage': damage_after_save,
            'damage_type': damage_type, 'magical': magical_origin(ability)}])
        applied_damage = resolution['damage']
        apply_character_damage(target_character, applied_damage)
        from services.combat_control_damage_save_service import settle_control_damage_save
        damage_save = await settle_control_damage_save(db, session, target_character, applied_damage,
            combat=combat, enemies=enemies)
        condition_result = None if defer_consequences else await _apply_recharge_condition_to_target(
            db,
            session_id=session_id,
            session=session,
            target=target_character,
            ability=ability,
            save_detail=save_detail,
        )
        target_state = build_character_target_state(target_character)
        target_state["target_name"] = target_name
        if damage_save:
            target_state['condition_damage_save'] = damage_save
        if condition_result:
            target_state["conditions"] = target_character.conditions or []
            target_state["condition_durations"] = target_character.condition_durations or {}
            target_state["life_state"] = get_life_state(target_character)
            target_state["concentration"] = target_character.concentration
            if condition_result.get("concentration_check"):
                target_state["concentration_check"] = condition_result["concentration_check"]
            if condition_result.get("concentration_effect_updates"):
                target_state["concentration_effect_updates"] = condition_result["concentration_effect_updates"]
        return {
            **unknown_origin_fields(resolution),
            "target_id": str(target_character.id),
            "target_name": target_name,
            "is_enemy": False,
            "damage": applied_damage,
            "base_damage": base_damage,
            "damage_after_save": damage_after_save,
            "damage_type": damage_type,
            **damage_origin_fields(ability),
            "save": save_detail,
            "condition_result": condition_result,
            "concentration_check": (condition_result or {}).get("concentration_check"),
            "concentration_effect_updates": (condition_result or {}).get("concentration_effect_updates") or [],
            "forced_movement": None,
            "target_new_hp": target_character.hp_current,
            "target_state": target_state,
            **target_state,
        }

    target_enemy = next((item for item in enemies if str(item.get("id")) == str(target.get("id"))), None)
    if not target_enemy:
        return None

    target_name = target_enemy.get("name", target_name)
    resolution = resolve_typed_damage_resistance(target_enemy, [{'damage': damage_after_save,
        'damage_type': damage_type, 'magical': magical_origin(ability)}])
    applied_damage = resolution['damage']
    from services.combat_enemy_damage_service import apply_enemy_injury
    injury = await apply_enemy_injury(db, session=session, session_id=session_id,
        enemy=target_enemy, enemies=enemies, damage=applied_damage, combat=combat,
        defer_concentration=defer_consequences)
    if saved_event is not None:
        saved_event['enemy_injury'] = deepcopy(injury['damage_result'])
    condition_result = None if defer_consequences else await _apply_recharge_condition_to_target(
        db,
        session_id=session_id,
        session=session,
        target=target_enemy,
        ability=ability,
        save_detail=save_detail,
    )
    target_state = {**injury['target_state'], **_enemy_target_state(target_enemy)}
    return {
        **unknown_origin_fields(resolution),
        "target_id": str(target_enemy.get("id")),
        "target_name": target_name,
        "is_enemy": True,
        "damage": applied_damage,
        "base_damage": base_damage,
        "damage_after_save": damage_after_save,
        "damage_type": damage_type,
        **damage_origin_fields(ability),
        "save": save_detail,
        "condition_result": condition_result,
        "forced_movement": None,
        "target_new_hp": target_enemy["hp_current"],
        "target_state": target_state,
        **target_state,
    }


async def _apply_recharge_condition_to_target(
    db,
    *,
    session_id: str,
    session,
    target: dict[str, Any] | Character,
    ability: dict[str, Any],
    save_detail: dict[str, Any] | None,
) -> dict[str, Any] | None:
    condition = _recharge_condition(ability)
    if not condition:
        return None

    save_succeeded = bool(save_detail and save_detail.get("success"))
    if save_succeeded:
        return {
            "condition": condition,
            "applied": False,
            "immune": False,
            "reason": "save_success",
        }

    if is_condition_immune(target, condition):
        return {
            "condition": condition,
            "applied": False,
            "immune": True,
            "reason": "condition_immunity",
        }

    duration_rounds = _recharge_condition_duration(ability)
    if isinstance(target, dict):
        conditions = list(target.get("conditions", []) or [])
        if condition not in conditions:
            conditions.append(condition)
        target["conditions"] = conditions
        if duration_rounds is not None:
            durations = dict(target.get("condition_durations", {}) or {})
            durations[condition] = duration_rounds
            target["condition_durations"] = durations
        return {
            "condition": condition,
            "applied": True,
            "immune": False,
            "duration_rounds": duration_rounds,
        }

    conditions = list(target.conditions or [])
    if condition not in conditions:
        conditions.append(condition)
    target.conditions = conditions
    if duration_rounds is not None:
        durations = dict(target.condition_durations or {})
        durations[condition] = duration_rounds
        target.condition_durations = durations
    concentration_log = break_concentration_if_incapacitated(target, session_id)
    concentration_effect_updates = []
    if concentration_log:
        concentration_effect_updates = await clear_concentration_effects_for_caster(
            db,
            session,
            target.id,
            spell_name=(concentration_log.dice_result or {}).get("spell_name"),
        )
        db.add(concentration_log)
    result = {
        "condition": condition,
        "applied": True,
        "immune": False,
        "duration_rounds": duration_rounds,
        "concentration_broken": bool(concentration_log),
    }
    if concentration_log:
        result["concentration_check"] = concentration_log.dice_result
    if concentration_effect_updates:
        result["concentration_effect_updates"] = concentration_effect_updates
    return result


def _recharge_condition(ability: dict[str, Any]) -> str | None:
    for key in ("condition_on_failed_save", "condition_name", "condition"):
        condition = normalize_condition(ability.get(key))
        if condition:
            return condition
    values = ability.get("conditions_on_failed_save")
    if isinstance(values, list):
        for value in values:
            condition = normalize_condition(value)
            if condition:
                return condition
    return None


def _recharge_condition_duration(ability: dict[str, Any]) -> int | None:
    for key in ("condition_duration_rounds", "duration_rounds", "condition_duration"):
        value = ability.get(key)
        if value is None:
            continue
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            continue
    return None


def _public_recharge_ability_payload(ability: dict[str, Any], *, displacement_only=False) -> dict[str, Any]:
    payload = {
        "ability_id": ability.get("id"),
        "name": ability.get("name"),
        "recharge": ability.get("recharge"),
    }
    payload["targeting"] = ability.get("targeting")
    if displacement_only:
        payload["displacement_only"] = True
    else:
        payload.update(damage_origin_fields(ability))
    for key in (
        "threshold",
        "area",
        "damage_dice",
        "damage_type",
        "save",
        "save_dc",
        "half_on_save",
        "push_distance_ft",
        "pull_distance_ft",
        "condition_on_failed_save",
        "condition_duration_rounds",
    ):
        if key in ability and (not displacement_only or key not in {"damage_dice", "damage_type"}):
            payload[key] = ability.get(key)
    return payload


def _choose_pure_recharge_targets(
    target_id: str | None,
    candidates: list[dict[str, Any]],
    ability: dict[str, Any],
    *,
    actor_id: str,
    positions: dict[str, Any],
    grid_data: dict[str, Any],
) -> list[dict[str, Any]]:
    from services.combat_banishment_service import is_banished
    from services.combat_recharge_service import (
        recharge_displacement_range_tiles, recharge_displacement_target_allowed, recharge_displacement_template,
    )

    origin = positions.get(str(actor_id))
    ranked = []
    for target in candidates:
        point = positions.get(str(target.get('id')))
        if (target.get('hp_current', 0) > 0 and not is_banished(target)
                and recharge_displacement_target_allowed(ability, origin, point, grid_data)):
            rank = 0 if str(target['id']) == str(target_id) else 1
            ranked.append((chebyshev_distance(origin, point), rank, target))
    anchor = next((item[2] for item in ranked if item[1] == 0), None)
    if anchor is None:
        return []
    template = recharge_displacement_template(ability)
    area = template != 'range' or ability.get('area') or ability.get('aoe') is True or ability.get('targets') == 'multiple'
    if not area:
        return [anchor]

    limit = _max_area_targets(ability, default=len(ranked))
    if template in {'cone', 'line'}:
        return _template_area_targets(ranked, target_id=target_id, template_type=template,
            range_tiles=recharge_displacement_range_tiles(ability), actor_position=origin, positions=positions)[:limit]
    ranked.sort(key=lambda item: (item[1], item[0], str(item[2]['id'])))
    return [item[2] for item in ranked[:limit]]


def _choose_special_targets(
    target_id: str | None,
    all_characters: list[dict[str, Any]],
    ability: dict[str, Any],
    *,
    actor_id: str,
    positions: dict[str, Any],
) -> list[dict[str, Any]]:
    from services.combat_banishment_service import is_banished
    alive = [item for item in all_characters if item.get("hp_current", 0) > 0 and not is_banished(item)]
    if _is_area_recharge_ability(ability):
        targets = _area_special_targets(
            alive,
            target_id=target_id,
            ability=ability,
            actor_id=actor_id,
            positions=positions,
        )
        if targets:
            return targets

    if target_id:
        for item in alive:
            if str(item.get("id")) == str(target_id):
                return [item]
    if alive:
        return [min(alive, key=lambda item: item.get("hp_current", 999))]
    return []


def _is_area_recharge_ability(ability: dict[str, Any]) -> bool:
    if ability.get("targets") == "multiple":
        return True
    if ability.get("aoe") is True:
        return True
    text = " ".join(
        str(ability.get(key, ""))
        for key in ("area", "targeting", "description", "extra_effects", "reach_or_range")
    ).lower()
    return any(
        marker in text
        for marker in (
            "cone",
            "line",
            "radius",
            "sphere",
            "cube",
            "each creature",
            "all creatures",
            "area",
        )
    )


def _area_special_targets(
    alive: list[dict[str, Any]],
    *,
    target_id: str | None,
    ability: dict[str, Any],
    actor_id: str,
    positions: dict[str, Any],
) -> list[dict[str, Any]]:
    if not alive:
        return []

    max_targets = _max_area_targets(ability, default=min(4, len(alive)))
    if not positions:
        return alive[:max_targets]

    actor_position = positions.get(str(actor_id))
    ranked = []
    for target in alive:
        target_position = positions.get(str(target.get("id")))
        if not target_position:
            continue
        distance = chebyshev_distance(actor_position, target_position)
        ranked.append((distance, 0 if str(target.get("id")) == str(target_id) else 1, target))

    if not ranked:
        return alive[:max_targets]

    range_tiles = _area_range_tiles(ability)
    template_targets = _template_area_targets(
        ranked,
        target_id=target_id,
        template_type=_area_template_type(ability),
        range_tiles=range_tiles,
        actor_position=actor_position,
        positions=positions,
    )
    if template_targets:
        return template_targets[:max_targets]

    in_range = [item for item in ranked if item[0] <= range_tiles]
    candidates = in_range or ranked
    candidates.sort(key=lambda item: (item[1], item[0], str(item[2].get("id"))))
    return [item[2] for item in candidates[:max_targets]]


def _area_range_tiles(ability: dict[str, Any]) -> int:
    from services.combat_ai_role_decision_service import _recharge_range_tiles
    return _recharge_range_tiles(ability)


def _area_template_type(ability: dict[str, Any]) -> str:
    text = " ".join(
        str(ability.get(key, ""))
        for key in ("area", "targeting", "description", "extra_effects", "reach_or_range")
    ).lower()
    if "cone" in text:
        return "cone"
    if "line" in text:
        return "line"
    if any(marker in text for marker in ("radius", "sphere", "burst", "aura")):
        return "radius"
    return "range"


def _template_area_targets(
    ranked: list[tuple[int, int, dict[str, Any]]],
    *,
    target_id: str | None,
    template_type: str,
    range_tiles: int,
    actor_position: dict[str, Any] | None,
    positions: dict[str, Any],
) -> list[dict[str, Any]]:
    if template_type not in {"cone", "line", "radius"} or not actor_position:
        return []

    anchor_position = positions.get(str(target_id)) if target_id else None
    if not anchor_position and ranked:
        anchor_position = positions.get(str(ranked[0][2].get("id")))
    if not anchor_position:
        return []

    selected = []
    for item in ranked:
        if template_type in {"cone", "line"} and item[0] > range_tiles:
            continue
        if _point_in_area_template(
            actor_position=actor_position,
            anchor_position=anchor_position,
            target_position=positions.get(str(item[2].get("id"))),
            template_type=template_type,
            range_tiles=range_tiles,
        ):
            selected.append(item)
    selected.sort(key=lambda item: (item[1], item[0], str(item[2].get("id"))))
    return [item[2] for item in selected]


def _point_in_area_template(
    *,
    actor_position: dict[str, Any],
    anchor_position: dict[str, Any],
    target_position: dict[str, Any] | None,
    template_type: str,
    range_tiles: int,
) -> bool:
    if not target_position:
        return False

    dx = int(target_position.get("x", 0)) - int(actor_position.get("x", 0))
    dy = int(target_position.get("y", 0)) - int(actor_position.get("y", 0))
    distance = max(abs(dx), abs(dy))
    if distance <= 0:
        return False

    if template_type == "radius":
        anchor_dx = int(target_position.get("x", 0)) - int(anchor_position.get("x", 0))
        anchor_dy = int(target_position.get("y", 0)) - int(anchor_position.get("y", 0))
        return max(abs(anchor_dx), abs(anchor_dy)) <= range_tiles

    if distance > range_tiles:
        return False

    direction = _template_direction(actor_position, anchor_position)
    if direction == (0, 0):
        return False

    if template_type == "line":
        return _point_on_line_template(dx, dy, direction, range_tiles)
    if template_type == "cone":
        return _point_in_cone_template(dx, dy, direction, range_tiles)
    return False


def _template_direction(
    actor_position: dict[str, Any],
    anchor_position: dict[str, Any],
) -> tuple[int, int]:
    dx = int(anchor_position.get("x", 0)) - int(actor_position.get("x", 0))
    dy = int(anchor_position.get("y", 0)) - int(actor_position.get("y", 0))
    return (_sign(dx), _sign(dy))


def _point_on_line_template(
    dx: int,
    dy: int,
    direction: tuple[int, int],
    range_tiles: int,
) -> bool:
    step_x, step_y = direction
    if step_x == 0:
        return dx == 0 and _same_direction(dy, step_y) and abs(dy) <= range_tiles
    if step_y == 0:
        return dy == 0 and _same_direction(dx, step_x) and abs(dx) <= range_tiles
    return (
        abs(dx) == abs(dy)
        and _same_direction(dx, step_x)
        and _same_direction(dy, step_y)
        and abs(dx) <= range_tiles
    )


def _point_in_cone_template(
    dx: int,
    dy: int,
    direction: tuple[int, int],
    range_tiles: int,
) -> bool:
    distance = max(abs(dx), abs(dy))
    if distance <= 0 or distance > range_tiles:
        return False

    dir_x, dir_y = direction
    magnitude = math.hypot(dx, dy)
    dir_magnitude = math.hypot(dir_x, dir_y)
    if not magnitude or not dir_magnitude:
        return False
    cosine = ((dx * dir_x) + (dy * dir_y)) / (magnitude * dir_magnitude)
    return cosine >= math.cos(math.radians(45))


def _same_direction(value: int, direction: int) -> bool:
    return direction == 0 or (value != 0 and _sign(value) == direction)


def _sign(value: int) -> int:
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0


def _max_area_targets(ability: dict[str, Any], *, default: int) -> int:
    for key in ("max_targets", "target_count"):
        value = ability.get(key)
        if value is None:
            continue
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            continue
    return max(1, default)


def _roll_recharge_save(target: dict[str, Any], ability: dict[str, Any]) -> dict[str, Any] | None:
    save_ability = ability.get("saving_throw") or ability.get("save")
    save_dc = ability.get("save_dc")
    if not save_ability or save_dc is None:
        return None
    return roll_saving_throw(target, str(save_ability), int(save_dc))


def _half_on_save(ability: dict[str, Any]) -> bool:
    if "half_on_save" in ability:
        return bool(ability.get("half_on_save"))
    text = f"{ability.get('description', '')} {ability.get('extra_effects', '')}".lower()
    return "half" in text or "save for half" in text or "successful save" in text


def _recharge_target_state(target):
    if isinstance(target, dict):
        from services.combat_enemy_damage_service import enemy_target_state
        return enemy_target_state(target)
    return build_character_target_state(target)


def _enemy_target_state(enemy: dict[str, Any]) -> dict[str, Any]:
    hp = enemy.get("hp_current", 0)
    return {
        "target_id": enemy.get("id"),
        "target_name": enemy.get("name", "Enemy"),
        "hp_current": hp,
        "new_hp": hp,
        "conditions": enemy.get("conditions", []),
        "condition_durations": enemy.get("condition_durations", {}),
        "life_state": "dead" if hp <= 0 else "alive",
    }


def _target_summary(target_results: list[dict[str, Any]]) -> str:
    names = [str(result.get("target_name") or result.get("target_id")) for result in target_results]
    if len(names) <= 3:
        return ", ".join(names)
    return f"{', '.join(names[:3])}, and {len(names) - 3} more"


async def _check_party_combat_outcome(db, session, enemies: list[dict[str, Any]], all_characters: list[dict[str, Any]]):
    party_hps = []
    for character in all_characters:
        character_id = character.get("id")
        if not character_id:
            continue
        db_character = await db.get(Character, str(character_id))
        party_hps.append(db_character.hp_current if db_character else int(character.get("hp_current") or 0))
    return svc.check_combat_over(enemies, max(party_hps, default=0))


def _special_narration(
    *,
    actor_name: str,
    ability: dict[str, Any],
    target_name: str,
    damage: int,
    damage_type: str | None,
    save_detail: dict[str, Any] | None,
    target_results: list[dict[str, Any]] | None = None,
    reason: str = "",
) -> str:
    save_text = ""
    if target_results and len(target_results) > 1:
        failed = sum(1 for result in target_results if not (result.get("save") or {}).get("success"))
        saved = len(target_results) - failed
        save_text = f" {len(target_results)} targets affected"
        if saved or failed:
            save_text += f" ({failed} failed, {saved} succeeded saves)"
        save_text += "."
    elif save_detail:
        outcome = "succeeds" if save_detail.get("success") else "fails"
        save_text = f" {target_name} {outcome} a DC {save_detail.get('dc')} {save_detail.get('ability')} save."
    conditions = [
        str((result.get("condition_result") or {}).get("condition"))
        for result in target_results or []
        if (result.get("condition_result") or {}).get("applied")
    ]
    condition_text = f" Conditions applied: {', '.join(sorted(set(conditions)))}." if conditions else ""
    reason_text = f" ({reason})" if reason else ""
    damage_text = f", dealing {damage} {damage_type} damage" if damage_type else ""
    return (
        f"{actor_name} uses {ability.get('name', 'a special ability')} on {target_name}"
        f"{damage_text}.{save_text}{condition_text}{reason_text}"
    )


def _normalize_name(value: Any) -> str:
    return str(value or "").strip().lower().replace("_", " ").replace("-", " ")


def _safe_flag_modified(instance: Any, field: str) -> None:
    try:
        flag_modified(instance, field)
    except Exception:
        pass


def _save_turn_state(combat: Any, entity_id: str, turn_state: dict[str, Any]) -> None:
    states = dict(getattr(combat, "turn_states", None) or {})
    states[str(entity_id)] = turn_state
    combat.turn_states = states
    _safe_flag_modified(combat, "turn_states")
