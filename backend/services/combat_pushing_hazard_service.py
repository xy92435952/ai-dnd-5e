"""A pushing maneuver resumes after its destination's saved hazard choice."""
from contextlib import nullcontext
from copy import deepcopy

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_active_aftermath_service import FRAME, refresh_aftermath
from services.combat_command_service import combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_hazard_decision_service import hazard_choice_response
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_pushing_service import advance_pushing
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY, commit_revisioned


async def refresh_pushing_states(db, session, combat, source, target, root):
    from services.combat_active_aftermath_service import live_target_state
    from services.combat_pushing_service import _entity
    updates = {str(state['target_id']): deepcopy(state) for state in root.get('target_results', [])
        if state.get('target_id')}
    for actor, field in ((source, 'actor_state'), (target, 'target_state')):
        identity = str(actor['id'] if isinstance(actor, dict) else actor.id)
        current = {**live_target_state(actor), 'position': deepcopy(combat.entity_positions.get(identity))}
        root[field] = {**root.get(field, {}), **current}
        updates[identity] = {**updates.get(identity, {}), **current}
    for identity, state in updates.items():
        if identity not in (combat.entity_positions or {}):
            continue
        actor = await _entity(db, session, (session.game_state or {}).get('enemies', []), identity)
        state.update(**live_target_state(actor), position=deepcopy(combat.entity_positions[identity]))
    target_id = str(target['id'] if isinstance(target, dict) else target.id)
    root['target_state'].update(updates[target_id])
    root.update(target_new_hp=root['target_state']['hp_current'], target_results=list(updates.values()),
        entity_positions=deepcopy(combat.entity_positions))
    root['maneuver_effect']['target_results'] = deepcopy(root['target_results'])


async def advance_saved_push(db, *, session, combat, frame, root):
    effect = await advance_pushing(db, session=session, combat=combat, pending=frame['pending'],
        enemies=list((session.game_state or {}).get('enemies', [])), target_state=root['target_state'],
        progress=frame['pushing'])
    update_push_result(combat, root, effect)
    if not effect.get('pending_movement'):
        frame.pop('pushing', None)


def update_push_result(combat, root, effect):
    previous = root.get('maneuver_effect') or {}
    root['narration'] = root['narration'].removesuffix(' ' + previous.get('narration', '')) + ' ' + effect['narration']
    root.update(maneuver_effect=deepcopy(effect), target_new_hp=root['target_state'].get('hp_current'),
        target_results=deepcopy([*root.get('target_results', []), *effect['target_results']]),
        entity_positions=deepcopy(combat.entity_positions),
        pending_movement=bool(effect.get('pending_movement')))


async def resume_pushing_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    owner = continuation.get('owner_id')
    frame = deepcopy(get_turn_state(combat, owner).get(FRAME) or {})
    pending, progress = frame.get('pending') or {}, frame.get('pushing') or {}
    if (frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or pending.get('pending_attack_id') != continuation.get('pending_attack_id')
            or str(pending.get('target_id')) != str(character.id) or progress.get('phase') != 'hazard'
            or progress.get('cursor') != continuation.get('cursor')
            or req.target_id not in {None, str(character.id)} or req.pending_spell_id
            or not hazard_position_matches(combat, character, continuation)
            or progress.get('position') != continuation['position']):
        raise HTTPException(409, '推离危险豁免所属攻击、进度或位置已经改变，请刷新。')
    source = await db.get(Character, owner)
    record = combat_receipt(session, f"damage:{pending['pending_attack_id']}")
    if (not source or not record or record.response is None
            or str(source.session_id) != str(session.id) or str(character.session_id) != str(session.id)):
        raise HTTPException(409, '推离攻击的参与角色或伤害回执已经改变，请刷新。')
    root = deepcopy(record.response)
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        from services.combat_hazard_concentration_service import apply_hazard_with_concentration
        hazard, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
            character=character, continuation=continuation, save=save, req=req)
        if not prompt:
            progress['result']['hazards'].append(hazard)
            progress['phase'] = 'ready'
        narration = hazard_result_to_log_text(hazard)
        response = {**hazard_choice_response(character, req, hazard, save, narration, prompt=prompt,
            concentration=bool(continuation.get('completed_hazard')),
            control_damage='hazard_control_checkpoint' in continuation),
            'actor_id': str(character.id), 'attack_roll_resumed': True, 'combat_id': str(combat.id)}
        response = await refresh_aftermath(db, session=session, combat=combat, character=character,
            req=req, source=source, target=character, frame=frame, root=root, response=response)
        from services.combat_hazard_concentration_service import refresh_hazard_receipts
        refresh_hazard_receipts(session, combat, continuation, response)
        if not prompt:
            db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=response['narration'],
                dice_result=response['dice_result']))
        # refresh_aftermath owns both the root damage receipt and all child receipts.
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, None if root.get('combat_over') else combat,
        CombatUpdate(action='saving_throw', actor_id=str(character.id), actor_name=character.name,
            target_id=str(character.id), target_state=response['target_state'], actor_state=response['actor_state'],
            narration=response['narration'], dice_result=response['dice_result'], maneuver_effect=root['maneuver_effect'],
            target_results=root.get('target_results', []), reaction_prompt=response.get('reaction_prompt'),
            pending_save=response['pending_save'], pending_pushing=response['pending_pushing'],
            pending_after_damage=response['pending_after_damage'], pending_movement=response['pending_movement'], combat_over=root.get('combat_over', False),
            outcome=root.get('outcome')), db=db)
    return response


