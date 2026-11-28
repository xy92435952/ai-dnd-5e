"""Resume an elemental contact inside a paid Ready or opportunity weapon push."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state


_MISMATCH = '原移动、反应攻击、推离或环境伤害回执已改变，请刷新。'
_BOUND = 'enemy_hazard_linked_receipts'
_AI_BOUND = 'enemy_hazard_linked_ai_opening'


def linked_window(window):
    continuation = window.cast_state.get('continuation') or {}
    return continuation.get('source') == 'pushing' and continuation.get('movement_depth') is not None


def linked_ai_push_parent(combat, pending, *, borrowed=False):
    from api.combat.schemas import MoveRequest
    from services.combat_linked_pushing_ready_service import _borrowed_root

    target = str(pending.get('target_id'))
    attack, maneuver = pending.get('attack_origin') or {}, pending.get('maneuver') or {}
    phase = attack.get('pushing_weapon_source')
    token = turn_token(combat)
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (phase not in {'ready', 'opportunity'} or attack.get('kind') != 'movement_attack'
            or attack.get('movement_depth') != 0 or attack.get('movement_owner_id') != target
            or pending.get('target_is_enemy') is not True or pending.get('hit') is not True
            or pending.get('turn_token') != token or not pending.get('pending_attack_id')
            or maneuver.get('name') != 'pushing' or maneuver.get('spent') is not True
            or (maneuver.get('save_result') or {}).get('success') is not False
            or not 0 <= index < len(order) or not order[index].get('is_enemy')
            or str(order[index].get('character_id')) != target):
        return None
    root = movement_frame(combat, target, 0) or (_borrowed_root(combat, target) if borrowed else None) or {}
    ai = (get_turn_state(combat, target).get('ai_attack_continuation') or {}).get('movement') or {}
    try:
        request = MoveRequest.model_validate(root.get('request'))
    except ValueError:
        return None
    if (root.get('kind') is not None or root.get('phase') != phase or not root.get('route')
            or root.get('turn_token') != token or request.expected_turn_token != token
            or not request.request_id or ai.get('request_id') != request.request_id or ai.get('completed')
            or request.combat_id != str(combat.id) or request.entity_id != target
            or root['request'] != request.model_dump()):
        return None
    return root, request


def supports_linked_enemy_hazard(combat, pending):
    return linked_ai_push_parent(combat, pending, borrowed=True) is not None


def _parent(combat, window):
    continuation = window.cast_state['continuation']
    owner, depth = continuation.get('movement_owner_id'), continuation.get('movement_depth')
    caster = window.caster_id
    if (continuation.get('enemy_hazard_parent') is not True or owner != caster or depth != 1
            or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)):
        return None
    frame = movement_frame(combat, caster, depth) or {}
    source, pending, progress = (frame.get(key) or {} for key in ('source', 'pending', 'progress'))
    root = linked_ai_push_parent(combat, pending)
    result, plan = progress.get('result') or {}, progress.get('plan') or {}
    cursor, path = continuation.get('cursor'), plan.get('path') or []
    point = (window.pending_snapshot.get('hazard') or {}).get('position')
    if (root is None or frame.get('kind') != 'pushing' or frame.get('turn_token') != window.turn_token
            or source.get('kind') != 'movement_hit' or source.get('parent_owner_id') != owner
            or source.get('parent_depth') != 0 or source.get('owner_id') != continuation.get('owner_id')
            or source.get('owner_id') != pending['maneuver'].get('source_id')
            or source.get('pending_attack_id') != pending['pending_attack_id']
            or pending['pending_attack_id'] != continuation.get('pending_attack_id')
            or frame.get('phase') != 'hazard' or progress.get('phase') != 'hazard'
            or progress.get('enemy_hazard_wait') != window.pending_spell_id
            or (frame.get('prompt') or {}).get('instant_spell_id') != window.pending_spell_id
            or progress.get('cursor') != cursor or type(cursor) is not int or not 0 <= cursor < len(path)
            or not point or path[cursor] != point or progress.get('position') != point
            or frame.get('origin') != point or root[0].get('origin') != point
            or (combat.entity_positions or {}).get(owner) not in (point, None)
            or progress.get('old_position') != (path[cursor - 1] if cursor else plan.get('from'))
            or result.get('path') != path[:cursor + 1] or result.get('distance_ft') != (cursor + 1) * 5
            or result.get('pending_movement') is not True):
        return None
    return frame, *root


def linked_parent_matches(combat, window):
    return _parent(combat, window) is not None


def linked_push_origin_records(session, combat, window, parent, *, bound=True, stamp_key=_BOUND,
        bind_ready_declaration=False, current_prompt=True):
    from services.combat_evasive_service import move_command_payload
    from services.combat_linked_pushing_ready_service import _is_reaction
    from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

    frame, root, request = parent
    target = request.entity_id
    pending, progress = frame['pending'], frame['progress']
    attack, maneuver = pending['attack_origin'], pending['maneuver']
    source, phase = maneuver['source_id'], root['phase']
    choice = attack.get('pushing_choice_origin') or {}
    releases = [entry for entry in root.get('child_receipts') or [] if entry.get('actor_id') == source
        and _is_reaction(entry, combat, target, 'ready_attack' if phase == 'ready' else 'opportunity_attack')]
    if (len(releases) != 1 or choice.get('actor_id') != source
            or not _is_reaction(choice, combat, target, 'pushing_attack')
            or choice['payload'].get('pending_reaction_id') != attack.get('_paid_pushing_reaction_id')
            or choice['payload'].get('maneuver_distance_ft') != maneuver['distance_ft']
            or choice not in (root.get('child_receipts') or [])):
        raise HTTPException(409, _MISMATCH)
    movement = {'key': f'move:{request.request_id}', 'actor_id': target, 'payload': move_command_payload(request)}
    release = releases[0]
    origins = [movement, release, choice]
    declaration = attack.get('weapon_declaration_origin')
    if declaration:
        payload = declaration.get('payload') or {}
        if (phase != 'ready' or declaration.get('actor_id') != source or not payload.get('request_id')
                or declaration.get('key') != f"ready:{payload['request_id']}"
                or payload.get('combat_id') != window.combat_id or payload.get('entity_id') != source
                or payload.get('action_type') != 'attack' or payload.get('target_id') not in {None, target}):
            raise HTTPException(409, _MISMATCH)
        origins.append(declaration)
    _require_movement_receipts(session, window.combat_id, origins)
    move, weapon, push = (combat_receipt(session, origin['key']).response for origin in origins[:3])
    weapon_effect, push_effect = weapon.get('reaction_effect') or {}, push.get('reaction_effect') or {}
    phase_rows = (move.get('ready_action_results') or [] if phase == 'ready'
        else move.get('opportunity_attacks') or [])
    hits = [entry for entry in phase_rows if entry.get('actor_id') == source and entry.get('target_id') == target
        and (entry.get('maneuver_effect') or {}).get('name') == 'pushing']
    if (move.get('entity_id') != target or not move.get('pending_movement')
            or (move.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id
            or (move.get('entity_positions') or {}).get(target) != progress['position']
            or weapon.get('pending_reaction_id') != release['payload']['pending_reaction_id']
            or weapon_effect.get('type') != f'{phase}_trigger' or weapon_effect.get('accepted') is not True
            or weapon_effect.get('target_id') != target
            or push.get('pending_reaction_id') != choice['payload']['pending_reaction_id']
            or push_effect.get('type') != 'hit_maneuver' or push_effect.get('accepted') is not True
            or push_effect.get('target_id') != target or len(hits) != 1
            or any((push_effect.get('maneuver') or {}).get(k) != maneuver[k]
                for k in ('name', 'source_id', 'distance_ft', 'save_result'))):
        raise HTTPException(409, _MISMATCH)
    if current_prompt and window.caster_id != target:
        prompt = move['reaction_prompt']
        if (prompt.get('pending_reaction_id') != window.reaction_id
                or prompt.get('reactor_character_id') != window.reactor_id
                or (not window.bardic_check and not window.cutting_words_check
                    and prompt.get('caster_id') != window.stack[-1].caster_id)):
            raise HTTPException(409, _MISMATCH)
    hit = hits[0]
    if (hit.get('attack_result') != pending['attack_roll']
            or any(hit['maneuver_effect'].get(k) != progress['result'].get(k)
                for k in ('path', 'distance_ft', 'requested_distance_ft', 'save', 'hazards', 'from', 'to'))):
        raise HTTPException(409, _MISMATCH)
    evidence = {
        'origins': origins,
        'attack_result': hit['attack_result'],
        'damage_roll': hit.get('damage_roll'),
        'damage': hit.get('damage'),
        'raw_damage': hit.get('raw_damage'),
        'superiority_roll': push.get('dice_roll'),
    }
    if declaration and bind_ready_declaration:
        evidence['ready_declaration_response'] = combat_receipt(session, declaration['key']).response
    digest = combat_command_fingerprint(evidence)
    saved = progress.get(stamp_key)
    if (bound and saved is None) or (saved is not None and saved != digest):
        raise HTTPException(409, _MISMATCH)
    return origins, digest



def linked_push_ai_opening_digest(session, combat, window, parent):
    from services.combat_opportunity_trigger_service import AI_ORIGIN
    from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin, _require_movement_receipts

    _, root, request = parent
    target = request.entity_id
    payload = {'combat_id': window.combat_id, 'expected_turn_token': request.expected_turn_token}
    ready = {'key': f'ai-enemy-ready-spell-origin:{window.combat_id}:{request.expected_turn_token}',
        'actor_id': target, 'payload': payload}
    opportunity = opportunity_ai_origin(combat, target)
    marker = root.get(AI_ORIGIN)
    origins = [origin for origin in (ready, opportunity) if combat_receipt(session, origin['key']) is not None]
    if marker and (marker.get('key') != opportunity['key'] or opportunity not in origins):
        raise HTTPException(409, _MISMATCH)
    _require_movement_receipts(session, window.combat_id, origins)
    evidence = {}
    for origin in origins:
        receipt = combat_receipt(session, origin['key'])
        original = receipt.response.get('reaction_prompt') or {}
        if (not receipt.response.get('pending_movement') or not original.get('pending_reaction_id')
                or (marker and origin == opportunity
                    and original['pending_reaction_id'] != marker.get('prompt_id'))):
            raise HTTPException(409, _MISMATCH)
        evidence[origin['key']] = receipt.response
    return combat_command_fingerprint(evidence)


def _require_ai_opening(session, combat, window, parent):
    actual = linked_push_ai_opening_digest(session, combat, window, parent)
    previous = parent[0]['progress'].get(_AI_BOUND)
    if previous is not None and previous != actual:
        raise HTTPException(409, _MISMATCH)


def bind_linked_enemy_hazard(session, combat, prompt):
    from services.instant_counterspell_service import windows

    window = windows(session).get((prompt or {}).get('instant_spell_id'))
    if not window or not linked_window(window):
        return
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, _MISMATCH)
    _, digest = linked_push_origin_records(session, combat, window, parent, bound=False)
    frame = parent[0]
    frame['progress'][_BOUND] = digest
    frame['progress'][_AI_BOUND] = linked_push_ai_opening_digest(session, combat, window, parent)
    save_movement_frame(combat, window.caster_id, frame)


async def require_linked_hazard_origin(db, session, combat, window):
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, _MISMATCH)
    linked_push_origin_records(session, combat, window, parent)
    _require_ai_opening(session, combat, window, parent)
    source = await db.get(Character, parent[0]['source']['owner_id'])
    if source is None or str(source.session_id) != str(session.id):
        raise HTTPException(409, _MISMATCH)


async def resume_linked_enemy_hazard(db, *, session, combat, window, result, prompt):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_reaction_move_continuation_service import finish_reaction_move_child
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
    from services.state_revision_service import combat_revision_after_commit

    response = enemy_hazard_choice_fields(window, result, prompt)
    response.update(attack_roll_resumed=True, combat_id=window.combat_id,
        combat_revision=combat_revision_after_commit(db, session), pending_movement=bool(prompt),
        reaction_prompt=prompt)
    response['narration'] = response.get('narration') or '敌方正在施放吸收元素，等待反制。'
    if window.cast_state.get('closing_combat'):
        return close_linked_push_wait(session, combat, window, response,
            owner_id=window.caster_id, wait_key='enemy_hazard_wait')
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, _MISMATCH)
    linked_push_origin_records(session, combat, window, parent)
    _require_ai_opening(session, combat, window, parent)
    frame = parent[0]
    if prompt:
        frame['prompt'] = deepcopy(prompt)
        save_movement_frame(combat, window.caster_id, frame)
        refresh_waiting_receipts(session, window, prompt)
        return response
    if result is None or not window.choices:
        raise HTTPException(409, _MISMATCH)
    req = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, req.character_id)
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, _MISMATCH)

    async def settle(_session_id, _req, _db, _user_id):
        frame['phase'], frame['prompt'] = 'ready', None
        progress = frame['progress']
        progress.pop('enemy_hazard_wait')
        progress.pop(_BOUND)
        progress.pop(_AI_BOUND, None)
        progress['phase'] = 'ready'
        progress['result']['hazards'].append(deepcopy(result))
        save_movement_frame(combat, window.caster_id, frame)
        db.add(GameLog(session_id=session.id, role='system', log_type='combat',
            content=response['narration'], dice_result=response['dice_result']))
        return response

    return await finish_reaction_move_child(db, session=session, combat=combat, frame=frame,
        owner_id=window.caster_id, req=req, user_id=await character_operator(db, session, observer) or str(session.user_id),
        resolve_reaction=settle, saved_defense=True, publish=False)


def close_linked_push_wait(session, combat, window, response, *, owner_id, wait_key):
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state

    frame = movement_frame(combat, owner_id, 1) or {}
    if (frame.get('progress') or {}).get(wait_key) == window.pending_spell_id:
        take_movement_frame(combat, owner_id, 1)
        take_movement_frame(combat, owner_id, 0)
    closed = {'reaction_prompt': None, 'pending_counterspell': False, 'pending_defense': False,
        'pending_damage': False, 'pending_save': False, 'pending_movement': False, 'combat_over': True}
    state = read_gameplay_state(session)
    for row in state.adjudication.combat_commands.values():
        if row.combat_id != window.combat_id or not row.response:
            continue
        for view in (row.response, row.response.get('movement_result') or {}):
            if (view.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id:
                view.update(closed, combat_revision=response['combat_revision'])
    write_gameplay_state(session, state)
    return {**response, **closed, 'cancelled': True, 'entity_positions': deepcopy(combat.entity_positions or {})}
