"""Resolve Counterspell while a paid reaction movement is paused mid-fall."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_movement_frame_service import save_movement_frame
from services.feather_fall_service import FeatherFallError
from services.instant_counterspell_service import advance, matches, windows
from services.move_feather_fall_counterspell_service import (
    begin_nested_fall_spell, counter_prompt as project_counter_prompt, finish_window, group_feather_selection,
    nested_feather_payment_identity, require_waiting_receipt,
)
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch


KIND = 'reaction_move_feather_fall'
FLAG = 'reaction_move_feather_fall_counterspell'
counter_prompt = project_counter_prompt


def _step_stamp(frame):
    return combat_command_fingerprint({
        'source': frame['source'], 'plan': frame['plan'], 'cursor': frame['cursor'],
        'participant': frame['ready_trigger_index'], 'origin': frame['origin'],
    })


async def stage(db, *, session, combat, caster, req, pending, target):
    from services.combat_reaction_move_fall_service import require_reaction_move_fall

    event, frame = require_reaction_move_fall(combat, pending)
    owner = pending['movement_owner_id']
    window = await begin_nested_fall_spell(db, session, combat, caster, req, pending, event, target,
        parent={'parent_kind': KIND, 'movement_owner_id': owner, 'step_stamp': _step_stamp(frame)})
    frame['fall_wait'] = window.pending_spell_id
    save_movement_frame(combat, owner, frame)
    await advance(db, session, combat, window)
    return window


def _parent(combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_fall_move_service import PRIVATE
    from services.combat_reaction_move_fall_service import require_reaction_move_fall

    cast, pending = window.cast_state, window.pending_snapshot
    payload = (cast.get('origin') or {}).get('payload') or {}
    spell = window.stack[0]
    if (combat is None or window.engine != 'defense' or cast.get('parent_kind') != KIND
            or window.combat_id != str(combat.id) or pending.get('movement_owner_id') != cast.get('movement_owner_id')
            or pending.get('reactor_character_id') != window.caster_id
            or payload.get('reaction_type') != 'feather_fall' or payload.get('character_id') != window.caster_id
            or payload.get('pending_reaction_id') != pending.get('pending_reaction_id')
            or spell.caster_id != window.caster_id or spell.side != 'party' or spell.spell_name != '羽落术'
            or spell.spell_level != (cast.get('payment') or {}).get('slot_level_number')):
        return None
    try:
        event, frame = require_reaction_move_fall(combat, pending, wait_id=window.pending_spell_id)
        stamp = _step_stamp(frame)
    except (HTTPException, KeyError, ValueError):
        return None
    snapshot = cast.get('fall_snapshot') or {}
    if (event != snapshot.get('event') or frame['turn_token'] != window.turn_token
            or stamp != cast.get('step_stamp')):
        return None
    if marker := pending.get('boss_fall_group'):
        try:
            req = ReactionRequest(**payload)
            if (req.combat_id != str(combat.id) or req.pending_spell_id
                    or req.target_id not in {None, event['target_id']}
                    or snapshot.get('version') != 2 or snapshot.get('events') != pending[PRIVATE]['events']
                    or snapshot.get('fall_id') != marker['id']
                    or snapshot.get('cast_id') != f"{marker['id']}:{req.pending_reaction_id}"
                    or group_feather_selection(req, pending) != cast['payment']['target_ids']):
                return None
        except (FeatherFallError, KeyError, TypeError, ValueError):
            return None
    elif snapshot.get('version') != 1:
        return None
    return event, frame


def parent_matches(combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_reaction_move_feather_fall_service import parent_matches as enemy_parent_matches

        return enemy_parent_matches(combat, window)
    return _parent(combat, window) is not None


def owns_counter_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if not pending.get(FLAG) or pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == KIND)


async def require_origin_receipt(db, session, window, *, combat):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_reaction_move_feather_fall_service import require_origin_receipt as require_enemy_origin

        return await require_enemy_origin(db, session, combat, window)
    from api.combat.schemas import MoveRequest, ReactionRequest
    from services.combat_evasive_service import move_command_payload
    from services.combat_feather_fall_service import require_combat_feather_fall_payment
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_ready_move_continuation_service import parent_frames

    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, '原反应移动的位置或回合已改变，请刷新。')
    _, frame = parent
    cast = window.cast_state
    origin = cast['origin']
    if origin['receipt_key'] != f"reaction:{window.pending_snapshot['pending_reaction_id']}":
        raise HTTPException(409, '原反应移动的羽落术反应已改变，请刷新。')
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'])
    chain = await parent_frames(db, session, combat, cast['movement_owner_id'], frame)
    root_owner, root = chain[-1]
    source = root.get('source') or {}
    if source.get('kind') == 'maneuver':
        request = ReactionRequest(**source['request'])
        require_waiting_receipt(session, window, f'reaction:{request.pending_reaction_id}',
            root_owner, reaction_command_payload(request))
        attack = source['prompt']['pending_attack_id']
        if combat_receipt(session, f'damage:{attack}'):
            require_waiting_receipt(session, window, f'damage:{attack}', source['prompt']['source_id'],
                {'pending_attack_id': attack})
    elif root.get('kind') == 'normal':
        request = MoveRequest(**root['request'])
        if request.request_id:
            require_waiting_receipt(session, window, f'move:{request.request_id}', root_owner, move_command_payload(request))
    try:
        snapshot, saved = cast['fall_snapshot'], cast['payment']
        cast_id, selected = nested_feather_payment_identity(snapshot, saved)
        payment = require_combat_feather_fall_payment(session, combat, cast_id, window.caster_id,
            snapshot, selected, saved)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payment.get('outcome') is not None:
        raise HTTPException(409, '原羽落术费用已结算，请刷新。')


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_reaction_move_feather_fall_service import continue_enemy_cast

        return await continue_enemy_cast(db, session, combat, window)
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.combat_reaction_move_fall_service import complete_paid_reaction_move_fall
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    cast = window.cast_state
    origin = cast['origin']
    caster = await db.get(Character, window.caster_id)
    if not caster or not matches(session, combat, window) or cast.get('closing_combat'):
        snapshot, payment = cast['fall_snapshot'], cast['payment']
        window.outcome = 'cancelled'
        try:
            cast_id, selected = nested_feather_payment_identity(snapshot, payment)
            cancel_combat_feather_fall_payment(session, combat, cast_id, window.caster_id,
                snapshot, selected, payment)
        except (FeatherFallError, KeyError, TypeError) as exc:
            raise HTTPException(409, '原羽落术费用或目标已改变，请刷新。') from exc
        finish_window(db, session, combat, window)
        row = combat_receipt(session, origin['receipt_key'])
        response = {**deepcopy(row.response if row and row.response else {}),
            'action': 'reaction', 'reaction_type': 'feather_fall', 'reaction_resolved': True,
            'pending_reaction_id': window.pending_snapshot['pending_reaction_id'], 'actor_id': window.caster_id,
            'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
            'pending_damage': False, 'pending_movement': False, 'cancelled': True,
            'narration': '原反应移动的羽落术已失效，保留已支付的法术位和反应。'}
        if snapshot['version'] == 2:
            response['reaction_effect'] = {key: deepcopy(payment[key])
                for key in ('slot_level', 'slot_level_number', 'reaction_spent', 'target_ids', 'target_names')}
            response['reaction_effect'].update(outcome='cancelled', feather_fall_descents=[])
    elif window.reactor_id:
        refresh_waiting_receipts(session, window, await counter_prompt(db, session, combat, window))
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    else:
        request = ReactionRequest(**origin['payload'])

        async def resume(_session_id, _request, _db, _user_id):
            return await complete_paid_reaction_move_fall(db, session=session, combat=combat,
                caster=caster, req=request, window=window)

        operator = await character_operator(db, session, caster)
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            await finish_movement_reaction(db, session_id=str(session.id), req=request,
                user_id=operator or session.host_user_id or session.user_id, resolve_reaction=resume,
                saved_defense_owner=cast['movement_owner_id'])
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    return response, CombatUpdate(**response)