_ENEMY_PUSH_FLAG = 'enemy_hazard_absorb_counterspell'
_PUSH_MISMATCH = '原推离攻击、环境伤害或反制回执已改变，请刷新。'


def is_enemy_push_prompt(prompt):
    prompt = prompt or {}
    return bool(prompt.get(_ENEMY_PUSH_FLAG) and prompt.get('pending_pushing')
        and prompt.get('active_aftermath_owner_id') and prompt.get('pending_attack_id'))


def save_enemy_push_wait(combat, pending, progress, prompt):
    from services.combat_turn_state_service import save_turn_state

    owner = str(pending['maneuver']['source_id'])
    progress['enemy_hazard_wait'] = prompt['instant_spell_id']
    state = get_turn_state(combat, owner)
    frame = state.get(FRAME) or {}
    # The outer damage handler adds its aftermath events in this same transaction.
    # Projecting its first prompt already needs the actual saved pushed position.
    if (frame.get('pending') or {}).get('pending_attack_id') != pending['pending_attack_id']:
        frame = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
            'pending': deepcopy(pending), 'receipts': []}
    state[FRAME] = {**frame, 'pushing': deepcopy(progress)}
    save_turn_state(combat, owner, state)


def _enemy_push_frame(combat, window):
    continuation = window.cast_state.get('continuation') or {}
    owner, attack_id = continuation.get('owner_id'), continuation.get('pending_attack_id')
    if (continuation.get('source') != 'pushing' or continuation.get('enemy_hazard_parent') is not True
            or not owner or not attack_id or continuation.get('movement_depth') is not None
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)):
        return None
    frame = get_turn_state(combat, owner).get(FRAME) or {}
    pending, progress = frame.get('pending') or {}, frame.get('pushing') or {}
    maneuver, planned = pending.get('maneuver') or {}, progress.get('plan') or {}
    position = (window.pending_snapshot.get('hazard') or {}).get('position')
    cursor = continuation.get('cursor')
    path = planned.get('path') or []
    result = progress.get('result') or {}
    if (frame.get('combat_id') != window.combat_id or frame.get('turn_token') != window.turn_token
            or pending.get('turn_token') != window.turn_token or pending.get('pending_attack_id') != attack_id
            or str(pending.get('target_id')) != window.caster_id or pending.get('target_is_enemy') is not True
            or (pending.get('attack_origin') or {}).get('kind') is not None
            or not pending.get('_pushing_maneuver_origin') or maneuver.get('name') != 'pushing'
            or str(maneuver.get('source_id')) != owner or (maneuver.get('save_result') or {}).get('success') is not False
            or progress.get('phase') != 'hazard' or progress.get('enemy_hazard_wait') != window.pending_spell_id
            or progress.get('cursor') != cursor or type(cursor) is not int or not 0 <= cursor < len(path)
            or not position or path[cursor] != position or progress.get('position') != position
            or (combat.entity_positions or {}).get(window.caster_id) not in (None, position)
            or result.get('path') != path[:cursor + 1] or result.get('distance_ft') != (cursor + 1) * 5
            or result.get('pending_movement') is not True):
        return None
    return owner, attack_id, frame


def enemy_hazard_parent_matches(combat, window):
    from services.combat_linked_pushing_hazard_service import linked_window, linked_parent_matches

    if linked_window(window):
        return linked_parent_matches(combat, window)
    return _enemy_push_frame(combat, window) is not None


