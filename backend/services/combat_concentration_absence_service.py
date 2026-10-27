"""Close an obsolete post-damage save without touching a replacement spell."""
from copy import deepcopy

from models import GameLog
from services.combat_banishment_service import is_banished
from services.combat_concentration_service import finish_concentration_check


def cancelled_damage_concentration(character, continuation):
    return bool(
        continuation.get('kind') == 'concentration'
        and continuation.get('source') in {'active_attack', 'incoming_hit', 'ray_spell'}
        and is_banished(character)
        and (continuation.get('check') or {}).get('spell_name')
        and character.concentration != continuation['check']['spell_name']
    )


def finish_saved_damage_concentration(character, continuation, save, session_id):
    """Return the saved result; absence never undoes damage or ends a new spell."""
    check = {**deepcopy(continuation['check']), 'roll_result': deepcopy(save), 'broke': not save['success']}
    if not cancelled_damage_concentration(character, continuation):
        return check, finish_concentration_check(character, check, session_id)
    check.update(broke=False, cancelled=True, cancellation_reason='participant_absent')
    log = GameLog(session_id=session_id, role='system', log_type='dice',
        content=f"{character.name} 已离场且【{check['spell_name']}】专注已结束。关闭旧豁免，保留已结算伤害，不消耗不屈。",
        dice_result={**deepcopy(save), 'type': 'concentration', 'dc': check['dc'],
            'spell_name': check['spell_name'], 'broke': False, 'cancelled': True,
            'cancellation_reason': 'participant_absent'})
    return check, log
