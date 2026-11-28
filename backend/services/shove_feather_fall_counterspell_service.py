"""Continue a paid Feather Fall against the original shove command."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_receipt, remember_combat_response
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_caster, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.instant_counterspell_service import advance, matches
from services.move_feather_fall_counterspell_service import (
    begin_paid_window, counter_prompt, finish_window, require_waiting_receipt,
)


KIND = 'shove_feather_fall'


async def stage_shove_fall_counter(db, *, session, combat, caster, req, pending, payment, snapshot):
    from services.combat_shove_fall_service import require_shove_fall, set_shove_fall_wait

    owner = pending['shove_fall_owner_id']
    _, frame = require_shove_fall(combat, str(caster.id), req, pending)
    window = begin_paid_window(session, combat, caster, req, pending, payment, snapshot, parent={
        'parent_kind': KIND, 'owner_id': owner, 'shove_request_id': frame['request']['request_id']})
    set_shove_fall_wait(combat, owner, frame, window.pending_spell_id)
    await advance(db, session, combat, window)
    return window


async def stage_enemy_shove_fall(db, session, combat, target, frame, *, countered_casters=()):
    from services.combat_shove_fall_service import OWNER, set_shove_fall_wait

    owner, target_id = frame['owner_id'], frame['target_id']
    last_effect = None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, target, frame['event'],
            pending={OWNER: owner, 'target_id': target_id},
            parent={'parent_kind': KIND, 'owner_id': owner, 'shove_request_id': frame['request']['request_id'],
                'countered_casters': list(countered_casters)},
            allow_ally=True, declined=countered_casters)
        if window is None:
            return last_effect, None
        frame['countered_casters'] = list(countered_casters)
        set_shove_fall_wait(combat, owner, frame, window.pending_spell_id)
        effect, prompt = await open_enemy_fall_counter(db, session, combat, target, window)
        if prompt or effect['outcome'] != 'countered':
            return effect, prompt
        last_effect = effect
        countered_casters = (*countered_casters, window.caster_id)


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_shove_fall_service import require_shove_fall

    cast, pending = window.cast_state, window.pending_snapshot
    if cast.get('automatic_enemy'):
        from services.combat_shove_fall_service import OWNER, require_enemy_shove_fall_frame

        try:
            frame = require_enemy_shove_fall_frame(combat, cast['owner_id'], window.pending_spell_id)
            event = frame['event']
            if (cast.get('parent_kind') == KIND and frame['request']['request_id'] == cast.get('shove_request_id')
                    and cast.get('countered_casters', []) == frame.get('countered_casters', [])
                    and pending == {OWNER: frame['owner_id'], 'target_id': frame['target_id']}
                    and enemy_fall_window_matches(combat, window, event, allow_ally=True)):
                return event, frame
        except (HTTPException, KeyError, TypeError, ValueError):
            pass
        return None
    payload = (cast.get('origin') or {}).get('payload') or {}
    spell = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or pending.get('shove_fall_owner_id') != cast.get('owner_id')
            or payload.get('reaction_type') != 'feather_fall' or payload.get('character_id') != window.caster_id
            or spell.caster_id != window.caster_id or spell.side != 'party' or spell.spell_name != '羽落术'
            or spell.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        event, frame = require_shove_fall(combat, window.caster_id, ReactionRequest(**payload), pending,
            wait_id=window.pending_spell_id)
    except (HTTPException, ValueError, KeyError):
        return None
    if (event != (cast.get('fall_snapshot') or {}).get('event') or frame['turn_token'] != window.turn_token
            or frame['request']['request_id'] != cast.get('shove_request_id')):
        return None
    return event, frame


def parent_matches(combat, window):
    return _parent(combat, window) is not None


def require_origin_receipt(session, window, *, combat):
    from api.combat.schemas import GrappleShoveRequest
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.combat_turn_command_service import turn_command_key, turn_command_payload
    from services.feather_fall_service import FeatherFallError

    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原推撞位置或回合已变化，请刷新。')
    event, frame = parent
    cast = window.cast_state
    request = GrappleShoveRequest(**frame['request'])
    receipt = require_waiting_receipt(session, window, turn_command_key(request), frame['owner_id'],
        turn_command_payload(request, 'grapple_shove'), waiting='pending_damage')
    if cast.get('automatic_enemy'):
        if window.caster_id != event['target_id']:
            from services.combat_shove_fall_service import shove_contest_stamp

            prompt = receipt.response.get('reaction_prompt') or {}
            if (frame.get('contest_stamp') != shove_contest_stamp(receipt.response)
                    or not prompt.get('shove_feather_fall_counterspell')
                    or prompt.get('pending_reaction_id') != window.reaction_id
                    or prompt.get('reactor_character_id') != window.reactor_id):
                raise HTTPException(409, '原推撞检定或反制回执已改变，请刷新。')
        require_enemy_fall_payment(session, combat, window)
        return
    origin = cast['origin']
    if origin['receipt_key'] != f"reaction:{window.pending_snapshot['pending_reaction_id']}":
        raise HTTPException(409, '原推撞羽落术反应已变化，请刷新。')
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'],
        waiting='pending_damage')
    try:
        saved = require_combat_feather_fall_payment(session, combat, event['id'], window.caster_id,
            cast['fall_snapshot'], [event['target_id']], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if saved['outcome'] is not None:
        raise HTTPException(409, '原羽落术费用已结算，请刷新。')


async def require_waiting_shove_replay(db, session, req, replay):
    from models import CombatState
    from services.instant_counterspell_service import windows

    if req.action_type != 'shove' or req.shove_type != 'push':
        return
    prompt = replay.get('reaction_prompt') or {}
    pending = [window for window in windows(session).values()
        if window.cast_state.get('parent_kind') == KIND and window.combat_id == req.combat_id
        and window.cast_state.get('shove_request_id') == req.request_id]
    if not pending and not prompt.get('shove_feather_fall_counterspell'):
        return
    combat = await db.get(CombatState, req.combat_id)
    if (not combat or len(pending) != 1 or not prompt.get('shove_feather_fall_counterspell')
            or pending[0].pending_spell_id != prompt.get('instant_spell_id')):
        raise HTTPException(409, '原推撞羽落反制已改变，请刷新。')
    require_origin_receipt(session, pending[0], combat=combat)


def _cancel(db, session, combat, window):
    from api.combat.schemas import GrappleShoveRequest
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_shove_fall_service import FRAME, shove_fall_receipt
    from services.combat_turn_command_service import turn_command_key, turn_command_payload
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    cast = window.cast_state
    snapshot = cast['fall_snapshot']
    event = snapshot['event']
    window.outcome = 'cancelled'
    automatic = cast.get('automatic_enemy')
    effect = None
    if automatic:
        effect = finish_enemy_fall_spell(db, session, combat, window, None)
    else:
        cancel_combat_feather_fall_payment(session, combat, event['id'], window.caster_id, snapshot,
            [event['target_id']], cast['payment'])
        finish_window(db, session, combat, window)
    flags = {'reaction_prompt': None, 'pending_damage': False, 'pending_counterspell': False, 'pending_movement': False,
        'pending_save': False, 'pending_concentration': False, 'pending_defense': False, 'cancelled': True}
    if automatic:
        flags.update(combat_over=bool(cast.get('closing_combat')), reaction_effect=effect)
    owner = cast['owner_id']
    state = get_turn_state(combat, owner)
    frame = state.get(FRAME) or {}
    if (frame.get('wait_id') == window.pending_spell_id and frame.get('combat_id') == window.combat_id
            and (frame.get('request') or {}).get('request_id') == cast['shove_request_id']):
        state.pop(FRAME, None)
        save_turn_state(combat, owner, state)
        try:
            original = shove_fall_receipt(session, combat, frame)
        except HTTPException:
            original = None
        if original and (original.response.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id:
            req = GrappleShoveRequest(**frame['request'])
            remember_combat_response(session, key=turn_command_key(req), combat_id=window.combat_id, actor_id=owner,
                payload=turn_command_payload(req, 'grapple_shove'), response={**original.response, **flags})
    origin_key = (cast.get('origin') or {}).get('receipt_key')
    saved = combat_receipt(session, origin_key) if origin_key else None
    return {**(deepcopy(saved.response) if saved and saved.response else {}), **flags,
        'action': 'reaction', 'reaction_type': 'feather_fall', 'reaction_resolved': True,
        'pending_reaction_id': window.pending_snapshot.get('pending_reaction_id'), 'actor_id': window.caster_id,
        'target_id': event['target_id'],
        'narration': '原推撞羽落术已失效，保留已支付的反应和法术位。'}


async def _continue_enemy(db, session, combat, window):
    from services.combat_shove_fall_service import _target, finish_enemy_shove_fall, shove_fall_receipt

    if window.outcome == 'cancelled' or window.cast_state.get('closing_combat') or not matches(session, combat, window):
        return _cancel(db, session, combat, window)
    event, frame = _parent(combat, window)
    target = await _target(db, session, event)
    caster = enemy_fall_caster(session, window)
    if not isinstance(target, dict) or caster is None:
        return _cancel(db, session, combat, window)
    root = deepcopy(shove_fall_receipt(session, combat, frame).response)
    prompt = await counter_prompt(db, session, combat, window) if window.reactor_id else None
    effect = None if prompt else finish_enemy_fall_spell(db, session, combat, window, target)
    backup_effect = None
    if effect and effect['outcome'] == 'countered':
        countered_casters = (*window.cast_state.get('countered_casters', ()), window.caster_id)
        backup_effect, prompt = await stage_enemy_shove_fall(
            db, session, combat, target, frame, countered_casters=countered_casters)
    return await finish_enemy_shove_fall(db, session, combat, frame, root, target=target, caster=caster,
        effect=effect, backup_effect=backup_effect, prompt=prompt, choices=window.choices)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        response = await _continue_enemy(db, session, combat, window)
        return response, CombatUpdate(**response)

    from api.combat.schemas import ReactionRequest
    from services.combat_shove_fall_service import complete_paid_shove_fall, refresh_waiting_shove_fall

    origin = window.cast_state['origin']
    caster = await db.get(Character, window.caster_id)
    if not caster or not matches(session, combat, window) or window.cast_state.get('closing_combat'):
        response = _cancel(db, session, combat, window)
    elif window.reactor_id:
        _, response = await refresh_waiting_shove_fall(db, session, combat, caster,
            ReactionRequest(**origin['payload']), window, await counter_prompt(db, session, combat, window))
    else:
        _, response = await complete_paid_shove_fall(db, session, combat, caster,
            ReactionRequest(**origin['payload']), window)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
