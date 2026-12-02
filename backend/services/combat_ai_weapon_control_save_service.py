"""Resume an NPC weapon attack after the defender's paid-damage save."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_control_damage_choice_service import KIND, accept_control_damage_choice, advance_control_damage_choice
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

FRAME = 'pending_ai_weapon_control_save'
SOURCE = 'ai_weapon_damage'


def is_weapon_control_prompt(prompt):
    continuation = (prompt or {}).get('continuation') or {}
    return continuation.get('kind') == KIND and continuation.get('source') == SOURCE


def capture_paid_weapon_save(combat, character, pending, checkpoint):
    actor_id = str(pending['attacker_id'])
    state = get_turn_state(combat, actor_id)
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': pending['ai_weapon_origin']['turn_token'],
        'actor_id': actor_id, 'target_id': str(character.id), 'hit_id': pending['pending_reaction_id'],
        'checkpoint': checkpoint, 'choices': []}
    save_turn_state(combat, actor_id, state)


async def advance_paid_weapon_save(db, session, combat, character, pending, settled, *, retaliation, continuation_origin):
    actor_id = str(pending['attacker_id'])
    state = get_turn_state(combat, actor_id)
    frame = state.get(FRAME)
    if not frame or frame['hit_id'] != pending.get('pending_reaction_id'):
        return None
    target = {}
    prompt = await advance_control_damage_choice(db, session=session, combat=combat, character=character,
        checkpoint=frame['checkpoint'], target_state=target, origin={'source': SOURCE,
            'attacker_id': actor_id, 'target_id': str(character.id), 'hit_id': frame['hit_id']})
    # The choice writes the defender's state. Update the attacker afterward.
    state = get_turn_state(combat, actor_id)
    if prompt:
        frame.update(pending_hit=deepcopy(pending), settled=deepcopy(settled), retaliation=deepcopy(retaliation),
            defense_receipt=deepcopy(continuation_origin))
        state[FRAME] = frame
    else:
        settled.update(target)
        state.pop(FRAME)
    save_turn_state(combat, actor_id, state)
    return prompt


def bind_weapon_save_wait(session, combat, settled, prompt, response):
    """A previous defense can open the save in the defender's request."""
    if not is_weapon_control_prompt(prompt):
        return False
    from services.ai_agathys_absorb_parent_service import _remember_root, _settle_summary

    response.update(pending_save=True, pending_after_damage=True)
    actor_id = prompt['continuation']['attacker_id']
    state = get_turn_state(combat, actor_id)
    attack = state['ai_attack_continuation']
    summary = attack['incoming_summary']
    _settle_summary(summary, settled)
    save_turn_state(combat, actor_id, state)
    _remember_root(session, combat, actor_id, turn_token(combat), summary, prompt)
    return True


async def resolve_weapon_control_save(db, *, session, combat, character, req, prompt, user_id):
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.ai_agathys_absorb_parent_service import _remember_root, _refresh_defender_receipt, _settle_summary
    from services.combat_banishment_return_ai_service import check_ai_outcome
    from services.combat_command_service import remember_combat_response
    from services.combat_incoming_attack_service import finish_incoming_hit
    from services.combat_reaction_command_service import reaction_command_payload
    from services.state_revision_service import commit_revisioned

    origin = prompt['continuation']
    actor_id, target_id, token = origin['attacker_id'], str(character.id), turn_token(combat)
    state = get_turn_state(combat, actor_id)
    frame = deepcopy(state.get(FRAME) or {})
    attack = state.get('ai_attack_continuation') or {}
    summary = attack.get('incoming_summary') or {}
    if (req.pending_spell_id or req.target_id not in {None, target_id} or req.combat_id != str(combat.id)
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != token
            or origin.get('turn_token') != token or state.get('ai_start_token') != token
            or not token.endswith(f':{actor_id}') or frame.get('hit_id') != origin.get('hit_id')
            or frame.get('actor_id') != actor_id or summary.get('actor_id') != actor_id
            or frame.get('target_id') != target_id or attack.get('target_id') != target_id
            or summary.get('target_id') != target_id or not summary.get('paid_hit')
            or (frame.get('pending_hit') or {}).get('pending_reaction_id') != frame.get('hit_id')):
        raise HTTPException(409, '原怪物攻击的受伤豁免已改变，请刷新。')

    save = accept_control_damage_choice(combat, character, req, frame['checkpoint'], prompt)
    receipt = {'key': f'reaction:{req.pending_reaction_id}', 'payload': reaction_command_payload(req),
        'id': req.pending_reaction_id, 'type': req.reaction_type, 'save': deepcopy(save)}
    frame['choices'].append(receipt)
    state[FRAME] = frame
    save_turn_state(combat, actor_id, state)
    settled = await finish_incoming_hit(db, session, combat, character, frame['pending_hit'], frame['settled'],
        retaliation=frame['retaliation'], continuation_origin=frame['defense_receipt'])
    next_prompt = settled.get('reaction_prompt')

    state = get_turn_state(combat, actor_id)
    attack = state['ai_attack_continuation']
    summary = attack['incoming_summary']
    _settle_summary(summary, settled)
    attack['return_summary'] = deepcopy(summary)
    state['_ai_weapon_reaction_turn'] = token
    if next_prompt and not is_weapon_control_prompt(next_prompt):
        attack['incoming_after_damage'] = {'defender_id': target_id, 'child': frame['defense_receipt']}
    save_turn_state(combat, actor_id, state)
    over, outcome = (False, None) if next_prompt else await check_ai_outcome(db, session, combat)
    root = _remember_root(session, combat, actor_id, token, summary, next_prompt, over=over, outcome=outcome)
    _refresh_defender_receipt(session, combat, target_id, frame['defense_receipt'], summary, settled,
        next_prompt, over=over, outcome=outcome)

    answer = {}
    for choice in frame['choices']:
        answer = {**root, 'action': 'saving_throw', 'actor_id': target_id, 'actor_name': character.name,
            'combat_id': str(combat.id), 'reaction_type': choice['type'], 'pending_reaction_id': choice['id'],
            'reaction_resolved': True, 'reaction_effect': {'type': 'condition_damage_save_choice', 'save': choice['save']}}
        remember_combat_response(session, key=choice['key'], combat_id=str(combat.id), actor_id=target_id,
            payload=choice['payload'], response=answer)
    await commit_revisioned(db, session, session_changed=over, combat_changed=True)
    await _broadcast_combat(session, None if over else combat, CombatUpdate(**answer), db=db)
    return await _project_combat_event_for_user(db, session, user_id, answer)
