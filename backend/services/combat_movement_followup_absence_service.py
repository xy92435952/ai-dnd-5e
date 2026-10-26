"""Cancel only the uncommitted part of a saved movement attack follow-up."""
from copy import deepcopy
from services.combat_movement_frame_service import movement_frame, save_movement_frame


def primary_cancelled(combat, pending, actor_id):
    origin = pending.get('attack_origin') or {}
    parent = movement_frame(combat, origin.get('movement_owner_id'), origin.get('movement_depth', 0)) or {}
    entries = (parent.get('ready_actions', []) if parent.get('phase') == 'ready'
        else [entry.get('result') or {} for entry in parent.get('opportunities', [])])
    return any(str(entry.get('actor_id')) == str(actor_id)
        and str(entry.get('target_id')) == str(pending.get('target_id')) and entry.get('cancelled') for entry in entries)


async def followup_absent(db, session, combat, pending, actor_id, *participants):
    if primary_cancelled(combat, pending, actor_id):
        return True
    from services.combat_banishment_service import is_banished
    from services.combat_incoming_attack_service import incoming_damage_source
    for identity in participants:
        if is_banished(await incoming_damage_source(db, session, identity)):
            return True
    return False


def cancelled_effect(name):
    return {'name': name, 'cancelled': True, 'cancellation_reason': 'participant_absent',
        'narration': '参与者已离场或原攻击已取消，结束未结算的战技后续；保留已结算伤害和已付成本。'}


def attach_cancelled_followup(combat, pending, actor_id, effect):
    origin = pending['attack_origin']
    parent = movement_frame(combat, origin['movement_owner_id'], origin['movement_depth'])
    if parent is None:
        return
    entries = (parent.get('ready_actions', []) if parent.get('phase') == 'ready'
        else [entry.get('result') or {} for entry in parent.get('opportunities', [])])
    for entry in entries:
        if str(entry.get('actor_id')) == str(actor_id) and str(entry.get('target_id')) == str(pending['target_id']):
            entry['maneuver_effect'] = deepcopy(effect)
    save_movement_frame(combat, origin['movement_owner_id'], parent)
