"""A child defense completes a saved, independently paid reaction movement."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_move_continuation_service import (
    PENDING_MOVE, movement_waiting_prompt, public_move_state,
    record_settled_movement_hit, refresh_movement_hit_state,
)
from services.combat_reaction_command_service import reaction_command_payload, project_pending_reactions
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit, commit_revisioned


async def finish_reaction_move_child(db, *, session, combat, frame, owner_id, req, user_id,
        resolve_reaction, riposte_origin=None, protection_trigger=None):
    from api.combat.schemas import ReactionRequest
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat, _project_ai_control_prompts_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_maneuvering_service import finish_maneuver_movement
    from services.combat_reaction_movement_service import execute_reaction_movement
    actor = await db.get(Character, owner_id)
    source = frame['source']
    if actor is None or source.get('kind') != 'maneuver':
        raise HTTPException(409, '原反应移动已经失效，请刷新。')
    root_req = ReactionRequest(**source['request'])
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    with atomic_combat_batch(db):
        response = await resolve_reaction(str(session.id), req, db, user_id)
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        target_id = (frame['ready_actions'][-1].get('target_id') if frame['phase'] == 'ready' else owner_id)
        if settled and str((settled.get('target_state') or {}).get('target_id')) == str(target_id):
            record_settled_movement_hit(combat, owner_id, settled)
        await refresh_movement_hit_state(db, combat, owner_id, req.character_id, response)
        state = get_turn_state(combat, owner_id)
        frame = deepcopy(state[PENDING_MOVE])
        waiting = movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id)
        if waiting:
            movement = {**deepcopy(frame['result']), 'pending_movement': True, 'reaction_prompt': waiting,
                'ready_action_results': deepcopy(frame['ready_actions']),
                'opportunity_results': deepcopy(frame['opportunities']),
                'actor_state': {**build_character_target_state(actor), 'position': deepcopy(frame['origin'])}}
        else:
            state.pop(PENDING_MOVE)
            save_turn_state(combat, owner_id, state)
            movement = await execute_reaction_movement(db, session=session, combat=combat, actor=actor,
                path=frame['plan']['path'], protected_target_id=frame['protected_target_id'], continuation=frame)
        root = await finish_maneuver_movement(db, session=session, combat=combat, character=actor,
            req=root_req, prompt=source['prompt'], movement=movement)
        stamp = combat_revision_after_commit(db, session)
        reactor = await db.get(Character, req.character_id)
        snapshot = None if root['combat_over'] else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=str(req.character_id))
        response.update(combat_revision=stamp, combat=snapshot,
            actor_id=req.character_id, actor_state=build_character_target_state(reactor),
            turn_state=public_move_state(get_turn_state(combat, req.character_id)),
            entity_positions=deepcopy(combat.entity_positions),
            reaction_movement_result=deepcopy(root['reaction_effect']),
            pending_movement=root['pending_movement'], reaction_prompt=root['reaction_prompt'],
            pending_save=bool(root['reaction_prompt']) and root['reaction_prompt'].get('trigger') in {
                'failed_saving_throw', 'reaction_saving_throw'},
            awaiting_attack=(root['reaction_prompt'] or {}).get('resolution_stage') == 'before_attack',
            combat_over=root['combat_over'], outcome=root['outcome'])
        if protection_trigger and protection_trigger.get('parent_kind') != 'riposte':
            attacks = [*[entry['result'] for entry in movement['opportunity_results']],
                *movement['ready_action_results']]
            triggered = next((entry for entry in attacks if entry.get('actor_id') == protection_trigger['attacker_id']
                and entry.get('attack_result')), None)
            if triggered:
                attack = deepcopy(triggered['attack_result'])
                response['dice_result'] = {**(response.get('dice_result') or {}), 'attack': attack}
                response['narration'] = f'{response.get("narration", "")} {triggered.get("narration", "")}'.strip()
                rolls = [attack['d20']] + ([attack['other_roll']] if attack.get('other_roll') is not None else [])
                response['dice_roll'] = {'faces': 20, 'result': attack['d20'], 'rolls': rolls,
                    'count': len(rolls), 'label': '反应移动触发的攻击'}
        origins = [*frame.get('child_receipts', []), {'key': key, 'actor_id': req.character_id, 'payload': payload}]
        state = get_turn_state(combat, owner_id)
        if state.get(PENDING_MOVE):
            state[PENDING_MOVE]['child_receipts'] = deepcopy(origins)
            save_turn_state(combat, owner_id, state)
        # Every completed child now points to the same current parent result.
        # This includes Protection followed by Shield or a concentration save.
        for origin in origins[:-1]:
            record = combat_receipt(session, origin['key'])
            if record and record.response:
                previous = deepcopy(record.response)
                previous.update({field: deepcopy(response[field]) for field in (
                    'combat_revision', 'entity_positions', 'reaction_movement_result', 'pending_movement',
                    'pending_save', 'awaiting_attack', 'reaction_prompt', 'combat_over', 'outcome')})
                previous['turn_state'] = public_move_state(get_turn_state(combat, origin['actor_id']))
                previous['combat'] = None if root['combat_over'] else await _build_combat_snapshot(
                    db, session, combat, viewer_character_id=str(origin['actor_id']))
                remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                    actor_id=origin['actor_id'], payload=origin['payload'], response=previous)
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=req.character_id,
            payload=payload, response=response)
        if riposte_origin and not response['awaiting_attack']:
            from services.combat_riposte_service import refresh_riposte_receipt
            await refresh_riposte_receipt(db, session, combat, riposte_origin,
                reactor_id=req.character_id, concentration_check=response.get('concentration_check'))
    await commit_revisioned(db, session, session_changed=bool(response['combat_over']), combat_changed=True)
    await _broadcast_combat(session, None if response['combat_over'] else combat,
        CombatUpdate(actor_id=req.character_id, action='reaction', narration=response.get('narration'),
            reaction_prompt=response.get('reaction_prompt'), reaction_type=req.reaction_type,
            reaction_effect=response.get('reaction_effect'), entity_positions=response['entity_positions'],
            dice_result=response.get('dice_result'), combat_over=response['combat_over'], outcome=response['outcome']), db=db)
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)
