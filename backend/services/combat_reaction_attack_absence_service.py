"""Cancel only the unsettled attack of a saved Riposte or Commander's Strike."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_banishment_service import is_banished
from services.combat_incoming_attack_service import incoming_damage_source


async def reaction_attack_absence(db, session, actor, target_id):
    target = await incoming_damage_source(db, session, target_id) if target_id else None
    return is_banished(actor), is_banished(target)


def cancelled_reaction_effect(frame=None):
    rolled = ((frame or {}).get('weapon_dice') or {}).get('attack') or {}
    result = {'cancelled': True, 'cancellation_reason': 'participant_absent',
        'resolution': 'interrupted', 'damage': 0, 'awaiting_attack': False,
        'awaiting_damage': False, 'attack_rolled': bool(rolled)}
    if rolled:
        result.update(attack={**deepcopy(rolled['attack_roll']), 'hit': False, 'cancelled': True},
            damage_roll=deepcopy(rolled['damage_roll']))
    return result


def require_saved_reaction_positions(combat, actor_id, target_id, context, absence):
    for identity, absent in zip((str(actor_id), str(target_id)), absence):
        live = (combat.entity_positions or {}).get(identity)
        saved = (context.get('positions') or {}).get(identity)
        if saved != live and not (absent and live is None):
            raise HTTPException(409, '原反应攻击的参与者位置已经改变，请刷新。')
