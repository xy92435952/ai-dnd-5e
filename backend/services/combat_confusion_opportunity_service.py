"""Opportunity attacks before entry and reaction continuation for compelled movement."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

KIND = 'confusion_opportunity'


async def opportunity_before_confusion_step(db, session, combat, actor, owner_id, destination, after, moved):
    from services.combat_fear_service import can_see_fear_source
    from services.combat_core_spell_service import sight_blocked
    from services.combat_movement_actor_service import movement_occupants, refresh_movement_actor, movement_value
    from services.combat_opportunity_attack_service import resolve_opportunity_attacks
    from services.combat_action_rules_service import incapacitating_reasons
    from services.combat_confusion_contact_service import _return_pending
    from services.weapon_bond_service import plane_of

    positions = combat.entity_positions or {}
    origin = positions[owner_id]
    frame = movement_frame(combat, owner_id, 0)
    if frame:
        if frame.get('kind') != KIND or frame['origin'] != origin or frame['destination'] != destination:
            raise HTTPException(409, '混乱术移动的原借机边界已经改变，请刷新。')
        if frame.get('prompt'):
            return frame['prompt'], False
    else:
        entities = await movement_occupants(db, session, combat, actor, positions)
        opponents = [str(row['character_id']) for row in combat.turn_order
            if str(row['character_id']) in entities['entities'] and str(row['character_id']) not in entities['friends']]
        frame = {'kind': KIND, 'depth': 0, 'turn_token': turn_token(combat), 'phase': 'opportunity',
            'origin': deepcopy(origin), 'destination': deepcopy(destination), 'after': deepcopy(after),
            'opponents': list(dict.fromkeys(opponents)), 'opponent_index': 0, 'opportunities': [],
            'child_receipts': [], 'prompt': None}
    while frame['opponent_index'] < len(frame['opponents']):
        reactor_id = frame['opponents'][frame['opponent_index']]
        settled = next(((entry.get('result') or {}).get('movement_stop') for entry in frame['opportunities']
            if (entry.get('result') or {}).get('movement_stop')), None)
        if settled:
            return _finish_edge(combat, owner_id, moved, frame, stop=settled)
        from services.combat_movement_actor_service import load_movement_actor
        reactor = await load_movement_actor(db, session, reactor_id)
        reactor_origin = positions.get(reactor_id)
        if (reactor is not None and reactor_origin and plane_of(reactor, session) == plane_of(actor, session)
                and can_see_fear_source(reactor, actor, reactor_origin, origin, combat.grid_data or {})
                and not sight_blocked(combat.grid_data or {}, reactor_origin, origin)):
            save_movement_frame(combat, owner_id, frame)
            attacks = await resolve_opportunity_attacks(db, session, combat, owner_id, origin, destination, positions,
                opportunity_actor_id=reactor_id, include_elevation=True, allow_incoming_reactions=True)
            for attack in attacks:
                if attack.get('log') is not None:
                    db.add(attack['log'])
                frame['opportunities'].append({key: deepcopy(value) for key, value in attack.items()
                    if key not in {'log', 'reaction_prompt'}})
                if attack.get('reaction_prompt'):
                    frame['prompt'] = deepcopy(attack['reaction_prompt'])
                    save_movement_frame(combat, owner_id, frame)
                    return frame['prompt'], False
        frame['opponent_index'] += 1
        actor = refresh_movement_actor(session, actor)
        positions = combat.entity_positions or {}
        if int(movement_value(actor, 'hp_current', 0) or 0) <= 0 or incapacitating_reasons(actor):
            return _finish_edge(combat, owner_id, moved, frame, stop={'reason': 'incapacitated'})
        if positions.get(owner_id) != origin:
            return _finish_edge(combat, owner_id, moved, frame, stop={'reason': 'displaced'})
        if _return_pending(combat):
            save_movement_frame(combat, owner_id, frame)
            return None, False
    stop = next((entry['result']['movement_stop'] for entry in frame['opportunities']
        if entry['result'].get('movement_stop')), None)
    return _finish_edge(combat, owner_id, moved, frame, stop=stop)


def _finish_edge(combat, owner_id, moved, frame, *, stop):
    take_movement_frame(combat, owner_id, 0)
    if frame['opportunities']:
        moved.setdefault('opportunity_attacks', []).extend(frame['opportunities'])
    if not stop:
        return None, True
    moved['stop_reason'] = stop.get('reason') or stop['type']
    if stop.get('type') == 'sentinel':
        state = get_turn_state(combat, owner_id)
        state['sentinel_stop_turn_token'] = turn_token(combat)
        save_turn_state(combat, owner_id, state)
    return None, False


def require_confusion_movement_wait(session, combat, frame, req, *, saved_defense=False):
    from services.combat_command_service import combat_receipt, replay_combat_response
    from services.combat_confusion_contact_service import require_confusion_turn_receipt
    from services.combat_hazard_decision_service import hazard_wait_identity
    from services.combat_reaction_command_service import reaction_command_payload

    saved_prompt = frame.get('prompt') or {}
    if saved_prompt.get('pending_reaction_id') != req.pending_reaction_id:
        receipt = combat_receipt(session, f'reaction:{req.pending_reaction_id}') if saved_defense else None
        paid_prompt = ((receipt.response or {}).get('reaction_prompt') or {}) if receipt else {}
        if (not receipt or receipt.combat_id != str(combat.id) or receipt.actor_character_id != req.character_id
                or not (saved_prompt.get('confusion_ready_defense_counterspell')
                    or saved_prompt.get('reaction_move_feather_fall_counterspell'))
                or saved_prompt.get('instant_spell_id') != paid_prompt.get('instant_spell_id')):
            raise HTTPException(409, '原混乱术移动反应已经改变，请刷新。')
        replay_combat_response(receipt, reaction_command_payload(req))
    event_id = hazard_wait_identity(saved_prompt)
    require_confusion_turn_receipt(session, combat, frame['after'], event_id)
    return event_id


async def resume_confusion_movement_boundary(db, *, session, combat, owner_id, frame, pending):
    from services.combat_banishment_return_hazard_service import return_hazard_results
    from services.combat_turn_start_hazard_service import _ordinary_wait, begin_turn_start_hazard, finish_hazard_boundary

    frame['prompt'] = pending
    if not pending and frame['phase'] == 'opportunity':
        if frame['opportunities'][-1]['result'].get('awaiting_attack'):
            frame['opportunities'].pop()
        else:
            frame['opponent_index'] += 1
    save_movement_frame(combat, owner_id, frame)
    after = frame['after']
    if pending:
        hazard, prompt = _ordinary_wait(combat, owner_id, pending, return_hazard_results(combat))
    else:
        hazard, prompt = await begin_turn_start_hazard(db, session=session, combat=combat, entity_id=owner_id, after=after)
    confusion = get_turn_state(combat, owner_id).get('confusion_turn')
    boundary = await finish_hazard_boundary(db, session, combat, after, hazard, prompt)
    return {**boundary, 'confusion_turn': confusion, 'next_turn_index': combat.current_turn_index,
        'round_number': combat.round_number}


async def finish_confusion_movement_reaction(db, *, session, combat, frame, owner_id, req, user_id,
        resolve_reaction, saved_defense=False):
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_command_service import remember_combat_response
    from services.combat_turn_start_hazard_service import _refresh_origin_receipts
    from services.combat_move_continuation_service import (
        movement_waiting_prompt, record_settled_movement_hit, refresh_movement_hit_state,
    )
    from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
    from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit, commit_revisioned

    event_id = require_confusion_movement_wait(session, combat, frame, req, saved_defense=saved_defense)
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response = await resolve_reaction(str(session.id), req, db, user_id)
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        if settled and str((settled.get('target_state') or {}).get('target_id')) == owner_id:
            record_settled_movement_hit(combat, owner_id, settled)
        await refresh_movement_hit_state(db, combat, owner_id, req.character_id, response)
        from services.combat_movement_sweeping_service import resume_movement_sweeps
        from services.combat_movement_pushing_service import resume_movement_pushes
        from services.combat_movement_maneuvering_service import resume_movement_maneuvering

        await resume_movement_sweeps(db, session=session, combat=combat, owner_id=owner_id, settled=settled)
        await resume_movement_pushes(db, session=session, combat=combat, owner_id=owner_id)
        await resume_movement_maneuvering(db, session=session, combat=combat, owner_id=owner_id)
        candidate = response.get('reaction_prompt') or {}
        if response.get('pending_counterspell') and candidate.get('reaction_move_feather_fall_counterspell'):
            pending = candidate
        elif saved_defense and frame['phase'] == 'ready' and response.get('pending_counterspell'):
            pending = {**candidate, 'confusion_ready_defense_counterspell': True}
        else:
            pending = movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id, combat=combat)
        frame = movement_frame(combat, owner_id, 0)
        if all(origin['key'] != key for origin in frame['child_receipts']):
            frame['child_receipts'].append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        boundary = await resume_confusion_movement_boundary(db, session=session, combat=combat,
            owner_id=owner_id, frame=frame, pending=pending)
        over = boundary['combat_over']
        response.update(**boundary, entity_positions=deepcopy(combat.entity_positions or {}),
            combat_revision=combat_revision_after_commit(db, session),
            combat=None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=set()))
        _refresh_origin_receipts(session, event_id, response, combat_id=str(combat.id))
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(req.character_id),
            payload=payload, response=response)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(**response), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
