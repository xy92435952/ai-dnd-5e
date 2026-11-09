"""Resume one released self ward inside its original movement transaction."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_ready_spell_hit_service import FRAME, continue_ready_spell_choice
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def resume_ready_temporary_hp_choice(db, *, session, combat, character, req, decision):
    origin = decision['origin']
    caster_id = str(origin.get('caster_id') or '')
    state = get_turn_state(combat, caster_id)
    frame = deepcopy(state.get(FRAME) or {})
    context = frame.get('context') or {}
    pending = context.get('pending') or {}
    resolution = pending.get('temporary_hp_resolution') or {}
    ready = frame.get('ready_action') or {}
    owner_id = str(ready.get('_movement_owner_id') or '')
    parent = movement_frame(combat, owner_id, ready.get('_movement_depth', 0)) or {}
    entries = parent.get('ready_actions') or []
    if (origin.get('source') != 'ready_spell' or not frame.get('temporary_hp_choice')
            or frame.get('engine') != 'character' or caster_id != str(character.id)
            or decision.get('recipient_id') != caster_id or decision.get('source_id') != caster_id
            or decision.get('pending_reaction_id') != req.pending_reaction_id
            or req.pending_spell_id or req.target_id not in {None, caster_id}
            or frame.get('target_id') != caster_id or pending.get('target_ids') != [caster_id]
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or resolution.get('origin') != origin or origin.get('ready_action') != ready
            or not owner_id or parent.get('phase') != 'ready' or not entries
            or entries[-1].get('actor_id') != caster_id or entries[-1].get('target_id') != caster_id
            or not entries[-1].get('pending_save')):
        raise HTTPException(409, '准备法术临时生命选择或所属移动已经改变，请刷新。')
    pending['temporary_hp_decision'] = deepcopy(decision)
    context['pending'] = pending
    context['cast_state'] = deepcopy(resolution)
    state.pop(FRAME, None)
    save_turn_state(combat, caster_id, state)
    # Confirmation applies the saved decision and clears only its own pool choice.
    # The movement parent synchronizes all original receipts and commits once.
    return await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
        req=req, effect={'temporary_hp_choice': decision['choice']}, frame=frame,
        context=context, caster_id=caster_id)
