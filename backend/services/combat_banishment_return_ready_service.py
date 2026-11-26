"""Saved arrival Ready triggers, with no synthetic move, route or opportunity attack.

The private reaction-frame stack is shared with Ready's real child movements.
An arrival root has its own kind and never enters the ordinary move executor.
"""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_banishment_return_event_service import arrival_position
from services.combat_banishment_return_hazard_service import _events, _current_turn, event_for, event_turn
from services.combat_banishment_service import LEDGER_KEY, is_banished
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state


def save_return_ready(combat, identity, **changes):
    # A child spell/hit may have added another return. Never restore an old ledger.
    grid = deepcopy(combat.grid_data)
    event = next(record['return_event'] for cast in grid[LEDGER_KEY]['casts'].values()
        for record in cast['targets'].values() if (record.get('return_event') or {}).get('id') == identity)
    event.update(deepcopy(changes))
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')


def return_ready_results(combat, *, exclude_ids=(), current_turn_only=True):
    from services.combat_move_continuation_service import public_move_state
    results = []
    for event in _events(combat):
        if event['id'] in exclude_ids or (current_turn_only and event_turn(event) != _current_turn(combat)):
            continue
        for entry in deepcopy(event.get('ready_results') or []):
            if entry.get('turn_state'):
                entry['turn_state'] = public_move_state(entry['turn_state'])
            results.append(entry)
    return results


async def _available(db, session, combat, event, candidate):
    from services.combat_movement_actor_service import load_movement_actor
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_core_spell_service import field
    from services.combat_fear_service import can_see_fear_source
    from services.weapon_bond_service import plane_of
    actor_id, target_id = candidate['actor_id'], event['target_id']
    actor = await load_movement_actor(db, session, actor_id)
    target = await load_movement_actor(db, session, target_id)
    state, positions = get_turn_state(combat, actor_id), combat.entity_positions or {}
    return bool(actor is not None and target is not None and not is_banished(actor)
        and not is_banished(target) and field(actor, 'hp_current', 0) > 0
        and field(target, 'hp_current', 0) > 0 and can_take_reaction(actor)
        and not state.get('reaction_used') and state.get('ready_action') == candidate['ready_action']
        and positions.get(actor_id) == candidate['actor_position']
        and positions.get(target_id) == arrival_position(event)
        and plane_of(actor, session).casefold() == plane_of(target, session).casefold()
        and can_see_fear_source(actor, target, positions[actor_id], positions[target_id], combat.grid_data or {}))


async def advance_return_ready(db, session, combat, owner_id, frame, waiting=None):
    from services.combat_ready_action_service import resolve_ready_action
    from services.combat_ready_trigger_service import clear_ready_trigger
    from services.combat_service import CombatService
    from api.combat._shared import _has_ally_adjacent_to
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    event = event_for(combat, frame['return_event_id'])
    if not event or event['target_id'] != owner_id or event_turn(event) != _current_turn(combat):
        raise HTTPException(409, '返场准备动作的原事件已经改变，请刷新。')
    if waiting:
        if waiting.get('trigger') == 'return_checkpoint':
            from services.combat_banishment_return_owned_move_service import suspend_return_move
            return await suspend_return_move(db, session, combat, owner_id, frame)
        frame['prompt'] = deepcopy(waiting)
        save_movement_frame(combat, owner_id, frame)
        save_return_ready(combat, event['id'], ready_wait=waiting['pending_reaction_id'],
            ready_results=frame['ready_actions'])
        return {'reaction_prompt': waiting}
    entries = frame['ready_actions']
    if frame.pop('in_flight', False):
        # Before-roll placeholders resume the held declaration or saved dice.
        # Paid damage / completed nested movement is already settled by its child.
        if entries[-1].get('awaiting_attack') or entries[-1].get('awaiting_return'):
            entries.pop()
        else:
            entries[-1].pop('reaction_prompt', None)
            frame['ready_index'] += 1
    while frame['ready_index'] < len(event['ready_candidates']):
        candidate = event['ready_candidates'][frame['ready_index']]
        actor_id = candidate['actor_id']
        state = get_turn_state(combat, actor_id)
        resuming_attack = bool(state.get('movement_attack_continuation'))
        resuming_spell = bool((state.get('pending_ready_spell_hit') or {}).get('return_wait'))
        if not resuming_attack and not resuming_spell and not await _available(db, session, combat, event, candidate):
            clear_ready_trigger(combat, actor_id)
            frame['ready_index'] += 1
            continue
        ready = {**deepcopy(candidate['ready_action']), '_movement_owner_id': owner_id,
            '_movement_depth': frame['depth'], '_return_event_id': event['id']}
        save_movement_frame(combat, owner_id, frame)
        result = await resolve_ready_action(db=db, session=session, combat=combat,
            actor_id=actor_id, target_id=owner_id, ready=ready, combat_service=CombatService(),
            has_ally_adjacent_to=_has_ally_adjacent_to, allow_incoming_reactions=True,
            resolve_opportunity_attacks=resolve_opportunity_attacks)
        if result:
            entries.append(result)
        # Child effects can move or banish the returning creature legitimately.
        frame['origin'] = deepcopy((combat.entity_positions or {}).get(owner_id))
        if (result or {}).get('awaiting_return'):
            frame['in_flight'] = True
            from services.combat_banishment_return_owned_move_service import suspend_return_move
            return await suspend_return_move(db, session, combat, owner_id, frame)
        prompt = (result or {}).get('reaction_prompt')
        if prompt:
            frame.update(in_flight=True, prompt=deepcopy(prompt))
            if prompt.get('trigger') == 'return_checkpoint':
                from services.combat_banishment_return_owned_move_service import suspend_return_move
                return await suspend_return_move(db, session, combat, owner_id, frame)
            save_movement_frame(combat, owner_id, frame)
            save_return_ready(combat, event['id'], ready_wait=prompt['pending_reaction_id'],
                ready_index=frame['ready_index'], ready_results=entries)
            return {'reaction_prompt': prompt}
        clear_ready_trigger(combat, actor_id)
        frame['ready_index'] += 1
    take_movement_frame(combat, owner_id, frame['depth'])
    save_return_ready(combat, event['id'], status='complete', ready_wait=None,
        ready_index=frame['ready_index'], ready_results=entries)
    return {'reaction_prompt': None}


