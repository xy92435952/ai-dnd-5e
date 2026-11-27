"""Cast a hostile mover's Feather Fall on its original paid movement."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_feather_fall_service import (
    begin_combat_feather_fall, combat_feather_fall_option, finish_combat_feather_fall,
    prepare_combat_feather_fall, require_combat_feather_fall_payment,
)
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import FeatherFallError
from services.move_feather_fall_counterspell_service import KIND, counter_prompt, finish_window, require_waiting_receipt


_STALE = '原敌方羽落术、落差或AI移动回执已改变，请刷新。'


def _marker(window):
    cast = window.cast_state
    return {'counterspell_id': window.pending_spell_id,
        'fingerprint': combat_command_fingerprint({
            'caster_id': window.caster_id, 'request_id': cast['movement_request_id'],
            'pending': window.pending_snapshot, 'snapshot': cast['fall_snapshot'], 'payment': cast['payment'],
        })}


def enemy_parent_matches(combat, window):
    from services.combat_fall_move_service import _matches_drop, _matches_move_participant

    cast, root = window.cast_state, window.stack[0]
    caster_id = window.caster_id
    event = cast['fall_snapshot']['event']
    if (cast['fall_snapshot']['version'] != 1 or event['target_id'] != caster_id
            or event['combat_id'] != str(combat.id) or event['turn_token'] != turn_token(combat)
            or window.pending_snapshot != {'movement_owner_id': caster_id, 'target_id': caster_id}
            or root.caster_id != caster_id or root.side != 'enemy' or root.spell_name != '羽落术'
            or root.spell_level != cast['payment']['slot_level_number']
            or get_turn_state(combat, caster_id).get('pending_defense_cast') != _marker(window)):
        return False
    if cast.get('opening') is True:
        return (combat.entity_positions or {}).get(caster_id) == event['position'] and _matches_drop(combat, event)
    frame = movement_frame(combat, caster_id, 0)
    request = (frame or {}).get('request') or {}
    return bool(frame and frame.get('kind') is None and frame.get('phase') == 'hazard'
        and frame.get('fall_wait') == window.pending_spell_id and frame.get('origin') == event['position']
        and frame.get('turn_token') == window.turn_token and request.get('entity_id') == caster_id
        and request.get('request_id') == cast['movement_request_id']
        and _matches_move_participant(combat, caster_id, frame, event))


def require_enemy_fall_origin(session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import require_ai_move_fall_parent
    from services.combat_evasive_service import move_command_payload

    cast = window.cast_state
    if cast.get('opening') or not enemy_parent_matches(combat, window):
        raise HTTPException(409, _STALE)
    owner = window.caster_id
    frame = movement_frame(combat, owner, 0)
    if not require_ai_move_fall_parent(session, combat, owner, frame):
        raise HTTPException(409, _STALE)
    request = MoveRequest(**frame['request'])
    row = require_waiting_receipt(session, window, f'move:{request.request_id}', owner, move_command_payload(request))
    snapshot = cast['fall_snapshot']
    try:
        slip = require_combat_feather_fall_payment(
            session, combat, snapshot['fall_id'], owner, snapshot, [owner], cast['payment'])
    except FeatherFallError as exc:
        raise HTTPException(409, _STALE) from exc
    if slip.get('outcome') is not None:
        raise HTTPException(409, _STALE)
    return row


async def stage_enemy_fall(db, session, combat, enemy, event, request_id):
    from services.instant_counterspell_service import advance, save
    from services.spell_component_service import session_component_others

    caster_id = event['target_id']
    state = get_turn_state(combat, caster_id)
    ai_move = (state.get('ai_attack_continuation') or {}).get('movement') or {}
    if not request_id or request_id != ai_move.get('request_id') or ai_move.get('completed'):
        return None, None
    others = await session_component_others(db, session)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [enemy])
    except FeatherFallError:
        return None, None
    if not combat_feather_fall_option(session, combat, enemy, snapshot, target_entities=[enemy],
            component_others=others):
        return None, None
    if state.get('pending_defense_cast'):
        raise HTTPException(409, _STALE)
    try:
        payment = begin_combat_feather_fall(session, combat, enemy, snapshot, [caster_id],
            cast_id=event['id'], target_entities=[enemy], component_others=others)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=str(uuid4()),
        pending_snapshot={'movement_owner_id': caster_id, 'target_id': caster_id},
        cast_state={'parent_kind': KIND, 'automatic_enemy': True, 'opening': True,
            'movement_owner_id': caster_id, 'movement_request_id': request_id,
            'actor_name': enemy['name'], 'fall_snapshot': snapshot, 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='羽落术', spell_level=payment['slot_level_number'])])
    state = get_turn_state(combat, caster_id)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    await advance(db, session, combat, window)
    public = await counter_prompt(db, session, combat, window) if window.reactor_id else None
    window.cast_state.pop('opening')
    if public:
        save(session, window)
        return None, public
    return _finish_spell(db, session, combat, window, enemy), None


def _finish_spell(db, session, combat, window, enemy):
    from services.combat_movement_actor_service import refresh_movement_actor

    cast = window.cast_state
    snapshot = cast['fall_snapshot']
    owner = window.caster_id
    enemy = refresh_movement_actor(session, enemy)
    try:
        effect = finish_combat_feather_fall(session, combat, enemy, snapshot, [owner],
            cast_id=snapshot['fall_id'], target_entities=[enemy], payment=cast['payment'],
            countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    visible = {key: value for key, value in effect.items() if key not in {'spell_slots', 'material_cost'}}
    visible.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    narration = f"{cast['actor_name']}的羽落术被反制。" if effect.get('counterspelled') else f"{cast['actor_name']}施放羽落术，开始缓慢下降。"
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    return visible


def protected_enemy_fall(event, effect):
    from services.combat_fall_move_service import TRIGGER

    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'protected': True, 'feather_fall': effect}


async def continue_enemy_fall(db, session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_control_service import ai_combat_driver_user_id
    from services.combat_ai_move_continuation_service import record_ai_move_result, remember_ai_move_fall_progress
    from services.combat_evasive_service import move_command_payload
    from services.combat_fall_move_service import _falling_target, _ordinary_fall_origin, land_fall, offer_fall_reaction
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_hazard_service import hazard_result_to_log_text
    from services.instant_counterspell_service import matches
    from services.move_feather_fall_counterspell_service import _cancel
    from services.state_revision_service import combat_revision_after_commit

    owner, cast = window.caster_id, window.cast_state
    event = cast['fall_snapshot']['event']
    frame = movement_frame(combat, owner, 0)
    if window.outcome == 'cancelled' or cast.get('closing_combat') or not matches(session, combat, window):
        response = await _cancel(db, session, combat, window)
        return response, CombatUpdate(**response)
    request = MoveRequest(**frame['request'])
    key = f'move:{request.request_id}'
    effect = None
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, owner)
        moved = deepcopy(combat_receipt(session, key).response)
    else:
        enemy = await _falling_target(db, session, owner)
        effect = _finish_spell(db, session, combat, window, enemy)
        prompt = None
        if effect.get('counterspelled'):
            prompt = await offer_fall_reaction(db, session, combat, event, enemy, parent={'movement_owner_id': owner})
        if prompt:
            frame['fall_wait'] = prompt['pending_reaction_id']
            frame['child_receipts'] = [*frame.get('child_receipts', []), *[
                {'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': choice['payload']}
                for choice in window.choices]]
            save_movement_frame(combat, owner, frame)
            moved = deepcopy(combat_receipt(session, key).response)
            moved.update(reaction_prompt=prompt, pending_counterspell=False, pending_defense=False, pending_damage=True)
        else:
            take_movement_frame(combat, owner, 0)
            if effect.get('counterspelled'):
                hazard, _ = await land_fall(db, session, combat, enemy, event,
                    continuation=_ordinary_fall_origin(owner, request.request_id))
                hazard['feather_fall'] = effect
                db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                    content=hazard_result_to_log_text(hazard), dice_result={'hazard': hazard}))
            else:
                hazard = protected_enemy_fall(event, effect)
            frame.pop('fall_wait')
            frame['hazard_results'][owner] = hazard
            # Taking fall damage may itself remove the actor from the battlefield.
            if position := (combat.entity_positions or {}).get(owner):
                frame['origin'] = deepcopy(position)
            from api.combat.movement import _execute_combat_move
            operator = await ai_combat_driver_user_id(db, session)
            moved = await _execute_combat_move(str(session.id), request, db, operator, continuation=frame)

        moved['combat_revision'] = combat_revision_after_commit(db, session)
        if moved.get('combat'):
            moved['combat']['combat_revision'] = moved['combat_revision']
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=owner,
            payload=move_command_payload(request), response=moved)
        if not moved.get('combat_over'):
            record_ai_move_result(combat, owner, request, moved)
        await remember_ai_move_fall_progress(db, session, combat, owner, request, moved)

    response = {'action': 'reaction', 'reaction_effect': effect, 'actor_id': owner,
        'target_id': owner, 'movement_result': moved, 'narration': moved.get('narration'),
        **{key: moved.get(key) for key in ('combat', 'combat_revision', 'entity_positions', 'reaction_prompt', 'outcome')},
        **{key: bool(moved.get(key)) for key in ('pending_movement', 'pending_defense', 'pending_counterspell',
            'pending_damage', 'pending_save', 'pending_concentration', 'combat_over')}}
    return response, CombatUpdate(**response)
