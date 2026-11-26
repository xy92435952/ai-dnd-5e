"""Resume the saved weapon push after a paid Feather Fall counterspell chain."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.instant_counterspell_service import advance, matches
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, finish_window, require_waiting_receipt,
)


KIND = 'pushing_feather_fall'


async def stage_pushing_fall_counter(db, *, session, combat, caster, req, pending, payment, snapshot):
    from services.combat_pushing_fall_service import require_pushing_fall, set_pushing_fall_wait

    owner = pending['active_aftermath_owner_id']
    _, frame = require_pushing_fall(combat, str(caster.id), req, pending)
    window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot, parent={
        'parent_kind': KIND, 'owner_id': owner, 'attack_id': pending['pending_attack_id'],
        'cursor': frame['pushing']['cursor']})
    set_pushing_fall_wait(combat, owner, frame, window.pending_spell_id)
    await advance(db, session, combat, window)
    return window


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_pushing_fall_service import require_pushing_fall

    cast = window.cast_state
    pending = window.pending_snapshot
    payload = (cast.get('origin') or {}).get('payload') or {}
    stack = window.stack[0]
    if (not combat or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or payload.get('reaction_type') != 'feather_fall'
            or payload.get('character_id') != window.caster_id
            or pending.get('active_aftermath_owner_id') != cast.get('owner_id')
            or pending.get('pending_attack_id') != cast.get('attack_id')
            or stack.caster_id != window.caster_id or stack.side != 'party' or stack.spell_name != '羽落术'
            or stack.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        event, frame = require_pushing_fall(combat, window.caster_id, ReactionRequest(**payload), pending,
            wait_id=window.pending_spell_id)
    except (HTTPException, ValueError, KeyError):
        return None
    if (event != (cast.get('fall_snapshot') or {}).get('event') or frame['pushing']['cursor'] != cast.get('cursor')
            or frame['turn_token'] != window.turn_token):
        return None
    return event


def parent_matches(combat, window):
    return _parent(combat, window) is not None


def require_origin_receipt(session, window, *, combat):
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.feather_fall_service import FeatherFallError

    event = _parent(combat, window)
    if event is None:
        raise HTTPException(409, '原推离、坠落高度或回合已改变，请刷新。')
    cast = window.cast_state
    origin, attack_id = cast['origin'], cast['attack_id']
    if origin['receipt_key'] != f"reaction:{window.pending_snapshot['pending_reaction_id']}":
        raise HTTPException(409, '原推离羽落术反应身份已改变，请刷新。')
    require_waiting_receipt(session, window, f'damage:{attack_id}', cast['owner_id'],
        {'pending_attack_id': attack_id}, waiting='pending_pushing')
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'],
        waiting='pending_pushing')
    try:
        payment = require_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            cast['fall_snapshot'], [event['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment['outcome'] is not None:
        raise HTTPException(409, '原羽落术费用已经结算，请刷新。')


def _cancel(db, session, combat, window):
    from services.combat_active_aftermath_service import FRAME, public_state
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    cast = window.cast_state
    snapshot = cast['fall_snapshot']
    event = snapshot['event']
    window.outcome = 'cancelled'
    cancel_combat_feather_fall_payment(session, combat, event['id'], window.caster_id, snapshot,
        [event['target_id']], cast['payment'])
    finish_window(db, session, combat, window)
    owner, attack_id = cast['owner_id'], cast['attack_id']
    state = get_turn_state(combat, owner)
    frame = state.get(FRAME) or {}
    wait = (frame.get('pushing') or {}).get('fall_wait') or {}
    if ((frame.get('pending') or {}).get('pending_attack_id') == attack_id
            and wait.get('reaction_id') == window.pending_spell_id):
        state.pop(FRAME, None)
        if (state.get('pending_attack') or {}).get('pending_attack_id') == attack_id:
            state.pop('pending_attack')
        save_turn_state(combat, owner, state)
    closed = {'reaction_prompt': None, 'pending_counterspell': False, 'pending_pushing': False,
              'pending_movement': False, 'pending_defense': False, 'pending_damage': False,
              'pending_save': False, 'combat': None, 'cancelled': True}
    damage_key = f'damage:{attack_id}'
    damage = combat_receipt(session, damage_key)
    payload = {'pending_attack_id': attack_id}
    if (damage and damage.response and damage.combat_id == window.combat_id and damage.actor_character_id == owner
            and damage.fingerprint == combat_command_fingerprint(payload)
            and (damage.response.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id):
        remember_combat_response(session, key=damage_key, combat_id=window.combat_id, actor_id=owner,
            payload=payload, response={**damage.response, **closed, 'turn_state': public_state(combat, owner)})
    previous = combat_receipt(session, cast['origin']['receipt_key'])
    result = {**(deepcopy(previous.response) if previous and previous.response else {}), **closed}
    result.update(action='reaction', reaction_type='feather_fall', reaction_resolved=True,
        pending_reaction_id=window.pending_snapshot['pending_reaction_id'], actor_id=window.caster_id,
        turn_state=public_state(combat, window.caster_id),
        narration='原推离羽落术已失效，保留已支付的反应和法术位。')
    return result


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_pushing_fall_service import complete_paid_pushing_fall, refresh_waiting_pushing_fall

    origin = window.cast_state['origin']
    caster = await db.get(Character, window.caster_id)
    if not caster or not matches(session, combat, window) or window.cast_state.get('closing_combat'):
        response = _cancel(db, session, combat, window)
    elif window.reactor_id:
        _, response = await refresh_waiting_pushing_fall(db, session, combat, caster,
            ReactionRequest(**origin['payload']), window)
    else:
        _, response = await complete_paid_pushing_fall(db, session, combat, caster,
            ReactionRequest(**origin['payload']), window)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
