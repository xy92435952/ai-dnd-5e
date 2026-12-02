"""A hazard child resumes one participant of a paid reaction-movement step."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_hazard_decision_service import hazard_with_choice, hazard_choice_response
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_frame_service import movement_frame, movement_origin_matches, save_movement_frame, take_movement_frame
from services.combat_pushing_service import _hazard_damage


async def reaction_hazard_with_choice(db, *, session, combat, entity_id, position, owner_id, depth, participant,
        cursor=None, enemy_hazard_parent=False):
    continuation = {'source': 'reaction_move', 'movement_owner_id': str(owner_id),
        'movement_depth': depth, 'participant_index': participant}
    if enemy_hazard_parent:
        from services.combat_grapple_rules_service import grapple_sources
        enemy = next((row for row in (session.game_state or {}).get('enemies', [])
            if str(row.get('id')) == entity_id), None)
        if enemy and owner_id in grapple_sources(enemy.get('condition_durations')):
            continuation.update(enemy_hazard_parent=True, cursor=cursor)
    async def apply_damage(**resolved):
        return await _hazard_damage(db, session, combat,
            list((session.game_state or {}).get('enemies') or []), entity_id, position, **resolved)
    return await hazard_with_choice(db, session=session, combat=combat, entity_id=entity_id, position=position,
        continuation=continuation, damage_resolver=apply_damage)


async def resume_reaction_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    owner = continuation['movement_owner_id']
    frame = movement_frame(combat, owner, continuation['movement_depth'])
    participant = continuation['participant_index']
    triggers = ((frame or {}).get('step') or {}).get('triggers') or []
    if (not frame or frame.get('kind') != 'reaction' or frame.get('phase') != 'hazard'
            or frame.get('ready_trigger_index') != participant or not 0 <= participant < len(triggers)
            or triggers[participant]['target_id'] != str(character.id)
            or triggers[participant]['to'] != continuation['position']
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, '反应移动的危险豁免或受害者位置已经改变，请刷新。')
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    result['trigger'] = 'reaction_movement'
    if not prompt:
        frame['result']['hazards'].append(deepcopy(result))
        save_movement_frame(combat, owner, frame)
    # The existing movement parent persists the completed route and all receipts;
    # Ready's finisher writes its hazard logs once after the chain finishes.
    response = hazard_choice_response(character, req, result, save, hazard_result_to_log_text(result), prompt=prompt,
        concentration=bool(continuation.get('completed_hazard')),
        control_damage='hazard_control_checkpoint' in continuation)
    from services.combat_hazard_concentration_service import refresh_hazard_receipts
    refresh_hazard_receipts(session, combat, continuation, response)
    return response

_ENEMY_HAZARD = 'enemy_hazard_absorb_counterspell'
_STALE = '原反应移动的拖带、地格或回执已经改变，请刷新。'


def _enemy_parent(combat, window):
    from services.combat_reaction_movement_service import is_active_maneuver_move

    continuation = window.cast_state.get('continuation') or {}
    owner, depth = continuation.get('movement_owner_id'), continuation.get('movement_depth')
    if (continuation.get('source') != 'reaction_move' or not continuation.get('enemy_hazard_parent')
            or not owner or depth != 0 or owner == window.caster_id
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)):
        return None
    frame = movement_frame(combat, owner, depth) or {}
    participant = continuation.get('participant_index')
    step = frame.get('step') or {}
    triggers = step.get('triggers') or []
    position = (window.pending_snapshot.get('hazard') or {}).get('position')
    if (frame.get('kind') != 'reaction' or frame.get('phase') != 'hazard'
            or frame.get('turn_token') != window.turn_token or not is_active_maneuver_move(frame.get('source'))
            or frame.get('enemy_hazard_wait') != window.pending_spell_id
            or frame.get('cursor') != continuation.get('cursor') or frame.get('ready_trigger_index') != participant
            or not movement_origin_matches(combat, owner, frame) or not position
            or type(participant) is not int or not 0 < participant < len(triggers)
            or triggers[0].get('target_id') != owner or triggers[participant].get('target_id') != window.caster_id
            or triggers[participant].get('to') != position
            or (combat.entity_positions or {}).get(window.caster_id) not in (None, position)):
        return None
    return owner, frame


def enemy_hazard_parent_matches(combat, window):
    return _enemy_parent(combat, window) is not None


def _parent_receipts(session, combat, window, owner, frame):
    from services.ready_weapon_shield_counterspell_service import (
        _maneuver_parent_receipts, require_maneuver_parent_receipts,
    )

    require_maneuver_parent_receipts(session, combat, owner, frame)
    origins = _maneuver_parent_receipts(combat, owner, frame)
    attack, move = (combat_receipt(session, origin['key']).response for origin in origins)
    result = frame['result']
    movement = move.get('reaction_effect') or {}
    for receipt in (attack, move):
        prompt = receipt.get('reaction_prompt') or {}
        if not receipt.get('pending_movement') or not prompt.get(_ENEMY_HAZARD) \
                or prompt.get('instant_spell_id') != window.pending_spell_id:
            raise HTTPException(409, _STALE)
    if any(movement.get(key) != result.get(key) for key in
            ('from', 'to', 'path', 'distance_ft', 'cost_ft', 'hazards')):
        raise HTTPException(409, _STALE)
    digest = combat_command_fingerprint({
        'frame': {key: frame.get(key) for key in ('source', 'plan', 'cursor', 'step', 'ready_trigger_index')},
        'attack': {key: attack.get(key) for key in ('d20', 'attack_result', 'total_damage', 'raw_damage',
            'damage_roll', 'damage_rolls', 'maneuver_damage', 'target_id')},
    })
    saved = frame.get('enemy_hazard_fingerprint')
    if saved is not None and saved != digest:
        raise HTTPException(409, _STALE)
    return origins, digest


def bind_enemy_reaction_hazard(session, combat, prompt):
    from services.instant_counterspell_service import windows

    window = windows(session).get(prompt.get('instant_spell_id'))
    if window is None or (window.cast_state.get('continuation') or {}).get('source') != 'reaction_move':
        return
    parent = _enemy_parent(combat, window)
    if parent is None:
        raise HTTPException(409, _STALE)
    owner, frame = parent
    _, digest = _parent_receipts(session, combat, window, owner, frame)
    frame['enemy_hazard_fingerprint'] = digest
    save_movement_frame(combat, owner, frame)


async def require_enemy_hazard_origin(db, session, combat, window):
    from models import Character

    parent = _enemy_parent(combat, window)
    if parent is None:
        raise HTTPException(409, _STALE)
    owner, frame = parent
    _, digest = _parent_receipts(session, combat, window, owner, frame)
    character = await db.get(Character, owner)
    if (not character or str(character.session_id) != str(session.id)
            or frame.get('enemy_hazard_fingerprint') != digest):
        raise HTTPException(409, _STALE)


def _close_enemy_hazard(session, combat, window, response, result):
    from services.ready_weapon_shield_counterspell_service import _maneuver_parent_receipts

    saved = window.cast_state['continuation']
    owner = saved['movement_owner_id']
    frame = movement_frame(combat, owner, saved['movement_depth'])
    if not frame or frame.get('enemy_hazard_wait') != window.pending_spell_id:
        return response
    try:
        origins = _maneuver_parent_receipts(combat, owner, frame)
    except HTTPException:
        return response
    result_copy = deepcopy(frame['result'])
    if result:
        result_copy['hazards'].append(deepcopy(result))
    result_copy.update(pending_movement=False, reaction_prompt=None, stop_reason='combat_ended')
    fields = {'pending_movement': False, 'pending_counterspell': False, 'pending_damage': False,
        'pending_defense': False, 'pending_save': False, 'reaction_prompt': None, 'combat_over': True,
        'combat_revision': response['combat_revision'], 'entity_positions': response['entity_positions']}
    take_movement_frame(combat, owner, saved['movement_depth'])
    for origin in [*origins, *frame.get('child_receipts', [])]:
        record = combat_receipt(session, origin['key'])
        if (not record or not record.response or record.combat_id != window.combat_id
                or record.actor_character_id != str(origin['actor_id'])
                or record.fingerprint != combat_command_fingerprint(origin['payload'])
                or (record.response.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
            continue
        updated = {**record.response, **fields, 'reaction_movement_result': deepcopy(result_copy)}
        if origin['key'] == origins[1]['key']:
            updated.update(reaction_effect=deepcopy(result_copy), reaction_resolved=True)
        remember_combat_response(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=origin['actor_id'], payload=origin['payload'], response=updated,
            follow_spell_receipt=record.follow_spell_receipt)
    return {**response, **fields, 'reaction_movement_result': result_copy}


async def resume_enemy_hazard(db, *, session, combat, window, result, prompt):
    from api.combat.schemas import ReactionRequest
    from models import Character, GameLog
    from services.character_control_service import character_operator
    from services.combat_reaction_move_continuation_service import finish_reaction_move_child
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.state_revision_service import combat_revision_after_commit

    response = enemy_hazard_choice_fields(window, result, prompt)
    response.update(combat_id=window.combat_id, combat_revision=combat_revision_after_commit(db, session),
        entity_positions=deepcopy(combat.entity_positions or {}))
    response['narration'] = response.get('narration') or '被拖带的敌方正在施放吸收元素，等待反制。'
    if window.cast_state.get('closing_combat'):
        response.update(combat_over=True, pending_movement=False, reaction_prompt=None)
        return _close_enemy_hazard(session, combat, window, response, result)
    parent = _enemy_parent(combat, window)
    if parent is None or not window.choices:
        raise HTTPException(409, _STALE)
    owner, frame = parent
    req = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, req.character_id)
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, _STALE)
    if result:
        frame['result']['hazards'].append(deepcopy(result))
        save_movement_frame(combat, owner, frame)
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=response['narration'], dice_result={'hazard': deepcopy(result)}))

    async def reuse_result(_session_id, _req, _db, _user_id):
        return response

    operator = await character_operator(db, session, observer)
    return await finish_reaction_move_child(db, session=session, combat=combat, frame=frame, owner_id=owner,
        req=req, user_id=operator or session.host_user_id or session.user_id, resolve_reaction=reuse_result,
        publish=False)
