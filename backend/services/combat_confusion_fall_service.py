"""Bind an authored fall to the exact edge paid by a Confusion turn."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_fall_move_service import TRIGGER
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_start_effect_service import turn_start_effects
from services.combat_turn_state_service import get_turn_state, save_turn_state


def matches_confusion_fall_step(combat, owner, frame):
    from services.combat_confusion_contact_service import CONTACT
    from services.combat_confusion_opportunity_service import KIND

    contact = turn_start_effects(combat).get(CONTACT) or {}
    source, step = frame.get('source') or {}, frame.get('step') or {}
    ready = contact.get('ready_step') or {}
    cursor = contact.get('cursor')
    moved = (get_turn_state(combat, owner).get('confusion_turn') or {}).get('movement') or {}
    return bool(frame.get('kind') == source.get('kind') == KIND
        and source.get('owner_id') == contact.get('owner') == str(owner)
        and frame.get('phase') == 'hazard' and frame.get('turn_token') == turn_token(combat)
        and frame.get('depth') == frame.get('ready_trigger_index') == 0
        and contact.get('fall_pending') is True and ready.get('target_id') == str(owner)
        and type(cursor) is int and 0 < cursor <= len(contact.get('path') or [])
        and frame.get('cursor') == cursor == moved.get('steps')
        and step.get('point') == contact['path'][cursor - 1] == contact['position'] == moved.get('to') == ready.get('to')
        and step.get('old') == ready.get('from') and step.get('old') != step.get('point')
        and step.get('fall_stops_route') is True and frame.get('plan') == {
            'path': contact['path'], 'direction_index': moved['direction_index']}
        and source.get('origin') == (frame.get('after') or {}).get('origin'))


async def settle_confusion_fall_event(db, session, combat, owner, frame, event, target, *, effect=None):
    from services.combat_fall_move_service import offer_fall_reaction
    from services.combat_reaction_move_fall_service import _land, _prompt_parent, _save_outcome
    from services.enemy_move_feather_fall_service import protected_enemy_fall

    hazard, prompt = None, None
    if effect and effect.get('outcome') == 'resolved':
        hazard = protected_enemy_fall(event, effect)
    else:
        prompt = await offer_fall_reaction(db, session, combat, event, target, parent=_prompt_parent(owner, 0))
        if prompt and effect:
            frame['step']['enemy_fall_effect'] = effect
        if not prompt:
            hazard, prompt = await _land(db, session, combat, target, event, owner_id=owner, depth=0, participant=0)
            if effect:
                hazard['feather_fall'] = effect
    frame['prompt'] = prompt
    _save_outcome(combat, frame, owner_id=owner, target_id=owner, hazard=hazard, prompt=prompt)
    return prompt


async def fall_after_confusion_step(db, session, combat, owner, contact, moved, after):
    from services.combat_confusion_contact_service import complete_confusion_contact
    from services.combat_confusion_opportunity_service import KIND
    from services.combat_fall_move_service import capture_fall, is_falling_under_protection
    from services.combat_reaction_move_fall_service import _target
    from services.enemy_confusion_feather_fall_service import stage_enemy_confusion_fall

    frame = movement_frame(combat, owner, 0)
    step = contact['ready_step']
    entered = step['to']
    if frame:
        if not matches_confusion_fall_step(combat, owner, frame):
            raise HTTPException(409, '混乱术原先支付的坠落格已经改变，请刷新。')
        if frame.get('prompt'):
            return frame['prompt']
        if frame.get('fall_wait'):
            raise HTTPException(409, '混乱术坠落还在等待原反应，请刷新。')
    else:
        event = capture_fall(combat, target_id=owner, position=entered)
        target = await _target(db, session, owner)
        if not event or target is None:
            # The creature may have left the scene before the contact resolved.
            contact.pop('fall_pending')
            complete_confusion_contact(db, session, combat, contact, None)
            return None
        frame = {'kind': KIND, 'phase': 'hazard', 'depth': 0, 'turn_token': turn_token(combat),
            'source': {'kind': KIND, 'owner_id': owner, 'origin': deepcopy(after['origin'])},
            'after': deepcopy(after), 'origin': deepcopy(entered), 'cursor': contact['cursor'],
            'plan': {'path': deepcopy(contact['path']), 'direction_index': moved['direction_index']},
            'step': {'point': deepcopy(entered), 'old': deepcopy(step['from']),
                'triggers': [deepcopy(step)], 'fall_stops_route': True},
            'ready_triggers': [deepcopy(step)], 'ready_trigger_index': 0, 'ready_actions': [],
            'opportunities': [], 'child_receipts': [], 'result': {'to': deepcopy(entered), 'hazards': []},
            'fall_event': event, 'prompt': None}
        effect, prompt = None, None
        if isinstance(target, dict):
            effect, prompt = await stage_enemy_confusion_fall(db, session, combat, target, frame, event)
        if not prompt:
            prompt = await settle_confusion_fall_event(db, session, combat, owner, frame, event, target, effect=effect)
        if prompt:
            return prompt

    point = deepcopy((combat.entity_positions or {}).get(owner))
    hazard = next(iter(frame['result']['hazards']), None)
    if not hazard and point and is_falling_under_protection(session, combat, owner):
        hazard = {'trigger': TRIGGER, 'target_id': owner, 'protected': True,
            'position': point, 'final_damage': 0}
    take_movement_frame(combat, owner, 0)
    contact.pop('fall_pending')
    if point:
        contact['position'] = point
        step['to'] = point
        moved.update(to=point, path=[*moved['path'][:-1], point])
    moved['stop_reason'] = 'fall'
    state = get_turn_state(combat, owner)
    state['confusion_turn']['movement'] = moved
    save_turn_state(combat, owner, state)
    complete_confusion_contact(db, session, combat, contact, hazard)
    return None
