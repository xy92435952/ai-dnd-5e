"""Declare a bounded illusion through the same Ready hold and receipt as a player."""
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm.attributes import flag_modified

from schemas.monster_spellcasting import MonsterSpellGrant
from services.cantrip_source_service import CAST_KEY, bind_spell, spell_derived
from services.combat_ai_budget_service import decision_allowed
from services.combat_ai_illusion_service import ai_disguise_metamagic, capture_ai_illusion, planned_illusion_triggers
from services.combat_core_spell_service import field, put
from services.combat_death_save_service import turn_token
from services.combat_disguise_service import is_disguise_self
from services.combat_minor_illusion_service import is_minor_illusion
from services.combat_ready_action_service import (
    READY_TRIGGER_TARGET_DODGES, READY_TRIGGER_TARGET_MOVES, build_ready_spell_payload,
)
from services.combat_ready_spell_concentration_service import set_ready_spell_concentration_hold
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from services.enemy_reaction_slot_service import record_enemy_spell_slot
from services.metamagic_service import spend_metamagic, tune_spell
from services.monster_spellcasting_service import SPENT_FIELD, pay_monster_spell_grant
from services.spell_material_service import material_receipt, pay_spell_material, plan_spell_material
from services.spell_service import spell_service


def persist_enemy_ready_costs(session, caster):
    """Preserve the current roster while saving this caster's own Ready mutations."""
    state = session.game_state or {}
    actors = list(state.get('enemies') or ())
    updates = {key: caster[key] for key in ('concentration', 'class_resources', 'spell_slots', 'equipment', SPENT_FIELD)
        if key in caster}
    session.game_state = {**state, 'enemies': [
        {**actor, **updates} if actor['id'] == caster['id'] else actor for actor in actors]}
    flag_modified(session, 'game_state')


async def declare_ai_ready_illusion(db, *, session, combat, caster, enemies, decision):
    if caster is None or not decision.get('_planned'):
        return None
    spell_name = decision.get('action_name')
    spell = spell_service.get(spell_name)
    if not spell or not (is_minor_illusion(spell) or is_disguise_self(spell)):
        return None
    enemy = isinstance(caster, dict)
    actor_id = str(field(caster, 'id'))
    level = decision.get('spell_level')
    state = get_turn_state(combat, actor_id)
    if type(level) is not int or not decision_allowed(state, decision, actor=caster):
        return None
    from services.character_roster import CharacterRoster
    party = await CharacterRoster(db, session).party()
    participants = [*party, *enemies]
    trigger_id = decision.get('target_id')
    selected = (decision.get('_ready_spell_trigger') or decision.get('_illusion_trigger')
        or {'id': 'any_movement', 'target_id': trigger_id})
    options = planned_illusion_triggers(session, combat, caster, participants)
    trigger = next((row for row in options if row['target_id'] == trigger_id
        and {key: value for key, value in row.items() if key != 'label'} == selected), None)
    if trigger is None:
        return None
    try:
        metamagic = ai_disguise_metamagic(spell, decision)
        if metamagic:
            spell = tune_spell(caster, spell, metamagic)
        if not enemy:
            spell = bind_spell(caster, spell, spell_name=spell_name)
        derived = (caster.get('derived') or {}) if enemy else spell_derived(caster, spell)
        facts, dc = capture_ai_illusion(session, combat, caster, spell, level, decision,
            actor_id if is_disguise_self(spell) else None, derived.get('spell_save_dc'))
        if type(dc) is not int or dc <= 0:
            return None
        grant_data = facts.get('_monster_spell_grant')
        grant = MonsterSpellGrant.model_validate(grant_data) if grant_data else None
        from services.eldritch_invocation_service import MASK_OF_MANY_FACES
        from services.artificer_initiate_service import SOURCE_ID as INITIATE_FREE, spend as spend_initiate
        disguise_resource = (facts.get('disguise_cast') or {}).get('resource')
        material = plan_spell_material(caster, spell, others=participants, omit_verbal_somatic=metamagic == 'subtle',
            waived_components=grant.waived_components if grant else (),
            spell_resource='monster_grant' if grant else disguise_resource)
        slots = None
        if level and disguise_resource not in {'magic_initiate', MASK_OF_MANY_FACES, INITIATE_FREE} and grant is None:
            slots, error = spell_service.consume_slot(dict(field(caster, 'spell_slots') or {}), level)
            if error:
                return None
    except (HTTPException, ValidationError, ValueError):
        return None

    cast_id = facts.pop('ai_illusion_effect_id', None) or str(uuid4())
    facts.pop('disguise_save_dc', None)
    if disguise_resource == INITIATE_FREE:
        spend_initiate(caster, spell_name)
    elif disguise_resource == 'magic_initiate':
        from services.magic_initiate_spell_service import consume_magic_initiate_spell_use
        consume_magic_initiate_spell_use(caster)
    if grant:
        pay_monster_spell_grant(session, caster, grant)
    if slots is not None:
        put(caster, 'spell_slots', slots)
    pay_spell_material(caster, material, session=session)
    spend_metamagic(caster, metamagic)
    marker, updates = await set_ready_spell_concentration_hold(db, session, caster,
        spell_name=spell_name, caster_id=actor_id, enemies=enemies if enemy else None)
    slot_key = spell_service.slot_key(level) if slots is not None else None
    facts['ready_illusion_cast'] = {'id': cast_id, 'dc': dc}
    if metamagic == 'extended':
        facts['ready_illusion_cast']['duration_rounds'] = spell['_metamagic_duration']
    if metamagic:
        facts['sorcery_points_paid'] = 1
    if enemy:
        facts['ready_illusion_cast']['hold_id'] = caster['class_resources'][INSTANCE_KEY]['id']
        persist_enemy_ready_costs(session, caster)
        if slot_key:
            record_enemy_spell_slot(session, caster, slot_key)
    target_name = next(row.get('name') or trigger_id for row in combat.turn_order if str(row.get('character_id')) == trigger_id)
    trigger_kind = READY_TRIGGER_TARGET_DODGES if trigger['id'] == READY_TRIGGER_TARGET_DODGES else READY_TRIGGER_TARGET_MOVES
    trigger_match = trigger['id'] if trigger_kind == READY_TRIGGER_TARGET_MOVES else None
    trigger_square = trigger.get('trigger_square')
    ready = build_ready_spell_payload(actor_id=actor_id, actor_name=field(caster, 'name') or actor_id, target_id=trigger_id,
        target_name=target_name, spell_name=spell_name, spell_level=level, concentration_spell_name=marker,
        slot_already_consumed=slots is not None, slot_key=None if enemy else slot_key,
        slots_remaining=slots.get(slot_key) if slots and not enemy else None,
        trigger=trigger_kind, trigger_match=trigger_match, trigger_square=trigger_square)
    ready.update(facts)
    if CAST_KEY in spell:
        ready[CAST_KEY] = spell[CAST_KEY]
    if material:
        ready['material_cost'] = material_receipt(material)
    payload = {'request_id':cast_id, 'entity_id':actor_id, 'combat_id':str(combat.id),
        'expected_turn_token':turn_token(combat), 'action_type':'spell', 'trigger':ready['trigger'],
        'target_id':trigger_id, 'spell_name':spell_name, 'spell_level':level,
        **({'trigger_match': trigger_match} if trigger_match not in {None, 'any_movement'} else {}),
        **({'trigger_square': trigger_square} if trigger_square is not None else {}),
        **{key: facts[key] for key in ('illusion_placement', 'disguise_cast', '_monster_spell_grant', 'metamagic') if key in facts}}
    return await stage_ai_ready_spell(db, session, combat, caster, ready, spell, payload, updates)


