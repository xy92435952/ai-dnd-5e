"""Suspend a paid Agathys cast until its recipient selects one temporary-HP pool."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_temporary_hp_choice_service import (
    armor_of_agathys_grant, offer_temporary_hp_choice, bind_temporary_hp_origin,
)


async def stage_spell_temporary_hp_choice(db, *, session, combat, caster, pending, spell, cast_state):
    from services.combat_temporary_hp_service import is_armor_of_agathys
    from services.character_control_service import is_ai_controlled
    from services.dnd_rules import get_temporary_hp
    if (pending.get('temporary_hp_decision') or not is_armor_of_agathys(pending['spell_name'], spell)
            or pending.get('spell_type') != 'utility'):
        return
    targets = pending.get('target_ids') or []
    if targets != [str(caster.id)]:
        raise HTTPException(409, '寒冰护甲的受益者必须是原施法者。')
    if get_temporary_hp(caster) <= 0 or is_ai_controlled(session, caster):
        return
    from services.combat_spell_effect_service import resolve_spell_condition_duration
    from services.combat_pending_spell_service import store_pending_spell
    from services.combat_turn_state_service import get_turn_state
    from services.combat_spell_save_phase_service import SpellSavePending
    grant = armor_of_agathys_grant(spell_level=pending['spell_level'],
        duration_rounds=resolve_spell_condition_duration(pending['spell_name'], spell, default_rounds=600) or 600)
    prompt = offer_temporary_hp_choice(combat, source_id=str(caster.id),
        source_name=caster.name, target=caster, grant=grant)
    origin = deepcopy(cast_state['origin'])
    bind_temporary_hp_origin(combat, caster.id, origin)
    pending['temporary_hp_resolution'] = deepcopy(cast_state)
    pending['slot_already_consumed'] = True
    if origin.get('source') == 'ready_spell':
        from services.combat_spell_hit_reaction_service import stage_spell_hit
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)
    store_pending_spell(combat, str(caster.id), get_turn_state(combat, caster.id), pending)
    raise SpellSavePending(prompt)


async def resolve_spell_temporary_hp_choice(db, *, session, combat, character, req, decision):
    """Resume the saved cast and update both receipts in one outer transaction."""
    from services.combat_pending_spell_service import find_pending_spell
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.state_revision_service import commit_revisioned
    origin = decision['origin']
    if origin.get('source') != 'spell_confirm':
        raise HTTPException(409, '临时生命选择的原施法入口已变化，请刷新。')
    caster_id, saved = find_pending_spell(combat.turn_states or {}, origin.get('pending_spell_id'))
    resolution = (saved or {}).get('temporary_hp_resolution') or {}
    if (not saved or str(caster_id) != str(character.id) or resolution.get('origin') != origin
            or not resolution.get('spell') or decision['source_id'] != str(character.id)):
        raise HTTPException(409, '临时生命选择与原施法不一致，请刷新。')
    pending = deepcopy(saved)
    pending['temporary_hp_decision'] = deepcopy(decision)
    confirmed = await confirm_pending_spell(db, session_id=session.id, session=session,
        combat_obj=combat, caster=character, caster_entity_id=str(character.id), pending=pending,
        spell=deepcopy(resolution['spell']), state=session.game_state or {},
        enemies=list((session.game_state or {}).get('enemies', [])), damage_values=None,
        check_combat_outcome_func=check_and_cleanup_combat_outcome)
    caster_response, event = build_confirmed_spell_response(db, session=session,
        combat=combat, caster=character, confirmed=confirmed)
    from services.combat_banishment_return_spell_service import begin_spell_return
    caster_response, event = await begin_spell_return(db, session=session, combat=combat, caster=character,
        origin=origin, response=caster_response, event=event)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=str(character.id), payload=origin['payload'], response=caster_response)
    response = {**caster_response, 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'reaction_effect': {'temporary_hp_choice': decision['choice'],
            'target_state': deepcopy(confirmed.target_state)}}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
    from api.combat._shared import _broadcast_combat
    await _broadcast_combat(session, combat, event, db=db)
    return response
