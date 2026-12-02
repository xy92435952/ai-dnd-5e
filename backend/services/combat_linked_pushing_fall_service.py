"""Finish an authored fall in a paid Ready or opportunity attack."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, capture_fall, is_falling_under_protection, land_fall, offer_fall_reaction,
)
from services.combat_hazard_control_save_service import bind_fall_save, is_hazard_control_prompt
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import load_movement_actor, movement_value, refresh_movement_actor
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state


SOURCE = 'linked_pushing_fall'
STALE = '原反应推离的攻击、位置或坠落选择已经改变，请刷新。'


def _prompt_parent(pending):
    return {'linked_pushing_fall': True, 'movement_owner_id': str(pending['target_id']),
        'movement_depth': pending['attack_origin']['movement_depth'] + 1}


async def _target(db, session, identity):
    from services.combat_banishment_service import is_banished

    actor = await load_movement_actor(db, session, identity)
    if actor is None or is_banished(actor):
        raise HTTPException(409, STALE)
    return actor


async def _land(db, session, combat, pending, progress, target, event):
    from services.combat_pushing_service import _release_separated_grapples

    parent = _prompt_parent(pending)
    identity = event['target_id']
    hazard, prompt = await land_fall(db, session, combat, target, event,
        continuation={**parent, 'source': SOURCE, 'fall_event_id': event['id'],
            'pending_attack_id': pending['pending_attack_id'], 'cursor': progress['cursor']})
    progress['position'] = deepcopy(combat.entity_positions[identity])
    enemies = list((session.game_state or {}).get('enemies', []))
    released = await _release_separated_grapples(db, session, combat, enemies, identity, include_altitude=True)
    if released:
        progress['result']['target_results'].extend(released)
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        for entry in released:
            if entry['target_id'] == identity:
                hazard['conditions'] = deepcopy(entry['conditions'])
                if hazard.get('target_state'):
                    hazard['target_state']['conditions'] = deepcopy(entry['conditions'])
                break
    if prompt:
        parent['_linked_pushing_fall_concentration'] = True
        bind_fall_save(combat, identity, prompt, parent, result=hazard)
    else:
        _log_fall(db, session, hazard)
    return hazard, prompt


def _log_fall(db, session, hazard):
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=hazard_result_to_log_text(hazard), dice_result={'hazard': deepcopy(hazard)}))


def _protected_enemy_fall(event, effect):
    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'protected': True, 'final_damage': 0,
        'feather_fall': effect}


async def start_linked_pushing_fall(db, session, combat, pending, progress, target):
    """Check only a square that the paid push has actually entered."""
    from services.combat_banishment_service import is_banished

    identity = str(pending['target_id'])
    if (not target or is_banished(target) or identity != str(movement_value(target, 'id'))
            or is_falling_under_protection(session, combat, identity)):
        return False, None, None
    event = capture_fall(combat, target_id=identity, position=progress['position'])
    if not event:
        return False, None, None
    progress['drop_entered'] = True
    effect = None
    if isinstance(target, dict):
        from services.linked_pushing_feather_fall_counterspell_service import stage_enemy_linked_fall

        effect, prompt = await stage_enemy_linked_fall(db, session, combat, pending, progress, target, event)
        if prompt:
            progress.update(fall_event=event, fall_wait=prompt['instant_spell_id'])
            return True, None, prompt
        if effect and effect.get('outcome') == 'resolved':
            return True, _protected_enemy_fall(event, effect), None
        if effect:
            target = refresh_movement_actor(session, target)
    prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(pending))
    hazard = None
    if not prompt:
        hazard, prompt = await _land(db, session, combat, pending, progress, target, event)
        if effect:
            hazard['feather_fall'] = effect
    if prompt:
        progress['fall_event'] = event
        progress['fall_wait'] = prompt['pending_reaction_id']
    return True, hazard, prompt


def _require_frame(combat, owner, depth, wait_id, *, allow_absent=False):
    frame = movement_frame(combat, owner, depth) if owner and type(depth) is int and depth >= 1 else None
    source = (frame or {}).get('source') or {}
    if (not frame or frame.get('kind') != 'pushing' or source.get('kind') != 'movement_hit'
            or frame.get('phase') != 'hazard' or frame.get('turn_token') != turn_token(combat) or not wait_id):
        raise HTTPException(409, STALE)
    progress, attack = frame['progress'], frame['pending']
    origin, maneuver = attack.get('attack_origin') or {}, attack.get('maneuver') or {}
    event = progress.get('fall_event') or {}
    cursor, path = progress.get('cursor'), (progress.get('plan') or {}).get('path') or []
    live = (combat.entity_positions or {}).get(owner)
    if (not source.get('pending_attack_id') or not attack.get('hit')
            or attack.get('pending_attack_id') != source['pending_attack_id'] or str(attack.get('target_id')) != owner
            or maneuver.get('name') != 'pushing' or str(maneuver.get('source_id')) != source.get('owner_id')
            or origin.get('kind') != 'movement_attack' or origin.get('movement_depth') != depth - 1
            or origin.get('movement_owner_id') != source.get('parent_owner_id')
            or source.get('parent_depth') != depth - 1 or not movement_frame(combat, source['parent_owner_id'], depth - 1)
            or progress.get('phase') != 'hazard' or not progress.get('drop_entered') or progress.get('fall_wait') != wait_id
            or type(cursor) is not int or not 0 <= cursor < len(path) or progress['result'].get('path') != path[:cursor + 1]
            or progress['result'].get('distance_ft') != 5 * (cursor + 1)
            or not event.get('id') or event.get('combat_id') != str(combat.id) or event.get('turn_token') != frame['turn_token']
            or event.get('target_id') != owner or event.get('position') != path[cursor]
            or progress.get('position') != frame['origin']
            or ((live is not None or not allow_absent) and live != frame['origin'])):
        raise HTTPException(409, STALE)
    return event, frame


def require_linked_pushing_fall(combat, pending, *, wait_id=None):
    owner = pending.get('movement_owner_id')
    event, frame = _require_frame(combat, owner, pending.get('movement_depth'), wait_id or pending.get('pending_reaction_id'))
    cell = authored_drop_at(combat, event['position'])
    if (pending.get(SOURCE) is not True or pending.get('trigger') != TRIGGER
            or pending.get('combat_id') != event['combat_id'] or pending.get('target_id') != owner
            or (pending.get(PRIVATE) or {}).get('event') != event or frame['origin'] != event['position']
            or not cell or cell['landing_z_ft'] != event['landing_z_ft'] or cell['label'] != event['label']):
        raise HTTPException(409, STALE)
    return event, frame


def require_enemy_linked_fall(combat, owner, depth, wait_id):
    from services.combat_linked_pushing_hazard_service import supports_linked_enemy_hazard

    event, frame = _require_frame(combat, owner, depth, wait_id)
    attack = frame['pending']
    point = event['position']
    cell = authored_drop_at(combat, point)
    if (depth != 1 or not supports_linked_enemy_hazard(combat, attack)
            or frame['origin'] != point or not cell or cell['landing_z_ft'] != event['landing_z_ft']
            or cell['label'] != event['label']):
        raise HTTPException(409, STALE)
    return event, frame


def require_linked_pushing_concentration(combat, continuation, *, wait_id=None):
    identity = continuation['movement_owner_id']
    if wait_id is None:
        wait_id = (get_turn_state(combat, identity).get('pending_indomitable') or {}).get('pending_reaction_id')
    event, frame = _require_frame(combat, identity, continuation['movement_depth'], wait_id, allow_absent=True)
    hazard = continuation.get('completed_hazard') or {}
    landing = {**event['position'], 'z': event['landing_z_ft']}
    if (continuation.get('source') != SOURCE or not continuation.get('hazard_concentration')
            or continuation.get('fall_event_id') != event['id'] or continuation.get('turn_token') != event['turn_token']
            or continuation.get('pending_attack_id') != frame['pending']['pending_attack_id']
            or continuation.get('cursor') != frame['progress']['cursor']
            or hazard.get('trigger') != TRIGGER or hazard.get('target_id') != identity
            or continuation.get('position') != landing or frame['origin'] != landing):
        raise HTTPException(409, STALE)
    return event, frame


def _save_outcome(combat, frame, event, hazard, prompt):
    from services.combat_movement_pushing_service import sync_push_parent_positions

    owner = event['target_id']
    progress = frame['progress']
    progress['position'] = frame['origin'] = deepcopy((combat.entity_positions or {}).get(owner))
    if prompt:
        progress['fall_wait'] = prompt['pending_reaction_id']
    else:
        progress.pop('fall_wait', None)
        progress.pop('fall_event', None)
        progress['phase'] = frame['phase'] = 'ready'
        if hazard:
            progress['result']['hazards'].append(deepcopy(hazard))
    frame['prompt'] = deepcopy(prompt)
    save_movement_frame(combat, owner, frame)
    sync_push_parent_positions(combat, frame['pending'])


def _require_choice(combat, caster, req, pending):
    caster_id = str(caster.id)
    if (req.reaction_type not in {'feather_fall', 'decline'} or req.pending_spell_id
            or req.character_id != caster_id or pending.get('reactor_character_id') != caster_id
            or req.combat_id != str(combat.id) or req.pending_reaction_id != pending.get('pending_reaction_id')
            or req.target_id not in {None, pending.get('target_id')}):
        raise HTTPException(409, STALE)


async def _finish_choice(db, session, combat, caster, req, pending, event, frame, target, *, effect=None):
    hazard = prompt = None
    protected = effect is not None and not effect.get('counterspelled') and effect.get('outcome') != 'cancelled'
    if protected:
        effect['protected'] = True
        narration = f'{caster.name}施放羽落术，{movement_value(target, "name", "坠落者")}开始缓慢下降。'
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
    else:
        declined = [*pending[PRIVATE]['declined'], str(caster.id)]
        prompt = await offer_fall_reaction(db, session, combat, event, target,
            parent=_prompt_parent(frame['pending']), declined=declined)
        if prompt:
            narration = '等待下一位可施放羽落术的角色决定。'
        else:
            hazard, prompt = await _land(db, session, combat, frame['pending'], frame['progress'], target, event)
            narration = hazard_result_to_log_text(hazard)
            if is_hazard_control_prompt(prompt):
                narration += ' 坠落伤害已结算，等待持续效果的受伤豁免选择。'
            elif prompt:
                narration += ' 坠落伤害已结算，等待专注豁免选择。'
        if effect is not None:
            reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
            narration = f'{caster.name}的羽落术{reason}。{narration}'
    _save_outcome(combat, frame, event, hazard, prompt)
    waiting_fall = bool(prompt and prompt.get('trigger') == TRIGGER)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': event['target_id'],
        'reaction_prompt': prompt, 'pending_movement': bool(prompt), 'pending_counterspell': False,
        'pending_damage': waiting_fall, 'pending_defense': waiting_fall,
        'pending_save': bool(prompt) and not waiting_fall, 'remaining_slots': dict(caster.spell_slots or {}),
        **({'pending_after_damage': True} if is_hazard_control_prompt(prompt) else {}),
        'narration': narration, 'reaction_effect': effect if protected else {**(effect or {}), 'hazard': hazard},
        **({'dice_result': {'hazard': hazard}} if hazard else {})}


async def finish_enemy_linked_fall(db, session, combat, event, frame, *, effect, previous_effect=None):
    target = await _target(db, session, event['target_id'])
    outcome = effect.get('outcome')
    if not isinstance(target, dict) or outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, STALE)
    name = movement_value(target, 'name', '坠落者')
    caster_name = effect.get('caster_name') or name
    hazard = prompt = None
    protected = outcome == 'resolved'
    if protected:
        effect = {**effect, 'protected': True}
        hazard = _protected_enemy_fall(event, effect)
        narration = (f'{caster_name}施放羽落术，开始缓慢下降。' if effect.get('caster_id') == event['target_id']
            else f'{caster_name}施放羽落术，{name}开始缓慢下降。')
    else:
        prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(frame['pending']))
        reason = '已失效' if outcome == 'cancelled' else '被反制'
        narration = f'{caster_name}的羽落术{reason}。'
        if prompt:
            narration += '等待下一位可施放羽落术的角色决定。'
        else:
            hazard, prompt = await _land(db, session, combat, frame['pending'], frame['progress'], target, event)
            hazard['feather_fall'] = effect
            narration += hazard_result_to_log_text(hazard)
    _save_outcome(combat, frame, event, hazard, prompt)
    waiting_fall = bool(prompt and prompt['trigger'] == TRIGGER)
    reaction_effect = effect if protected else {**effect, 'hazard': hazard}
    if previous_effect:
        reaction_effect = {**previous_effect, 'hazard': hazard}
    return {'action': 'reaction', 'attack_roll_resumed': True, 'target_id': event['target_id'],
        'reaction_prompt': prompt, 'pending_movement': bool(prompt), 'pending_counterspell': False,
        'pending_damage': waiting_fall, 'pending_defense': waiting_fall,
        'pending_save': bool(prompt) and not waiting_fall, 'narration': narration,
        'reaction_effect': reaction_effect,
        **({'dice_result': {'hazard': hazard}} if hazard and not protected else {})}


async def require_linked_pushing_parent(db, session, combat, owner, frame):
    from services.combat_command_service import combat_receipt
    from services.combat_ready_move_continuation_service import parent_frames

    chain = await parent_frames(db, session, combat, owner, frame)
    attack = frame['pending']
    if choice := attack['attack_origin'].get('_paid_pushing_reaction_id'):
        row = combat_receipt(session, f'reaction:{choice}')
        if (not row or not row.response or row.combat_id != str(combat.id)
                or row.actor_character_id != frame['source']['owner_id']
                or row.response.get('reaction_type') != 'pushing_attack'
                or row.response.get('pending_reaction_id') != choice or not row.response.get('pending_movement')):
            raise HTTPException(409, '原反应推离的已付战技回执已经改变，请刷新。')
    return chain


async def resolve_linked_pushing_fall(db, *, session, combat, caster, req, pending):
    _require_choice(combat, caster, req, pending)
    event, frame = require_linked_pushing_fall(combat, pending)
    identity, caster_id = event['target_id'], str(caster.id)
    await require_linked_pushing_parent(db, session, combat, identity, frame)
    target = await _target(db, session, identity)
    state = get_turn_state(combat, caster_id)
    if state.get('pending_attack_reaction') != pending:
        raise HTTPException(409, STALE)
    if req.reaction_type == 'decline':
        state.pop('pending_attack_reaction')
        save_turn_state(combat, caster_id, state)
        return await _finish_choice(db, session, combat, caster, req, pending, event, frame, target)

    from services.combat_feather_fall_service import begin_combat_feather_fall, prepare_combat_feather_fall
    from services.combat_reaction_spell_timing_service import record_reaction_spell, require_reaction_spell_timing
    from services.feather_fall_service import FeatherFallError
    from services.linked_pushing_feather_fall_counterspell_service import counter_prompt, stage
    from services.spell_component_service import session_component_others

    require_reaction_spell_timing(combat, caster_id, state)
    try:
        snapshot = prepare_combat_feather_fall(session, combat, event, [target])
        payment = begin_combat_feather_fall(session, combat, caster, snapshot, [identity],
            cast_id=event['id'], target_entities=[target],
            component_others=await session_component_others(db, session), metamagic=getattr(req, 'metamagic', None),
            feather_fall_source=getattr(req, 'feather_fall_source', None),
            spell_slot_level=getattr(req, 'spell_slot_level', None))
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    state = get_turn_state(combat, caster_id)
    record_reaction_spell(combat, caster_id, state)
    save_turn_state(combat, caster_id, state)
    window = await stage(db, session=session, combat=combat, caster=caster, req=req,
        pending=pending, payment=payment, snapshot=snapshot)
    if not window.reactor_id:
        return await complete_paid_linked_pushing_fall(db, session=session, combat=combat,
            caster=caster, req=req, window=window)
    return {'action': 'reaction', 'reaction_type': req.reaction_type, 'reaction_resolved': True,
        'pending_reaction_id': req.pending_reaction_id, 'target_id': identity, 'pending_movement': True,
        'pending_counterspell': True, 'pending_damage': True, 'pending_defense': True,
        'remaining_slots': dict(caster.spell_slots or {}), 'reaction_prompt': await counter_prompt(db, session, combat, window),
        'narration': f'{caster.name}已支付羽落术费用，等待反制。坠落伤害尚未结算。'}


async def complete_paid_linked_pushing_fall(db, *, session, combat, caster, req, window):
    from services.combat_feather_fall_service import (cancel_combat_feather_fall_payment,
        feather_fall_payment_summary, finish_combat_feather_fall)
    from services.feather_fall_service import FeatherFallError
    from services.move_feather_fall_counterspell_service import finish_window

    if window.reactor_id or window.outcome not in {'resolved', 'countered', 'cancelled'}:
        raise HTTPException(409, '原羽落术尚未完成反制结算。')
    pending = window.pending_snapshot
    _require_choice(combat, caster, req, pending)
    event, frame = require_linked_pushing_fall(combat, pending, wait_id=window.pending_spell_id)
    owner = event['target_id']
    target = await _target(db, session, owner)
    snapshot, payment = window.cast_state['fall_snapshot'], window.cast_state['payment']
    try:
        if window.outcome == 'cancelled':
            cancel_combat_feather_fall_payment(session, combat, event['id'], str(caster.id), snapshot, [owner], payment)
            effect = feather_fall_payment_summary(payment)
            effect.update(outcome='cancelled', feather_fall_descents=[])
        else:
            effect = finish_combat_feather_fall(session, combat, caster, snapshot, [owner], cast_id=event['id'],
                target_entities=[target], payment=payment, countered=window.outcome == 'countered')
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    finish_window(db, session, combat, window)
    if window.events or window.choices:
        effect.update(outcome=window.outcome, counterspell_events=deepcopy(window.events))
    return await _finish_choice(db, session, combat, caster, req, pending, event, frame, target, effect=effect)


async def resume_linked_pushing_concentration(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    from services.combat_hazard_decision_service import hazard_choice_response

    event, frame = require_linked_pushing_concentration(combat, continuation, wait_id=req.pending_reaction_id)
    if str(character.id) != event['target_id'] or not hazard_position_matches(combat, character, continuation):
        raise HTTPException(409, STALE)
    hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    fields = {**_prompt_parent(frame['pending']), '_linked_pushing_fall_concentration': True}
    bind_fall_save(combat, str(character.id), prompt, fields, result=hazard)
    _save_outcome(combat, frame, event, hazard, prompt)
    if not prompt:
        _log_fall(db, session, hazard)
    return hazard_choice_response(character, req, hazard, save, hazard_result_to_log_text(hazard),
        prompt=prompt, concentration=True, control_damage='hazard_control_checkpoint' in continuation)
