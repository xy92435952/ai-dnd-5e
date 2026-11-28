"""Close a rolled, unpaid-to-HP active hit and its defender's choice together."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from services.combat_attack_absence_service import cancel_unavailable_attack
from services.combat_command_service import remember_combat_response
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned


async def cancel_active_damage(db, *, session, combat, source, target, req, frame, paid_effect=None):
    from services.combat_active_damage_service import FRAME
    from services.combat_active_aftermath_service import public_state
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    if req.reaction_type not in {'decline', 'parry', 'uncanny_dodge', 'absorb_elements', 'cutting_words_damage'}:
        raise HTTPException(409, '本次命中只能处理原伤害减免选择。')
    batch = nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)
    with batch:
        state = get_turn_state(combat, target.id)
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, target.id, state)
        state = get_turn_state(combat, source.id)
        state.pop(FRAME, None)
        save_turn_state(combat, source.id, state)
        root = cancel_unavailable_attack(db, session, combat, source, frame['pending'], damage_rolled=True)
        root.update(target_state=build_character_target_state(target), target_new_hp=target.hp_current,
            actor_state=build_character_target_state(source), turn_state=public_state(combat, source.id))
        remember_combat_response(session, key=frame['origin']['key'], combat_id=str(combat.id),
            actor_id=str(source.id), payload=frame['origin']['payload'], response=root)
        effect = {**(paid_effect or {}), 'cancelled': True, 'incoming_attack': {'damage': 0, 'cancelled': True,
            'target_state': deepcopy(root['target_state'])}}
        response = {**deepcopy(root), 'action': 'reaction', 'actor_id': str(target.id),
            'actor_state': deepcopy(root['target_state']), 'reaction_type': req.reaction_type,
            'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
            'attack_roll_resumed': True, 'reaction_effect': effect, 'dice_roll': None,
            'turn_state': public_state(combat, target.id), 'class_resources': dict(target.class_resources or {}),
            'remaining_slots': dict(target.spell_slots or {})}
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(target.id), payload=reaction_command_payload(req), response=response)
    event = CombatUpdate(action='reaction', actor_id=str(target.id),
        reaction_type=req.reaction_type, reaction_resolved=True, attack_roll_resumed=True,
        narration=root['narration'], reaction_effect=effect, target_state=root['target_state'],
        dice_result=root['dice_result'], pending_save=False, pending_damage=False, reaction_prompt=None)
    if paid_effect is not None:
        response['_turn_state_owner_id'] = str(target.id)
        return response, event
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, event, db=db)
    return response
