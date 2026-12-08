"""
api.combat.ai_turn_utils — shared helpers for AI combat turns.
"""
from services.combat_reaction_prompt_service import build_reaction_prompt, _actor_snapshot_for_attack_reaction
from sqlalchemy.orm.attributes import flag_modified

from api.combat._shared import (
    _calc_entity_turn_limits,
    _get_ts,
    _reset_ts,
    _save_ts,
    _set_active_ai_control_prompt,
    _tick_conditions_char,
    _tick_conditions_enemy,
)
from api.deps import entity_snapshot
from services.combat_death_save_service import record_turn_start, death_save_due, turn_token
from models import Character, GameLog
from services.character_roster import CharacterRoster
from services.combat_legendary_action_service import (
    build_lair_action_prompt,
    build_legendary_action_prompt,
    should_prompt_lair_action_for_turn_advance,
)
from services.combat_reaction_service import (
    calculate_absorb_elements_prevention,
    get_cutting_words_die,
    build_pending_spell_reaction,
    character_knows_absorb_elements,
    character_knows_counterspell,
    choose_absorb_elements_slot,
    choose_counterspell_slot,
    resolve_counterspell_eligibility,
    calculate_shield_prevention,
    calculate_uncanny_dodge_prevention,
)
from services.combat_action_rules_service import can_take_reaction
from services.dnd_rules import _normalize_class
from services.combat_turn_start_hazard_service import (
    begin_turn_start_hazard, turn_start_hazard_narration, turn_start_wait_fields,
)
from services.combat_confusion_service import (
    build_confusion_end_save_log,
    resolve_confusion_end_of_turn_save,
)
from services.combat_repeat_save_service import (
    build_condition_end_save_log,
    resolve_repeat_save_end_of_turn_saves,
)
from services.combat_ready_action_service import (
    apply_ready_action_expiry_to_turn_state,
    build_ready_action_expiry,
    build_ready_action_expiry_log,
    clear_expired_ready_spell_concentration_hold,
)




async def _build_lair_action_prompt_for_turn_advance(
    combat,
    session,
    db,
    turn_order,
    *,
    current_index: int,
    next_index: int,
    round_started: bool,
    target_candidates: list[dict] | None = None,
):
    state = session.game_state or {}
    enemies = list(state.get("enemies", []))
    lair_timing_reached = should_prompt_lair_action_for_turn_advance(
        turn_order,
        current_index=current_index,
        next_index=next_index,
        round_started=round_started,
    )
    if not lair_timing_reached:
        return None
    if (
        int(state.get("lair_action_prompted_round", 0) or 0) == int(combat.round_number or 0)
        or int(state.get("lair_action_used_round", 0) or 0) == int(combat.round_number or 0)
    ):
        return None

    if target_candidates is None:
        roster = CharacterRoster(db, session)
        target_candidates = [
            entity_snapshot(character, is_enemy=False)
            for character in await roster.party()
            if character and int(character.hp_current or 0) > 0
        ]
    current = turn_order[current_index % len(turn_order)] if turn_order else {}
    lair_action_prompt = build_lair_action_prompt(
        state,
        enemies,
        round_number=int(combat.round_number or 1),
        timing="initiative_count_20",
        trigger_entity_id=current.get("character_id") if isinstance(current, dict) else None,
        trigger_entity_name=current.get("name") if isinstance(current, dict) else None,
        positions=dict(combat.entity_positions or {}),
        target_candidates=target_candidates,
    )
    if lair_action_prompt:
        state["lair_action_prompted_round"] = int(combat.round_number or 1)
        state["enemies"] = enemies
        session.game_state = dict(state)
        flag_modified(session, "game_state")
        _set_active_ai_control_prompt(session, combat=combat, lair_action_prompt=lair_action_prompt)
    return lair_action_prompt


async def build_deferred_lair_action_prompt(combat, session, db, turn_order, context: dict | None):
    if not context:
        return None
    try:
        current_index = int(context.get("current_index"))
        next_index = int(context.get("next_index"))
    except (TypeError, ValueError):
        return None
    return await _build_lair_action_prompt_for_turn_advance(
        combat,
        session,
        db,
        turn_order,
        current_index=current_index,
        next_index=next_index,
        round_started=bool(context.get("round_started")),
    )