async def stage_ai_ready_spell(db, session, combat, caster, ready, spell, payload, updates):
    actor_id = ready['actor_id']
    receipt_key = f"ready:{payload['request_id']}"
    ready['ready_declaration_origin'] = {'key': receipt_key, 'payload': payload}
    state = get_turn_state(combat, actor_id)
    state['action_used'] = True
    if ready['spell_level']:
        state['leveled_action_spell_cast'] = True
    save_turn_state(combat, actor_id, state)
    from services.ready_counterspell_service import stage
    result, _ = await stage(db, session=session, combat=combat, caster=caster, ready=ready, spell=spell,
        receipt_key=receipt_key, payload=payload, concentration_effect_updates=updates, ai_turn=True)
    return result


async def finish_ai_ready_declaration(db, session, combat, caster, response, *, actor_id, token,
        advance, closing=False):
    from services.ai_counterspell_service import remember_result
    from services.combat_banishment_return_ai_spell_service import finish_ai_spell_turn

    result = {key:value for key,value in response.items() if key != 'combat'}
    result.update(actor_id=actor_id, damage=result.get('damage') or 0,
        next_turn_index=combat.current_turn_index, round_number=combat.round_number,
        entity_positions=dict(combat.entity_positions or {}),
        player_can_react=bool(result.get('reaction_prompt')))
    result.setdefault('actor_name', field(caster, 'name') or actor_id)
    if closing:
        result['combat_over'] = True
    if advance:
        from api.combat.ai_turn_utils import resolve_ai_end_of_turn
        enemies = list((session.game_state or {}).get('enemies') or ())
        is_enemy = isinstance(caster, dict)
        if is_enemy:
            caster = next((row for row in enemies if str(row['id']) == actor_id), caster)
        name = field(caster, 'name') or actor_id
        logs = await resolve_ai_end_of_turn(db, session_id=str(session.id), session=session, combat=combat,
            actor_name=name, is_enemy=is_enemy, enemy=caster if is_enemy else None,
            character=None if is_enemy else caster, enemies=enemies)
        db.add_all(logs)
        result = await finish_ai_spell_turn(db, session=session, combat=combat, actor_id=actor_id,
            actor_name=name, saved={'turn_token':token}, result=result)
    return remember_result(session, combat, actor_id, token, result,
        allow_new_defense=True, complete=closing or result.get('combat_over', False))
