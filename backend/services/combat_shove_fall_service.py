"""Resolve an authored fall inside the original ordinary Shove command."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import GameLog
from schemas.ws_events import CombatUpdate
from services.combat_active_aftermath_service import live_target_state, public_state
from services.combat_banishment_service import is_banished
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response,
)
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, land_fall, offer_fall_reaction,
)
from services.combat_hazard_control_save_service import is_hazard_control_prompt
from services.combat_movement_actor_service import load_movement_actor, movement_value, refresh_movement_actor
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


def _require_live_fall(combat, frame):
    event = frame['event']
    point = event['position']
    cell = authored_drop_at(combat, point)
    if (not cell or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']
            or (combat.entity_positions or {}).get(frame['target_id']) != point):
        raise HTTPException(409, '原推撞坠落的位置或落差已改变，请刷新。')
    return event


def require_enemy_shove_fall_frame(combat, owner_id, wait_id):
    frame = _require_frame(combat, owner_id, phase='enemy_counter', wait_id=wait_id)
    _require_live_fall(combat, frame)
    return frame


def require_shove_fall(combat, caster_id, req, pending, *, wait_id=None):
    frame = _require_frame(combat, pending.get(OWNER), phase='fall_choice',
        wait_id=wait_id or req.pending_reaction_id)
    event = _require_live_fall(combat, frame)
    if ((pending.get(PRIVATE) or {}).get('event') != event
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
    types = {'indomitable', 'decline'}
    if 'hazard_control_checkpoint' in continuation:
        types.add('bardic_spell_save')
    if (continuation.get('source') != SOURCE or continuation.get('event_id') != event['id']
            or not continuation.get('hazard_concentration') or not continuation.get('completed_hazard')
            or continuation.get('turn_token') != frame['turn_token'] or continuation.get('position') != landing
            or not hazard_position_matches(combat, character, continuation) or str(character.id) != frame['target_id']
            or req.character_id != frame['target_id'] or req.combat_id != str(combat.id) or req.pending_spell_id
            or req.target_id not in {None, frame['target_id']} or req.reaction_type not in types):
        raise HTTPException(409, '原推撞坠落的豁免选择已变化，请刷新。')
    return frame, shove_fall_receipt(session, combat, frame)


def _wait_fields(prompt, *, concentration=False):
    counter = bool(prompt and prompt.get('shove_feather_fall_counterspell'))
    control = is_hazard_control_prompt(prompt)
    save = bool(prompt and (concentration or control))
    return {'reaction_prompt': prompt, 'pending_movement': bool(prompt), 'pending_damage': bool(prompt) and not save,
        'pending_save': save, 'pending_concentration': save and not control, 'pending_after_damage': control,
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


async def _fall_fallback(db, session, combat, target, frame, *, declined=()):
    from services.combat_hazard_service import hazard_result_to_log_text

    prompt = await offer_fall_reaction(db, session, combat, frame['event'], target,
        parent={OWNER: frame['owner_id']}, declined=declined)
    if prompt:
        frame['phase'] = 'fall_choice'
        return None, prompt, '等待下一位可施放羽落术的角色决定。'
    hazard, prompt = await _land(db, session, combat, target, frame)
    narration = hazard_result_to_log_text(hazard)
    if prompt:
        frame['phase'] = 'concentration'
    else:
        _log_hazard(db, session, hazard, narration)
    return hazard, prompt, narration


def _protected(effect):
    return bool(effect and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled')


def shove_contest_stamp(response):
    return combat_command_fingerprint({key: response.get(key)
        for key in ('action', 'actor_id', 'target_id', 'success', 'dice_result', 'special_action')})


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
        'phase': 'fall_choice', 'wait_id': None, 'receipts': [], 'contest_stamp': shove_contest_stamp(result)}
    effect = prompt = hazard = None
    if isinstance(target, dict):
        from services.shove_feather_fall_counterspell_service import stage_enemy_shove_fall

        frame['phase'] = 'enemy_counter'
        effect, prompt = await stage_enemy_shove_fall(db, session, combat, target, frame)
        target = refresh_movement_actor(session, target)
    if not prompt and not _protected(effect):
        hazard, prompt, _ = await _fall_fallback(db, session, combat, target, frame)
    if prompt:
        set_shove_fall_wait(combat, owner_id, frame, prompt.get('instant_spell_id') or prompt['pending_reaction_id'])
    elif effect:
        _save_frame(combat, frame, complete=True)
    result.update(**_target_fields(combat, target, target_id),
        **_wait_fields(prompt, concentration=frame['phase'] == 'concentration'))
    if effect or hazard:
        result['reaction_effect'] = {**(effect or {}), **({'protected': True} if _protected(effect) else {}), 'hazard': hazard}
    await _finish_hazard_outcome(db, session, combat, result, hazard=hazard, prompt=prompt)


def _reaction_response(caster, req, effect, narration):
    response = {'action': 'reaction', 'actor_id': str(caster.id), 'actor_name': caster.name,
        'reaction_type': req.reaction_type, 'reaction_resolved': True, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_effect': effect, 'narration': narration, 'remaining_slots': dict(caster.spell_slots or {})}
    if effect.get('hazard'):
        response['dice_result'] = {'hazard': deepcopy(effect['hazard'])}
    return response


async def _refresh_shove_receipts(db, session, combat, frame, root, *, target, effect, prompt, previous):
    from services.combat_turn_command_service import turn_command_key, turn_command_payload

    owner_id, target_id = frame['owner_id'], frame['target_id']
    hazard = (effect or {}).get('hazard')
    if prompt:
        frame['wait_id'] = prompt.get('instant_spell_id') or prompt['pending_reaction_id']
    _save_frame(combat, frame, complete=not prompt)
    await _finish_hazard_outcome(db, session, combat, root, hazard=hazard, prompt=prompt)

    state = _target_fields(combat, target, target_id)
    shared = {**state, **_wait_fields(prompt, concentration=bool(prompt and frame['phase'] == 'concentration')),
        'target_id': target_id, 'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'combat_over': bool(root.get('combat_over')), 'outcome': root.get('outcome')}
    root.update(**shared, turn_state=public_state(combat, owner_id))
    if effect:
        root['reaction_effect'] = deepcopy(effect)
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
    return shared


async def _remember_results(db, session, combat, frame, root, *, target, character, req, response, prompt):
    actor_id = str(character.id)
    child_key = f'reaction:{req.pending_reaction_id}'
    child_payload = reaction_command_payload(req)
    previous = [entry for entry in frame['receipts'] if entry['key'] != child_key]
    frame['receipts'] = [*previous, {'key': child_key, 'actor_id': actor_id, 'payload': child_payload}]
    shared = await _refresh_shove_receipts(db, session, combat, frame, root, target=target,
        effect=response.get('reaction_effect'), prompt=prompt, previous=previous)
    response.update(**shared, turn_state=public_state(combat, actor_id))
    remember_combat_response(session, key=child_key, combat_id=str(combat.id), actor_id=actor_id,
        payload=child_payload, response=response)
    return root, response


async def finish_enemy_shove_fall(db, session, combat, frame, root, *, target, caster,
        effect, backup_effect=None, prompt=None, choices=()):
    """Keep each counter receipt on its own spell and the shove on the actual landing."""
    target = refresh_movement_actor(session, target)
    target_id = frame['target_id']
    caster_id = str(caster['id'])
    name = movement_value(caster, 'name', '施法者')
    hazard = None
    final_effect = backup_effect or effect
    previous = list(frame['receipts'])
    if prompt:
        narration = (f'{name}的羽落术被反制，等待下一位施法者的羽落术结算。' if effect else
            f'{name}已支付羽落术费用，等待反制。坠落伤害尚未结算。')
    elif _protected(final_effect):
        final_effect = {**final_effect, 'protected': True}
        protector_id = final_effect.get('caster_id') or caster_id
        protector = caster if protector_id == caster_id else await load_movement_actor(db, session, protector_id)
        protector_name = movement_value(protector, 'name', '施法者')
        subject = movement_value(target, 'name', '坠落者') if protector_id != target_id else ''
        narration = f'{protector_name}施放羽落术，{subject}开始缓慢下降。'
    else:
        hazard, prompt, narration = await _fall_fallback(db, session, combat, target, frame)
        narration = f'{name}的羽落术被反制。{narration}'
    if effect and prompt:
        # The instant-counterspell coordinator saves these requests. Refresh
        # their outcomes when a later cast or the actual landing settles.
        frame['receipts'].extend({'key': f"reaction:{choice['event_id']}",
            'actor_id': choice['actor_id'], 'payload': choice['payload']} for choice in choices)
    root_effect = {**final_effect, 'hazard': hazard} if final_effect else None
    reaction_effect = ({**effect, 'hazard': hazard} if backup_effect else root_effect) if effect else None
    shared = await _refresh_shove_receipts(db, session, combat, frame, root, target=target,
        effect=root_effect, prompt=prompt, previous=previous)
    return {'action': 'reaction', 'actor_id': caster_id, 'actor_name': name,
        'reaction_effect': reaction_effect, 'narration': narration, **shared,
        **({'dice_result': {'hazard': deepcopy(hazard)}} if hazard else {})}


async def _target(db, session, event):
    target = await load_movement_actor(db, session, event['target_id'])
    if target is None or is_banished(target):
        raise HTTPException(409, '原推撞目标不在战场，请刷新。')
    return target


async def _finish_choice(db, session, combat, caster, req, pending, frame, target, root, *, effect=None):
    prompt = hazard = None
    if _protected(effect):
        effect['protected'] = True
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        hazard, prompt, narration = await _fall_fallback(db, session, combat, target, frame, declined=declined)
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
    from services.combat_feather_fall_service import (cancel_combat_feather_fall_payment,
        feather_fall_payment_summary, finish_combat_feather_fall)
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
            effect = feather_fall_payment_summary(payment)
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
            cast_id=event['id'], target_entities=[target],
            component_others=await session_component_others(db, session), metamagic=getattr(req, 'metamagic', None),
            feather_fall_source=getattr(req, 'feather_fall_source', None),
            spell_slot_level=getattr(req, 'spell_slot_level', None))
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
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    from services.combat_hazard_decision_service import hazard_choice_response
    from services.combat_hazard_service import hazard_result_to_log_text

    frame, record = require_shove_hazard(session, combat, character, req, continuation)
    root = deepcopy(record.response)
    clear_absent_hazard_position(combat, character, session=session)
    hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    narration = hazard_result_to_log_text(hazard)
    if not prompt:
        _log_hazard(db, session, hazard, narration)
    response = hazard_choice_response(character, req, hazard, save, narration, prompt=prompt,
        concentration=True, control_damage='hazard_control_checkpoint' in continuation)
    response.update(actor_id=str(character.id), actor_name=character.name)
    _, response = await _remember_results(db, session, combat, frame, root, target=character,
        character=character, req=req, response=response, prompt=prompt)
    return await _publish(db, session, combat, response)
