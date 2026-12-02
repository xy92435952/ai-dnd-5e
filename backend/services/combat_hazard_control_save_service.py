"""Optional control-effect saves after paid environmental damage."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_control_damage_choice_service import KEYS, KIND, accept_control_damage_choice, advance_control_damage_choice
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state

SOURCE = 'hazard_damage'


def supports_hazard_control_save(continuation):
    if 'confusion_step' in continuation:
        return False
    source = continuation.get('source')
    trigger = (continuation.get('hazard') or {}).get('trigger')
    fall = trigger == 'fall_damage'
    if source == 'feather_fall_expiration':
        return bool(continuation.get(source)) and trigger in {'fall_damage', source}
    if continuation.get('return_event_id'):
        return source in {'banishment_return', 'turn_start'} and fall == bool(continuation.get('return_fall'))
    if fall:
        return source in {'ordinary_move', 'pushing', 'reaction_move_fall', 'area_push_fall',
            'shove_fall', 'linked_pushing_fall', 'boss_fall_damage', 'ai_recharge_fall'}
    return source in {'ordinary_move', 'turn_start', 'reaction_move', 'pushing', 'area_push'}


def is_hazard_control_prompt(prompt):
    origin = (prompt or {}).get('continuation') or {}
    return origin.get('kind') == KIND and origin.get('source') == SOURCE


def hazard_fall_save_key(prompt):
    if is_hazard_control_prompt(prompt):
        return KEYS[prompt['continuation']['choice']]
    return 'pending_indomitable'


def bind_fall_save(combat, target_id, prompt, fields, *, result=None):
    if not prompt:
        return
    state = get_turn_state(combat, target_id)
    key = hazard_fall_save_key(prompt)
    saved = {**state[key], **fields}
    if result is not None:
        origin = deepcopy(saved['continuation'])
        origin.get('hazard_parent', origin)['completed_hazard'] = deepcopy(result)
        saved['continuation'] = origin
    state[key] = saved
    save_turn_state(combat, target_id, state)
    prompt.update(fields)
    if is_hazard_control_prompt(prompt):
        prompt['continuation'] = saved['continuation']


async def ground_turn_save_precedes_control_check(db, combat, prompt):
    """Keep the AI receipt while a ground save can lead to a control save."""
    from models import Character
    from services.combat_control_rules_service import active_control_effects

    target_id = (prompt or {}).get('reactor_character_id')
    if not target_id or not prompt.get('pending_reaction_id'):
        return False
    pending = get_turn_state(combat, target_id).get(KEYS['indomitable']) or {}
    origin = pending.get('continuation') or {}
    if (pending.get('pending_reaction_id') != prompt['pending_reaction_id']
            or origin.get('kind') != 'hazard_save' or origin.get('source') != 'turn_start'
            or not supports_hazard_control_save(origin)):
        return False
    target = await db.get(Character, target_id)
    return target is not None and any(rule.damage_save for rule, _ in active_control_effects(
        target.conditions, target.condition_durations))


async def pause_paid_hazard_control_save(db, session, combat, character, saved, result, checkpoint):
    origin = {'source': SOURCE, 'target_id': str(character.id)}
    if owner := saved.get('movement_owner_id'):
        origin['movement_owner_id'] = owner
    prompt = await advance_control_damage_choice(db, session=session, combat=combat, character=character,
        checkpoint=checkpoint, target_state=result, origin=origin)
    if prompt:
        # This is stored on the server-owned prompt, whose continuation is
        # removed from both viewer snapshots and replies.
        parent = deepcopy(saved)
        for key in ('hazard_absorption_paid', 'hazard_absorption_choice'):
            parent.pop(key, None)
        parent['turn_token'] = prompt['continuation']['turn_token']
        parent['hazard_control_checkpoint'] = deepcopy(checkpoint)
        prompt['continuation']['hazard_parent'] = parent
        state = get_turn_state(combat, character.id)
        state[KEYS[prompt['continuation']['choice']]] = prompt
        save_turn_state(combat, character.id, state)
    return prompt


async def resolve_hazard_control_save(db, *, session, combat, character, req, prompt, user_id):
    from api.combat._shared import _project_ai_control_prompts_for_user
    from services.combat_banishment_service import is_banished
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_decision_service import resume_hazard_save
    from services.combat_movement_frame_service import movement_frame

    origin = prompt['continuation']
    parent = deepcopy(origin['hazard_parent'])
    result = parent['completed_hazard']
    target_id = str(character.id)
    if (req.pending_spell_id or req.target_id not in {None, target_id}
            or req.combat_id != str(combat.id) or prompt['combat_id'] != str(combat.id)
            or origin['turn_token'] != turn_token(combat) or origin['target_id'] != target_id
            or result.get('target_id') != target_id or not result.get('final_damage')
            or not supports_hazard_control_save(parent) or not hazard_position_matches(combat, character, parent)):
        raise HTTPException(409, '原环境伤害的受伤豁免、目标或位置已改变，请刷新。')
    if parent['source'] == 'feather_fall_expiration':
        from services.combat_turn_start_hazard_service import require_turn_start_feather_expiration
        require_turn_start_feather_expiration(session, combat, character, req, parent)
    if parent['source'] == 'ordinary_move':
        frame = movement_frame(combat, parent['movement_owner_id'], 0) or {}
        if (frame.get('phase') != 'hazard' or frame.get('turn_token') != origin['turn_token']
                or (frame.get('request') or {}).get('request_id') != parent.get('movement_request_id')
                or target_id not in (frame.get('hazard_targets') or ())
                or target_id in (frame.get('hazard_results') or {})):
            raise HTTPException(409, '原环境伤害所属移动已改变，请刷新。')
    absent = is_banished(character)
    if absent and req.reaction_type != 'decline':
        raise HTTPException(409, '受术者已离场，可放弃选择并保留已经结算的伤害。')
    checkpoint = parent['hazard_control_checkpoint']
    save = accept_control_damage_choice(combat, character, req, checkpoint, prompt)
    if absent:
        from services.combat_hazard_concentration_service import finish_hazard_concentration
        checkpoint.clear()
        await finish_hazard_concentration(db, session, character, result, None)
    response = await resume_hazard_save(db, session=session, combat=combat, character=character,
        req=req, continuation=parent, save=save, user_id=user_id)
    if parent['source'] in {'boss_fall_damage', 'ai_recharge_fall'}:
        return response
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)
