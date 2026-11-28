"""Durable contacts for movement compelled by a turn-start Confusion roll."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import GameLog
from services.combat_action_rules_service import action_blocking_reasons
from services.combat_confusion_service import (
    _plan_random_movement, _spend_turn_control, build_confusion_turn_log,
)
from services.combat_core_spell_service import field
from services.combat_hazard_decision_service import hazard_wait_identity, hazard_with_choice
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import refresh_movement_actor
from services.combat_turn_start_effect_service import save_turn_start_effects, turn_start_effects
from services.combat_turn_state_service import get_turn_state, save_turn_state

CONTACT = 'confusion_contacts'


def waiting_confusion_contact(combat, prompt):
    if not prompt:
        return False
    from services.combat_confusion_opportunity_service import KIND
    from services.combat_movement_frame_service import movement_frame

    frame = turn_start_effects(combat).get(CONTACT) or {}
    opportunity = movement_frame(combat, frame.get('owner'), 0) if frame.get('owner') else None
    if opportunity and opportunity.get('kind') == KIND and opportunity.get('prompt'):
        return hazard_wait_identity(opportunity['prompt']) == hazard_wait_identity(prompt)
    return bool(frame.get('wait') and frame['wait'] == hazard_wait_identity(prompt))


def require_confusion_turn_receipt(session, combat, after, wait_id):
    from services.combat_command_service import combat_receipt, replay_combat_response

    origin = after['origin']
    receipt = combat_receipt(session, origin['key'])
    hazard = ((receipt.response or {}).get('turn_start_hazard') or {}) if receipt else {}
    if (not receipt or receipt.combat_id != str(combat.id) or receipt.actor_character_id != origin['actor_id']
            or hazard.get('pending_reaction_id') != wait_id):
        raise HTTPException(409, '原混乱术移动的回合回执已经改变，请刷新。')
    replay_combat_response(receipt, origin['payload'])


def confusion_contact_matches(combat, entity_id, continuation, wait_id):
    frame = turn_start_effects(combat).get(CONTACT) or {}
    return (frame.get('owner') == str(entity_id) and frame.get('cursor') == continuation['confusion_step']
        and frame.get('position') == continuation['position'] and frame.get('wait') == wait_id)


def complete_confusion_contact(db, session, combat, frame, result):
    final = None
    if result:
        from services.combat_fall_move_service import TRIGGER as FALL_TRIGGER

        trigger = FALL_TRIGGER if result.get('trigger') == FALL_TRIGGER else 'movement'
        final = {**deepcopy(result), 'trigger': trigger, 'confusion_contact': True}
        if not final.get('protected'):
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=hazard_result_to_log_text(final), dice_result={'hazard': final}))
    frame.update(prompt=None, wait=None)
    if final:
        frame['last_contact'] = final
    save_turn_start_effects(combat, **{CONTACT: frame})


def resolve_saved_confusion_contact(db, session, combat, entity_id, continuation, wait_id, result, prompt):
    if not confusion_contact_matches(combat, entity_id, continuation, wait_id):
        raise HTTPException(409, '原混乱术移动格或回执已经改变，请刷新。')
    frame = turn_start_effects(combat)[CONTACT]
    if 'ready_step' not in frame:
        # A saved pre-Ready contact already paid the entered step.
        movement = get_turn_state(combat, entity_id)['confusion_turn']['movement']
        path = movement['path']
        previous = path[-2] if len(path) > 1 else movement['from']
        frame['ready_step'] = {'target_id': entity_id, 'from': previous, 'to': continuation['position']}
    if prompt:
        frame.update(prompt=prompt, wait=hazard_wait_identity(prompt))
        save_turn_start_effects(combat, **{CONTACT: frame})
    else:
        complete_confusion_contact(db, session, combat, frame, result)


def _finish(db, session, combat, owner, actor, moved, frame):
    state = get_turn_state(combat, owner)
    state['confusion_turn']['movement'] = moved
    _spend_turn_control(state)
    save_turn_state(combat, owner, state)
    updates = {CONTACT: None, 'confusion_complete': True}
    if frame and frame['cursor']:
        # Entering the final square is the turn's ordinary contact, even when
        # that tile had no hazard. The boundary must never roll it a second time.
        updates.update(ordinary_hazard_complete=True, ordinary_hazard=frame['last_contact'])
    save_turn_start_effects(combat, **updates)
    result = state['confusion_turn']
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=build_confusion_turn_log(field(actor, 'name', owner), result), dice_result={'confusion': result}))


def _return_pending(combat):
    from services.combat_banishment_return_hazard_service import _current_turn, _events, event_turn

    return any(event_turn(event) == _current_turn(combat) and event['status'] != 'complete'
        for event in _events(combat))


async def advance_confusion_contacts(db, session, combat, entity_id, actor, after):
    from services.banishment_world_service import present_in_scene
    from services.combat_confusion_fall_service import fall_after_confusion_step
    from services.combat_confusion_opportunity_service import KIND, opportunity_before_confusion_step
    from services.combat_fall_move_service import authored_drop_at, is_falling_under_protection
    from services.combat_confusion_ready_service import ready_after_confusion_step
    from services.combat_movement_frame_service import movement_frame, take_movement_frame
    from services.mending_contact_events_service import forget_displaced_contacts

    state = get_turn_state(combat, entity_id)
    moved = state['confusion_turn']['movement']
    frame = turn_start_effects(combat).get(CONTACT)
    if not frame:
        if 'steps' in moved:
            # Pre-upgrade saves can already contain the committed random move.
            _finish(db, session, combat, entity_id, actor, moved, None)
            return None
        plan = _plan_random_movement(combat, entity_id, actor, combat.entity_positions or {}, state,
            direction_index=moved['direction_index'])
        frame = {'owner': entity_id, 'path': plan.get('path', []), 'cursor': 0, 'position': plan.get('from'),
            'prompt': None, 'wait': None, 'last_contact': None}
        moved = {**plan, 'applied': False, 'to': plan.get('from'), 'path': [], 'steps': 0, 'movement_cost': 0}
        state['confusion_turn']['movement'] = moved
        save_turn_state(combat, entity_id, state)
        save_turn_start_effects(combat, **{CONTACT: frame})
    if frame['prompt']:
        return frame['prompt']

    while True:
        if frame.get('fall_pending'):
            prompt = await fall_after_confusion_step(db, session, combat, entity_id, frame, moved, after)
            if prompt or _return_pending(combat):
                return prompt
        if frame.get('ready_step'):
            prompt = await ready_after_confusion_step(db, session, combat, entity_id, frame, moved, after)
            if prompt or _return_pending(combat):
                return prompt
        if frame['cursor'] >= len(frame['path']) or moved.get('stop_reason') == 'fall':
            break
        actor = refresh_movement_actor(session, actor)
        positions = combat.entity_positions or {}
        origin = positions.get(entity_id)
        if (actor is None or field(actor, 'hp_current', 0) <= 0 or action_blocking_reasons(actor)
                or not present_in_scene(actor, session) or origin != frame['position']):
            break
        destination = frame['path'][frame['cursor']]
        state = get_turn_state(combat, entity_id)
        legal = _plan_random_movement(combat, entity_id, actor, positions, state,
            direction_index=moved['direction_index'], step_limit=1)
        if not legal.get('path') or destination != legal['path'][0]:
            break
        prompt, enter = await opportunity_before_confusion_step(db, session, combat, actor, entity_id,
            destination, after, moved)
        if prompt:
            return prompt
        if not enter:
            if _return_pending(combat) and not moved.get('stop_reason'):
                return None
            break
        actor = refresh_movement_actor(session, actor)
        positions = combat.entity_positions or {}
        state = get_turn_state(combat, entity_id)
        legal = _plan_random_movement(combat, entity_id, actor, positions, state,
            direction_index=moved['direction_index'], step_limit=1)
        if positions.get(entity_id) != origin or not legal.get('path') or destination != legal['path'][0]:
            break
        cost = legal['movement_cost']
        next_positions = {**positions, entity_id: destination}
        forget_displaced_contacts(session, positions, next_positions)
        combat.entity_positions = next_positions
        flag_modified(combat, 'entity_positions')
        frame.update(cursor=frame['cursor'] + 1, position=destination,
            ready_step={'target_id': entity_id, 'from': origin, 'to': destination})
        moved = {**moved, 'applied': True, 'to': destination, 'path': [*moved['path'], destination],
            'steps': frame['cursor'], 'movement_cost': moved['movement_cost'] + cost}
        state['movement_used'] += cost
        state['confusion_turn']['movement'] = moved
        save_turn_state(combat, entity_id, state)
        if authored_drop_at(combat, destination) and not is_falling_under_protection(session, combat, entity_id):
            frame['fall_pending'] = True
            save_turn_start_effects(combat, **{CONTACT: frame})
            continue
        save_turn_start_effects(combat, **{CONTACT: frame})
        result, prompt = await hazard_with_choice(db, session=session, combat=combat,
            entity_id=entity_id, position=destination, continuation={'source': 'turn_start',
                'confusion_step': frame['cursor'], 'position': destination, 'after': after})
        if prompt:
            frame.update(prompt=prompt, wait=hazard_wait_identity(prompt))
            save_turn_start_effects(combat, **{CONTACT: frame})
            return prompt
        complete_confusion_contact(db, session, combat, frame, result)
        if _return_pending(combat):
            return None

    opportunity = movement_frame(combat, entity_id, 0)
    if opportunity and opportunity.get('kind') == KIND:
        take_movement_frame(combat, entity_id, 0)
        if opportunity['opportunities']:
            moved.setdefault('opportunity_attacks', []).extend(opportunity['opportunities'])
    _finish(db, session, combat, entity_id, actor, moved, frame)
    return None
