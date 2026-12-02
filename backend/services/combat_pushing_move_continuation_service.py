"""Ready defenses and nested voluntary movement return to a paid pushing hit."""
from contextvars import ContextVar
from copy import deepcopy
from contextlib import nullcontext
from services.state_revision_service import COMBAT_BATCH_KEY

from fastapi import HTTPException

from models import Character
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned

_resolving = ContextVar('pushing_child', default=None)


def resolving_pushing_child(combat, req):
    # Set only after the parent chain and original paid attack were validated.
    return _resolving.get() == (str(combat.id), str(req.character_id), req.pending_reaction_id)


def pushing_ready_shield_binder(prompt):
    from services.ready_enemy_weapon_shield_service import FLAG as WEAPON, bind_movement as bind_weapon
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL, bind_movement as bind_spell

    prompt = prompt or {}
    if prompt.get(WEAPON):
        return bind_weapon
    if prompt.get(SPELL) and prompt.get('pending_pushing'):
        return bind_spell
    return None


def bind_pushing_shield_after_choices(session, combat, prompt, choices):
    bind = pushing_ready_shield_binder(prompt)
    if not bind:
        return
    owner_id = prompt['movement_owner_id']
    frame = movement_frame(combat, owner_id, 0)
    if not frame or frame.get('kind') != 'pushing' or (frame.get('source') or {}).get('kind') != 'pushing':
        raise HTTPException(409, '护盾术的原推离已经改变，请刷新。')
    tracked = {origin['key']: origin for origin in frame.get('bound_parent_receipts', [])}
    for choice in choices:
        key = f"reaction:{choice['event_id']}"
        tracked[key] = {'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
    frame['bound_parent_receipts'] = list(tracked.values())
    save_movement_frame(combat, owner_id, frame)
    bind(session, combat, prompt)


def pause_pushing(combat, pending, progress, prompt):
    owner_id = str(pending['target_id'])
    origin = pending.get('attack_origin') or {}
    linked = origin.get('kind') == 'movement_attack'
    source = {'kind': 'pushing', 'owner_id': str(pending['maneuver']['source_id']),
        'pending_attack_id': pending['pending_attack_id']}
    if linked:
        source.update(kind='movement_hit', parent_owner_id=origin['movement_owner_id'], parent_depth=origin['movement_depth'])
    frame = {'kind': 'pushing', 'depth': origin['movement_depth'] + 1 if linked else 0, 'turn_token': turn_token(combat),
        'origin': deepcopy(combat.entity_positions[owner_id]), 'phase': progress['phase'],
        'pending': deepcopy(pending), 'progress': deepcopy(progress),
        'source': source,
        'ready_actions': deepcopy(progress['result']['ready_action_results']),
        'opportunities': [], 'prompt': deepcopy(prompt)}
    previous = movement_frame(combat, owner_id, frame['depth']) or {}
    if previous.get('kind') == frame['kind'] and previous.get('source') == source:
        for key in ('child_receipts', 'protection_receipts', 'bound_parent_receipts'):
            if previous.get(key):
                frame[key] = deepcopy(previous[key])
    if linked and (prompt or {}).get('trigger') == 'return_checkpoint':
        frame['return_checkpoint'] = True
    save_movement_frame(combat, owner_id, frame)


def pushing_prompts(combat, owner_id, attack_id):
    prompts = []
    for identity in (combat.turn_states or {}):
        frame = movement_frame(combat, identity, 0) or {}
        source = frame.get('source') or {}
        if (frame.get('kind') == 'pushing' and source.get('owner_id') == str(owner_id)
                and source.get('pending_attack_id') == attack_id and frame.get('prompt')
                and frame['prompt'].get('trigger') != 'return_checkpoint'):
            prompts.append({**deepcopy(frame['prompt']), 'pending_pushing': True})
    return prompts


async def advance_pushing_frame(db, session, combat, owner_id, frame, waiting):
    from services.combat_pushing_service import advance_pushing
    from services.combat_reaction_command_service import strip_nested_ready_prompts
    progress = frame['progress']
    entries = deepcopy(frame['ready_actions'])
    for entry in entries:
        strip_nested_ready_prompts(entry)
    if not waiting:
        entries = [entry for entry in entries if not entry.get('awaiting_attack') and not entry.get('awaiting_return')]
        for entry in entries:
            entry.pop('reaction_prompt', None)
    progress['result']['ready_action_results'] = entries
    if waiting:
        frame['prompt'] = deepcopy(waiting)
        save_movement_frame(combat, owner_id, frame)
        return progress['result']
    take_movement_frame(combat, owner_id, frame.get('depth', 0))
    # Completed declarations have been consumed. Only remaining Ready triggers
    # run again; the entered square and its hazard must not run a second time.
    return await advance_pushing(db, session=session, combat=combat, pending=frame['pending'],
        enemies=list((session.game_state or {}).get('enemies', [])),
        target_state={'target_id': owner_id}, progress=progress)


async def pushing_parent_context(db, session, combat, owner_id, frame, *, allow_other=False):
    """Validate the already-paid attack before admitting any child reaction."""
    from services.combat_active_aftermath_service import FRAME
    from services.combat_ready_move_continuation_service import parent_frames
    chain = await parent_frames(db, session, combat, owner_id, frame)
    root_owner, root_frame = chain[-1]
    if allow_other and root_frame.get('kind') != 'pushing':
        return None
    source_info = root_frame.get('source') or {}
    attack_owner = source_info.get('owner_id')
    attack_id = source_info.get('pending_attack_id')
    aftermath = deepcopy(get_turn_state(combat, attack_owner).get(FRAME) or {})
    pending = aftermath.get('pending') or {}
    record = combat_receipt(session, f'damage:{attack_id}')
    source = await db.get(Character, attack_owner) if attack_owner else None
    if (root_frame.get('kind') != 'pushing' or aftermath.get('combat_id') != str(combat.id)
            or aftermath.get('turn_token') != turn_token(combat)
            or pending.get('pending_attack_id') != attack_id
            or str(pending.get('target_id')) != root_owner or not source
            or str(source.session_id) != str(session.id) or not record or not record.response
            or record.combat_id != str(combat.id) or record.actor_character_id != str(attack_owner)
            or record.fingerprint != combat_command_fingerprint({'pending_attack_id': attack_id})):
        raise HTTPException(409, '推离的原攻击或后续选择已经改变，请刷新。')
    return chain, root_owner, source_info, aftermath, pending, record, source


async def finish_pushing_move_child(db, *, session, combat, frame, owner_id, req, user_id,
        resolve_reaction, riposte_origin=None, protection_trigger=None):
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_active_aftermath_service import FRAME, refresh_aftermath
    from services.combat_move_continuation_service import (
        movement_waiting_prompt, record_settled_movement_hit, refresh_movement_hit_state)
    from services.combat_ready_move_continuation_service import advance_movement_chain
    from services.combat_reaction_command_service import project_pending_reactions
    from services.combat_pushing_service import _entity
    from services.combat_pushing_hazard_service import update_push_result
    from services.combat_ready_spell_hit_service import FRAME as READY_SPELL_HIT
    from services.combat_ready_trigger_service import pushing_ready_spell
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL_SHIELD, require_ready_spell_origin
    from services.ready_enemy_weapon_shield_service import resuming_ready_movement

    chain, root_owner, source_info, aftermath, pending, record, source = await pushing_parent_context(
        db, session, combat, owner_id, frame)
    attack_owner = source_info['owner_id']
    root = deepcopy(record.response)
    origins = [origin for _, saved in chain for field in ('child_receipts', 'protection_receipts')
        for origin in saved.get(field, [])]
    aftermath['receipts'] = list({origin['key']: origin for origin in [*aftermath['receipts'], *origins]}.values())
    original_req = req.model_copy(deep=True)
    entry = ((frame.get('ready_actions') or [{}])[-1] if frame['phase'] == 'ready'
        else ((frame.get('opportunities') or [{}])[-1].get('result') or {}))
    incoming = frame.get('prompt') or {}
    same_choice = (incoming.get('pending_reaction_id') == req.pending_reaction_id
        and incoming.get('reactor_character_id') == str(req.character_id))
    counter_choice = (same_choice and incoming.get(SPELL_SHIELD) and incoming.get('pending_pushing')
        and req.reaction_type in {'counterspell', 'decline'})
    ready = {}
    if (owner_id == root_owner and frame.get('depth') == 0 and same_choice
            and incoming.get('trigger') == 'ray_target_choice' and req.reaction_type == 'ray_target'):
        ready = (get_turn_state(combat, req.character_id).get(READY_SPELL_HIT) or {}).get('ready_action') or {}
    receipt_context = {'movement_hit': {'actor_id': entry['actor_id'],
        'target_id': entry.get('target_id') or owner_id}} if entry.get('actor_id') else None
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        token = _resolving.set((str(combat.id), str(req.character_id), req.pending_reaction_id))
        try:
            scoped = ready and pushing_ready_spell(combat, ready)
            with resuming_ready_movement(session, combat, owner_id, 0) if scoped else nullcontext():
                if scoped:
                    require_ready_spell_origin(session, combat, ready, owner_id, required=True)
                response = await resolve_reaction(str(session.id), req, db, user_id)
        finally:
            _resolving.reset(token)
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        target_id = ((frame.get('ready_actions') or [{}])[-1].get('target_id')
            if frame['phase'] == 'ready' else owner_id)
        if settled and str((settled.get('target_state') or {}).get('target_id')) == str(target_id):
            record_settled_movement_hit(combat, owner_id, settled)
        await refresh_movement_hit_state(db, combat, owner_id, req.character_id, response)
        from services.combat_movement_sweeping_service import resume_movement_sweeps
        await resume_movement_sweeps(db, session=session, combat=combat, owner_id=owner_id, settled=settled)
        from services.combat_movement_pushing_service import resume_movement_pushes
        await resume_movement_pushes(db, session=session, combat=combat, owner_id=owner_id)
        from services.combat_movement_maneuvering_service import resume_movement_maneuvering
        await resume_movement_maneuvering(db, session=session, combat=combat, owner_id=owner_id)
        frame = movement_frame(combat, owner_id)
        waiting = movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id, combat=combat)
        _, root_frame, effect = await advance_movement_chain(db, session=session, combat=combat,
            owner_id=owner_id, frame=frame, waiting=waiting, user_id=user_id)
        effect['target_results'].extend(deepcopy(state) for state in (
            response.get('actor_state'), response.get('target_state'), *(response.get('target_results') or []))
            if state and state.get('target_id'))
        update_push_result(combat, root, effect)
        if effect.get('pending_movement'):
            aftermath['pushing'] = deepcopy(root_frame['progress'])
        else:
            aftermath.pop('pushing', None)
        reactor = await db.get(Character, req.character_id)
        target = await _entity(db, session, (session.game_state or {}).get('enemies', []), root_owner)
        response.update(attack_roll_resumed=True,
            awaiting_attack=(waiting or {}).get('resolution_stage') in {'before_attack', 'before_ready_action', 'before_attack_effect'})
        if protection_trigger and protection_trigger.get('parent_kind') != 'riposte':
            from services.combat_reaction_move_continuation_service import _movement_attacks
            triggered = next((entry for entry in _movement_attacks(effect)
                if entry.get('actor_id') == protection_trigger['attacker_id'] and entry.get('attack_result')), None)
            if triggered:
                attack = deepcopy(triggered['attack_result'])
                response['dice_result'] = {**(response.get('dice_result') or {}), 'attack': attack}
                rolls = [attack['d20']] + ([attack['other_roll']] if attack.get('other_roll') is not None else [])
                response['dice_roll'] = {'faces': 20, 'result': attack['d20'], 'rolls': rolls,
                    'count': len(rolls), 'label': '推离触发的准备攻击'}
        response = await refresh_aftermath(db, session=session, combat=combat, character=reactor,
            req=original_req, source=source, target=target, frame=aftermath, root=root, response=response,
            receipt_context=receipt_context, defer_spell_shield_binding=bool(counter_choice))
        if riposte_origin and not response['awaiting_attack']:
            from services.combat_riposte_service import refresh_riposte_receipt
            await refresh_riposte_receipt(db, session, combat, riposte_origin,
                reactor_id=req.character_id, concentration_check=response.get('concentration_check'))
    await commit_revisioned(db, session, session_changed=bool(response['combat_over']), combat_changed=True)
    await _broadcast_combat(session, None if response['combat_over'] else combat,
        CombatUpdate(action='reaction', actor_id=req.character_id, actor_state=response['actor_state'],
            narration=response.get('narration'), reaction_type=req.reaction_type,
            reaction_effect=response.get('reaction_effect'), reaction_prompt=response.get('reaction_prompt'),
            dice_result=response.get('dice_result'), maneuver_effect=root['maneuver_effect'],
            target_results=root.get('target_results', []), entity_positions=deepcopy(combat.entity_positions),
            pending_pushing=response['pending_pushing'], pending_movement=response['pending_movement'],
            pending_save=response['pending_save'], combat_over=response['combat_over'], outcome=response['outcome'],
            **{key: response[key] for key in ('pending_counterspell', 'pending_defense', 'pending_after_damage')
                if key in response}), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
