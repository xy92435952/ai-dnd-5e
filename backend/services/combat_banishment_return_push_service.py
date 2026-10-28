"""Restore an active weapon's paid push after actual arrival consequences."""
from copy import deepcopy


def embedded_push_source(pending):
    origin = pending.get('attack_origin') or {}
    if origin.get('kind') == 'movement_attack':
        return {'kind': 'movement_hit', 'parent_owner_id': origin['movement_owner_id'],
            'parent_depth': origin['movement_depth'], 'depth': origin['movement_depth'] + 1}
    return None


def active_push_return_due(combat, pending):
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    source = embedded_push_source(pending)
    if source:
        from services.combat_banishment_return_reaction_move_service import reaction_return_due
        return reaction_return_due(combat, source)
    origin = pending.get('attack_origin') or {}
    return origin.get('kind') in {None, 'ai_attack'} and has_unfinished_returns(combat)


def pushing_return_fields(root):
    if (root.get('maneuver_effect') or {}).get('name') != 'pushing':
        return {}
    defaults = {'maneuver_effect': {}, 'target_results': [], 'pending_pushing': False,
        'pending_concentration': False, 'pending_retaliation': False, 'pending_after_damage': False}
    return {key: deepcopy(root.get(key, default)) for key, default in defaults.items()}


async def resume_return_push(db, session, combat, frame):
    from services.combat_active_aftermath_service import aftermath_prompts
    from services.combat_pushing_hazard_service import advance_saved_push
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    from services.combat_turn_start_hazard_service import _begin_return_consequences
    aftermath = frame['attack_aftermath']
    from services.combat_banishment_return_nested_push_service import capture_push_nested_return, resume_push_nested_return
    from services.combat_banishment_return_push_damage_service import offer_pushing_hit_after_return
    if aftermath.get('pushing'):
        prompt = await offer_pushing_hit_after_return(db, session, combat, aftermath, frame['response'])
        if prompt:
            return prompt, True
    while aftermath.get('pushing'):
        if frame.get('nested_frames'):
            await resume_push_nested_return(db, session, combat, frame)
        else:
            await advance_saved_push(db, session=session, combat=combat, frame=aftermath, root=frame['response'])
        await capture_push_nested_return(db, session, combat, frame)
        prompts = await aftermath_prompts(db, combat, frame['actor_id'], frame['attack_pending']['pending_attack_id'])
        if prompts:
            return prompts[0], True
        if has_unfinished_returns(combat):
            prompt = await _begin_return_consequences(db, session=session, combat=combat,
                owner_id=frame['turn']['actor_id'], after={'kind': 'banishment_command', 'command_id': frame['id']})
            if prompt:
                return prompt, False
        else:
            break
    return None, False


async def begin_ai_push_return(db, session, combat, actor, frame, root):
    from services.combat_banishment_return_ai_service import begin_ai_return
    from services.combat_active_aftermath_service import FRAME
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    state = get_turn_state(combat, actor.id)
    state.pop(FRAME, None)
    state.pop('pending_attack', None)
    save_turn_state(combat, actor.id, state)
    return await begin_ai_return(db, session=session, combat=combat, actor_id=str(actor.id),
        token=state['ai_start_token'], response=root, push_aftermath=frame)


async def finish_ai_push_return(db, session, combat, frame):
    from models import Character
    from services.combat_active_aftermath_service import FRAME, waiting_flags
    from services.combat_active_after_damage_service import advance_after_events
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_banishment_return_command_service import save_command_frame
    aftermath, root = frame['attack_aftermath'], frame['response']
    actor = await db.get(Character, frame['actor_id'])
    prompt, handoff = await resume_return_push(db, session, combat, frame)
    if prompt and not handoff:
        save_command_frame(combat, frame)
        return {}, prompt, False
    if not prompt:
        prompt = await advance_after_events(db, session, combat, actor, aftermath, root)
    state = get_turn_state(combat, actor.id)
    if prompt:
        known = {row['key'] for row in aftermath['receipts']}
        aftermath['receipts'].extend(deepcopy(row) for row in frame.get('child_receipts', []) if row['key'] not in known)
        state[FRAME] = aftermath
        state['pending_attack'] = {**deepcopy(aftermath['pending']), **waiting_flags([prompt])}
    else:
        state.pop(FRAME, None)
        state.pop('pending_attack', None)
    save_turn_state(combat, actor.id, state)
    return {**waiting_flags([prompt] if prompt else []),
        'pending_movement': bool(aftermath.get('pushing')), 'ai_turn_resumable': not prompt,
        'ai_return_complete': False, 'combat_over': False, 'outcome': None}, prompt, bool(prompt)


async def sync_ai_push_return(db, session, combat, frame, response):
    from services.combat_command_service import combat_receipt, remember_combat_response
    from services.combat_banishment_return_attack_service import return_attack_fields
    pending = frame['attack_pending']
    key = f"damage:{pending['pending_attack_id']}"
    record = combat_receipt(session, key)
    # The AI turn may include a previous action. This damage receipt belongs
    # only to the paid push action; keep its own damage and narration prefix.
    root = deepcopy(record.response) if record and record.response else deepcopy(response)
    from services.combat_pushing_hazard_service import update_push_result
    update_push_result(combat, root, response['maneuver_effect'])
    root.update(return_attack_fields(response))
    for field in ('actor_state', 'target_state', 'target_new_hp'):
        if field in response:
            root[field] = deepcopy(response[field])
    for maneuver in root.get('maneuver_results', []):
        if maneuver.get('name') == 'pushing':
            maneuver['effect'] = deepcopy(response['maneuver_effect'])
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=frame['actor_id'],
        payload={'pending_attack_id': pending['pending_attack_id']}, response=root)
    for item in frame['attack_aftermath'].get('receipts', []):
        old = combat_receipt(session, item['key'])
        if old and old.response:
            remember_combat_response(session, key=item['key'], combat_id=str(combat.id), actor_id=item['actor_id'],
                payload=item['payload'], response={**deepcopy(old.response), **return_attack_fields(response)})
