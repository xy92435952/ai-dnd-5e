"""Resolve an authored fall inside the original ordinary Shove command."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from schemas.ws_events import CombatUpdate
from services.combat_active_aftermath_service import live_target_state, public_state
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, land_fall, offer_fall_reaction,
)
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit, commit_revisioned


FRAME = 'pending_shove_fall'
OWNER = 'shove_fall_owner_id'
SOURCE = 'shove_fall'
TURN_COMMAND = 'grapple_shove'


def _save_frame(combat, frame, *, complete=False):
    owner_id = frame['owner_id']
    state = get_turn_state(combat, owner_id)
    if complete:
        state.pop(FRAME, None)
    else:
        state[FRAME] = frame
    save_turn_state(combat, owner_id, state)


def set_shove_fall_wait(combat, owner_id, frame, wait_id):
    if frame['owner_id'] != str(owner_id):
        raise HTTPException(409, '原推撞行动者已经变化，请刷新。')
    frame['wait_id'] = wait_id
    _save_frame(combat, frame)


def _turn_request(frame):
    from api.combat.schemas import GrappleShoveRequest
    return GrappleShoveRequest.model_validate(frame['request'])


def shove_fall_receipt(session, combat, frame, *, previous_wait_id=None):
    from services.combat_turn_command_service import turn_command_key, turn_command_payload

    req = _turn_request(frame)
    record = combat_receipt(session, turn_command_key(req))
    if (record is None or record.response is None or record.combat_id != str(combat.id)
            or record.actor_character_id != frame['owner_id'] or not record.response.get('pending_movement')):
        raise HTTPException(409, '原推撞行动回执已失效，请刷新。')
    replay_combat_response(record, turn_command_payload(req, TURN_COMMAND))
    prompt = record.response.get('reaction_prompt') or {}
    wait_ids = {frame['wait_id'], previous_wait_id} - {None}
    if not wait_ids.intersection((prompt.get('pending_reaction_id'), prompt.get('instant_spell_id'))):
        raise HTTPException(409, '原推撞坠落回执与当前选择不一致，请刷新。')
    return record


def _entered_shove_step(origin, destination):
    return bool(origin and destination and origin.get('z') == destination.get('z')
        and max(abs(origin['x'] - destination['x']), abs(origin['y'] - destination['y'])) == 1)


def _require_frame(combat, owner_id, *, phase, wait_id):
    frame = deepcopy(get_turn_state(combat, owner_id).get(FRAME) or {})
    request = frame.get('request') or {}
    event = frame.get('event') or {}
    if (not owner_id or not wait_id or frame.get('phase') != phase or frame.get('wait_id') != wait_id
            or frame.get('combat_id') != str(combat.id) or frame.get('owner_id') != owner_id
            or frame.get('turn_token') != turn_token(combat) or request.get('expected_turn_token') != frame['turn_token']
            or request.get('combat_id') != frame['combat_id'] or request.get('target_id') != frame['target_id']
            or request.get('action_type') != 'shove' or request.get('shove_type') != 'push' or not request.get('request_id')
            or event.get('target_id') != frame['target_id'] or event.get('combat_id') != frame['combat_id']
            or event.get('turn_token') != frame['turn_token'] or not event.get('id')
            or not _entered_shove_step(frame.get('origin'), event.get('position'))):
        raise HTTPException(409, '原推撞行动或坠落已改变，请刷新。')
    return frame


def require_shove_fall(combat, caster_id, req, pending, *, wait_id=None):
    frame = _require_frame(combat, pending.get(OWNER), phase='fall_choice',
        wait_id=wait_id or req.pending_reaction_id)
    event = frame['event']
    point = event['position']
    cell = authored_drop_at(combat, point)
    if (not cell or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']
            or (combat.entity_positions or {}).get(frame['target_id']) != point
            or (pending.get(PRIVATE) or {}).get('event') != event
            or pending.get('trigger') != TRIGGER or pending.get('combat_id') != str(combat.id)
            or pending.get('target_id') != frame['target_id'] or pending.get('reactor_character_id') != str(caster_id)
            or req.character_id != str(caster_id) or req.combat_id != str(combat.id)
            or req.pending_reaction_id != pending.get('pending_reaction_id') or req.pending_spell_id
            or req.target_id not in {None, frame['target_id']} or req.reaction_type not in {'feather_fall', 'decline'}
            or (wait_id is None and get_turn_state(combat, caster_id).get('pending_attack_reaction') != pending)):
        raise HTTPException(409, '原推撞坠落的位置、目标或反应已改变，请刷新。')
    return event, frame


def require_shove_hazard(session, combat, character, req, continuation):
    from services.combat_hazard_absence_service import hazard_position_matches

    frame = _require_frame(combat, continuation.get('owner_id'), phase='concentration', wait_id=req.pending_reaction_id)
    event = frame['event']
    landing = {**event['position'], 'z': event['landing_z_ft']}
    if (continuation.get('source') != SOURCE or continuation.get('event_id') != event['id']
            or not continuation.get('hazard_concentration') or not continuation.get('completed_hazard')
            or continuation.get('turn_token') != frame['turn_token'] or continuation.get('position') != landing
            or not hazard_position_matches(combat, character, continuation) or str(character.id) != frame['target_id']
            or req.character_id != frame['target_id'] or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.target_id not in {None, frame['target_id']} or req.reaction_type not in {'indomitable', 'decline'}):
        raise HTTPException(409, '原推撞坠落的专注选择已变化，请刷新。')
    return frame, shove_fall_receipt(session, combat, frame)


def _wait_fields(prompt, *, concentration=False):
    counter = bool(prompt and prompt.get('shove_feather_fall_counterspell'))
    damage = bool(prompt) and not concentration
    return {'reaction_prompt': prompt, 'pending_movement': bool(prompt), 'pending_damage': damage,
        'pending_save': concentration, 'pending_concentration': concentration,
        'pending_counterspell': counter, 'pending_defense': counter}


def _target_fields(combat, target, target_id):
    return {'target_state': {**live_target_state(target),
                'position': deepcopy((combat.entity_positions or {}).get(target_id))},
            'entity_positions': deepcopy(combat.entity_positions)}


async def _land(db, session, combat, target, frame):
    return await land_fall(db, session, combat, target, frame['event'], continuation={
        'source': SOURCE, 'owner_id': frame['owner_id'], 'event_id': frame['event']['id']})


def _log_hazard(db, session, hazard, narration):
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=narration, dice_result={'hazard': deepcopy(hazard)}))


async def _finish_hazard_outcome(db, session, combat, result, *, hazard, prompt):
    if hazard is None or prompt:
        return
    from api.combat._shared import svc
    from services.combat_outcome_service import check_and_cleanup_combat_outcome

    over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
        enemies=list((session.game_state or {}).get('enemies', [])), check_combat_over=svc.check_combat_over)
    result.update(combat_over=over, outcome=outcome)


async def start_shove_fall(db, session, combat, *, actor_id, req, result, origin, destination):
    """Begin only after the usual contest actually moves its target and spends the attack."""
    target_id, owner_id = str(req.target_id), str(actor_id)
    if (req.action_type != 'shove' or req.shove_type != 'push' or not result.get('success')
            or not _entered_shove_step(origin, destination)):
        return
    event = capture_fall(combat, target_id=target_id, position=destination)
    if event is None or is_falling_under_protection(session, combat, target_id):
        return
    target = await load_movement_actor(db, session, target_id)
    if target is None or is_banished(target):
        return
    frame = {'combat_id': str(combat.id), 'turn_token': turn_token(combat), 'owner_id': owner_id,
        'target_id': target_id, 'request': req.model_dump(), 'event': event, 'origin': deepcopy(origin),
        'phase': 'fall_choice', 'wait_id': None, 'receipts': []}
    prompt = await offer_fall_reaction(db, session, combat, event, target, parent={OWNER: owner_id})
    hazard = None
    if not prompt:
        hazard, prompt = await _land(db, session, combat, target, frame)
        if prompt:
            frame['phase'] = 'concentration'
        else:
            from services.combat_hazard_service import hazard_result_to_log_text
            _log_hazard(db, session, hazard, hazard_result_to_log_text(hazard))
    if prompt:
        set_shove_fall_wait(combat, owner_id, frame, prompt['pending_reaction_id'])
    result.update(**_target_fields(combat, target, target_id),
        **_wait_fields(prompt, concentration=frame['phase'] == 'concentration'))
    if hazard:
        result['reaction_effect'] = {'hazard': hazard}
    await _finish_hazard_outcome(db, session, combat, result, hazard=hazard, prompt=prompt)


def _reaction_response(caster, req, effect, narration):
    response = {'action': 'reaction', 'actor_id': str(caster.id), 'actor_name': caster.name,
        'reaction_type': req.reaction_type, 'reaction_resolved': True, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_effect': effect, 'narration': narration, 'remaining_slots': dict(caster.spell_slots or {})}
    if effect.get('hazard'):
        response['dice_result'] = {'hazard': deepcopy(effect['hazard'])}
    return response


async def _remember_results(db, session, combat, frame, root, *, target, character, req, response, prompt):
    from services.combat_turn_command_service import turn_command_key, turn_command_payload

    owner_id, target_id = frame['owner_id'], frame['target_id']
    actor_id = str(character.id)
    hazard = (response.get('reaction_effect') or {}).get('hazard')
    if prompt:
        frame['wait_id'] = prompt.get('instant_spell_id') or prompt['pending_reaction_id']
    child_key = f'reaction:{req.pending_reaction_id}'
    child_payload = reaction_command_payload(req)
    previous = [entry for entry in frame['receipts'] if entry['key'] != child_key]
    frame['receipts'] = [*previous, {'key': child_key, 'actor_id': actor_id, 'payload': child_payload}]
    _save_frame(combat, frame, complete=not prompt)
    await _finish_hazard_outcome(db, session, combat, root, hazard=hazard, prompt=prompt)

    state = _target_fields(combat, target, target_id)
    shared = {**state, **_wait_fields(prompt, concentration=bool(prompt and frame['phase'] == 'concentration')),
        'target_id': target_id, 'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'combat_over': bool(root.get('combat_over')), 'outcome': root.get('outcome')}
    root.update(**shared, turn_state=public_state(combat, owner_id))
    if response.get('reaction_effect'):
        root['reaction_effect'] = deepcopy(response['reaction_effect'])
    original = _turn_request(frame)
    remember_combat_response(session, key=turn_command_key(original), combat_id=str(combat.id), actor_id=owner_id,
        payload=turn_command_payload(original, TURN_COMMAND), response=root)

    for entry in previous:
        record = combat_receipt(session, entry['key'])
        if record is None or record.response is None:
            continue
        replay = replay_combat_response(record, entry['payload'])
        replay.update(**shared, turn_state=public_state(combat, entry['actor_id']))
        if hazard and (replay.get('reaction_effect') or {}).get('hazard'):
            replay['reaction_effect']['hazard'] = deepcopy(hazard)
            replay['dice_result'] = {**(replay.get('dice_result') or {}), 'hazard': deepcopy(hazard)}
        remember_combat_response(session, key=entry['key'], combat_id=str(combat.id), actor_id=entry['actor_id'],
            payload=entry['payload'], response=replay, follow_spell_receipt=record.follow_spell_receipt)
    response.update(**shared, turn_state=public_state(combat, actor_id))
    remember_combat_response(session, key=child_key, combat_id=str(combat.id), actor_id=actor_id,
        payload=child_payload, response=response)
    return root, response


async def _target(db, session, event):
    target = await load_movement_actor(db, session, event['target_id'])
    if target is None or is_banished(target):
        raise HTTPException(409, '原推撞目标不在战场，请刷新。')
    return target


async def _finish_choice(db, session, combat, caster, req, pending, frame, target, root, *, effect=None):
    from services.combat_hazard_service import hazard_result_to_log_text

    event = frame['event']
    prompt = hazard = None
    if effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled':
        effect['protected'] = True
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, event, target,
            parent={OWNER: frame['owner_id']}, declined=declined)
        if prompt:
            narration = '等待下一位可施放羽落术的角色决定。'
        else:
            hazard, prompt = await _land(db, session, combat, target, frame)
            narration = hazard_result_to_log_text(hazard)
            if prompt:
                frame['phase'] = 'concentration'
            else:
                _log_hazard(db, session, hazard, narration)
        if effect is not None:
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            narration = f'{caster.name}的羽落术{reason}。{narration}'
    response = _reaction_response(caster, req, {**(effect or {}), 'hazard': hazard}, narration)
    return await _remember_results(db, session, combat, frame, root, target=target,
        character=caster, req=req, response=response, prompt=prompt)


async def refresh_waiting_shove_fall(db, session, combat, caster, req, window, prompt):
    event, frame = require_shove_fall(combat, caster.id, req, window.pending_snapshot, wait_id=window.pending_spell_id)
    target = await _target(db, session, event)
    root = deepcopy(shove_fall_receipt(session, combat, frame, previous_wait_id=req.pending_reaction_id).response)
    response = _reaction_response(caster, req, {}, f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。')
    return await _remember_results(db, session, combat, frame, root, target=target,
        character=caster, req=req, response=response, prompt=prompt)


async def complete_paid_shove_fall(db, session, combat, caster, req, window):
    from services.combat_feather_fall_service import cancel_combat_feather_fall_payment, finish_combat_feather_fall
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_window

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    event, frame = require_shove_fall(combat, caster.id, req, pending, wait_id=window.pending_spell_id)
    target = await _target(db, session, event)
    root = deepcopy(shove_fall_receipt(session, combat, frame, previous_wait_id=req.pending_reaction_id).response)
    target_ids = [event['target_id']]
    snapshot, payment = window.cast_state['fall_snapshot'], window.cast_state['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, event['id'], str(caster.id), snapshot, target_ids, payment)
            effect = {key: payment[key] for key in ('slot_level', 'slot_level_number', 'reaction_spent')}
            effect.update(outcome='cancelled', feather_fall_descents=[])
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, target_ids, cast_id=event['id'],
                target_entities=[target], payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return await _finish_choice(db, session, combat, caster, req, pending, frame, target, root, effect=effect)


async def _cast(db, session, combat, caster, req, pending, event, target):
    from services.combat_feather_fall_service import begin_combat_feather_fall, prepare_combat_feather_fall
    from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import counter_prompt
    from services.shove_feather_fall_counterspell_service import stage_shove_fall_counter
    from services.spell_component_service import session_component_others

    caster_id = str(caster.id)
    require_reaction_spell_timing(combat, caster_id, get_turn_state(combat, caster_id))
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [event['target_id']],
            cast_id=event['id'], target_entities=[target], component_others=await session_component_others(db, session))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = await stage_shove_fall_counter(db, session=session, combat=combat, caster=caster, req=req,
        pending=pending, payment=payment, snapshot=snapshot)
    if window.reactor_id:
        prompt = await counter_prompt(db, session, combat, window)
        return await refresh_waiting_shove_fall(db, session, combat, caster, req, window, prompt)
    return await complete_paid_shove_fall(db, session, combat, caster, req, window)


async def _publish(db, session, combat, response):
    from api.combat._shared import _broadcast_combat

    ended = bool(response.get('combat_over'))
    await commit_revisioned(db, session, session_changed=ended, combat_changed=True)
    await _broadcast_combat(session, None if ended else combat, CombatUpdate(**response), db=db)
    return response


async def resolve_shove_fall(db, session, combat, caster, req, pending):
    event, frame = require_shove_fall(combat, caster.id, req, pending)
    target = await _target(db, session, event)
    root = deepcopy(shove_fall_receipt(session, combat, frame).response)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if req.reaction_type == 'decline':
            state = get_turn_state(combat, caster.id)
            state.pop('pending_attack_reaction', None)
            save_turn_state(combat, caster.id, state)
            _, response = await _finish_choice(db, session, combat, caster, req, pending, frame, target, root)
        else:
            _, response = await _cast(db, session, combat, caster, req, pending, event, target)
    return await _publish(db, session, combat, response)


async def resume_shove_fall_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import clear_absent_hazard_position
    from services.combat_hazard_decision_service import hazard_choice_response
    from services.combat_hazard_service import hazard_result_to_log_text

    frame, record = require_shove_hazard(session, combat, character, req, continuation)
    root = deepcopy(record.response)
    clear_absent_hazard_position(combat, character, session=session)
    hazard = deepcopy(continuation['completed_hazard'])
    narration = hazard_result_to_log_text(hazard)
    _log_hazard(db, session, hazard, narration)
    response = hazard_choice_response(character, req, hazard, save, narration, concentration=True)
    response.update(actor_id=str(character.id), actor_name=character.name)
    _, response = await _remember_results(db, session, combat, frame, root, target=character,
        character=character, req=req, response=response, prompt=None)
    return await _publish(db, session, combat, response)