async def advance_ai_turn(
    combat,
    session,
    db,
    turn_order,
    next_index: int,
    *,
    include_lair_prompt: bool = True,
    preserve_turn_states: dict[str, dict] | None = None,
    origin: dict | None = None,
    finish_current_turn: bool = True,
    planned_round_started: bool | None = None,
):
    """Advance combat state to the next turn and reset the next actor's turn state."""
    current_index = combat.current_turn_index or 0
    if finish_current_turn and turn_order and _get_ts(combat, turn_order[current_index]['character_id']).get('ai_continue_turn'):
        return {'next_turn_index': current_index, 'ai_turn_continues': True}
    if origin is None and turn_order:
        from services.ai_counterspell_service import identity
        original_token = turn_token(combat)
        combat_id = str(combat.id)
        origin = {'key': identity(combat_id, original_token), 'actor_id': str(turn_order[current_index]['character_id']),
            'payload': {'combat_id': combat_id, 'expected_turn_token': original_token}}
    from services.combat_caster_end_condition_service import advance_caster_end_turn
    from services.combat_chill_touch_service import advance_chill_touch_caster_turn
    from services.combat_source_maneuver_service import expire_source_maneuvers
    from services.combat_ice_storm_terrain_service import advance_ice_storm_terrain_turn
    if finish_current_turn and turn_order:
        from services.combat_absorb_elements_service import advance_enemy_absorb_elements
        advance_enemy_absorb_elements(session, combat, turn_order[current_index]['character_id'], phase='end')
        from services.long_casting_action_service import finish_long_casting_turn
        await finish_long_casting_turn(db, session, combat, turn_order[current_index]['character_id'])
        from services.combat_slow_spell_delay_service import expire_delayed_spell
        expire_delayed_spell(db, session, combat, turn_order[current_index]['character_id'])
        await expire_source_maneuvers(db, session, combat, source_id=turn_order[current_index]['character_id'])
        await advance_chill_touch_caster_turn(db, session, combat,
            caster_id=turn_order[current_index]['character_id'], phase='end')
        await advance_caster_end_turn(db, session, combat,
            caster_id=turn_order[current_index]['character_id'], phase='end')
        advance_ice_storm_terrain_turn(session, combat,
            caster_id=turn_order[current_index]['character_id'], phase='end')
    round_started = next_index == 0 if planned_round_started is None else planned_round_started
    if finish_current_turn and include_lair_prompt:
        from services.combat_legendary_turn_boundary_service import stage_legendary_turn_boundary
        legendary = await stage_legendary_turn_boundary(db, session, combat, next_index=next_index,
            round_started=round_started, origin=origin, preserve_turn_states=preserve_turn_states)
        if legendary:
            return {'next_turn_index': current_index, 'legendary_action_prompt': legendary}
    combat.current_turn_index = next_index
    if round_started:
        combat.round_number += 1
        from services.long_casting_clock_service import advance_combat_clock
        await advance_combat_clock(db, session, combat, previous_round=combat.round_number - 1)
        from services.stoneskin_presence_service import advance_offboard_stoneskin_round
        await advance_offboard_stoneskin_round(db, session, combat)
    from services.combat_banishment_hooks import on_banishment_turn_start
    await on_banishment_turn_start(db, session, combat)
    turn_start_hazard = None
    hazard_prompt = None
    turn_start_hazard_log = ""
    turn_start_recovery = None
    expired_ready_action = None
    ready_action_expired_log = ""
    confusion_turn_result = None
    if turn_order:
        next_turn = turn_order[next_index]
        next_entity_id = next_turn["character_id"]
        from services.ray_of_frost_service import expire_ray_of_frost_source
        await expire_ray_of_frost_source(db, session, combat, source_id=next_entity_id)
        await advance_chill_touch_caster_turn(db, session, combat, caster_id=next_entity_id, phase='start')
        await advance_caster_end_turn(db, session, combat, caster_id=next_entity_id, phase='start')
        advance_ice_storm_terrain_turn(session, combat, caster_id=next_entity_id, phase='start')
        from services.combat_shocking_grasp_service import advance_shocking_grasp_target_start
        await advance_shocking_grasp_target_start(db, session, combat, target_id=next_entity_id)
        await expire_source_maneuvers(db, session, combat, source_id=next_entity_id, phase="start")
        expired_ready_action = build_ready_action_expiry(combat, str(next_entity_id))
        next_atk_max, next_move_max = await _calc_entity_turn_limits(db, session, next_entity_id)
        _reset_ts(combat, next_entity_id, attacks_max=next_atk_max, movement_max=next_move_max)
        turn_start_recovery = record_turn_start(combat, await db.get(Character, next_entity_id), db=db, session_id=session.id)
        preserved_turn_state = (
            dict(preserve_turn_states.get(str(next_entity_id)) or {})
            if preserve_turn_states
            else {}
        )
        if preserved_turn_state:
            next_turn_state = _get_ts(combat, str(next_entity_id))
            for key in (
                "ready_action_resolved",
                "ready_action_failed",
                "ready_action_expired",
            ):
                if key in preserved_turn_state:
                    next_turn_state[key] = preserved_turn_state[key]
            _save_ts(combat, str(next_entity_id), next_turn_state)
        if expired_ready_action:
            await clear_expired_ready_spell_concentration_hold(db, str(next_entity_id), expired_ready_action, session=session)
            apply_ready_action_expiry_to_turn_state(combat, str(next_entity_id), expired_ready_action)
            ready_log = build_ready_action_expiry_log(str(session.id), expired_ready_action)
            ready_action_expired_log = ready_log.content
            db.add(ready_log)
        turn_start_hazard, hazard_prompt = await begin_turn_start_hazard(
            db=db,
            session=session,
            combat=combat,
            entity_id=str(next_entity_id),
            after={'turn_order': turn_order, 'current_index': current_index, 'next_index': next_index,
                'round_started': round_started, 'include_lair_prompt': include_lair_prompt, 'origin': origin},
        )
        confusion_turn_result = _get_ts(combat, str(next_entity_id)).get('confusion_turn')
        hazard_log = '' if hazard_prompt else turn_start_hazard_narration(turn_start_hazard)
        if hazard_log:
            turn_start_hazard_log = hazard_log
            db.add(GameLog(
                session_id=session.id,
                role="system",
                content=hazard_log,
                log_type="combat",
                dice_result={"hazard": turn_start_hazard},
            ))


    ai_control_target_candidates = None
    current = turn_order[current_index % len(turn_order)] if turn_order else {}

    async def get_ai_control_target_candidates():
        nonlocal ai_control_target_candidates
        if ai_control_target_candidates is None:
            roster = CharacterRoster(db, session)
            ai_control_target_candidates = [
                entity_snapshot(character, is_enemy=False)
                for character in await roster.party()
                if character and int(character.hp_current or 0) > 0
            ]
        return ai_control_target_candidates

    lair_action_prompt = None
    legendary_action_prompt = None
    if include_lair_prompt and not hazard_prompt:
        target_candidates = await get_ai_control_target_candidates()
        lair_action_prompt = await _build_lair_action_prompt_for_turn_advance(
            combat,
            session,
            db,
            turn_order,
            current_index=current_index,
            next_index=next_index,
            round_started=round_started,
            target_candidates=target_candidates,
        )

        if not lair_action_prompt:
            state = session.game_state or {}
            enemies = list(state.get("enemies", []) or [])
            legendary_action_prompt = build_legendary_action_prompt(
                enemies,
                trigger_entity_id=current.get("character_id") if isinstance(current, dict) else None,
                trigger_entity_name=current.get("name") if isinstance(current, dict) else None,
                positions=dict(combat.entity_positions or {}),
                target_candidates=target_candidates,
            )
            if legendary_action_prompt:
                state["enemies"] = enemies
                session.game_state = dict(state)
                flag_modified(session, "game_state")
    _set_active_ai_control_prompt(
        session,
        combat=combat,
        lair_action_prompt=lair_action_prompt,
        legendary_action_prompt=legendary_action_prompt,
    )

    return {
        **turn_start_wait_fields(hazard_prompt),
        "turn_start_hazard": turn_start_hazard,
        "turn_start_recovery": turn_start_recovery,
        "turn_start_hazard_log": turn_start_hazard_log,
        "expired_ready_action": expired_ready_action,
        "ready_action_expired_log": ready_action_expired_log,
        "confusion_turn": confusion_turn_result,
        "lair_action_prompt": lair_action_prompt,
        "legendary_action_prompt": legendary_action_prompt,
    }



