"""Finish a destination hazard without repeating Arcane Charge or Action Surge."""
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_hazard_decision_service import hazard_choice_response
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_turn_state_service import get_turn_state
from services.combat_reaction_command_service import reaction_command_payload
from services.state_revision_service import commit_revisioned, combat_revision_after_commit


def update_charge_feature_receipt(session, combat, character, *, key, command, previous,
        response, base_narration, hazard):
    feature = deepcopy(previous.response)
    feature.update({name: deepcopy(response[name]) for name in ('pending_save', 'pending_damage',
        'pending_defense', 'reaction_prompt', 'target_state', 'combat_over', 'outcome', 'combat_revision', 'combat')})
    if 'pending_counterspell' in feature or response.get('pending_counterspell'):
        feature['pending_counterspell'] = bool(response.get('pending_counterspell'))
    from services.combat_move_continuation_service import public_move_state
    target = feature['target_state']
    feature.update(actor_state=deepcopy(target), turn_state=public_move_state(get_turn_state(combat, character.id)),
        class_resources=deepcopy(character.class_resources or {}), hp_current=character.hp_current,
        temporary_hp=target.get('temporary_hp', 0), narration=base_narration + response['narration'])
    for field in ('dice_result', 'special_action'):
        feature[field] = {**feature[field], 'hazard_result': deepcopy(hazard),
            **{name: deepcopy(feature[name]) for name in ('actor_state', 'target_state', 'turn_state',
                'class_resources', 'narration')}}
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(character.id),
        payload=command, response=feature)


async def resume_arcane_charge_hazard(db, *, session, combat, character, req, continuation, save):
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat
    from api.combat.class_features import _class_feature_entity_state
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from schemas.ws_events import CombatUpdate
    from services.combat_hazard_absence_service import hazard_position_matches, clear_absent_hazard_position
    if continuation.get('arcane_charge_fall_id'):
        from services.arcane_charge_fall_service import resume_charge_fall_concentration
        return await resume_charge_fall_concentration(db, session=session, combat=combat,
            character=character, req=req, continuation=continuation, save=save)
    state = get_turn_state(combat, character.id)
    current = (combat.turn_order or [])[combat.current_turn_index]
    if (not state.get('arcane_charge_used') or str(current.get('character_id')) != str(character.id)
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, '奥能冲锋的落点或所属回合已经改变，请刷新。')
    command = continuation.get('feature_request') or {}
    key = f"feature:{command['request_id']}" if command.get('request_id') else None
    previous = combat_receipt(session, key) if key else None
    paid_identity = continuation.get('hazard_absorption_paid')
    if (continuation.get('hazard_absorption_choice') or paid_identity) and key:
        previous_prompt = (previous.response.get('reaction_prompt') or {}) if previous and previous.response else {}
        prompt_matches = (previous_prompt.get('instant_spell_id') == paid_identity
            and previous_prompt.get('hazard_absorb_counterspell') is True) if paid_identity else (
                previous_prompt.get('pending_reaction_id') == req.pending_reaction_id)
        if (not previous or not previous.response or previous.combat_id != str(combat.id)
                or previous.actor_character_id != str(character.id)
                or previous.fingerprint != combat_command_fingerprint(command)
                or not prompt_matches):
            raise HTTPException(409, '奥能冲锋的原命令回执或等待阶段已经改变，请刷新。')
    clear_absent_hazard_position(combat, character, session=session)
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration, refresh_hazard_receipts
    hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    narration = hazard_result_to_log_text(hazard)
    over, outcome = False, None
    if not prompt:
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration,
            dice_result={'hazard': hazard}))
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=CombatService().check_combat_over)
    target = {**_class_feature_entity_state(character), 'position': deepcopy((combat.entity_positions or {}).get(str(character.id)))}
    from services.combat_move_continuation_service import public_move_state
    response = {**hazard_choice_response(character, req, hazard, save, narration, prompt=prompt,
        concentration=bool(continuation.get('completed_hazard'))),
        'actor_id': str(character.id), 'actor_state': target, 'target_state': target,
        'turn_state': public_move_state(get_turn_state(combat, character.id)), 'combat_over': over, 'outcome': outcome,
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=str(character.id))}
    if paid_identity:
        response.setdefault('pending_counterspell', False)
    if previous and previous.response:
        update_charge_feature_receipt(session, combat, character, key=key, command=command, previous=previous,
            response=response, base_narration=continuation['feature_narration'], hazard=hazard)
    refresh_hazard_receipts(session, combat, continuation, response)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(action='saving_throw',
        actor_id=str(character.id), actor_name=character.name, target_id=str(character.id),
        target_state=target, actor_state=target, narration=narration, dice_result=response['dice_result'],
        reaction_prompt=prompt, pending_save=response['pending_save'], pending_damage=response['pending_damage'],
        pending_defense=response['pending_defense'], concentration_check=hazard.get('concentration_check'),
        combat_over=over, outcome=outcome), db=db)
    return response
