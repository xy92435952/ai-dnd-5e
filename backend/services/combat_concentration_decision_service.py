"""Finish an already-damaged character's saved concentration decision."""
from copy import deepcopy

from services.combat_reaction_command_service import reaction_command_payload
from fastapi import HTTPException

from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_concentration_absence_service import cancelled_damage_concentration, finish_saved_damage_concentration
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
from services.combat_incoming_attack_service import offer_after_incoming_damage
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import commit_revisioned


async def resume_concentration_decision(db, *, session, combat, character, req, continuation, save, user_id):
    if (continuation.get('source') != 'incoming_hit'
            or (req.target_id is not None and str(req.target_id) != str(character.id))
            or req.pending_spell_id
            or (character.concentration != continuation['check']['spell_name']
                and not cancelled_damage_concentration(character, continuation))):
        raise HTTPException(409, '待处理专注豁免的法术已经改变，请刷新。')
    check, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    pending_hit = continuation['pending_hit']
    db.add(log)
    updates, ready_clear = [], None
    if check['broke']:
        updates = await clear_concentration_effects_for_caster(db, session, character.id, spell_name=check['spell_name'])
        ready_clear = await clear_ready_spell_for_lost_concentration(db, session, character,
            concentration_spell_name=check['spell_name'], reason='concentration_lost', triggered_by=pending_hit['attacker_id'])
    target = {**build_character_target_state(character), 'target_name': character.name,
        'class_resources': dict(character.class_resources or {})}
    if updates:
        target['concentration_effect_updates'] = updates
    if ready_clear and ready_clear.ready_action_failed:
        target['ready_action_failed'] = ready_clear.ready_action_failed
    from services.combat_banishment_return_ai_service import defer_ai_incoming_returns
    deferred = await defer_ai_incoming_returns(db, session, combat, character, pending_hit, continuation['damage'],
        check=log.dice_result, receipts=[continuation.get('receipt'),
            {'key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req)}])
    if not deferred:
        from services.combat_banishment_return_move_service import defer_moving_hit_return
        deferred = await defer_moving_hit_return(db, session, combat, character, pending_hit, continuation['damage'],
            receipts=[continuation.get('receipt'), {'key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req)}])
    if not deferred:
        from services.combat_banishment_return_reaction_move_service import defer_reaction_move_return
        deferred = await defer_reaction_move_return(db, session, combat, character, pending_hit, continuation['damage'],
            receipts=[continuation.get('receipt'), {'key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req)}])
    if not deferred:
        from services.combat_banishment_return_push_damage_service import defer_pushing_hit_return
        deferred = await defer_pushing_hit_return(db, session, combat, character, pending_hit, continuation['damage'],
            receipts=[continuation.get('receipt'), {'key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req)}])
    prompt = None if deferred else await offer_after_incoming_damage(db, session, combat, character, pending_hit, continuation['damage'])
    if pending_hit.get('reaction_spell_origin'):
        from services.combat_reaction_spell_save_service import refresh_rebuke_after_concentration
        await refresh_rebuke_after_concentration(db, session, combat, pending_hit['reaction_spell_origin'], log.dice_result, prompt)
    if pending_hit.get('riposte_origin'):
        from services.combat_riposte_service import refresh_riposte_receipt
        await refresh_riposte_receipt(db, session, combat, pending_hit['riposte_origin'],
            reactor_id=character.id, concentration_check=log.dice_result)
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
        enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=CombatService().check_combat_over)
    lair = None
    if not over and not prompt:
        from api.combat.ai_turn_utils import build_deferred_lair_action_prompt
        lair = await build_deferred_lair_action_prompt(combat, session, db, combat.turn_order or [],
            pending_hit.get('deferred_lair_action'))
    response = {'action': 'saving_throw', 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'pending_save': False,
        'reaction_prompt': None if over else prompt, 'narration': log.content,
        'target_id': str(character.id), 'target_state': target, 'actor_state': target,
        'class_resources': dict(character.class_resources or {}), 'turn_state': get_turn_state(combat, character.id),
        'concentration_check': log.dice_result, 'dice_result': log.dice_result,
        'reaction_effect': {'class_resources': dict(character.class_resources or {}), 'save': save,
            'concentration_check': log.dice_result}, 'combat_over': over, 'outcome': outcome,
        'lair_action_prompt': lair}
    if save.get('indomitable'):
        response['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']), 'rolls': save['indomitable']['rolls'],
            'count': len(save['indomitable']['rolls']), 'label': '不屈：专注豁免'}
    from services.combat_banishment_return_ai_service import tag_ai_return_reaction
    await tag_ai_return_reaction(db, session, combat, pending_hit, response)
    original = continuation.get('receipt')
    if original:
        record = combat_receipt(session, original['key'])
        if record and record.response is not None:
            refreshed = {**deepcopy(record.response), **{key: response[key] for key in (
                'pending_save', 'reaction_prompt', 'target_state', 'actor_state', 'class_resources',
                'turn_state', 'concentration_check', 'combat_over', 'outcome', 'lair_action_prompt')}}
            # The original defense receipt also embeds the paid injury in its
            # effect and log views. A replay must not restore that old spell.
            for field in ('reaction_effect', 'dice_result', 'special_action'):
                incoming = (refreshed.get(field) or {}).get('incoming_attack')
                if incoming and (incoming.get('target_state') or {}).get('target_id') == str(character.id):
                    incoming['target_state'] = {**incoming['target_state'], **deepcopy(target)}
                    incoming['concentration_check'] = deepcopy(log.dice_result)
            remember_combat_response(session, key=original['key'], combat_id=str(combat.id),
                actor_id=str(character.id), payload=original['payload'], response=refreshed)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req),
        response=response)
    from services.ai_agathys_absorb_parent_service import refresh_paid_agathys_after_hit

    refresh_paid_agathys_after_hit(session, combat, pending_hit, character.id, response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    from api.combat._shared import _broadcast_combat, _project_ai_control_prompts_for_user
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='saving_throw', actor_id=str(character.id),
        actor_name=character.name, target_id=str(character.id), target_state=target, narration=log.content,
        reaction_prompt=None if over else prompt, concentration_check=log.dice_result,
        combat_over=over, outcome=outcome, lair_action_prompt=lair), db=db)
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)
