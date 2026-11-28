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
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit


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
    if window.cast_state.get('confusion_fall'):
        from services.enemy_confusion_feather_fall_service import enemy_confusion_fall_parent

        return enemy_confusion_fall_parent(combat, window) is not None
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_reaction_move_feather_fall_service import parent_matches as enemy_parent_matches

        return enemy_parent_matches(combat, window)
    return _parent(combat, window) is not None


async def require_confusion_fall_replay(db, session, combat_id, response):
    from models import CombatState

    moved = (response.get('confusion_turn') or {}).get('movement') or {}
    replay_prompt = response.get('reaction_prompt') or {}
    if not moved.get('steps') or not replay_prompt.get(FLAG):
        return
    window = windows(session).get(replay_prompt.get('instant_spell_id'))
    combat = await db.get(CombatState, combat_id)
    if combat is None or window is None:
        raise HTTPException(409, '原混乱术坠落反制等待已改变，请刷新。')
    await require_origin_receipt(db, session, window, combat=combat)


def owns_counter_request(session, state, req):
    pending = state.get('pending_spell_reaction') or {}
    if not pending.get(FLAG) or pending.get('pending_reaction_id') != req.pending_reaction_id:
        return False
    window = windows(session).get(pending.get('instant_spell_id'))
    return bool(window and window.cast_state.get('parent_kind') == KIND)


async def require_origin_receipt(db, session, window, *, combat):
    if window.cast_state.get('confusion_fall'):
        from services.enemy_confusion_feather_fall_service import require_enemy_confusion_fall_origin

        return require_enemy_confusion_fall_origin(session, combat, window)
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
    from services.combat_confusion_contact_service import require_confusion_turn_receipt
    from services.combat_confusion_opportunity_service import KIND as CONFUSION_MOVEMENT

    chain = await parent_frames(db, session, combat, cast['movement_owner_id'], frame)
    root_owner, root = chain[-1]
    confusion = root.get('kind') == CONFUSION_MOVEMENT
    require_waiting_receipt(session, window, origin['receipt_key'], window.caster_id, origin['payload'],
        waiting='pending_counterspell' if confusion else 'pending_movement')
    source = root.get('source') or {}
    if confusion:
        require_confusion_turn_receipt(session, combat, root['after'], window.pending_spell_id)
    elif (len(chain) == 3 and frame['source']['kind'] == 'ready' and chain[1][1].get('kind') == 'pushing'
            and (chain[1][1].get('source') or {}).get('kind') == 'movement_hit'):
        from services.combat_ai_move_continuation_service import require_ai_move_fall_parent
        from services.combat_linked_pushing_ready_service import require_linked_ready_fall_origins

        require_linked_ready_fall_origins(session, combat, window, frame)
        require_ai_move_fall_parent(session, combat, root_owner, root)
    elif source.get('kind') == 'maneuver':
        request = ReactionRequest(**source['request'])
        require_waiting_receipt(session, window, f'reaction:{request.pending_reaction_id}',
            root_owner, reaction_command_payload(request))
        attack = source['prompt']['pending_attack_id']
        if combat_receipt(session, f'damage:{attack}'):
            require_waiting_receipt(session, window, f'damage:{attack}', source['prompt']['source_id'],
                {'pending_attack_id': attack})
    elif root.get('kind') == 'area_push' and source.get('family') == 'area':
        from services.combat_area_push_continuation_service import require_area_push_parent
        from services.combat_ready_move_continuation_service import require_direct_area_ready_origin

        await require_area_push_parent(db, session, combat, root_owner, root)
        require_direct_area_ready_origin(session, combat, root)
    elif root.get('kind') == 'pushing' and source.get('kind') == 'pushing':
        from services.combat_pushing_move_continuation_service import pushing_parent_context

        _, _, _, _, pending, _, _ = await pushing_parent_context(db, session, combat, root_owner, root)
        attack = pending['pending_attack_id']
        require_waiting_receipt(session, window, f'damage:{attack}', source['owner_id'],
            {'pending_attack_id': attack}, waiting='pending_pushing')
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


