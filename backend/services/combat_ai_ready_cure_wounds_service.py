"""Declare a delegated Twinned Cure Wounds with the shared Ready lifecycle."""
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from services.artificer_initiate_service import AI_ACTION_SOURCE, SOURCE_ID, capture_ready_payment, spend
from services.cantrip_source_service import CAST_KEY, bind_spell
from services.character_control_service import is_ai_controlled
from services.character_roster import CharacterRoster
from services.combat_ai_budget_service import decision_allowed
from services.combat_ai_cure_wounds_service import SPELL_NAME, cure_wounds_options
from services.combat_ai_ready_illusion_service import stage_ai_ready_spell
from services.combat_death_save_service import turn_token
from services.combat_ready_action_service import READY_TRIGGER_TARGET_MOVES, build_ready_spell_payload, validate_ready_spell
from services.combat_ready_spell_concentration_service import set_ready_spell_concentration_hold
from services.combat_ready_spell_targets_service import capture_twinned_ready
from services.combat_turn_state_service import get_turn_state
from services.metamagic_service import TWINNED_CURE_WOUNDS, metamagic_cost, spend_metamagic, tune_spell
from services.spell_material_service import material_receipt, pay_spell_material, plan_session_spell_material
from services.spell_service import spell_service


async def declare_ai_ready_twinned(db, *, session, combat, caster, enemies, decision):
    if (not isinstance(caster, Character) or not is_ai_controlled(session, caster)
            or not decision.get('_planned') or decision.get(TWINNED_CURE_WOUNDS) is not True
            or decision.get('action_type') != 'ready_spell' or decision.get('action_name') != SPELL_NAME):
        return None
    actor_id = str(caster.id)
    level = decision.get('spell_level')
    if type(level) is not int or not decision_allowed(get_turn_state(combat, actor_id), decision, actor=caster):
        return None
    trigger_choice = decision.get('_ready_spell_trigger')
    if not isinstance(trigger_choice, dict):
        return None
    trigger_id, source = decision.get('target_id'), decision.get(AI_ACTION_SOURCE)
    party = await CharacterRoster(db, session).party()
    options = await cure_wounds_options(db, session, combat, caster, party, enemies)
    if not any(option['action_type'] == 'ready_spell' and option['target_id'] == trigger_id
            and option['spell_level'] == level and option.get(AI_ACTION_SOURCE) == source
            and any({key: value for key, value in trigger.items() if key != 'label'} == trigger_choice
                for trigger in option['_ready_spell_triggers'])
            for option in options):
        return None

    try:
        spell = validate_ready_spell(SPELL_NAME, level)
        spell = tune_spell(caster, spell, 'twinned', spell_level=level)
        spell = bind_spell(caster, spell, spell_name=SPELL_NAME, source_id=SOURCE_ID if source else None)
        material = await plan_session_spell_material(db, session, caster, spell, enemies=enemies, spell_resource=source)
    except HTTPException:
        return None

    slot_key = None
    slots_left = None
    if source == SOURCE_ID:
        spend(caster, SPELL_NAME)
    else:
        slots, error = spell_service.consume_slot(dict(caster.spell_slots or {}), level)
        if error:
            return None
        slot_key = spell_service.slot_key(level)
        slots_left = slots[slot_key]
        caster.spell_slots = slots
    pay_spell_material(caster, material, session=session)
    spend_metamagic(caster, 'twinned', spell_level=level)
    marker, updates = await set_ready_spell_concentration_hold(db, session, caster,
        spell_name=SPELL_NAME, caster_id=actor_id)
    target_name = next(row.get('name') or trigger_id for row in combat.turn_order
        if str(row.get('character_id')) == trigger_id)
    trigger_match = trigger_choice['id']
    held = build_ready_spell_payload(actor_id=actor_id, actor_name=caster.name, target_id=trigger_id,
        target_name=target_name, spell_name=SPELL_NAME, spell_level=level,
        concentration_spell_name=marker, slot_already_consumed=slot_key is not None,
        slot_key=slot_key, slots_remaining=slots_left, trigger_match=trigger_match)
    held.update(metamagic='twinned', sorcery_points_paid=metamagic_cost('twinned', level))
    held.update(capture_twinned_ready(caster, spell))
    if CAST_KEY in spell:
        held[CAST_KEY] = spell[CAST_KEY]
    if source:
        held.update(capture_ready_payment(caster, source, level))
    if material:
        held['material_cost'] = material_receipt(material)
    payload = {'request_id': str(uuid4()), 'entity_id': actor_id, 'combat_id': str(combat.id),
        'expected_turn_token': turn_token(combat), 'action_type': 'spell', 'trigger': READY_TRIGGER_TARGET_MOVES,
        'target_id': trigger_id, 'spell_name': SPELL_NAME, 'spell_level': level, 'metamagic': 'twinned',
        **({'trigger_match': trigger_match} if trigger_match != 'any_movement' else {}),
        **({'spell_resource': source} if source else {})}
    return await stage_ai_ready_spell(db, session, combat, caster, held, spell, payload, updates)
