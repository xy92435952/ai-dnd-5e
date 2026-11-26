"""Close an obsolete post-damage save without touching a replacement spell."""
from copy import deepcopy

from services.combat_banishment_service import is_banished
from services.combat_concentration_service import finish_concentration_check, cancelled_concentration_check
from services.concentration_identity_service import saved_concentration_replaced


def cancelled_damage_concentration(character, continuation):
    return bool(damage_concentration_cancellation_reason(character, continuation))


def damage_concentration_cancellation_reason(character, continuation):
    check = continuation.get('check') or {}
    if (continuation.get('kind') != 'concentration'
            or continuation.get('source') not in {'active_attack', 'incoming_hit', 'ray_spell', 'acid_spell_damage', 'area_spell_damage', 'missile_spell_damage', 'single_spell_damage', 'ai_spell_damage', 'ai_recharge_damage', 'boss_save_damage', 'ready_spell_damage', 'ready_spell_contact', 'feather_fall_expiration'}
            or not check.get('spell_name')):
        return None
    if saved_concentration_replaced(character, check):
        return 'concentration_replaced'
    if is_banished(character) and character.concentration != check['spell_name']:
        return 'participant_absent'
    if continuation.get('source') == 'feather_fall_expiration' and character.concentration != check['spell_name']:
        return 'concentration_replaced'
    return None


def finish_saved_damage_concentration(character, continuation, save, session_id):
    """Return the saved result; absence never undoes damage or ends a new spell."""
    check = {**deepcopy(continuation['check']), 'roll_result': deepcopy(save), 'broke': not save['success']}
    reason = damage_concentration_cancellation_reason(character, continuation)
    if not reason:
        return check, finish_concentration_check(character, check, session_id)
    return check, cancelled_concentration_check(character, check, session_id, reason)
