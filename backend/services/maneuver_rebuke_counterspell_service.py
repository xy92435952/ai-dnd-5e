"""Keep settled maneuver attacks and their command identity while Rebuke waits."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services import riposte_defense_counterspell_service as riposte
from services import commanders_defense_counterspell_service as commanders


def supports(incoming, combat):
    return (riposte.supports(incoming, combat, stage='after_damage')
        or commanders.supports(incoming, combat, stage='after_damage'))


def receipt_identity(record):
    if not record or not record.response:
        return None
    root=record.response
    effect=root.get('reaction_effect') or {}
    fields=('attack','attack_roll','damage','total_damage','raw_damage','damage_rolls',
        'hit','is_crit','target_id','maneuver','superiority_roll','weapon_roll')
    return {'combat_id':record.combat_id,'actor_id':record.actor_character_id,'fingerprint':record.fingerprint,
        'root':{key:deepcopy(root[key]) for key in (*fields,'dice_roll') if key in root},
        'effect':{key:deepcopy(effect[key]) for key in fields if key in effect}}


def capture_parent(session, combat, incoming, payload):
    is_riposte=riposte.supports(incoming, combat, stage='after_damage')
    adapter=riposte if is_riposte else commanders
    parent=adapter.capture_parent(combat,incoming,payload)
    frame=parent['parent_frame']
    if frame.get('combat_id')!=str(combat.id) or frame.get('turn_token')!=turn_token(combat):
        raise HTTPException(409,'原战技攻击所属战斗或回合已改变，请刷新。')
    key=incoming['riposte_origin']['key'] if is_riposte else frame['reaction_key']
    keys=[key,frame['origin']['key']] if is_riposte else [key]
    if not is_riposte and frame.get('maneuver_origin'):
        keys.append(frame['maneuver_origin']['key'])
    receipts={key:receipt_identity(combat_receipt(session,key)) for key in keys}
    if any(not value or value['combat_id']!=str(combat.id) for value in receipts.values()):
        raise HTTPException(409,'原战技攻击回执已改变，请刷新。')
    if receipts[key]['actor_id']!=incoming['attacker_id']:
        raise HTTPException(409,'原战技攻击者已改变，请刷新。')
    return {**parent,'parent_kind':'riposte_rebuke' if is_riposte else 'commanders_rebuke','maneuver_receipts':receipts}


def receipt_matches(session, window):
    return all(receipt_identity(combat_receipt(session,key))==value
        for key,value in window.cast_state['maneuver_receipts'].items())
