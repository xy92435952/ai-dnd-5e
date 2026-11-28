"""Keep a mapped Arcane Charge fall attached to its already executed teleport."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.arcane_charge_hazard_service import update_charge_feature_receipt
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, land_fall, offer_fall_reaction,
)
from services.combat_hazard_decision_service import hazard_choice_response
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.session_access_service import assert_character_in_session
from services.state_revision_service import combat_revision_after_commit, commit_revisioned

FRAME = '_arcane_charge_fall'
OWNER = 'arcane_charge_fall_owner_id'
COUNTER = 'arcane_charge_feather_fall_counterspell'


def charge_fall_frame(combat, target_id):
    return get_turn_state(combat, target_id).get(FRAME)


def _save_frame(combat, target_id, frame):
    state = get_turn_state(combat, target_id)
    if frame is None:
        state.pop(FRAME, None)
    else:
        state[FRAME] = deepcopy(frame)
    save_turn_state(combat, target_id, state)


def save_charge_fall_wait(combat, target_id, wait_id):
    frame = charge_fall_frame(combat, target_id)
    if not frame:
        raise HTTPException(409, '奥能冲锋的原坠落已改变，请刷新。')
    _save_frame(combat, target_id, {**frame, 'wait_id': wait_id})


def _current_charge(combat, event, position):
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    target_id = event['target_id']
    return (event['combat_id'] == str(combat.id)
        and 0 <= index < len(order) and str(order[index]['character_id']) == target_id
        and event['turn_token'] == turn_token(combat)
        and get_turn_state(combat, target_id).get('arcane_charge_used')
        and (combat.entity_positions or {}).get(target_id) == position)


def validate_charge_fall(combat, req, pending, *, wait_id=None):
    target_id = pending.get(OWNER)
    event = (pending.get(PRIVATE) or {}).get('event')
    frame = charge_fall_frame(combat, target_id)
    cell = authored_drop_at(combat, event['position']) if event else None
    if (not frame or not event or frame.get('event') != event or event['target_id'] != target_id
            or frame.get('stage') != 'fall' or frame.get('wait_id') != (wait_id or req.pending_reaction_id)
            or not _current_charge(combat, event, event['position'])
            or cell is None or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']
            or pending.get('trigger') != TRIGGER or req.reaction_type not in {'feather_fall', 'decline'}
            or req.pending_spell_id or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.combat_id != str(combat.id) or req.character_id != pending.get('reactor_character_id')
            or req.target_id not in {None, target_id}):
        raise HTTPException(409, '奥能冲锋的原落点、回合或反应已改变，请刷新。')
    return event, frame


def _feature_receipt(session, combat, frame, wait_id):
    command = frame['feature_request']
    target_id = frame['event']['target_id']
    row = combat_receipt(session, frame['feature_key'])
    if (not command or command.get('feature_name') != 'arcane_charge'
            or command.get('entity_id') not in {None, target_id}
            or not row or not row.response or row.combat_id != str(combat.id)
            or row.actor_character_id != target_id or row.fingerprint != combat_command_fingerprint(command)
            or row.response.get('feature') != 'arcane_charge'):
        return None
    prompt = row.response.get('reaction_prompt') or {}
    identity = prompt.get('instant_spell_id') if prompt.get(COUNTER) else prompt.get('pending_reaction_id')
    return row if wait_id and wait_id == identity else None


def require_charge_fall_parent(session, combat, frame, *, wait_id):
    row = _feature_receipt(session, combat, frame, wait_id)
    if row is None:
        raise HTTPException(409, '奥能冲锋的原命令回执或等待阶段已改变，请刷新。')
    return row


async def _target(db, session, target_id):
    target = await db.get(Character, target_id)
    if target is None or is_banished(target):
        raise HTTPException(409, '原奥能冲锋的坠落目标已经离开战场。')
    await assert_character_in_session(target, session, db)
    return target


def _landing(event):
    return {**event['position'], 'z': event['landing_z_ft']}


def _protected(character, event):
    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'target_name': character.name,
        'position': deepcopy(event['position']), 'label': event['label'], 'protected': True}


def _log_hazard(db, session, hazard):
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=hazard_result_to_log_text(hazard), dice_result={'hazard': hazard}))


def _continuation(frame):
    return {'source': 'arcane_charge', 'arcane_charge_fall_id': frame['event']['id'], **{
        key: deepcopy(frame[key]) for key in ('feature_key', 'feature_request', 'feature_narration')}}


async def _land_charge_fall(db, session, combat, target, event, frame):
    from services.combat_pushing_service import _release_separated_grapples

    hazard, prompt = await land_fall(db, session, combat, target, event, continuation=_continuation(frame))
    hazard['position'] = _landing(event)
    identity = event['target_id']
    enemies = list((session.game_state or {}).get('enemies', []))
    released = await _release_separated_grapples(db, session, combat, enemies, identity, include_altitude=True)
    if released:
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        hazard['grapple_updates'] = released
        for entry in released:
            if entry['target_id'] == identity:
                hazard['conditions'] = deepcopy(entry['conditions'])
                hazard['target_state'].update({key: deepcopy(entry[key]) for key in ('conditions', 'condition_durations')})
                break
    if prompt:
        state = get_turn_state(combat, identity)
        state['pending_indomitable']['continuation']['completed_hazard'] = deepcopy(hazard)
        save_turn_state(combat, identity, state)
    else:
        _log_hazard(db, session, hazard)
    return hazard, prompt


async def begin_charge_fall(db, *, session, combat, character, position, feature_key, feature_request, feature_narration):
    event = capture_fall(combat, target_id=character.id, position=position)
    if not event:
        return False, None, None
    if is_falling_under_protection(session, combat, event['target_id']):
        return True, _protected(character, event), None
    frame = {'event': event, 'feature_key': feature_key, 'feature_request': deepcopy(feature_request),
        'feature_narration': feature_narration, 'reactor_receipts': []}
    prompt = await offer_fall_reaction(db, session, combat, event, character, parent={OWNER: event['target_id']})
    if prompt:
        _save_frame(combat, character.id, {**frame, 'stage': 'fall', 'wait_id': prompt['pending_reaction_id']})
        return True, None, prompt
    result, prompt = await _land_charge_fall(db, session, combat, character, event, frame)
    if prompt:
        _save_frame(combat, character.id, {**frame, 'stage': 'concentration', 'wait_id': prompt['pending_reaction_id']})
    return True, result, prompt


def _wait_fields(prompt):
    counter = bool(prompt and prompt.get(COUNTER))
    damage = counter or bool(prompt and prompt.get('trigger') == TRIGGER)
    return {'pending_save': bool(prompt) and not damage, 'pending_damage': damage, 'pending_defense': damage,
        'pending_counterspell': counter, 'reaction_prompt': prompt, 'player_can_react': bool(prompt)}


def _character_state(combat, character):
    from api.combat.class_features import _class_feature_entity_state

    return {**_class_feature_entity_state(character),
        'position': deepcopy((combat.entity_positions or {}).get(str(character.id)))}


async def _reply(db, session, combat, caster, target, req, *, prompt=None, hazard=None, effect=None, narration,
        cleanup=False):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_move_continuation_service import public_move_state
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService

    over, outcome = False, None
    if cleanup and not prompt:
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=CombatService().check_combat_over)
    caster_id = str(caster.id)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'actor_id': caster_id, 'actor_name': caster.name,
        'actor_state': _character_state(combat, caster), 'target_state': _character_state(combat, target),
        'target_id': str(target.id), 'target_name': target.name, 'narration': narration,
        'turn_state': public_move_state(get_turn_state(combat, caster_id)), 'remaining_slots': dict(caster.spell_slots or {}),
        'class_resources': deepcopy(caster.class_resources or {}), 'entity_positions': deepcopy(combat.entity_positions),
        'combat_over': over, 'outcome': outcome, 'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=caster_id),
        **({'reaction_effect': {**(effect or {}), **({'hazard': hazard} if hazard else {})}} if effect or hazard else {}),
        **({'dice_result': {'hazard': hazard}} if hazard and not hazard.get('protected') else {}),
        **_wait_fields(prompt)}


def _sync_child_receipts(session, combat, frame, response, hazard):
    shared = ('pending_save', 'pending_damage', 'pending_defense', 'pending_counterspell', 'reaction_prompt',
        'player_can_react', 'target_state', 'entity_positions', 'combat_over', 'outcome', 'combat_revision',
        'combat', 'concentration_check')
    for origin in frame['reactor_receipts']:
        row = combat_receipt(session, origin['key'])
        if (not row or not row.response or row.actor_character_id != origin['actor_id']
                or row.combat_id != str(combat.id) or row.fingerprint != combat_command_fingerprint(origin['payload'])):
            continue
        previous = deepcopy(row.response)
        previous.update({key: deepcopy(response[key]) for key in shared if key in response})
        if origin['actor_id'] == response.get('actor_id'):
            for key in ('actor_state', 'turn_state', 'class_resources'):
                if key in response:
                    previous[key] = deepcopy(response[key])
        if hazard:
            previous['reaction_effect'] = {**(previous.get('reaction_effect') or {}), 'hazard': deepcopy(hazard)}
            if not hazard.get('protected'):
                previous['dice_result'] = {**(previous.get('dice_result') or {}), 'hazard': deepcopy(hazard)}
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=origin['actor_id'], payload=origin['payload'], response=previous)


def _child_receipt(caster, req):
    return {'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(caster.id),
        'payload': reaction_command_payload(req)}


def _save_choice(session, combat, caster, target, req, frame, response, *, previous, hazard=None):
    update_charge_feature_receipt(session, combat, target, key=frame['feature_key'],
        command=frame['feature_request'], previous=previous, response=response,
        base_narration=frame['feature_narration'], hazard=hazard)
    _sync_child_receipts(session, combat, frame, response, hazard)
    receipt = _child_receipt(caster, req)
    remember_combat_response(session, combat_id=str(combat.id), response=response, **receipt)


async def waiting_charge_cast(db, session, combat, caster, req, frame, *, prompt):
    previous = require_charge_fall_parent(session, combat, frame, wait_id=req.pending_reaction_id)
    target = await _target(db, session, frame['event']['target_id'])
    response = await _reply(db, session, combat, caster, target, req, prompt=prompt,
        narration=' 已支付羽落术费用，正在等待反制。')
    _save_choice(session, combat, caster, target, req, frame, response, previous=previous)
    return response


async def settle_charge_fall(db, session, combat, caster, req, pending, fall, frame, *, effect=None):
    target_id = fall['target_id']
    live = charge_fall_frame(combat, target_id)
    wait_id = live['wait_id'] if live else None
    if not live or live.get('event') != fall:
        raise HTTPException(409, '奥能冲锋的原坠落等待已改变，请刷新。')
    previous_prompt = combat_receipt(session, frame['feature_key'])
    prior = (previous_prompt.response.get('reaction_prompt') or {}) if previous_prompt and previous_prompt.response else {}
    # An automatic enemy Counterspell can close this window before any client sees it.
    receipt_wait = wait_id if prior.get(COUNTER) else req.pending_reaction_id
    previous = require_charge_fall_parent(session, combat, frame, wait_id=receipt_wait)
    target = await _target(db, session, target_id)
    result = prompt = None
    if ((effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled')
            or is_falling_under_protection(session, combat, target_id)):
        result = _protected(target, fall)
        narration = f' {target.name}受羽落术保护，开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration.strip()))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, fall, target, parent={OWNER: target_id}, declined=declined)
        if prompt:
            narration = ' 等待下一位可施放羽落术的角色决定。'
        else:
            result, prompt = await _land_charge_fall(db, session, combat, target, fall, frame)
            narration = hazard_result_to_log_text(result)
        if effect and effect.get('counterspelled'):
            narration = f' {caster.name}的羽落术被反制。{narration}'
    if prompt:
        _save_frame(combat, target_id, {**frame, 'wait_id': prompt['pending_reaction_id'],
            'stage': 'fall' if prompt['trigger'] == TRIGGER else 'concentration',
            'reactor_receipts': [*frame['reactor_receipts'], _child_receipt(caster, req)]})
    else:
        _save_frame(combat, target_id, None)
    response = await _reply(db, session, combat, caster, target, req, prompt=prompt, hazard=result,
        effect=effect, narration=narration, cleanup=True)
    _save_choice(session, combat, caster, target, req, frame, response, previous=previous, hazard=result)
    return response


async def resume_charge_fall_concentration(db, *, session, combat, character, req, continuation, save):
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate

    frame = charge_fall_frame(combat, character.id)
    fall = frame['event'] if frame else None
    if (not fall or frame.get('stage') != 'concentration' or frame['wait_id'] != req.pending_reaction_id
            or _continuation(frame) != {key: continuation.get(key) for key in _continuation(frame)}
            or continuation.get('position') != _landing(fall) or not _current_charge(combat, fall, _landing(fall))
            or not continuation.get('completed_hazard')):
        raise HTTPException(409, '奥能冲锋坠落后的原专注等待已改变，请刷新。')
    previous = require_charge_fall_parent(session, combat, frame, wait_id=req.pending_reaction_id)
    hazard = {**deepcopy(continuation['completed_hazard']), 'position': _landing(fall)}
    _save_frame(combat, character.id, None)
    _log_hazard(db, session, hazard)
    narration = hazard_result_to_log_text(hazard)
    response = await _reply(db, session, combat, character, character, req, hazard=hazard,
        narration=narration, cleanup=True)
    saving = hazard_choice_response(character, req, hazard, save, narration, concentration=True)
    response.update({key: saving[key] for key in ('action', 'reaction_effect', 'dice_result', 'dice_roll',
        'concentration_check', 'cancelled', 'cancellation_reason', 'cancelled_action') if key in saving})
    _save_choice(session, combat, character, character, req, frame, response, previous=previous, hazard=hazard)
    over = response['combat_over']
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(**response), db=db)
    return response


async def cancel_charge_fall(db, session, combat, frame, *, prompt_id, closing_combat=False):
    fall = frame['event']
    target_id = fall['target_id']
    live = charge_fall_frame(combat, target_id)
    if not live or live.get('event') != fall or live.get('wait_id') != prompt_id:
        return
    _save_frame(combat, target_id, None)
    target = await db.get(Character, target_id)
    if target is None:
        return
    try:
        await assert_character_in_session(target, session, db)
    except HTTPException as error:
        if error.status_code != 403:
            raise
        return
    from api.combat._shared import _build_combat_snapshot
    previous = _feature_receipt(session, combat, frame, prompt_id)
    over = closing_combat or not session.combat_active
    result = {'trigger': TRIGGER, 'target_id': target_id, 'label': fall['label'],
        'cancelled': True, 'applied': False, 'final_damage': 0}
    response = {**_wait_fields(None), 'target_state': _character_state(combat, target),
        'combat_over': over, 'outcome': None, 'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=target_id),
        'entity_positions': deepcopy(combat.entity_positions),
        'narration': ' 原奥能冲锋坠落已失效。'}
    if previous:
        update_charge_feature_receipt(session, combat, target, key=frame['feature_key'],
            command=frame['feature_request'], previous=previous, response=response,
            base_narration=frame['feature_narration'], hazard=result)
    _sync_child_receipts(session, combat, frame, response, result)