async def _close_parent_movement(db, session, combat, window, response):
    from services.combat_movement_frame_service import take_movement_frame
    from services.combat_reaction_move_continuation_service import close_maneuver_fall_effect
    from services.combat_ready_move_continuation_service import close_paid_ready_fall_movement, parent_frames
    from services.enemy_ready_drag_feather_fall_service import ready_parent_frame
    from services.ready_weapon_shield_counterspell_service import _maneuver_parent_receipts

    parent = _parent(combat, window)
    if parent is None:
        return response
    _, child = parent
    owner = window.cast_state['movement_owner_id']
    from services.combat_confusion_opportunity_service import KIND as CONFUSION_MOVEMENT
    if child.get('kind') == CONFUSION_MOVEMENT:
        from services.combat_turn_start_hazard_service import _refresh_origin_receipts
        from services.combat_turn_state_service import get_turn_state

        response.update(turn_start_hazard=None, player_can_react=False,
            confusion_turn=get_turn_state(combat, owner).get('confusion_turn'), ai_counter_complete=True,
            next_turn_index=combat.current_turn_index, round_number=combat.round_number)
        _refresh_origin_receipts(session, window.pending_spell_id, response, combat_id=str(combat.id))
        take_movement_frame(combat, owner, 0)
        return response
    if ready_parent_frame(combat, child) is not None:
        return await close_paid_ready_fall_movement(db, session, combat, window, owner, child, response)
    try:
        chain = await parent_frames(db, session, combat, owner, child)
        root_owner, frame = chain[-1]
        source = frame.get('source') or {}
        if (child['source']['kind'] == 'ready' and len(chain) == 3 and chain[1][1].get('kind') == 'pushing'
                and (chain[1][1].get('source') or {}).get('kind') == 'movement_hit'):
            from services.combat_linked_pushing_ready_service import close_linked_ready_fall_movement

            return await close_linked_ready_fall_movement(db, session, combat, window, chain, response)
        if child['source']['kind'] == 'ready' and (frame.get('kind') == 'shove'
                or frame.get('kind') == 'pushing' and source.get('kind') == 'pushing'
                or frame.get('kind') == 'area_push' and source.get('family') == 'area'):
            from services.combat_ready_move_continuation_service import close_forced_ready_fall

            return await close_forced_ready_fall(db, session, combat, window, chain, response)
        if source.get('kind') != 'maneuver' or source['prompt'].get('movement_owner_id') is not None:
            return response
        ai = bool(source['prompt'].get('ai_attack_followup'))
        attack, move = _maneuver_parent_receipts(combat, root_owner, frame, ai=ai)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return response

    narration = '战斗已结束，保留已完成的机动移动。'
    movement = {**frame['result'], 'pending_movement': False, 'reaction_prompt': None,
        'stop_reason': 'combat_ended'}
    end = {key: response[key] for key in ('reaction_prompt', 'pending_movement', 'pending_counterspell',
        'pending_defense', 'pending_damage', 'pending_save', 'pending_concentration', 'combat',
        'combat_over', 'cancelled', 'combat_revision', 'entity_positions')}
    end['reaction_movement_result'] = movement
    origins = [attack, move]
    for identity, saved in chain:
        take_movement_frame(combat, identity, saved.get('depth', 0))
        for field in ('child_receipts', 'protection_receipts', 'bound_parent_receipts'):
            origins.extend(saved.get(field, []))

    maneuver_effect = None
    for key, origin in {item['key']: item for item in origins}.items():
        if key == window.cast_state['origin']['receipt_key']:
            continue
        row = combat_receipt(session, key)
        if (not row or not row.response or row.combat_id != window.combat_id
                or row.actor_character_id != origin['actor_id']
                or row.fingerprint != combat_command_fingerprint(origin['payload'])):
            continue
        updated = {**row.response, **end}
        if key in {move['key'], attack['key']}:
            updated = close_maneuver_fall_effect(updated, movement, narration)
        if key == attack['key']:
            updated['can_smite'] = False
            maneuver_effect = updated.get('maneuver_effect')
        remember_combat_response(session, key=key, combat_id=window.combat_id,
            actor_id=origin['actor_id'], payload=origin['payload'], response=updated,
            follow_spell_receipt=row.follow_spell_receipt)
    if ai:
        from services.combat_ai_maneuver_turn_service import sync_maneuver_turn

        result = {**end, 'ai_turn_resumable': False}
        if maneuver_effect is not None:
            result['maneuver_effect'] = maneuver_effect
        sync_maneuver_turn(session, combat, source['prompt'], result, closed=True)
    return {**response, **end}


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('confusion_fall'):
        from services.enemy_confusion_feather_fall_service import continue_enemy_confusion_fall

        return await continue_enemy_confusion_fall(db, session, combat, window)
    if window.cast_state.get('automatic_enemy'):
        from services.enemy_reaction_move_feather_fall_service import continue_enemy_cast

        return await continue_enemy_cast(db, session, combat, window)
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment, feather_fall_payment_summary
    from services.combat_move_continuation_service import finish_movement_reaction
    from services.combat_reaction_move_fall_service import complete_paid_reaction_move_fall
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    cast = window.cast_state
    origin = cast['origin']
    caster = await db.get(Character, window.caster_id)
    closing = bool(cast.get('closing_combat') or not session.combat_active)
    if closing or not caster or not matches(session, combat, window):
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
        if closing or snapshot['version'] == 2:
            fields = ('target_ids', 'target_names') if snapshot['version'] == 2 else ()
            response['reaction_effect'] = feather_fall_payment_summary(payment, *fields)
            response['reaction_effect'].update(outcome='cancelled', feather_fall_descents=[])
        if closing and combat is not None:
            response.update(combat=None, combat_over=True, pending_save=False, pending_concentration=False,
                combat_revision=combat_revision_after_commit(db, session),
                entity_positions=deepcopy(combat.entity_positions or {}))
            response = await _close_parent_movement(db, session, combat, window, response)
    elif window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        from services.combat_linked_pushing_ready_service import linked_ready_move_push_parent

        parent = _parent(combat, window)
        linked = linked_ready_move_push_parent(combat, parent[1]) if parent else None
        if linked:
            from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts

            await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, linked[2].entity_id)
        else:
            refresh_waiting_receipts(session, window, public)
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
