"""Complete the Ready actions after a paid, one-square shove."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_move_continuation_service import (
    movement_waiting_prompt, public_move_state, record_settled_movement_hit, refresh_movement_hit_state,
)
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
from services.combat_ready_move_continuation_service import advance_movement_chain, parent_frames
from services.combat_shove_ready_service import shove_ready_origin
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import (
    COMBAT_BATCH_KEY, atomic_combat_batch, combat_revision_after_commit, commit_revisioned,
)


def shove_ready_shield_binder(prompt):
    from services.ready_enemy_weapon_shield_service import FLAG as WEAPON, bind_movement as bind_weapon
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL, bind_movement as bind_spell

    prompt = prompt or {}
    if prompt.get(WEAPON):
        return bind_weapon
    if prompt.get(SPELL) and prompt.get('shove_ready_pending'):
        return bind_spell
    return None


def bind_shove_shield_after_choices(session, combat, prompt, choices):
    bind = shove_ready_shield_binder(prompt)
    if not bind:
        return
    owner_id = prompt['movement_owner_id']
    frame = movement_frame(combat, owner_id, 0)
    if not frame or frame.get('kind') != 'shove':
        raise HTTPException(409, '护盾术的原推撞已变化，请刷新。')
    shove_ready_origin(session, combat, frame)
    tracked = {origin['key']: origin for origin in frame.get('bound_parent_receipts', [])}
    for choice in choices:
        key = f"reaction:{choice['event_id']}"
        tracked[key] = {'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
    frame['bound_parent_receipts'] = list(tracked.values())
    save_movement_frame(combat, owner_id, frame)
    bind(session, combat, prompt)


def _selected_ray(combat, owner_id, frame, req):
    from services.combat_ready_spell_hit_service import FRAME
    from services.combat_ready_trigger_service import shove_ready_spell

    if req.reaction_type != 'ray_target' or frame.get('kind') != 'shove':
        return None
    state = get_turn_state(combat, req.character_id)
    prompt = state.get('pending_attack_reaction') or {}
    spell = state.get(FRAME) or {}
    if (prompt.get('trigger') != 'ray_target_choice' or prompt.get('movement_owner_id') != owner_id
            or prompt.get('reactor_character_id') != req.character_id
            or prompt.get('pending_reaction_id') != req.pending_reaction_id
            or spell.get('pending_reaction_id') != req.pending_reaction_id):
        return None
    ready = spell.get('ready_action') or {}
    return ready if shove_ready_spell(combat, ready) else None


async def finish_shove_ready_child(db, *, session, combat, frame, owner_id, req, user_id, resolve_reaction,
        saved_defense=False):
    from api.combat._shared import _broadcast_combat, _build_combat_snapshot, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.ready_enemy_spell_shield_counterspell_service import require_ready_spell_origin
    from services.ready_enemy_weapon_shield_service import resuming_ready_movement
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    chain = await parent_frames(db, session, combat, owner_id, frame)
    root_owner, root_frame = chain[-1]
    source = shove_ready_origin(session, combat, root_frame)
    combat_id = str(combat.id)
    origins = {origin['key']: origin for _, saved in chain
        for field in ('protection_receipts', 'bound_parent_receipts', 'child_receipts') for origin in saved.get(field, [])}
    _require_movement_receipts(session, combat_id, origins.values())
    key = f'reaction:{req.pending_reaction_id}'
    payload = reaction_command_payload(req)
    ready = _selected_ray(combat, owner_id, frame, req)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        with resuming_ready_movement(session, combat, owner_id, 0) if ready else nullcontext():
            if ready:
                require_ready_spell_origin(session, combat, ready, owner_id, required=True)
            response = await resolve_reaction(str(session.id), req, db, user_id)
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        if settled and (settled.get('target_state') or {}).get('target_id') == owner_id:
            record_settled_movement_hit(combat, owner_id, settled)
        await refresh_movement_hit_state(db, combat, owner_id, req.character_id, response)
        from services.combat_movement_sweeping_service import resume_movement_sweeps
        from services.combat_movement_pushing_service import resume_movement_pushes
        from services.combat_movement_maneuvering_service import resume_movement_maneuvering

        await resume_movement_sweeps(db, session=session, combat=combat, owner_id=owner_id, settled=settled)
        await resume_movement_pushes(db, session=session, combat=combat, owner_id=owner_id)
        await resume_movement_maneuvering(db, session=session, combat=combat, owner_id=owner_id)
        active = movement_frame(combat, owner_id, frame.get('depth', 0))
        waiting = movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id, combat=combat)
        raw = movement_waiting_prompt(combat.turn_states or {}, owner_id, combat=combat)
        if (raw and waiting and raw.get('pending_reaction_id') == waiting.get('pending_reaction_id')
                and (shove_ready_shield_binder(raw) or raw.get('trigger') == 'ray_target_choice')):
            waiting = {**raw, **waiting}
        _, _, root = await advance_movement_chain(db, session=session, combat=combat,
            owner_id=owner_id, frame=active, waiting=waiting, user_id=user_id)
        root['combat_revision'] = combat_revision_after_commit(db, session)
        prompt = root.get('reaction_prompt') or {}
        shared = {field: deepcopy(root[field]) for field in (
            'combat_revision', 'combat_over', 'outcome', 'entity_positions', 'ready_action_results',
            'pending_movement', 'pending_damage', 'pending_save', 'pending_counterspell', 'pending_defense',
            'pending_concentration', 'pending_after_damage', 'reaction_prompt') if field in root}
        shared['shove_result'] = deepcopy(root)
        shared['awaiting_attack'] = prompt.get('resolution_stage') in {
            'before_attack', 'before_ready_action', 'before_attack_effect'}
        remember_combat_response(session, combat_id=combat_id, response=root, **source)
        for prior in origins.values():
            if prior['key'] == key:
                continue
            record = combat_receipt(session, prior['key'])
            previous = {**record.response, **shared,
                'turn_state': public_move_state(get_turn_state(combat, prior['actor_id']))}
            previous['combat'] = None if root['combat_over'] else await _build_combat_snapshot(
                db, session, combat, viewer_character_id=prior['actor_id'])
            remember_combat_response(session, combat_id=combat_id, response=previous,
                follow_spell_receipt=record.follow_spell_receipt, **prior)
        response.update(shared, turn_state=public_move_state(get_turn_state(combat, req.character_id)))
        response['combat'] = None if root['combat_over'] else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=req.character_id)
        remember_combat_response(session, key=key, combat_id=combat_id, actor_id=req.character_id,
            payload=payload, response=response)
        final_frame = movement_frame(combat, root_owner, 0)
        if final_frame:
            origins[key] = {'key': key, 'actor_id': req.character_id, 'payload': payload}
            final_frame['child_receipts'] = list(origins.values())
            save_movement_frame(combat, root_owner, final_frame)
        bind = shove_ready_shield_binder(prompt)
        if bind and not (saved_defense and prompt.get('shove_ready_pending')):
            bind(session, combat, prompt)
    await commit_revisioned(db, session, session_changed=root['combat_over'], combat_changed=True)
    await _broadcast_combat(session, None if root['combat_over'] else combat,
        CombatUpdate(actor_id=req.character_id, action='reaction', narration=response.get('narration'),
            reaction_type=req.reaction_type, reaction_effect=response.get('reaction_effect'),
            dice_result=response.get('dice_result'), **{field: value for field, value in shared.items() if field != 'combat_revision'}), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