async def resolve_ai_end_of_turn(db, **kwargs):
    from services.eldritch_knight_service import load_spell_sources
    actor = kwargs.get('enemy') if kwargs.get('is_enemy') else kwargs.get('character')
    from services.combat_ai_budget_service import finish_ai_action
    if finish_ai_action(kwargs.get('combat'), actor):
        return []
    if kwargs.get('is_enemy') and actor:
        from services.combat_prop_service import consume_alarm_distraction
        consume_alarm_distraction(kwargs['session'], actor)
    sources = await load_spell_sources(db, kwargs['session'], actor, kwargs.get('enemies', []))
    logs = tick_ai_actor_conditions(**kwargs, spell_sources=sources)
    from services.combat_control_rules_service import end_control_concentration_after_saves
    await end_control_concentration_after_saves(db, kwargs['session'],
        [log.dice_result for log in logs if log.dice_result], enemies=kwargs.get('enemies'))
    if actor:
        from services.stoneskin_service import advance_stoneskin_clock
        await advance_stoneskin_clock(db, kwargs['session'], actor, enemies=kwargs.get('enemies'))
    return logs


def tick_ai_actor_conditions(
    *,
    session_id: str,
    session,
    combat=None,
    actor_name: str,
    is_enemy: bool,
    enemy,
    character,
    enemies: list[dict] | None = None,
    spell_sources=None,
) -> list[GameLog]:
    """Tick the AI actor's own conditions at the end of its turn."""
    tick_logs: list[GameLog] = []
    if is_enemy and enemy:
        confusion_end_save = resolve_confusion_end_of_turn_save(
            enemy,
            entity_id=str(enemy.get("id") or ""),
            actor_name=actor_name,
            combat=combat, spell_sources=spell_sources, auto_use_indomitable=True,
        )
        if confusion_end_save:
            tick_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=build_confusion_end_save_log(actor_name, confusion_end_save),
                log_type="combat",
                dice_result=confusion_end_save,
            ))
        condition_end_saves = resolve_repeat_save_end_of_turn_saves(
            enemy,
            entity_id=str(enemy.get("id") or ""),
            actor_name=actor_name,
            combat=combat,
            spell_sources=spell_sources, auto_use_indomitable=True,
        )
        for condition_end_save in condition_end_saves:
            tick_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=build_condition_end_save_log(actor_name, condition_end_save),
                log_type="combat",
                dice_result=condition_end_save,
            ))
        from services.condition_period_service import combat_period
        removed = _tick_conditions_enemy(enemy, period=combat_period(combat))
        for condition in removed:
            tick_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=f"🟢 {actor_name} 的【{condition}】状态到期解除",
                log_type="system",
            ))
        if enemies is not None:
            state = session.game_state or {}
            state["enemies"] = enemies
            session.game_state = dict(state)
            flag_modified(session, "game_state")
    elif not is_enemy and character:
        confusion_end_save = resolve_confusion_end_of_turn_save(
            character,
            entity_id=str(getattr(character, "id", "")),
            actor_name=actor_name,
            combat=combat, spell_sources=spell_sources, auto_use_indomitable=True,
        )
        if confusion_end_save:
            tick_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=build_confusion_end_save_log(actor_name, confusion_end_save),
                log_type="combat",
                dice_result=confusion_end_save,
            ))
        condition_end_saves = resolve_repeat_save_end_of_turn_saves(
            character,
            entity_id=str(getattr(character, "id", "")),
            actor_name=actor_name,
            combat=combat,
            spell_sources=spell_sources, auto_use_indomitable=True,
        )
        for condition_end_save in condition_end_saves:
            tick_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=build_condition_end_save_log(actor_name, condition_end_save),
                log_type="combat",
                dice_result=condition_end_save,
            ))
        from services.combat_absorb_elements_service import advance_absorb_elements
        advance_absorb_elements(character, combat, phase='end')
        from services.condition_period_service import combat_period
        removed = _tick_conditions_char(character, period=combat_period(combat))
        for condition in removed:
            tick_logs.append(GameLog(
                session_id=session_id,
                role="system",
                content=f"🟢 {actor_name} 的【{condition}】状态到期解除",
                log_type="system",
            ))
    return tick_logs




