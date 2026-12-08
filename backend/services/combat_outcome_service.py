from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models import Character, CombatState
from services.combat_ai_aftermath_service import remember_weapon_reaction_exit


async def check_and_cleanup_combat_outcome(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    enemies: list[dict[str, Any]],
    check_combat_over: Callable[[list[dict[str, Any]], int], tuple[bool, str | None]],
) -> tuple[bool, str | None]:
    from services.world_entity_reconciliation import record_subdued_encounter, sync_npc_combat_state
    from services.encounter_objectives import automatic_objective, settle_objective
    from services.long_casting_clock_service import finish_combat_clock
    sync_npc_combat_state(session, enemies)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    from services.combat_turn_start_effect_service import turn_start_effects
    if (has_unfinished_returns(combat) or (session.game_state or {}).get('_combat_feather_fall_expiration')
            or (combat and turn_start_effects(combat).get('ordinary_hazard_wait'))):
        return False, None
    if combat and any(state.get('pending_recharge_damage') or state.get('pending_boss_save_damage')
                      or (state.get('pending_defense_cast') or {}).get('enemy_boss_weapon_shield')
                      for state in (combat.turn_states or {}).values()):
        return False, None
    if combat and any(state.get('pending_weapon_dice') or state.get('pending_rally_choice') or state.get('pending_temporary_hp_choice') or state.get('pending_temporary_hp_resolution') or state.get('pending_maneuver_move') or state.get('pending_movement_continuation')
            or (((state.get('ai_spell_continuation') or {}).get('hit_resolution') or {}).get('ray_damage') or {}).get('aftermath')
            or ((state.get('pending_indomitable') or {}).get('continuation') or {}).get('kind') == 'hazard_save'
            or (state.get('pending_attack_reaction') or {}).get('trigger') == 'hazard_absorb'
            or state.get('pending_commanders_resolution') or state.get('pending_legendary_resolution')
            or state.get('pending_shove_fall')
            or state.get('pending_riposte_resolution') or state.get('pending_active_miss') or state.get('pending_active_hit') or state.get('pending_spell_hit') or state.get('pending_ready_spell_hit') or state.get('pending_active_damage') or state.get('pending_active_aftermath')
            for state in (combat.turn_states or {}).values()):
        return False, None  # An in-flight effect still needs a choice or its saved continuation.
    if automatic_objective(combat):
        result = await settle_objective(db, session, combat)
        if result:
            from services.combat_source_maneuver_service import expire_source_maneuvers
            await expire_source_maneuvers(db, session, combat, clear=True)
            from services.combat_rescue_service import clear_rescue_links
            await clear_rescue_links(db,session)
            from services.combat_absorb_elements_service import clear_combat_absorb_elements
            await clear_combat_absorb_elements(db, session)
            remember_weapon_reaction_exit(session, combat, result['outcome'])
            await finish_combat_clock(db, session, combat, outcome=result['outcome'])
            await db.delete(combat)
            return True, result['outcome']
        # An authored exit/hold goal replaces the default kill-all victory.
        return False, None
    player = await db.get(Character, session.player_character_id)
    player_hp = player.hp_current if player else 0
    combat_over, outcome = check_combat_over(enemies, player_hp)

    if combat_over:
        from services.combat_banishment_service import finish_combat_banishments
        if combat and not await finish_combat_banishments(db, session=session, combat=combat):
            return False, None
        if has_unfinished_returns(combat):
            return False, None
        from services.combat_source_maneuver_service import expire_source_maneuvers
        await expire_source_maneuvers(db, session, combat, clear=True)
        from services.combat_rescue_service import clear_rescue_links
        await clear_rescue_links(db,session)
        from services.combat_absorb_elements_service import clear_combat_absorb_elements
        await clear_combat_absorb_elements(db, session)
        remember_weapon_reaction_exit(session, combat, outcome)
        if outcome == 'victory':
            record_subdued_encounter(session, combat, (session.game_state or {}).get('enemies', enemies))
        await finish_combat_clock(db, session, combat, outcome=outcome)
        try:
            result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
            old_state = result.scalars().first()
            if old_state:
                await db.delete(old_state)
        except Exception:
            pass
        try:
            from api.combat._shared import _release_turn_advance_lock
            _release_turn_advance_lock(session_id)
        except Exception:
            pass

    return combat_over, outcome
