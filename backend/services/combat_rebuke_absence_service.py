"""Close obsolete Rebuke windows and keep their paid event receipts aligned."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_receipt, combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def rebuke_trigger_absent(db, session, character, pending):
    """An after-damage trigger has paid HP, but has not started Rebuke."""
    if pending.get('resolution_stage') != 'after_damage' or pending.get('trigger') != 'incoming_attack':
        return False
    from services.combat_incoming_attack_service import incoming_damage_source
    source = await incoming_damage_source(db, session, pending.get('attacker_id'))
    return is_banished(character) or is_banished(source)


async def rebuke_save_absent(db, session, event):
    if event.get('kind') != 'reaction_spell_save' or event.get('settled'):
        return False
    participants = [await db.get(Character, event.get(key)) for key in ('caster_id', 'target_id')
        if event.get(key)]
    if len(participants) != 2 or any(actor is None or str(actor.session_id) != str(session.id) for actor in participants):
        return False
    return any(is_banished(actor) for actor in participants)


def require_rebuke_damage_binding(session, combat, character, pending):
    event = pending.get('active_rebuke_event') or pending.get('ray_rebuke_event') or {}
    record = combat_receipt(session, event.get('key', ''))
    if (event.get('kind') != 'reaction_spell_save' or event.get('settled')
            or event.get('target_id') != str(character.id)
            or event.get('caster_id') != pending.get('attacker_id')
            or event.get('turn_token') != turn_token(combat)
            or event.get('key') != f"reaction:{event.get('pending_reaction_id')}"
            or record is None or record.combat_id != str(combat.id)
            or record.actor_character_id != event.get('caster_id')
            or record.fingerprint != combat_command_fingerprint(event.get('payload') or {})):
        raise HTTPException(409, '原地狱斥责的伤害或施法回执已经变化，请刷新。')


async def cancel_absent_rebuke_save(db, *, session, combat, character, req, pending, key):
    event = pending.get('continuation') or {}
    if not await rebuke_save_absent(db, session, event):
        return None
    record = combat_receipt(session, event.get('key', ''))
    if (pending.get('pending_reaction_id') != req.pending_reaction_id
            or req.combat_id != str(combat.id) or event.get('turn_token') != turn_token(combat)
            or event.get('target_id') != str(character.id)
            or req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or event.get('key') != f"reaction:{event.get('pending_reaction_id')}"
            or record is None or record.combat_id != str(combat.id)
            or record.actor_character_id != event.get('caster_id')
            or record.fingerprint != combat_command_fingerprint(event.get('payload') or {})):
        raise HTTPException(409, '原地狱斥责的豁免或施法回执已经变化，请刷新。')
    if req.reaction_type == 'indomitable':
        from services.indomitable_service import validate_reroll_die
        validate_reroll_die(pending['save_result'], req.indomitable_die)
    event = deepcopy(event)
    if key == 'pending_indomitable':
        event['save'] = deepcopy(pending['save_result'])
    event.update(cancelled=True, awaiting_damage=False, settled={'damage': 0})
    state = get_turn_state(combat, character.id)
    state.pop(key, None)
    save_turn_state(combat, character.id, state)
    from services.combat_reaction_spell_save_service import _caster_response, _finish_choice
    response = await _caster_response(db, session, combat, event)
    refresh_rebuke_save_receipts(session, combat, character, event, response)
    return await _finish_choice(db, session, combat, character, req, event, response)


def refresh_rebuke_save_receipts(session, combat, character, event, response):
    """Save-choice receipts carry the exact next save/defense and its cast key.

    Use that persisted binding, not matching dice or target names. This also
    handles saves created before cancellation support existed, preserving each
    receipt's fingerprint and already-spent inspiration/Indomitable.
    """
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.combat_temporary_hp_service import build_character_target_state
    state = read_gameplay_state(session)
    changed = False
    for key, record in state.adjudication.combat_commands.items():
        old = record.response
        if (key == event['key'] or not old or record.combat_id != str(combat.id)
                or record.actor_character_id != str(character.id)):
            continue
        effect = old.get('reaction_effect') or {}
        # A parent attack may expose this same next save. Keep its own attack
        # result; only an earlier Rebuke save choice owns this effect payload.
        if effect.get('reaction_type') != 'hellish_rebuke' or not (
                effect.get('awaiting_save') or effect.get('awaiting_damage') or old.get('pending_save')):
            continue
        prompt = old.get('reaction_prompt') or {}
        saved = prompt.get('continuation') or prompt.get('active_rebuke_event') or prompt.get('ray_rebuke_event') or {}
        if saved.get('kind') == 'concentration':
            saved = (saved.get('pending_hit') or {}).get('reaction_spell_origin') or {}
        if saved.get('kind') != 'reaction_spell_save' or any(
                saved.get(field) != event.get(field) for field in ('key', 'caster_id', 'target_id', 'turn_token')):
            continue
        record.response = {**deepcopy(old), 'pending_save': bool(response.get('pending_save')),
            'reaction_prompt': deepcopy(response.get('reaction_prompt')),
            'reaction_effect': deepcopy(response['reaction_effect']), 'dice_result': deepcopy(response['dice_result']),
            'narration': response['narration'], 'target_state': deepcopy(response['target_state']),
            'actor_state': build_character_target_state(character), 'class_resources': dict(character.class_resources or {}),
            'remaining_slots': dict(character.spell_slots or {}), 'turn_state': get_turn_state(combat, character.id),
            'dice_roll': None if event.get('cancelled') else deepcopy(old.get('dice_roll'))}
        changed = True
    if changed:
        write_gameplay_state(session, state)