def build_counterspell_prompt(
    *,
    player_check,
    player_ts: dict,
    actor_id: str,
    actor_name: str,
    spell_name: str,
    spell_level: int,
    spell_target_id: str | None,
    decision: dict,
    decided_reason: str,
    combat=None,
    caster_conditions: list[str] | None = None,
    component_others=(),
):
    if not player_check:
        return False, False, None
    if player_ts.get("reaction_used"):
        return True, False, None
    if not can_take_reaction(player_check):
        return True, False, None
    if not character_knows_counterspell(player_check):
        return True, False, None
    from services.combat_reaction_spell_timing_service import reaction_spell_error
    if reaction_spell_error(combat, player_check.id, player_ts):
        return True, False, None
    from services.combat_reaction_component_service import reaction_component_error
    if reaction_component_error(player_check, 'counterspell', others=component_others):
        return True, False, None

    slot_choice = choose_counterspell_slot(player_check.spell_slots or {}, spell_level)
    if not slot_choice:
        return True, False, None

    eligibility = resolve_counterspell_eligibility(
        reactor=player_check,
        caster_id=actor_id,
        combat=combat,
        caster_conditions=caster_conditions,
    )
    if not eligibility["can_counterspell"]:
        return True, False, None

    slot_key, slot_level = slot_choice
    declined = player_ts.get("resume_spell_reaction") or {}
    spell_target_key = str(spell_target_id) if spell_target_id is not None else None
    if (
        declined.get("trigger") == "spell_cast"
        and str(declined.get("caster_id")) == str(actor_id)
        and declined.get("spell_name") == spell_name
        and int(declined.get("spell_level") or 0) == int(spell_level or 0)
        and declined.get("spell_target_id") == spell_target_key
    ):
        return True, False, None

    pending_reaction = build_pending_spell_reaction(
        caster_id=actor_id,
        caster_name=actor_name,
        reactor_id=str(player_check.id),
        spell_name=spell_name,
        spell_level=spell_level,
        spell_target_id=spell_target_id,
        decision=decision,
        decided_reason=decided_reason,
    )
    player_ts["pending_spell_reaction"] = pending_reaction

    reaction = {
        "id": "counterspell",
        "name": "Counterspell",
        "type": "counterspell",
        "cost": f"{slot_key} spell slot",
        "slot_level": slot_key,
        "slot_level_number": slot_level,
        "slots_remaining": (player_check.spell_slots or {}).get(slot_key, 0),
        "effect": (
            f"Cancel {actor_name}'s {spell_name}"
            if spell_level <= slot_level
            else f"Attempt to cancel {actor_name}'s {spell_name} (DC {10 + int(spell_level or 0)})"
        ),
        "countered_spell": spell_name,
        "countered_spell_level": int(spell_level or 0),
    }
    return True, True, {
        "pending_reaction_id": pending_reaction.get("pending_reaction_id"),
        "combat_id": str(combat.id) if combat else None,
        "can_react": True,
        "reaction_used": player_ts.get("reaction_used", False),
        "trigger": "spell_cast",
        "context": f"{actor_name} is casting {spell_name}.",
        "attacker_name": actor_name,
        "attacker_id": actor_id,
        "caster_name": actor_name,
        "caster_id": actor_id,
        "spell_name": spell_name,
        "spell_level": int(spell_level or 0),
        "reactor_character_id": str(player_check.id),
        "target_id": actor_id,
        "spell_target_id": str(spell_target_id) if spell_target_id is not None else None,
        "range": eligibility,
        "spell_slots": player_check.spell_slots or {},
        "available_reactions": [reaction],
        "options": [{
            "type": "counterspell",
            "target_id": actor_id,
            "character_id": str(player_check.id),
            "label": f"{reaction['name']} - {reaction.get('effect', '')}".strip(" -"),
        }],
    }
