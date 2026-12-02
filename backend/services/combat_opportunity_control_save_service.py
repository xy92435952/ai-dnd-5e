"""Finish a paid opportunity hit before its interrupted walk or crawl continues."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_control_damage_choice_service import KIND, accept_control_damage_choice, advance_control_damage_choice
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state

FRAME = 'pending_opportunity_control_save'
SOURCE = 'opportunity_damage'


def is_opportunity_control_prompt(prompt):
    origin = (prompt or {}).get('continuation') or {}
    return origin.get('kind') == KIND and origin.get('source') == SOURCE


def capture_opportunity_save(combat, character, pending, checkpoint):
    state = get_turn_state(combat, character.id)
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'owner_id': pending['movement_owner_id'], 'hit_id': pending['pending_reaction_id'], 'checkpoint': checkpoint}
    save_turn_state(combat, character.id, state)


async def advance_opportunity_save(db, session, combat, character, pending, settled, *, retaliation, continuation_origin):
    state = get_turn_state(combat, character.id)
    frame = state.get(FRAME)
    if not frame or frame['hit_id'] != pending.get('pending_reaction_id'):
        return None
    target = {}
    prompt = await advance_control_damage_choice(db, session=session, combat=combat, character=character,
        checkpoint=frame['checkpoint'], target_state=target, origin={'source': SOURCE, 'hit_id': frame['hit_id'],
            'movement_owner_id': frame['owner_id'], 'target_id': str(character.id)})
    state = get_turn_state(combat, character.id)
    if prompt:
        frame.update(pending_hit=deepcopy(pending), settled=deepcopy(settled), retaliation=deepcopy(retaliation),
            defense_receipt=deepcopy(continuation_origin))
        state[FRAME] = frame
    else:
        settled.update(target)
        state.pop(FRAME)
    save_turn_state(combat, character.id, state)
    return prompt


async def resolve_opportunity_control_save(db, *, session, combat, character, req, prompt, user_id):
    from services.combat_incoming_attack_service import finish_incoming_hit
    from services.combat_move_continuation_service import record_settled_movement_hit

    origin = prompt['continuation']
    target_id, token = str(character.id), turn_token(combat)
    owner_id = origin['movement_owner_id']
    state = get_turn_state(combat, target_id)
    frame = deepcopy(state.get(FRAME) or {})
    parent = movement_frame(combat, owner_id) or {}
    hits = parent.get('opportunities') or []
    last = hits[-1]['result'] if hits else {}
    pending, injury = frame.get('pending_hit') or {}, frame.get('settled') or {}
    paid = last.get('incoming_attack') or {}
    if (req.pending_spell_id or req.target_id not in {None, target_id} or req.combat_id != str(combat.id)
            or frame.get('combat_id') != str(combat.id) or owner_id != target_id or frame.get('owner_id') != owner_id
            or origin.get('turn_token') != token or frame.get('turn_token') != token or parent.get('turn_token') != token
            or parent.get('phase') != 'opportunity' or parent.get('kind') is not None
            or origin.get('target_id') != target_id or pending.get('target_id') != target_id
            or origin.get('hit_id') != frame.get('hit_id') or pending.get('pending_reaction_id') != frame.get('hit_id')
            or last.get('actor_id') != pending.get('attacker_id') or not injury.get('damage')
            or paid.get('damage_application') != injury.get('damage_application')):
        raise HTTPException(409, '原借机攻击的伤后豁免已改变，请刷新。')
    save = accept_control_damage_choice(combat, character, req, frame['checkpoint'], prompt)
    state = get_turn_state(combat, target_id)
    state[FRAME] = frame
    save_turn_state(combat, target_id, state)
    settled = await finish_incoming_hit(db, session, combat, character, pending, injury,
        retaliation=frame['retaliation'], continuation_origin=frame['defense_receipt'])
    next_prompt = settled.pop('reaction_prompt')
    record_settled_movement_hit(combat, owner_id, settled, refresh=True)
    # The movement parent commits this response and all resumed steps together.
    return {'action': 'saving_throw', 'target_id': target_id, 'combat_id': str(combat.id),
        'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': True, 'target_state': settled['target_state'], 'reaction_prompt': next_prompt,
        'pending_after_damage': is_opportunity_control_prompt(next_prompt),
        'reaction_effect': {'type': 'condition_damage_save_choice', 'save': deepcopy(save),
            'incoming_attack': settled}}
