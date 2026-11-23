"""Keep a charged monster action and its reactions on one AI turn receipt."""

from services.ai_counterspell_service import identity, remember_result
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token


async def refresh_recharge_result(db, session, combat, frame, result):
    from services.combat_ai_exit_receipt_service import remember_ai_exit
    from services.combat_banishment_return_ai_service import begin_ai_return, update_ai_return_receipt
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.encounter_objectives import automatic_objective

    actor_id, token = frame['source_id'], frame['turn_token']
    over = result.get('combat_over', False)
    finalize_returns = result.pop('ai_return_finalize', False)
    if not over and not result.get('reaction_prompt'):
        objective = automatic_objective(combat)
        if objective:
            over, outcome = await check_and_cleanup_combat_outcome(
                db, session=session, session_id=session.id,
                enemies=list((session.game_state or {}).get('enemies', [])),
                check_combat_over=CombatService().check_combat_over,
            )
            result.update(combat_over=over, outcome=outcome)
        if over:
            result.update(combat=None, lair_action_prompt=None, legendary_action_prompt=None)
        elif (objective or finalize_returns) and turn_token(combat) != token:
            returning = await begin_ai_return(db, session=session, combat=combat,
                actor_id=actor_id, token=token, response=result, completed_turn=True)
            if returning:
                result = returning
    result = await update_ai_return_receipt(db, session=session, combat=combat,
        actor_id=actor_id, token=token, result=result)
    remember_result(session, combat, actor_id, token, result, allow_new_defense=True)
    remember_ai_exit(session, combat, actor_id, token, result)
    return result


async def remember_recharge_choice(db, session, combat, frame, actor_id, req, result):
    from services.combat_reaction_command_service import reaction_command_payload

    key = f'reaction:{req.pending_reaction_id}'
    follow = identity(str(combat.id), frame['turn_token']) if result.get('reaction_prompt') else None
    remember_combat_response(session, key=key,
        combat_id=str(combat.id), actor_id=str(actor_id), payload=reaction_command_payload(req),
        response=result, follow_spell_receipt=follow)
    if follow:
        from services.instant_counterspell_service import replay_following_spell
        return await replay_following_spell(db, session, combat_receipt(session, key), result)
    return result
