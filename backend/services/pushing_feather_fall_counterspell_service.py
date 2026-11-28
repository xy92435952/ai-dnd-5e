"""Resume the saved weapon push after a paid Feather Fall counterspell chain."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_caster, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.instant_counterspell_service import advance, matches, windows
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt, finish_window, require_waiting_receipt,
)


KIND = 'pushing_feather_fall'
_STALE = '原推撞攻击、坠落或武器伤害回执已改变，请刷新。'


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


async def stage_enemy_pushing_fall(db, session, combat, pending, progress, target, event, *, countered_casters=()):
    from services.combat_pushing_hazard_service import require_paid_pushing_maneuver

    kind = (pending.get('attack_origin') or {}).get('kind')
    ai = kind == 'ai_attack'
    source = '_ai_pushing_hit' if ai else '_pushing_maneuver_origin'
    if kind not in {None, 'ai_attack'} or not pending.get('target_is_enemy') or not pending.get(source):
        return None, None
    owner, attack_id = str(pending['maneuver']['source_id']), pending['pending_attack_id']
    target_id = event['target_id']
    parent = {'parent_kind': KIND, 'owner_id': owner, 'attack_id': attack_id,
        'cursor': progress['cursor'], 'opening': True, 'movement_family': 'pushing'}
    if ai:
        from services.combat_ai_pushing_service import require_paid_push

        parent['ai_push_stamp'] = require_paid_push(combat, pending, owner, attack_id, target_id)
        pending['_ai_pushing_fall'] = True
    else:
        require_paid_pushing_maneuver(session, pending, str(combat.id), owner, attack_id, target_id)
    previous_effect = None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, target, event,
            pending={'active_aftermath_owner_id': owner, 'pending_attack_id': attack_id,
                'target_id': target_id, 'pending_pushing': True},
            parent={**parent, 'countered_casters': list(countered_casters)},
            allow_ally=True, declined=countered_casters)
        if window is None:
            return previous_effect, None
        effect, prompt = await open_enemy_fall_counter(db, session, combat, target, window)
        if prompt or not effect.get('counterspelled'):
            return effect, prompt
        previous_effect = effect
        countered_casters = (*countered_casters, window.caster_id)


def _enemy_parent(combat, window):
    from services.combat_fall_move_service import _matches_drop
    from services.combat_pushing_fall_service import require_enemy_pushing_fall

    cast = window.cast_state
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    owner, attack_id = cast.get('owner_id'), cast.get('attack_id')
    if (cast.get('parent_kind') != KIND or not owner or not attack_id
            or window.pending_snapshot != {'active_aftermath_owner_id': owner, 'pending_attack_id': attack_id,
                'target_id': event.get('target_id'), 'pending_pushing': True}
            or not enemy_fall_window_matches(combat, window, event, allow_ally=True)):
        return None
    if cast.get('opening') is True:
        return event, None
    try:
        frame = require_enemy_pushing_fall(combat, owner, attack_id, event, window.pending_spell_id)
    except (HTTPException, KeyError, TypeError, ValueError):
        return None
    ai = (frame['pending'].get('attack_origin') or {}).get('kind') == 'ai_attack'
    if (ai != bool(cast.get('ai_push_stamp')) or frame['pushing']['cursor'] != cast.get('cursor')
            or not _matches_drop(combat, event)):
        return None
    return event, frame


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
    if window.cast_state.get('automatic_enemy'):
        parent = _enemy_parent(combat, window)
        if parent and parent[1] is None:
            from services.combat_fall_move_service import _matches_drop

            event = parent[0]
            return ((combat.entity_positions or {}).get(event['target_id']) == event['position']
                    and _matches_drop(combat, event))
        return parent is not None
    return _parent(combat, window) is not None


def _enemy_damage_record(session, combat, window, frame):
    from services.combat_pushing_hazard_service import pushing_weapon_damage_stamp, require_paid_pushing_maneuver

    cast = window.cast_state
    owner, attack_id = cast['owner_id'], cast['attack_id']
    target_id = cast['fall_snapshot']['event']['target_id']
    record = require_waiting_receipt(session, window, f'damage:{attack_id}', owner,
        {'pending_attack_id': attack_id}, waiting='pending_pushing')
    response, progress = record.response, frame['pushing']['result']
    effect = response.get('maneuver_effect') or {}
    if (str(response.get('actor_id')) != owner or str(response.get('target_id')) != target_id
            or effect.get('name') != 'pushing' or any(effect.get(key) != progress.get(key) for key in
                ('path', 'save', 'distance_ft', 'requested_distance_ft', 'hazards', 'from', 'to'))):
        raise HTTPException(409, _STALE)
    if cast.get('ai_push_stamp'):
        from services.combat_ai_maneuver_turn_service import require_paid_push_result
        from services.combat_ai_pushing_service import require_paid_push

        if cast['ai_push_stamp'] != require_paid_push(combat, frame['pending'], owner, attack_id, target_id):
            raise HTTPException(409, _STALE)
        require_paid_push_result(session, combat, owner, attack_id)
    else:
        require_paid_pushing_maneuver(session, frame['pending'], window.combat_id, owner, attack_id, target_id)
    return record, pushing_weapon_damage_stamp(response)


def bind_enemy_pushing_fall_damage(session, combat, prompt):
    from services.combat_active_aftermath_service import FRAME
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    if not (prompt or {}).get('pushing_feather_fall_counterspell'):
        return
    window = windows(session).get(prompt['instant_spell_id'])
    if window is None or not window.cast_state.get('automatic_enemy'):
        return
    parent = _enemy_parent(combat, window)
    if not parent or parent[1] is None:
        raise HTTPException(409, _STALE)
    _, frame = parent
    _, digest = _enemy_damage_record(session, combat, window, frame)
    saved = frame['pushing'].setdefault('enemy_fall_damage_stamp', digest)
    if saved != digest:
        raise HTTPException(409, _STALE)
    owner = window.cast_state['owner_id']
    state = get_turn_state(combat, owner)
    state[FRAME] = frame
    save_turn_state(combat, owner, state)


def require_origin_receipt(session, window, *, combat):
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.feather_fall_service import FeatherFallError

    if window.cast_state.get('automatic_enemy'):
        parent = _enemy_parent(combat, window)
        if not parent or parent[1] is None:
            raise HTTPException(409, _STALE)
        _, frame = parent
        _, digest = _enemy_damage_record(session, combat, window, frame)
        if window.cast_state.get('ai_push_stamp'):
            from services.combat_ai_maneuver_turn_service import require_ai_push_window

            require_ai_push_window(session, combat, window)
        if frame['pushing'].get('enemy_fall_damage_stamp') != digest:
            raise HTTPException(409, _STALE)
        require_enemy_fall_payment(session, combat, window)
        return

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
    if cast.get('automatic_enemy'):
        effect = finish_enemy_fall_spell(db, session, combat, window, None)
    else:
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
    if cast.get('automatic_enemy'):
        closed.update(reaction_effect=effect, combat_over=bool(cast.get('closing_combat')))
    damage_key = f'damage:{attack_id}'
    damage = combat_receipt(session, damage_key)
    payload = {'pending_attack_id': attack_id}
    if (damage and damage.response and damage.combat_id == window.combat_id and damage.actor_character_id == owner
            and damage.fingerprint == combat_command_fingerprint(payload)
            and (damage.response.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id):
        ai = bool(cast.get('ai_push_stamp') and (frame.get('pending') or {}).get('_ai_pushing_fall'))
        if ai:
            closed['ai_turn_resumable'] = not closed.get('combat_over')
        updated = {**damage.response, **closed, 'turn_state': public_state(combat, owner)}
        remember_combat_response(session, key=damage_key, combat_id=window.combat_id, actor_id=owner,
            payload=payload, response=updated)
        if ai:
            from services.combat_ai_maneuver_turn_service import sync_pushing_turn

            sync_pushing_turn(session, combat, frame['pending'], updated, closed=bool(closed.get('combat_over')))
    origin_key = (cast.get('origin') or {}).get('receipt_key')
    previous = combat_receipt(session, origin_key) if origin_key else None
    result = {**(deepcopy(previous.response) if previous and previous.response else {}), **closed}
    result.update(action='reaction', reaction_type='feather_fall', reaction_resolved=True,
        pending_reaction_id=window.pending_snapshot.get('pending_reaction_id'), actor_id=window.caster_id,
        turn_state=public_state(combat, window.caster_id),
        narration='原推离羽落术已失效，保留已支付的反应和法术位。')
    return result


async def _continue_enemy(db, session, combat, window):
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_pushing_fall_service import finish_enemy_pushing_fall

    if window.outcome == 'cancelled' or window.cast_state.get('closing_combat') or not matches(session, combat, window):
        return _cancel(db, session, combat, window)
    event, frame = _enemy_parent(combat, window)
    target = await load_movement_actor(db, session, event['target_id'])
    caster = enemy_fall_caster(session, window)
    if not isinstance(target, dict) or caster is None:
        return _cancel(db, session, combat, window)
    prompt = await counter_prompt(db, session, combat, window) if window.reactor_id else None
    effect = None if prompt else finish_enemy_fall_spell(db, session, combat, window, target)
    return await finish_enemy_pushing_fall(db, session, combat, window, event, frame,
        caster=caster, effect=effect, prompt=prompt)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        response = await _continue_enemy(db, session, combat, window)
        return response, CombatUpdate(**response)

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
