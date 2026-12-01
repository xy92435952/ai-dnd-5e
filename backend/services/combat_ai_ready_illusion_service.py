"""Declare a bounded illusion through the same Ready hold and receipt as a player."""
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from services.cantrip_source_service import CAST_KEY, bind_spell, spell_derived
from services.combat_ai_budget_service import decision_allowed
from services.combat_ai_illusion_service import can_automate_ready_illusion, capture_ai_illusion, planned_illusion_trigger
from services.combat_death_save_service import turn_token
from services.combat_disguise_service import is_disguise_self
from services.combat_minor_illusion_service import is_minor_illusion
from services.combat_ready_action_service import build_ready_spell_payload
from services.combat_ready_spell_concentration_service import set_ready_spell_concentration_hold
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.spell_material_service import material_receipt, pay_spell_material, plan_spell_material
from services.spell_service import spell_service


async def declare_ai_ready_illusion(db, *, session, combat, caster, enemies, decision):
    if caster is None or not decision.get('_planned'):
        return None
    spell_name = decision.get('action_name')
    spell = spell_service.get(spell_name)
    if not spell or not (is_minor_illusion(spell) or is_disguise_self(spell)):
        return None
    actor_id = str(caster.id)
    level = decision.get('spell_level')
    state = get_turn_state(combat, actor_id)
    if type(level) is not int or not decision_allowed(state, decision, actor=caster):
        return None
    from services.character_roster import CharacterRoster
    party = await CharacterRoster(db, session).party()
    participants = [*party, *enemies]
    trigger = planned_illusion_trigger(session, combat, caster, participants)
    if not trigger or trigger != decision.get('target_id'):
        return None
    try:
        spell = bind_spell(caster, spell, spell_name=spell_name)
        derived = spell_derived(caster, spell)
        if not can_automate_ready_illusion(derived, level):
            return None
        facts, dc = capture_ai_illusion(session, combat, caster, spell, level, decision,
            actor_id if is_disguise_self(spell) else None, derived.get('spell_save_dc'))
        if type(dc) is not int or dc <= 0:
            return None
        material = plan_spell_material(caster, spell, others=participants)
        free = (facts.get('disguise_cast') or {}).get('resource') == 'magic_initiate'
        slots = None
        if level and not free:
            slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), level)
            if error:
                return None
    except (HTTPException, ValidationError, ValueError):
        return None

    cast_id = facts.pop('ai_illusion_effect_id', None) or str(uuid4())
    facts['ready_illusion_cast'] = {'id': cast_id, 'dc': dc}
    facts.pop('disguise_save_dc', None)
    if free:
        from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
        consume_magic_initiate_spell_use(caster)
    if slots is not None:
        caster.spell_slots = slots
    pay_spell_material(caster, material, session=session)
    marker, updates = await set_ready_spell_concentration_hold(db, session, caster, spell_name=spell_name, caster_id=actor_id)
    slot_key = spell_service.slot_key(level) if slots is not None else None
    target_name = next(row.get('name') or trigger for row in combat.turn_order if str(row.get('character_id')) == trigger)
    ready = build_ready_spell_payload(actor_id=actor_id, actor_name=caster.name, target_id=trigger,
        target_name=target_name, spell_name=spell_name, spell_level=level, concentration_spell_name=marker,
        slot_already_consumed=slots is not None, slot_key=slot_key, slots_remaining=slots.get(slot_key) if slots else None)
    ready.update(facts)
    if CAST_KEY in spell:
        ready[CAST_KEY] = spell[CAST_KEY]
    if material:
        ready['material_cost'] = material_receipt(material)
    payload = {'request_id':cast_id, 'entity_id':actor_id, 'combat_id':str(combat.id),
        'expected_turn_token':turn_token(combat), 'action_type':'spell', 'trigger':ready['trigger'],
        'target_id':trigger, 'spell_name':spell_name, 'spell_level':level,
        **{key: facts[key] for key in ('illusion_placement', 'disguise_cast') if key in facts}}
    receipt_key = f'ready:{cast_id}'
    ready['ready_declaration_origin'] = {'key':receipt_key, 'payload':payload}
    state = get_turn_state(combat, actor_id)
    state['action_used'] = True
    if level:
        state['leveled_action_spell_cast'] = True
    save_turn_state(combat, actor_id, state)
    from services.ready_counterspell_service import stage
    result, _ = await stage(db, session=session, combat=combat, caster=caster, ready=ready, spell=spell,
        receipt_key=receipt_key, payload=payload, concentration_effect_updates=updates, ai_turn=True)
    return result


async def finish_ai_ready_declaration(db, session, combat, caster, window, response, *, advance):
    from services.ai_counterspell_service import remember_result
    from services.combat_banishment_return_ai_spell_service import finish_ai_spell_turn

    result = {key:value for key,value in response.items() if key != 'combat'}
    result.update(damage=0, next_turn_index=combat.current_turn_index, round_number=combat.round_number,
        entity_positions=dict(combat.entity_positions or {}), player_can_react=bool(window.reactor_id))
    if window.cast_state.get('closing_combat'):
        result['combat_over'] = True
    if advance:
        from api.combat.ai_turn_utils import resolve_ai_end_of_turn
        enemies = list((session.game_state or {}).get('enemies') or ())
        logs = await resolve_ai_end_of_turn(db, session_id=str(session.id), session=session, combat=combat,
            actor_name=caster.name, is_enemy=False, enemy=None, character=caster, enemies=enemies)
        db.add_all(logs)
        result = await finish_ai_spell_turn(db, session=session, combat=combat, actor_id=window.caster_id,
            actor_name=caster.name, saved={'turn_token':window.turn_token}, result=result)
    return remember_result(session, combat, window.caster_id, window.turn_token, result,
        allow_new_defense=True, complete=bool(window.cast_state.get('closing_combat')))