def _enemy_push_record(session, window, owner, attack_id, frame, *, require_bound=True):
    from services.combat_command_service import combat_command_fingerprint

    root = combat_receipt(session, f'damage:{attack_id}')
    state, pushing = frame['pending'], frame['pushing']
    response = root.response if root else None
    if not response:
        raise HTTPException(409, _PUSH_MISMATCH)
    prompt = response.get('reaction_prompt') or {}
    effect, progress = response.get('maneuver_effect') or {}, pushing['result']
    if (root.combat_id != window.combat_id or root.actor_character_id != owner
            or root.fingerprint != combat_command_fingerprint({'pending_attack_id': attack_id})
            or str(response.get('actor_id')) != owner or str(response.get('target_id')) != window.caster_id
            or not response.get('pending_pushing') or not is_enemy_push_prompt(prompt)
            or prompt.get('instant_spell_id') != window.pending_spell_id
            or effect.get('name') != 'pushing'
            or any(effect.get(key) != progress.get(key) for key in
                ('path', 'save', 'distance_ft', 'requested_distance_ft', 'hazards', 'from', 'to'))):
        raise HTTPException(409, _PUSH_MISMATCH)
    digest = pushing_weapon_damage_stamp(response)
    saved_digest = pushing.get('enemy_hazard_damage_receipt')
    if ((require_bound and saved_digest is None) or (saved_digest is not None and saved_digest != digest)):
        raise HTTPException(409, _PUSH_MISMATCH)

    require_paid_pushing_maneuver(session, state, window.combat_id, owner, attack_id, window.caster_id)
    return root, digest


def pushing_weapon_damage_stamp(response):
    from services.combat_command_service import combat_command_fingerprint

    return combat_command_fingerprint({key: response.get(key) for key in (
        'damage_dice', 'damage_roll', 'damage_rolls', 'critical_damage_rolls', 'damage_total',
        'total_damage', 'raw_damage', 'maneuver_damage', 'target_id')})


def require_paid_pushing_maneuver(session, pending, combat_id, owner, attack_id, target_id):
    from services.combat_command_service import combat_command_fingerprint

    origin = pending.get('_pushing_maneuver_origin') or {}
    payload = origin.get('payload') or {}
    selection_id = f'hit_maneuver_{attack_id}'
    declaration = combat_receipt(session, origin.get('key'))
    accepted = declaration.response if declaration else None
    if (not accepted or origin.get('key') != f'reaction:{selection_id}' or origin.get('actor_id') != owner
            or declaration.combat_id != combat_id or declaration.actor_character_id != owner
            or declaration.fingerprint != combat_command_fingerprint(payload)
            or payload.get('pending_reaction_id') != selection_id or payload.get('combat_id') != combat_id
            or payload.get('character_id') != owner or payload.get('target_id') != target_id
            or payload.get('reaction_type') != 'pushing_attack'
            or payload.get('maneuver_distance_ft') != pending['maneuver']['distance_ft']
            or accepted.get('reaction_type') != 'pushing_attack' or accepted.get('attack_maneuver_resolved') is not True
            or accepted.get('pending_attack_id') != attack_id or accepted.get('target_id') != target_id):
        raise HTTPException(409, _PUSH_MISMATCH)


def bind_enemy_push_origin(session, combat, prompt):
    from services.combat_turn_state_service import save_turn_state
    from services.instant_counterspell_service import windows

    window = windows(session).get(prompt.get('instant_spell_id'))
    parent = _enemy_push_frame(combat, window) if window else None
    if parent is None:
        raise HTTPException(409, _PUSH_MISMATCH)
    owner, attack_id, frame = parent
    _, digest = _enemy_push_record(session, window, owner, attack_id, frame, require_bound=False)
    state = get_turn_state(combat, owner)
    frame['pushing']['enemy_hazard_damage_receipt'] = digest
    state[FRAME] = frame
    save_turn_state(combat, owner, state)


async def require_enemy_hazard_origin(db, session, combat, window):
    from services.combat_linked_pushing_hazard_service import linked_window, require_linked_hazard_origin

    if linked_window(window):
        return await require_linked_hazard_origin(db, session, combat, window)
    parent = _enemy_push_frame(combat, window)
    if parent is None:
        raise HTTPException(409, _PUSH_MISMATCH)
    owner, attack_id, frame = parent
    source = await db.get(Character, owner)
    if not source or str(source.session_id) != str(session.id):
        raise HTTPException(409, _PUSH_MISMATCH)
    _enemy_push_record(session, window, owner, attack_id, frame)


