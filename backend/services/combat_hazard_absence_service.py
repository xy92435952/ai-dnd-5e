"""Finish a saved environmental injury without reviving an absent token."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_banishment_service import is_banished

SOURCES = {'ordinary_move', 'reaction_move', 'reaction_move_fall', 'pushing', 'linked_pushing_fall', 'shove_fall', 'area_push', 'area_push_fall', 'turn_start', 'arcane_charge', 'banishment_return', 'ai_recharge_fall', 'boss_fall_damage'}


def hazard_position_matches(combat, character, continuation):
    live = (combat.entity_positions or {}).get(str(character.id))
    return live == continuation['position'] or (live is None and is_banished(character))


def clear_absent_hazard_position(combat, character, *, session=None):
    """Called only after the original standalone hazard position was validated."""
    if is_banished(character) and str(character.id) in (combat.entity_positions or {}):
        from sqlalchemy.orm.attributes import flag_modified
        positions = dict(combat.entity_positions)
        positions.pop(str(character.id))
        from services.mending_contact_events_service import forget_displaced_contacts
        forget_displaced_contacts(session, combat.entity_positions, positions)
        combat.entity_positions = positions
        flag_modified(combat, 'entity_positions')


def cancelled_hazard_stage(character, continuation):
    if continuation.get('source') not in SOURCES:
        return None
    from services.concentration_identity_service import saved_concentration_replaced
    if (continuation.get('hazard_concentration') and continuation.get('completed_hazard')
            and saved_concentration_replaced(character, continuation.get('check') or {})):
        return 'concentration'
    if not is_banished(character):
        return None
    if continuation.get('kind') == 'hazard_save' and not continuation.get('completed_hazard'):
        return 'hazard'
    if (continuation.get('hazard_concentration') and continuation.get('completed_hazard')
            and character.concentration != (continuation.get('check') or {}).get('spell_name')):
        return 'concentration'
    return None


async def cancel_absent_hazard_choice(db, *, session, combat, character, req, pending):
    continuation = pending['continuation']
    stage = cancelled_hazard_stage(character, continuation)
    if not stage:
        return None
    if req.target_id not in {None, str(character.id)} or req.pending_spell_id or not hazard_position_matches(combat, character, continuation):
        raise HTTPException(409, '原环境豁免的目标或位置已经改变，请刷新。')
    from services.indomitable_service import validate_reroll_die
    save = deepcopy(pending['save_result'])
    if req.reaction_type == 'indomitable':
        validate_reroll_die(save, req.indomitable_die)
    from services.combat_temporary_hp_service import build_character_target_state
    target = build_character_target_state(character)
    if stage == 'hazard':
        result = {**deepcopy(continuation['hazard']), 'applied': False, 'cancelled': True,
            'cancellation_reason': 'participant_absent', 'target_id': str(character.id),
            'target_name': character.name, 'target_type': 'character',
            'hp_before': character.hp_current, 'hp_after': character.hp_current,
            'damage': 0, 'damage_after_save': 0, 'final_damage': 0, 'saving_throw': save,
            'conditions': list(character.conditions or []), 'target_state': target}
    else:
        result = deepcopy(continuation['completed_hazard'])
        result.update(concentration_choice_cancelled=True, target_state=target)
        result['concentration_check'] = {'cancelled': True, 'reason': 'concentration_ended',
            'spell_name': continuation['check']['spell_name'], 'original_save': save}
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    state = get_turn_state(combat, character.id)
    state.pop('pending_indomitable', None)
    save_turn_state(combat, character.id, state)
    from services.combat_hazard_decision_service import resume_hazard_save
    # Each family still validates its original participant, turn, position and
    # paid parent before persisting the completed decision atomically.
    return await resume_hazard_save(db, session=session, combat=combat, character=character, req=req,
        continuation={**deepcopy(continuation), 'completed_hazard': result}, save=save)