async def begin_return_ready(db, *, session, combat, owner_id, after):
    from services.combat_move_continuation_service import movement_waiting_prompt
    from services.combat_reaction_command_service import project_pending_reactions
    for event in _events(combat):
        if event_turn(event) != _current_turn(combat) or event['status'] == 'complete' or event.get('ready_movement'):
            continue
        if ((event.get('fall') and event.get('fall_result') is None)
                or (event.get('hazard') and event.get('hazard_result') is None)):
            continue
        target_id = event['target_id']
        frame = movement_frame(combat, target_id, 0)
        if frame:
            if frame.get('kind') != 'banishment_return' or frame['return_event_id'] != event['id']:
                raise HTTPException(409, '返场角色仍有其他未完成的反应，请先完成原选择。')
            waiting = movement_waiting_prompt(await project_pending_reactions(db, combat), target_id, combat=combat)
            if waiting:
                return waiting
            raise HTTPException(409, '返场准备动作的等待状态不一致，请恢复原选择。')
        arrival = arrival_position(event)
        frame = {'kind': 'banishment_return', 'depth': 0, 'phase': 'ready',
            'return_event_id': event['id'], 'turn_start_owner_id': owner_id, 'after': deepcopy(after),
            'known_return_ids': [item['id'] for item in _events(combat)],
            'turn_token': turn_token(combat), 'origin': deepcopy(arrival),
            'ready_actions': deepcopy(event.get('ready_results') or []), 'ready_index': event['ready_index'],
            'ready_trigger_index': 0, 'ready_triggers': [{'target_id': target_id, 'from': None, 'to': arrival}],
            'opportunities': []}
        result = await advance_return_ready(db, session, combat, target_id, frame)
        if result['reaction_prompt']:
            return result['reaction_prompt']
        # A child just created arrivals. Drain their contacts before more Ready.
        if event_for(combat, event['id']).get('ready_movement'):
            return None
    suspended = [event for event in _events(combat)
        if event_turn(event) == _current_turn(combat) and event.get('ready_movement')]
    if suspended:
        from services.combat_banishment_return_owned_move_service import resume_return_move
        result = await resume_return_move(db, session, combat, suspended[-1])
        return result.get('reaction_prompt')
    return None


async def finish_return_root(db, *, session, combat, frame, movement):
    if frame['after'].get('kind') == 'banishment_command':
        from services.combat_banishment_return_command_service import finish_return_command
        return await finish_return_command(db, session=session, combat=combat, after=frame['after'],
            waiting=movement.get('reaction_prompt'))
    from services.combat_turn_start_hazard_service import begin_turn_start_hazard, _finish_windows
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_service import CombatService
    from services.combat_hazard_service import hazard_result_to_log_text
    from models import GameLog
    # The root event is complete or still waiting; the stage ledger skips every
    # completed contact/confusion step when continuing the original turn.
    if movement.get('reaction_prompt'):
        from services.combat_turn_start_hazard_service import _return_wait
        result, prompt = _return_wait(combat, movement['reaction_prompt'])
    else:
        result, prompt = await begin_turn_start_hazard(db, session=session, combat=combat,
            entity_id=frame['turn_start_owner_id'], after=frame['after'])
    narration = '' if prompt else hazard_result_to_log_text(result)
    if narration:
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=narration, dice_result={'hazard': result}))
    over, outcome = False, None
    windows = {'lair_action_prompt': None, 'legendary_action_prompt': None}
    if not prompt:
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=CombatService().check_combat_over)
        if not over:
            windows = await _finish_windows(db, session, combat, frame['after'])
    return {**windows, 'turn_start_hazard': result, 'turn_start_hazard_log': narration,
        'confusion_turn': get_turn_state(combat, frame['turn_start_owner_id']).get('confusion_turn'),
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'pending_movement': False, 'reaction_prompt': prompt, 'player_can_react': bool(prompt),
        'combat_over': over, 'outcome': outcome}
