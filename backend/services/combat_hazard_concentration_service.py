"""A saved environmental injury checks concentration once before its parent resumes."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_concentration_service import do_concentration_check, finish_concentration_check
from services.combat_hazard_service import apply_hazard_damage_to_character
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state


async def finish_hazard_concentration(db, session, character, result, log):
    if log:
        db.add(log)
        result['concentration_check'] = deepcopy(log.dice_result)
        if log.dice_result.get('broke'):
            from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
            from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
            spell = log.dice_result['spell_name']
            updates = await clear_concentration_effects_for_caster(db, session, character.id, spell_name=spell)
            cleared = await clear_ready_spell_for_lost_concentration(db, session, character,
                concentration_spell_name=spell, reason='concentration_lost', triggered_by='environment')
            if updates:
                result['concentration_effect_updates'] = updates
            if cleared and cleared.ready_action_failed:
                result['ready_action_failed'] = cleared.ready_action_failed
    result['target_state'] = {**build_character_target_state(character),
        'class_resources': deepcopy(character.class_resources or {})}
    for key in ('concentration_effect_updates', 'ready_action_failed'):
        if result.get(key):
            result['target_state'][key] = deepcopy(result[key])


async def apply_hazard_with_concentration(db, *, session, combat, character, continuation, save, req=None):
    from services.combat_core_spell_service import wake_magical_sleep
    from services.combat_hazard_absorb_service import supports_hazard_absorption, settle_hazard_absorption_choice
    if 'hazard_control_checkpoint' in continuation:
        # The environment save, defenses and HP change have already settled.
        result = deepcopy(continuation['completed_hazard'])
        checkpoint = deepcopy(continuation['hazard_control_checkpoint'])
        if not checkpoint:
            return result, None
        return await finish_paid_hazard(db, session, combat, character, continuation, result, checkpoint, req)
    if continuation.get('hazard_absorption_paid'):
        from services.hazard_absorb_counterspell_service import settle_paid
        settle_paid(db, session, combat, character, req, continuation, save)
    elif continuation.get('hazard_absorption_choice'):
        waiting = await settle_hazard_absorption_choice(db, session=session, combat=combat, character=character,
            continuation=continuation, save=save, req=req)
        if waiting:
            return waiting
    if continuation.get('completed_hazard') is not None:
        return deepcopy(continuation['completed_hazard']), None
    if not continuation.get('hazard_absorption_resolved') and supports_hazard_absorption(continuation):
        from services.combat_hazard_absorb_service import stage_hazard_absorption
        from services.character_control_service import character_operator
        from services.spell_component_service import session_component_others
        if await character_operator(db, session, character):
            others = await session_component_others(db, session)
            waiting, prompt = stage_hazard_absorption(character=character, combat=combat,
                continuation=continuation, save=save, req=req, session=session, component_others=others)
            if prompt:
                return waiting, prompt
    hazard = continuation['hazard']
    result = apply_hazard_damage_to_character(character, hazard, saving_throw=save)
    if hazard.get('trigger') == 'fall_damage' and result['final_damage'] > 0 and not result.get('dead'):
        from services.dnd_rules import normalize_conditions
        conditions = list(character.conditions or [])
        if 'prone' not in normalize_conditions(conditions):
            character.conditions = [*conditions, 'prone']
    if continuation.get('hazard_absorption_effect'):
        result['absorb_elements'] = deepcopy(continuation['hazard_absorption_effect'])
    wake_magical_sleep(character, result['final_damage'])
    from services.combat_control_damage_save_service import settle_control_damage_save
    from services.combat_hazard_control_save_service import supports_hazard_control_save
    checkpoint = {} if supports_hazard_control_save(continuation) else None
    damage_save = await settle_control_damage_save(db, session, character, result['final_damage'], combat=combat,
        choice_checkpoint=checkpoint)
    if damage_save:
        result['condition_damage_save'] = damage_save
    result['conditions'] = list(character.conditions or [])
    if hazard.get('trigger') != 'fall_damage' and continuation['source'] in {
            'pushing', 'area_push', 'reaction_move', 'turn_start', 'banishment_return'}:
        result['trigger'] = {'pushing': 'forced_movement', 'area_push': 'forced_movement', 'reaction_move': 'reaction_movement',
            'turn_start': 'turn_start', 'banishment_return': 'banishment_return'}[continuation['source']]
    if continuation.get('return_event_id') and not continuation.get('return_fall'):
        result['trigger'] = 'banishment_return'
    return await finish_paid_hazard(db, session, combat, character, continuation, result, checkpoint, req)


async def finish_paid_hazard(db, session, combat, character, continuation, result, checkpoint, req=None):
    """Finalize after HP changes, pausing for optional control and concentration saves."""
    from services.combat_hazard_decision_service import public_hazard_choices
    from services.combat_reaction_command_service import reaction_command_payload
    saved = {**deepcopy(continuation), 'hazard_concentration': True, 'completed_hazard': deepcopy(result)}
    saved.pop('hazard_control_checkpoint', None)
    if req:
        origin = {'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(character.id),
            'payload': reaction_command_payload(req)}
        prior = {receipt['key']: receipt for receipt in saved.get('hazard_receipts', [])}
        saved['hazard_receipts'] = list({**prior, origin['key']: origin}.values())
    if checkpoint and checkpoint.get('control_save_pending'):
        from services.combat_hazard_control_save_service import pause_paid_hazard_control_save
        prompt = await pause_paid_hazard_control_save(db, session, combat, character, saved, result, checkpoint)
        result['conditions'] = list(character.conditions or [])
        saved['completed_hazard'] = deepcopy(result)
        if prompt:
            await finish_hazard_concentration(db, session, character, result, None)
            return result, prompt
    log = await do_concentration_check(character, result['final_damage'], str(session.id),
        session=session, combat=combat, continuation=saved, context=f"{result['label']}伤害后的专注豁免")
    if log and 'damage_application' in result:
        log.dice_result = {**log.dice_result, 'damage_applied': result['damage']}
    await finish_hazard_concentration(db, session, character, result, log)
    pending = get_turn_state(combat, character.id).get('pending_indomitable') or {}
    if (pending.get('continuation') or {}).get('hazard_concentration'):
        return result, public_hazard_choices(pending)
    return result, None


async def resume_hazard_concentration(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_decision_service import resume_hazard_save
    from services.combat_hazard_absence_service import hazard_position_matches, SOURCES
    if (continuation.get('source') not in SOURCES
            or not continuation.get('completed_hazard')
            or character.concentration != continuation['check']['spell_name']
            or req.target_id not in {None, str(character.id)} or req.pending_spell_id
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, '环境伤害的专注选择、法术或位置已经改变，请刷新。')
    check = {**deepcopy(continuation['check']), 'roll_result': deepcopy(save), 'broke': not save['success']}
    result = deepcopy(continuation['completed_hazard'])
    log = finish_concentration_check(character, check, str(session.id))
    await finish_hazard_concentration(db, session, character, result, log)
    # The same family validates and updates its saved parent. completed_hazard
    # bypasses both damage and the first concentration roll on this second visit.
    continuation = {**deepcopy(continuation), 'completed_hazard': result}
    return await resume_hazard_save(db, session=session, combat=combat, character=character,
        req=req, continuation=continuation, save=save)


def refresh_hazard_receipts(session, combat, continuation, response):
    """Standalone parents also refresh the earlier environmental-save receipt."""
    from services.combat_command_service import combat_receipt, remember_combat_response
    fields = ('pending_save', 'pending_after_damage', 'pending_defense', 'pending_damage', 'pending_counterspell', 'narration',
        'reaction_prompt', 'actor_state', 'target_state', 'turn_state', 'class_resources',
        'combat_over', 'outcome', 'combat_revision', 'combat', 'concentration_check')
    for origin in continuation.get('hazard_receipts', []):
        record = combat_receipt(session, origin['key'])
        if not record or not record.response:
            continue
        old = deepcopy(record.response)
        other_actor = continuation.get('return_fall') and origin['actor_id'] != response.get('target_id')
        old.update({key: deepcopy(response[key]) for key in fields if key in response
            and not (other_actor and key in {'actor_state', 'class_resources', 'turn_state'})})
        for field in ('reaction_effect', 'dice_result'):
            old[field] = {**old.get(field, {}), 'hazard': deepcopy(response['reaction_effect']['hazard'])}
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=origin['actor_id'], payload=origin['payload'], response=old)
