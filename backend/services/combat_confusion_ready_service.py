"""Settle held actions on a square already entered by Confusion movement."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_start_effect_service import save_turn_start_effects
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def ready_after_confusion_step(db, session, combat, owner_id, contact, moved, after):
    from api.combat._shared import _has_ally_adjacent_to, svc
    from services.combat_confusion_contact_service import CONTACT, _return_pending
    from services.combat_confusion_opportunity_service import KIND
    from services.combat_core_spell_service import field
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_movement_protection_service import clear_unavailable_movement_attacks
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    from services.combat_ready_action_service import (
        matching_ready_action_actor_ids_for_movement, resolve_ready_actions_for_movement,
    )
    from services.combat_reaction_command_service import strip_nested_ready_prompts
    from services.ready_enemy_weapon_shield_service import resuming_ready_movement

    step = contact['ready_step']
    origin, entered = step['from'], step['to']
    frame = movement_frame(combat, owner_id, 0)
    if frame:
        saved_step = (frame.get('ready_triggers') or [{}])[0]
        if (frame.get('kind') != KIND or frame.get('phase') != 'ready'
                or frame['cursor'] != contact['cursor'] or any(saved_step.get(key) != value for key, value in step.items())):
            raise HTTPException(409, '原混乱术移动的准备动作触发格已经改变，请刷新。')
        if frame.get('prompt'):
            return frame['prompt']
    displaced = (combat.entity_positions or {}).get(owner_id) != entered
    if not frame and not displaced:
        actor = await load_movement_actor(db, session, owner_id)
        if field(actor, 'hp_current', 0) > 0 and matching_ready_action_actor_ids_for_movement(
                combat, moving_id=owner_id, old_pos=origin, new_pos=entered, include_elevation=True):
            frame = {'kind': KIND, 'phase': 'ready', 'depth': 0, 'turn_token': turn_token(combat),
                'origin': deepcopy(entered), 'cursor': contact['cursor'], 'after': deepcopy(after),
                'ready_triggers': [step], 'ready_trigger_index': 0, 'ready_actions': [],
                'opportunities': [], 'child_receipts': [], 'prompt': None}
    if frame:
        # A completed result is carried across child choices. An unpaid attack,
        # release or return resumes from its own declaration and saved dice.
        finished = [row for row in frame['ready_actions']
            if not (row.get('awaiting_attack') or row.get('awaiting_damage') or row.get('awaiting_return'))]
        frame['ready_actions'] = finished
        save_movement_frame(combat, owner_id, frame)
        mover = await load_movement_actor(db, session, owner_id)
        gone = displaced or field(mover, 'hp_current', 0) <= 0
        with resuming_ready_movement(session, combat, owner_id, 0):
            results = await resolve_ready_actions_for_movement(db=db, session=session, combat=combat,
                moving_id=owner_id, old_pos=origin, new_pos=entered, released_only=gone,
                combat_service=svc, has_ally_adjacent_to=_has_ally_adjacent_to,
                resolve_opportunity_attacks=resolve_opportunity_attacks, allow_incoming_reactions=True,
                movement_owner_id=owner_id, revalidate_entered_position=True, include_elevation=True,
                excluded_actor_ids={row['actor_id'] for row in finished if row.get('actor_id')})
        frame = movement_frame(combat, owner_id, 0)
        frame['ready_actions'] = [*finished, *results]
        prompt = next((row['reaction_prompt'] for row in results if row.get('reaction_prompt')), None)
        for row in frame['ready_actions']:
            row.pop('reaction_prompt', None)
            strip_nested_ready_prompts(row)
        clear_unavailable_movement_attacks(db, session, combat, owner_id, source='ready')
        if prompt or _return_pending(combat):
            frame['prompt'] = prompt
            save_movement_frame(combat, owner_id, frame)
            return prompt
        take_movement_frame(combat, owner_id, 0)
        if frame['ready_actions']:
            moved.setdefault('ready_action_results', []).extend(frame['ready_actions'])
            state = get_turn_state(combat, owner_id)
            state['confusion_turn']['movement'] = moved
            save_turn_state(combat, owner_id, state)
    contact.pop('ready_step')
    save_turn_start_effects(combat, **{CONTACT: contact})
    return None