def _close_enemy_push(session, combat, window, result, response):
    from services.combat_active_aftermath_service import public_state
    from services.combat_command_service import combat_command_fingerprint, remember_combat_response
    from services.combat_turn_state_service import save_turn_state
    continuation = window.cast_state['continuation']
    owner, attack_id = continuation['owner_id'], continuation['pending_attack_id']
    state = get_turn_state(combat, owner)
    frame = state.get(FRAME) or {}
    if ((frame.get('pending') or {}).get('pending_attack_id') == attack_id
            and (frame.get('pushing') or {}).get('enemy_hazard_wait') == window.pending_spell_id):
        state.pop(FRAME, None)
        if (state.get('pending_attack') or {}).get('pending_attack_id') == attack_id:
            state.pop('pending_attack')
        save_turn_state(combat, owner, state)
    closed = {'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
        'pending_damage': False, 'pending_save': False, 'pending_pushing': False, 'pending_movement': False,
        'combat_over': bool(window.cast_state.get('closing_combat')), 'combat_revision': response['combat_revision'], 'entity_positions': deepcopy(combat.entity_positions or {})}
    payload = {'pending_attack_id': attack_id}
    key = f'damage:{attack_id}'
    record = combat_receipt(session, key)
    root = deepcopy(record.response) if record and record.response else {}
    if (root and record.combat_id == window.combat_id and record.actor_character_id == owner
            and record.fingerprint == combat_command_fingerprint(payload)
            and (root.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id):
        effect = root['maneuver_effect']
        effect.update(pending_movement=False, blocked_by='interrupted',
            to=deepcopy((combat.entity_positions or {}).get(window.caster_id)))
        if result:
            effect['hazards'].append(deepcopy(result))
        root.update(closed, turn_state=public_state(combat, owner))
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=owner,
            payload=payload, response=root)
        response['maneuver_effect'] = deepcopy(effect)
    response.update(closed, cancelled=True)
    return response


async def resume_enemy_hazard(db, *, session, combat, window, result, prompt):
    from services.combat_linked_pushing_hazard_service import linked_window, resume_linked_enemy_hazard

    if linked_window(window):
        return await resume_linked_enemy_hazard(db, session=session, combat=combat, window=window,
            result=result, prompt=prompt)
    from api.combat.schemas import ReactionRequest
    from services.combat_pushing_service import _entity
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.combat_turn_state_service import save_turn_state
    from services.state_revision_service import combat_revision_after_commit

    response = enemy_hazard_choice_fields(window, result, prompt)
    response.update(attack_roll_resumed=True, combat_id=window.combat_id,
        combat_revision=combat_revision_after_commit(db, session))
    response['narration'] = response.get('narration') or '敌方正在施放吸收元素，等待反制。'
    if window.cast_state.get('closing_combat'):
        return _close_enemy_push(session, combat, window, result, response)
    parent = _enemy_push_frame(combat, window)
    if parent is None:
        raise HTTPException(409, _PUSH_MISMATCH)
    owner, attack_id, frame = parent
    record, _ = _enemy_push_record(session, window, owner, attack_id, frame)
    source = await db.get(Character, owner)
    target = await _entity(db, session, (session.game_state or {}).get('enemies', []), window.caster_id)
    if source is None or str(source.session_id) != str(session.id) or target is None:
        return _close_enemy_push(session, combat, window, result, response)
    # This receipt belongs to a real decision in this Counterspell stack.
    # Closing combat is handled separately and creates no synthetic observer.
    request = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, request.character_id)
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, _PUSH_MISMATCH)
    frame = deepcopy(frame)
    if result:
        progress = frame['pushing']
        progress.pop('enemy_hazard_wait', None)
        progress['result']['hazards'].append(result)
        progress['phase'] = 'ready'
        source_state = get_turn_state(combat, owner)
        source_state[FRAME] = frame
        save_turn_state(combat, owner, source_state)
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=response['narration'],
            dice_result={'hazard': deepcopy(result)}))
    root = deepcopy(record.response)
    return await refresh_aftermath(db, session=session, combat=combat, character=observer, req=request,
        source=source, target=target, frame=frame, root=root, response=response)
