"""Apply an enemy's prepared Absorb Elements to an actual incoming hit."""
from copy import deepcopy

from fastapi import HTTPException

from services.banishment_world_service import present_in_scene
from services.combat_absorb_elements_service import apply_absorb_elements_state
from services.combat_action_rules_service import can_take_reaction
from services.combat_ai_spell_service import consume_named_spell_slot
from services.combat_reaction_component_service import reaction_component_error
from services.combat_reaction_service import (
    ABSORB_ELEMENTS_DAMAGE_TYPES, SLOT_LEVELS, character_knows_absorb_elements,
)
from services.combat_reaction_spell_timing_service import reaction_spell_error, record_reaction_spell
from services.combat_resistance_service import resolve_typed_damage_resistance
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class
from services.enemy_shield_service import _persist_enemy_fields, _saved_enemy


def _available(session, combat, enemy, component_others):
    if not enemy or not present_in_scene(enemy, session) or not can_take_reaction(enemy):
        return False
    identity = str(enemy['id'])
    state = get_turn_state(combat, identity)
    if state.get('reaction_used') or reaction_spell_error(combat, identity, state):
        return False
    preparation = SPELL_PREPARATION_TYPE.get(_normalize_class(enemy.get('char_class') or ''))
    spell_source = {**enemy, 'known_spells': []} if preparation in {'prepared', 'spellbook'} else enemy
    return character_knows_absorb_elements(spell_source) and not reaction_component_error(
        enemy, 'absorb_elements', others=component_others)


def enemy_absorb_payment_choice(session, combat, enemy, components, *, component_others=()):
    """Spend the lowest available slot only when resistance will reduce this hit."""
    live = _saved_enemy(session, combat, str(enemy.get('id') or ''))
    if not _available(session, combat, live, component_others):
        return None
    slots = live.get('spell_slots') or {}
    choice = next(((key, level) for key, level in SLOT_LEVELS.items()
        if type(slots.get(key)) is int and slots[key] > 0), None)
    if choice is None:
        return None
    before = resolve_typed_damage_resistance(live, components)
    for component in before['components']:
        kind = component['damage_type']
        if kind not in ABSORB_ELEMENTS_DAMAGE_TYPES or component['damage_after_resistance'] <= 0:
            continue
        protected = {**live, 'conditions': [*(live.get('conditions') or []), f'{kind}_resistance']}
        after = resolve_typed_damage_resistance(protected, components)
        if after['damage'] < before['damage']:
            slot, level = choice
            return {'slot_used': slot, 'slot_level': level, 'damage_type': kind,
                'original_damage': before['damage'], 'reduced_damage': after['damage'],
                'damage_prevented': before['damage'] - after['damage']}
    return None


def pay_enemy_absorb(session, combat, enemy, payment, *, component_others=()):
    """Accept the reaction before the counterspell chain, regardless of its outcome."""
    identity = str(enemy['id'])
    live = _saved_enemy(session, combat, identity)
    slot, level = payment['slot_used'], payment['slot_level']
    slots = (live or {}).get('spell_slots') or {}
    if (not _available(session, combat, live, component_others) or SLOT_LEVELS.get(slot) != level
            or type(slots.get(slot)) is not int or slots[slot] <= 0):
        raise HTTPException(409, '原吸收元素的敌方反应或所选法术位已不可用。')
    paid = dict(live)
    consume_named_spell_slot(paid, slot)
    _persist_enemy_fields(session, enemy, {'spell_slots': paid['spell_slots']})
    state = get_turn_state(combat, identity)
    record_reaction_spell(combat, identity, state)
    save_turn_state(combat, identity, state)
    return deepcopy(payment)


def apply_enemy_absorb(session, combat, enemy, payment):
    """Use the shared duration and hit rider on the same saved enemy."""
    live = _saved_enemy(session, combat, str(enemy['id']))
    if live is None or not present_in_scene(live, session):
        raise HTTPException(409, '原吸收元素的施法者已离开战场。')
    actor = deepcopy(live)
    effect = apply_absorb_elements_state(actor, payment['damage_type'], payment['slot_level'], combat=combat)
    _persist_enemy_fields(session, enemy, {
        'class_resources': actor['class_resources'], 'conditions': actor['conditions'],
        'condition_durations': actor.get('condition_durations') or {},
        'condition_sources': actor.get('condition_sources') or {},
    })
    return effect
