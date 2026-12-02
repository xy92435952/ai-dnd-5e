"""A forced area displacement returns to its own paid spell, never an attack."""
from contextlib import nullcontext
from contextvars import ContextVar
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state

_resolving = ContextVar('area_push_child', default=None)


def resolving_area_push_child(combat, req):
    # Only suppress the unrelated pending-attack gate inside a validated parent.
    # The child still performs its own current reaction/resource authorization.
    return _resolving.get() == (str(combat.id), str(req.character_id), req.pending_reaction_id)


async def allows_area_push_defense(db, session, combat, state, req):
    """The external paid-defense bridge runs before the movement wrapper."""
    from services.movement_defense_counterspell_service import owns_defense_request
    from services.movement_rebuke_counterspell_service import owns_request
    from services.movement_rebuke_parent_service import chain
    from services.ready_enemy_spell_shield_counterspell_service import owns_request as owns_ready_spell_shield
    if owns_ready_spell_shield(session, state, req):
        pending = state.get('pending_spell_reaction') or {}
        owner = pending.get('movement_owner_id')
        frame = movement_frame(combat, owner, 0) if owner else None
        if frame and is_area_weapon_parent(frame):
            await require_area_push_parent(db, session, combat, owner, frame)
            return True
    if not (await owns_defense_request(db, session, combat, state, req)
            or await owns_request(db, session, combat, state, req)):
        return False
    incoming = state.get('pending_attack_reaction') or {}
    owner = incoming.get('movement_owner_id')
    frame = movement_frame(combat, owner) if owner else None
    if not frame or chain(combat, owner, validate_root=False)[-1][1].get('kind') != 'area_push':
        return False
    await require_area_push_parent(db, session, combat, owner, frame)
    return True


def push_depth(cast_state):
    ready = cast_state['origin'].get('ready_action') or {}
    return int(ready.get('_movement_depth', -1)) + 1


def is_area_weapon_parent(frame):
    """Recognize a direct, receipt-backed Thunderwave displacement."""
    return (frame.get('kind') == 'area_push' and frame.get('depth', 0) == 0
        and (frame.get('source') or {}).get('family') == 'area'
        and bool((frame.get('pending') or {}).get('area_roll_origin')))


def area_push_origin(combat, pending, cast_state, target_id):
    seq = pending['area_sequence']
    state = seq['push_state']
    progress = state['progress'][target_id]
    return {'source': 'area_push', 'family': state['family'], 'caster_id': state['caster_id'],
        'event_id': seq['event_id'], 'movement_owner_id': target_id,
        'movement_depth': push_depth(cast_state), 'cursor': progress['cursor']}


def save_area_push_frame(combat, pending, cast_state, prompt=None):
    seq = pending['area_sequence']
    state = seq['push_state']
    owner = state['targets'][state['index']]
    progress = state['progress'][owner]
    frame = {'kind': 'area_push', 'depth': push_depth(cast_state), 'turn_token': turn_token(combat),
        'origin': deepcopy((combat.entity_positions or {}).get(owner)), 'phase': progress['phase'],
        'source': {'kind': 'area_push', 'caster_id': state['caster_id'], 'event_id': seq['event_id'],
            'family': state['family']}, 'pending': deepcopy(pending), 'cast_state': deepcopy(cast_state),
        'ready_actions': deepcopy(progress['result']['ready_action_results']), 'opportunities': [],
        'prompt': deepcopy(prompt)}
    previous = movement_frame(combat, owner, frame['depth']) or {}
    if previous and (previous.get('kind') != 'area_push' or previous.get('source') != frame['source']):
        raise HTTPException(409, '区域推离原父帧已被替换，请刷新。')
    for key in ('child_receipts', 'protection_receipts', 'bound_parent_receipts'):
        if previous.get(key):
            frame[key] = deepcopy(previous[key])
    save_movement_frame(combat, owner, frame)
    return frame


async def pause_area_push(db, *, session, combat, caster, pending, cast_state, prompt):
    from services.combat_core_spell_service import field
    seq = pending['area_sequence']
    state = seq['push_state']
    owner = state['targets'][state['index']]
    progress = state['progress'][owner]
    prompt = {**deepcopy(prompt), 'movement_owner_id': owner, 'area_push_pending': True}
    progress['waiting_prompt'] = deepcopy(prompt)
    progress['result']['pending_movement'] = True
    from services.combat_active_aftermath_service import live_target_state
    from services.combat_pushing_service import _entity
    target = await _entity(db, session, list((session.game_state or {}).get('enemies', [])), owner)
    applied = seq['checkpoints'][owner]['application']['target_state']
    applied.update(**live_target_state(target), position=deepcopy(combat.entity_positions.get(owner)),
        forced_movement=deepcopy(progress['result']))
    applied['new_hp'] = applied['hp_current']
    save_area_push_frame(combat, pending, cast_state, prompt)
    pending['pending_movement'] = True
    if state['family'] in {'area_ai', 'area_ready_ai'}:
        pending['spell_target'] = prompt['reactor_character_id']
        if state['family'] == 'area_ready_ai':
            from services.combat_ready_spell_hit_service import stage_ready_spell_hit
            await stage_ready_spell_hit(db, session=session, combat=combat, caster_id=state['caster_id'],
                caster_name=field(caster, 'name'), ready_action=pending['ready_cast'],
                spell=pending['spell_data'], spell_name=pending['spell_name'], target_id=pending['spell_target'],
                attack_roll=None, context=pending, engine='enemy', after_prompt=prompt)
        else:
            from services.combat_ai_spell_hit_service import stage_ai_spell_hit
            await stage_ai_spell_hit(db, session=session, combat=combat, caster_id=state['caster_id'],
                caster_name=field(caster, 'name'), context=pending, after_prompt=prompt)
    else:
        from services.combat_spell_hit_reaction_service import stage_spell_hit
        await stage_spell_hit(db, session=session, combat=combat, caster=caster, pending=pending,
            spell=cast_state['spell'], cast_state=cast_state, after_prompt=prompt)
    raise HTTPException(409, '区域推离的原后续选择无法保存，请刷新。')


def validate_area_push_cast_state(frame, parent, saved):
    family = (frame.get('source') or {}).get('family')
    cast = frame.get('cast_state')
    if (family not in {'area', 'area_ai', 'area_ready', 'area_ready_ai'}
            or not isinstance(cast, dict) or not cast
            or cast != saved.get('area_cast_state')
            or family == 'area' and cast != parent.get('cast_state')
            or family == 'area_ready' and cast != (parent.get('context') or {}).get('cast_state')
            or family in {'area_ready', 'area_ready_ai'}
                and (cast.get('origin') or {}).get('ready_action') != parent.get('ready_action')):
        raise HTTPException(409, '区域推离的原施法上下文或请求身份已改变，请刷新。')


async def require_area_push_parent(db, session, combat, owner_id, frame):
    from services.combat_ready_move_continuation_service import parent_frames
    chain = await parent_frames(db, session, combat, owner_id, frame)
    root_owner, root = chain[-1]
    source = root.get('source') or {}
    pending = root.get('pending') or {}
    seq = pending.get('area_sequence') or {}
    state = seq.get('push_state') or {}
    family, caster_id = source.get('family'), source.get('caster_id')
    ts = get_turn_state(combat, caster_id)
    parent = deepcopy(ts.get('ai_spell_continuation' if family == 'area_ai' else
        'pending_ready_spell_hit' if family in {'area_ready', 'area_ready_ai'} else 'pending_spell_hit') or {})
    saved = (parent.get('hit_resolution') if family == 'area_ai' else
        (parent.get('context') or {}).get('pending') or parent.get('context') if family in {'area_ready', 'area_ready_ai'}
        else ts.get('pending_spell')) or {}
    validate_area_push_cast_state(root, parent, saved)
    if (root.get('kind') != 'area_push' or root.get('turn_token') != turn_token(combat)
            or seq.get('event_id') != source.get('event_id') or seq.get('phase') != 'displacements'
            or saved.get('area_sequence') != seq
            or any(saved.get(key) != pending.get(key) for key in
                ('area_plan', 'area_cast_snapshot', 'target_ids', 'resolved_saves', 'spell_level'))
            or parent.get('turn_token') != turn_token(combat) or state.get('caster_id') != caster_id
            or state.get('family') != family or not 0 <= state.get('index', -1) < len(state.get('targets', []))
            or state['targets'][state['index']] != root_owner):
        raise HTTPException(409, '区域推离的原施法、回合或父链已改变，请刷新。')
    return chain, root_owner, root, parent


def require_ai_area_fall_receipt(session, combat, frame, prompt):
    """Use a live paid frame for old saves only if it never bound an AI receipt."""
    from services.ai_counterspell_service import AI_AREA_FALL_RECEIPT_BOUND, identity
    from services.combat_command_service import combat_command_fingerprint, combat_receipt, replay_combat_response

    caster_id, token = frame['source']['caster_id'], frame['turn_token']
    command = {'combat_id': str(combat.id), 'expected_turn_token': token}
    row = combat_receipt(session, identity(command['combat_id'], token))
    parent = get_turn_state(combat, caster_id).get('ai_spell_continuation') or {}
    digest = parent.get(AI_AREA_FALL_RECEIPT_BOUND)
    if row is None and not digest:
        return None
    if row is None or row.combat_id != command['combat_id'] or row.actor_character_id != caster_id:
        raise HTTPException(409, 'AI雷鸣波原回执已缺失或改变，请刷新。')
    response = replay_combat_response(row, command)
    waiting = response.get('reaction_prompt') or {}
    fields = ('pending_reaction_id', 'reactor_character_id', 'movement_owner_id', 'trigger', 'instant_spell_id')
    if (response.get('actor_id') != caster_id or response.get('ai_counter_complete')
            or not response.get('pending_movement') or not prompt.get('pending_reaction_id')
            or not waiting.get('area_push_pending') or (digest and digest != combat_command_fingerprint(response))
            or any(waiting.get(key) != prompt.get(key) for key in fields)):
        raise HTTPException(409, 'AI雷鸣波原坠落等待回执已改变，请刷新。')
    return response


def supports_area_enemy_hazard(session, combat, pending, cast_state, continuation):
    """Check the origin before an enemy pays for its environmental reaction."""
    family = continuation['family']
    if family == 'area_ai':
        from services.combat_area_enemy_hazard_ai_service import supports_ai_area_hazard
        return supports_ai_area_hazard(session, combat, pending, cast_state, continuation)
    if family == 'area_ready':
        from services.combat_area_enemy_hazard_ready_service import supports_ready_area_hazard
        return supports_ready_area_hazard(session, combat, pending, cast_state, continuation)
    if family == 'area_ready_ai':
        from services.combat_area_enemy_hazard_npc_ready_service import supports_npc_ready_area_hazard
        return supports_npc_ready_area_hazard(session, combat, pending, cast_state, continuation)
    origin = cast_state['origin']
    return (family == 'area' and continuation['movement_depth'] == 0
        and bool(pending.get('area_roll_origin')) and origin.get('source') == 'spell_confirm'
        and origin.get('receipt_key') == f"spell-confirm:{pending['pending_spell_id']}")


def _enemy_hazard_area_frame(combat, window):
    from services.movement_rebuke_parent_service import area_spell_snapshot

    saved = window.cast_state['continuation']
    owner = saved['movement_owner_id']
    frame = movement_frame(combat, owner, saved['movement_depth']) or {}
    waiting = frame.get('prompt') or {}
    if (frame.get('kind') != 'area_push' or (frame.get('source') or {}).get('family') != saved['family']
            or frame.get('depth') != saved['movement_depth'] or owner != window.caster_id
            or window.combat_id != str(combat.id)
            or frame.get('turn_token') != window.turn_token or frame.get('phase') != 'hazard'
            or frame.get('origin') != window.pending_snapshot['hazard']['position']
            or waiting.get('instant_spell_id') != window.pending_spell_id
            or not waiting.get('enemy_hazard_absorb_counterspell')):
        return None
    try:
        pending = frame['pending']
        area_spell_snapshot(combat, owner, frame)
        progress = pending['area_sequence']['push_state']['progress'][owner]
        continuation = area_push_origin(combat, pending, frame['cast_state'], owner)
        route = progress['route']['path']
        cursor = progress['cursor']
        position = frame['origin']
        movement = progress['result']
        if (saved != {**continuation, 'enemy_hazard_parent': True}
                or progress['phase'] != 'hazard' or progress.get('waiting_prompt') != waiting
                or type(cursor) is not int or not 0 <= cursor < len(route)
                or route[cursor] != position or progress['position'] != position
                or movement['path'] != route[:cursor + 1]
                or movement['distance_ft'] != 5 * (cursor + 1)
                or movement['pending_movement'] is not True):
            return None
    except (HTTPException, KeyError, IndexError, TypeError):
        return None
    return frame


def enemy_hazard_parent_matches(combat, window):
    return _enemy_hazard_area_frame(combat, window) is not None


async def require_enemy_hazard_origin(db, session, combat, window):
    from services.combat_command_service import combat_receipt, replay_combat_response
    from services.ready_weapon_shield_counterspell_service import require_area_weapon_parent_receipts

    owner = window.caster_id
    frame = _enemy_hazard_area_frame(combat, window)
    if frame is None:
        raise HTTPException(409, '雷鸣波推离的原地格反应已改变，请刷新。')
    _, _, _, parent = await require_area_push_parent(db, session, combat, owner, frame)
    family = frame['source']['family']
    if family == 'area_ai':
        from services.combat_area_enemy_hazard_ai_service import require_ai_area_hazard_origin
        await require_ai_area_hazard_origin(db, session, combat, window, frame, parent)
        return
    if family == 'area_ready':
        from services.combat_area_enemy_hazard_ready_service import require_ready_area_defense_origin
        await require_ready_area_defense_origin(db, session, combat, window, frame, parent)
        return
    if family == 'area_ready_ai':
        from services.combat_area_enemy_hazard_npc_ready_service import require_npc_ready_area_origin
        require_npc_ready_area_origin(session, combat, window, frame, parent)
        return
    require_area_weapon_parent_receipts(session, combat, owner, frame)
    origin = frame['cast_state']['origin']
    root = combat_receipt(session, origin['receipt_key']).response
    if ((root.get('reaction_prompt') or {}).get('instant_spell_id') != window.pending_spell_id
            or root.get('pending_spell_id') != frame['pending']['pending_spell_id']):
        raise HTTPException(409, '雷鸣波原确认回执缺少该地格反应，请刷新。')
    prior_choices = frame['pending']['area_sequence']['reactions']
    if origin.get('bardic_receipt'):
        prior_choices = [*prior_choices, origin['bardic_receipt']]
    for choice in prior_choices:
        record = combat_receipt(session, choice['key'])
        if (not record or record.combat_id != str(combat.id)
                or record.actor_character_id != str(choice['actor_id'])):
            raise HTTPException(409, '雷鸣波原选择回执已改变，请刷新。')
        replay_combat_response(record, choice['payload'])


def settle_enemy_area_hazard(combat, window, frame, result, hazard):
    from services.combat_ray_spell_service import remember_ray_choice

    owner = window.caster_id
    sequence = frame['pending']['area_sequence']
    progress = sequence['push_state']['progress'][owner]
    progress.pop('waiting_prompt', None)
    progress['result']['hazards'].append(deepcopy(result))
    progress['result']['pending_movement'] = False
    for choice in window.choices:
        remember_ray_choice(sequence, {'actor_id': choice['actor_id'], 'key': f"reaction:{choice['event_id']}",
            'payload': deepcopy(choice['payload']), 'pending_reaction_id': choice['event_id'],
            'effect': deepcopy(hazard['reaction_effect']), 'kind': choice['kind']})
    if not window.cast_state.get('closing_combat'):
        progress['phase'] = frame['phase'] = 'ready'
        frame['prompt'] = None
        if owner not in (combat.entity_positions or {}):
            take_movement_frame(combat, owner, frame['depth'])
        else:
            save_movement_frame(combat, owner, frame)
    return progress


async def resume_enemy_hazard(db, *, session, combat, window, result, prompt):
    """Add the original tile injury, then continue the paid spell from this step."""
    from models import Character
    from services.combat_area_spell_continuation_service import (
        advance_saved_area_spell, area_ready_prompt_at_top, bind_area_shield_after_choices,
    )
    from services.combat_area_spell_service import area_results
    from services.combat_banishment_return_ray_service import decorate_ray_return
    from services.combat_command_service import combat_receipt, remember_combat_response
    from services.combat_confirmed_spell_response_service import build_waiting_spell_response
    from services.combat_ray_spell_service import sync_ray_choice_receipts
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_spell_save_decision_service import remember_bardic_spell_response
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields
    from services.state_revision_service import combat_revision_after_commit

    owner = window.caster_id
    closing = bool(window.cast_state.get('closing_combat'))
    frame = _enemy_hazard_area_frame(combat, window)
    if frame is None:
        if closing:
            return {**enemy_hazard_choice_fields(window, result, None), 'combat_over': True}
        raise HTTPException(409, '雷鸣波推离的原地格反应已改变，请刷新。')
    pending, cast = frame['pending'], frame['cast_state']
    source, origin = frame['source'], cast['origin']
    if source['family'] == 'area_ai':
        from services.combat_area_enemy_hazard_ai_service import resume_ai_area_hazard
        return await resume_ai_area_hazard(db, session=session, combat=combat, window=window,
            frame=frame, result=result, prompt=prompt)
    if source['family'] in {'area_ready', 'area_ready_ai'}:
        from services.combat_area_enemy_hazard_ready_service import resume_ready_area_hazard
        return await resume_ready_area_hazard(db, session=session, combat=combat, window=window,
            frame=frame, result=result, prompt=prompt)
    caster = await db.get(Character, source['caster_id'])
    if not caster or str(caster.session_id) != str(session.id):
        raise HTTPException(409, '雷鸣波的原施法者已缺失，请刷新。')
    sequence = pending['area_sequence']
    hazard = enemy_hazard_choice_fields(window, result, prompt)
    if prompt:
        try:
            await pause_area_push(db, session=session, combat=combat, caster=caster,
                pending=pending, cast_state=cast, prompt=prompt)
        except SpellHitPending as waiting:
            response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
                pending=pending, prompt=waiting.prompt)
        next_prompt = event.reaction_prompt
    else:
        progress = settle_enemy_area_hazard(combat, window, frame, result, hazard)
        if closing:
            live = deepcopy((combat.entity_positions or {}).get(owner))
            applied = sequence['checkpoints'][owner]['application']['target_state']
            applied['forced_movement'] = {**deepcopy(progress['result']), 'to': live}
            applied['position'] = live
            original = combat_receipt(session, origin['receipt_key'])
            targets = area_results(pending)
            response = {**deepcopy(original.response if original else {}), 'action': 'spell',
                'combat_over': True, 'target_results': targets, 'reaction_prompt': None,
                'pending_concentration': False, 'pending_after_damage': False}
            for dice in (response.get('dice_detail'), (response.get('dice_result') or {}).get('dice')):
                if isinstance(dice, dict):
                    dice['target_results'] = deepcopy(targets)
            next_prompt = None
            take_movement_frame(combat, owner, frame['depth'])
        else:
            response, event = await advance_saved_area_spell(db, session=session, combat=combat,
                caster=caster, pending=pending, cast_state=cast)
            next_prompt = event.reaction_prompt
    response.update(combat_revision=combat_revision_after_commit(db, session),
        entity_positions=deepcopy(combat.entity_positions or {}))
    if not next_prompt:
        response.update(pending_movement=False, pending_defense=False, pending_damage=False,
            pending_counterspell=False, pending_save=False, player_can_react=False)
    response = await decorate_ray_return(db, session, combat, pending, response, prompt=next_prompt)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=source['caster_id'], payload=origin['payload'], response=response)
    await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster, sequence=sequence,
        response=response, prompt=next_prompt, retain_viewer_prompt=bool(
            (next_prompt or {}).get('enemy_hazard_absorb_counterspell') or area_ready_prompt_at_top(next_prompt)))
    await remember_bardic_spell_response(db, session=session, combat=combat, origin=origin,
        caster_response=response, prompt=next_prompt)
    binder_origins = list(sequence['reactions'])
    if origin.get('bardic_receipt'):
        binder_origins.append(origin['bardic_receipt'])
    bind_area_shield_after_choices(session, combat, next_prompt, binder_origins)
    return {**hazard, **response, 'reaction_effect': hazard.get('reaction_effect'),
        'reaction_prompt': next_prompt, 'player_can_react': bool(next_prompt)}


async def resume_area_push_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration
    from services.combat_hazard_decision_service import hazard_choice_response
    from services.combat_hazard_service import hazard_result_to_log_text
    owner = continuation['movement_owner_id']
    frame = movement_frame(combat, owner, continuation['movement_depth'])
    if not frame:
        raise HTTPException(409, '区域推离的危险格记录已缺失，请刷新。')
    _, _, frame, _ = await require_area_push_parent(db, session, combat, owner, frame)
    seq = frame['pending']['area_sequence']
    progress = seq['push_state']['progress'][owner]
    if (str(character.id) != owner or continuation['event_id'] != seq['event_id']
            or progress['phase'] != 'hazard' or progress['cursor'] != continuation['cursor']
            or not hazard_position_matches(combat, character, continuation)):
        raise HTTPException(409, '区域推离危险格的原位置或选择已改变，请刷新。')
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    if prompt and prompt.get('hazard_absorb_counterspell'):
        # The paid cast owns the new prompt. Keep the movement and spell's
        # shared area sequence intact until the saved injury can finish.
        from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
        from services.instant_counterspell_service import windows
        window = windows(session)[prompt['instant_spell_id']]
        origin = frame['cast_state'].get('origin') or {}
        refresh_waiting_receipts(session, window, prompt, from_reaction_id=req.pending_reaction_id,
            hidden_origin=origin.get('receipt_key'))
        return {**hazard_choice_response(character, req, result, save, hazard_result_to_log_text(result),
            prompt=prompt), 'pending_movement': True}
    if prompt:
        progress['waiting_prompt'] = deepcopy(prompt)
        frame['prompt'] = deepcopy(prompt)
    else:
        progress.pop('waiting_prompt', None)
        progress['result']['hazards'].append(deepcopy(result))
        progress['phase'] = frame['phase'] = 'ready'
        frame['prompt'] = None
    save_movement_frame(combat, owner, frame)
    return hazard_choice_response(character, req, result, save, hazard_result_to_log_text(result),
        prompt=prompt, concentration=bool(continuation.get('completed_hazard')),
        control_damage='hazard_control_checkpoint' in continuation)


async def _remember_ready_fall_wait(db, session, combat, owner, outer, req, response):
    from services.combat_command_service import combat_receipt, remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload, strip_nested_ready_prompts
    from services.combat_ready_move_continuation_service import paused_normal_move, finish_normal_root

    prompt = response['reaction_prompt']
    key = f'reaction:{req.pending_reaction_id}'
    child = {'key': key, 'actor_id': str(req.character_id), 'payload': reaction_command_payload(req)}
    receipts = {saved['key']: saved for saved in outer.get('child_receipts', [])}
    receipts[key] = child
    outer['child_receipts'] = list(receipts.values())
    save_movement_frame(combat, owner, outer)
    paused = paused_normal_move(session, combat, owner, outer, prompt)
    feather_counter = bool(prompt.get('area_push_feather_fall_counterspell'))
    if feather_counter:
        paused.update(pending_counterspell=True, pending_defense=True, pending_damage=True)
        for entry in paused.get('ready_action_results', []):
            strip_nested_ready_prompts(entry)
    moved = await finish_normal_root(db, session=session, combat=combat, owner_id=owner, frame=outer, movement=paused)
    fields = {'pending_movement': True, 'pending_save': moved['pending_save'], 'reaction_prompt': prompt,
        'pending_after_damage': bool(moved.get('pending_after_damage')),
        'pending_damage': bool(feather_counter or response.get('pending_damage') or prompt.get('trigger') == 'fall_damage'),
        'pending_counterspell': feather_counter or bool(response.get('pending_counterspell')),
        'pending_defense': feather_counter or bool(response.get('pending_defense')),
        'combat_revision': moved['combat_revision'],
        'entity_positions': moved['entity_positions']}
    if feather_counter:
        from services.instant_counterspell_service import windows

        window = windows(session).get(prompt.get('instant_spell_id'))
        if (window and window.cast_state.get('automatic_enemy')
                and window.caster_id != window.cast_state.get('movement_owner_id')):
            fields['movement_result'] = moved
    response = {**response, **fields, 'actor_id': child['actor_id']}
    for receipt in receipts.values():
        previous = combat_receipt(session, receipt['key'])
        if receipt['key'] != key and (not previous or previous.response is None):
            continue
        answer = response if receipt['key'] == key else {**previous.response, **fields}
        remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
            actor_id=receipt['actor_id'], payload=receipt['payload'], response=answer,
            follow_spell_receipt=previous.follow_spell_receipt if previous else None)
    return response


def _finish_ready_fall_receipts(session, combat, outer):
    from services.combat_command_service import combat_receipt, remember_combat_response

    flags = ('pending_damage', 'pending_defense', 'pending_counterspell', 'pending_after_damage')
    for saved in outer.get('child_receipts', []):
        receipt = combat_receipt(session, saved['key'])
        if receipt and receipt.response and any(receipt.response.get(flag) for flag in flags):
            response = {**receipt.response, **dict.fromkeys(flags, False)}
            remember_combat_response(session, key=saved['key'], combat_id=str(combat.id),
                actor_id=saved['actor_id'], payload=saved['payload'], response=response,
                follow_spell_receipt=receipt.follow_spell_receipt)


async def finish_ready_area_movement(db, *, session, combat, ready, pending, req, user_id, response,
        remember_fall_wait=False):
    """Finish the trigger's original movement only after the paid push sequence ends."""
    sequence = pending['area_sequence']
    complete = sequence.get('displacements_complete')
    waiting_fall = (remember_fall_wait and not complete
        and (response.get('reaction_prompt') or {}).get('area_push_pending'))
    if not complete and not waiting_fall:
        return response
    owner = str(ready.get('_movement_owner_id') or ready['target_id'])
    outer = movement_frame(combat, owner, ready.get('_movement_depth', 0))
    if not outer:
        return response
    live = (combat.entity_positions or {}).get(owner)
    if live is None:
        outer['banished_during_ready'] = True
    else:
        outer['origin'] = deepcopy(live)
    for trigger in outer.get('ready_triggers') or []:
        identity = str(trigger.get('target_id'))
        if identity in sequence['push_state']['targets']:
            trigger['displaced_to'] = deepcopy((combat.entity_positions or {}).get(identity))
    if waiting_fall:
        if not outer.get('kind') and outer.get('request') and outer.get('depth', 0) == 0:
            return await _remember_ready_fall_wait(db, session, combat, owner, outer, req, response)
        return {**response, 'pending_movement': True}
    save_movement_frame(combat, owner, outer)

    from services.combat_move_continuation_service import finish_movement_reaction

    async def settled_child(_session_id, _req, _db, _user):
        return response

    moved = await finish_movement_reaction(db, session_id=str(session.id), req=req, user_id=user_id,
        resolve_reaction=settled_child, saved_defense_owner=owner)
    if remember_fall_wait and not moved.get('pending_movement'):
        _finish_ready_fall_receipts(session, combat, outer)
    return moved


async def advance_area_push_frame(db, session, combat, owner_id, frame, waiting):
    from services.combat_reaction_command_service import strip_nested_ready_prompts

    progress = frame['pending']['area_sequence']['push_state']['progress'][owner_id]
    entries = deepcopy(frame['ready_actions'])
    for entry in entries:
        strip_nested_ready_prompts(entry)
    if not waiting:
        entries = [entry for entry in entries if not entry.get('awaiting_attack') and not entry.get('awaiting_return')]
        for entry in entries:
            entry.pop('reaction_prompt', None)
            entry['awaiting_attack'] = False
            entry['awaiting_return'] = False
        progress.pop('waiting_prompt', None)
        take_movement_frame(combat, owner_id, frame['depth'])
    else:
        progress['waiting_prompt'] = deepcopy(waiting)
        frame['prompt'] = deepcopy(waiting)
        save_movement_frame(combat, owner_id, frame)
    progress['result']['ready_action_results'] = entries
    progress['result']['pending_movement'] = bool(waiting)
    return progress['result']


def _area_waiting_child(combat, source):
    pending = get_turn_state(combat, source['caster_id']).get('pending_spell') or {}
    sequence = pending.get('area_sequence') or {}
    state = sequence.get('push_state') or {}
    targets, index = state.get('targets') or [], state.get('index', -1)
    if sequence.get('event_id') != source['event_id'] or not 0 <= index < len(targets):
        return None, None
    owner = targets[index]
    frame = movement_frame(combat, owner, 0) or {}
    prompt = frame.get('prompt') or {}
    if frame.get('source') == source and prompt:
        return owner, prompt
    return None, None


def _save_area_child_receipts(combat, owner, origins):
    frame = movement_frame(combat, owner, 0)
    if not frame or not is_area_weapon_parent(frame):
        raise HTTPException(409, '准备动作的原区域推离已改变，请刷新。')
    frame['child_receipts'] = list({row['key']: row for row in (
        *frame.get('child_receipts', []), *origins)}.values())
    save_movement_frame(combat, owner, frame)


async def refresh_area_ready_spell_shield_wait(db, session, combat, window, waiting, effect):
    """Publish the next reactor without advancing the suspended area attack."""
    from schemas.ws_events import CombatUpdate
    from services.combat_command_service import combat_receipt, remember_combat_response

    owner = window.cast_state['movement_owner_id']
    frame = movement_frame(combat, owner, 0)
    await require_area_push_parent(db, session, combat, owner, frame)
    frame['prompt'] = deepcopy(waiting)
    save_movement_frame(combat, owner, frame)
    origin = frame['cast_state']['origin']
    caster_id = frame['source']['caster_id']
    key = origin['receipt_key']
    original = combat_receipt(session, key)
    fields = {'reaction_prompt': waiting, 'pending_counterspell': True, 'pending_movement': True,
        'pending_defense': True, 'pending_save': True, 'pending_damage': False, 'player_can_react': True}
    response = {**original.response, **fields}
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=caster_id,
        payload=origin['payload'], response=response)
    for child in frame.get('child_receipts', []):
        previous = combat_receipt(session, child['key'])
        remember_combat_response(session, key=child['key'], combat_id=str(combat.id), actor_id=child['actor_id'],
            payload=child['payload'], response={**previous.response, **fields})
    return {**response, 'reaction_effect': effect}, CombatUpdate(**response)


def remember_nested_ready_fall_wait(session, combat, req, root, response):
    from services.combat_command_service import remember_combat_response
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_ready_move_continuation_service import ready_fall_receipt, require_direct_area_ready_origin
    from services.instant_counterspell_service import windows
    from services.reaction_move_feather_fall_counterspell_service import KIND, parent_matches

    prompt = response['reaction_prompt']
    window = windows(session).get(prompt['instant_spell_id'])
    key = f'reaction:{req.pending_reaction_id}'
    payload = reaction_command_payload(req)
    saved = window.cast_state.get('origin') if window else None
    if (not saved or window.cast_state.get('parent_kind') != KIND or not parent_matches(combat, window)
            or saved['receipt_key'] != key or saved['payload'] != payload):
        raise HTTPException(409, '准备移动的原羽落术反制窗口已改变，请刷新。')
    origin, original = require_direct_area_ready_origin(session, combat, root)
    fields = {'pending_movement': True, 'pending_counterspell': True, 'pending_damage': True,
        'pending_defense': True, 'pending_save': False, 'player_can_react': True, 'reaction_prompt': prompt}
    combat_id = str(combat.id)
    remember_combat_response(session, combat_id=combat_id, response={**original.response, **fields},
        follow_spell_receipt=original.follow_spell_receipt, **origin)
    for choice in root['pending']['area_sequence']['reactions']:
        if not choice.get('key'):
            continue
        previous = ready_fall_receipt(session, combat_id, choice)
        if previous is not None and previous.response.get('pending_movement'):
            remember_combat_response(session, key=choice['key'], combat_id=combat_id, actor_id=choice['actor_id'],
                payload=choice['payload'], response={**previous.response, **fields},
                follow_spell_receipt=previous.follow_spell_receipt)
    response = {**response, **fields, 'actor_id': window.caster_id, 'combat_id': combat_id}
    remember_combat_response(session, key=key, combat_id=combat_id, actor_id=window.caster_id,
        payload=payload, response=response)
    return response


async def finish_area_push_child(db, *, session, combat, frame, owner_id, req, user_id,
        resolve_reaction, riposte_origin=None, protection_trigger=None):
    from models import Character
    from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
    from services.combat_move_continuation_service import movement_waiting_prompt, refresh_movement_hit_state
    from services.combat_ready_move_continuation_service import advance_movement_chain
    from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
    from services.combat_ray_concentration_service import continue_ray_frame
    from services.combat_area_spell_continuation_service import area_ready_shield_binder
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    from services.combat_ready_spell_hit_service import FRAME as READY_SPELL_HIT
    from services.combat_ready_trigger_service import area_ready_spell
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL_SHIELD, require_ready_spell_origin
    from services.ready_enemy_weapon_shield_service import resuming_ready_movement
    chain, root_owner, root, parent = await require_area_push_parent(db, session, combat, owner_id, frame)
    progress = root['pending']['area_sequence']['push_state']['progress'][root_owner]
    fall = progress.get('fall_event')
    source = root['source']
    area_weapon = is_area_weapon_parent(root)
    incoming = frame.get('prompt') or {}
    expected_choice = (incoming.get('pending_reaction_id') == req.pending_reaction_id
        and incoming.get('reactor_character_id') == str(req.character_id))
    if source['family'] == 'area_ai' and fall and expected_choice:
        require_ai_area_fall_receipt(session, combat, root, incoming)
    counter_choice = (incoming.get(SPELL_SHIELD) and incoming.get('instant_spell_id')
        and expected_choice and req.reaction_type in {'counterspell', 'decline'})
    ready = {}
    if (area_weapon and frame.get('depth') == 0 and owner_id == root_owner and expected_choice
            and incoming.get('trigger') == 'ray_target_choice' and req.reaction_type == 'ray_target'):
        ready = (get_turn_state(combat, req.character_id).get(READY_SPELL_HIT) or {}).get('ready_action') or {}
    if area_weapon:
        from services.ready_weapon_shield_counterspell_service import require_area_weapon_parent_receipts
        require_area_weapon_parent_receipts(session, combat, root_owner, root)
    shield_prompt = None
    ray_prompt = None
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        token = _resolving.set((str(combat.id), str(req.character_id), req.pending_reaction_id))
        try:
            scoped = ready and area_ready_spell(combat, ready)
            with resuming_ready_movement(session, combat, owner_id, 0) if scoped else nullcontext():
                if scoped:
                    require_ready_spell_origin(session, combat, ready, owner_id, required=True)
                child = await resolve_reaction(str(session.id), req.model_copy(deep=True), db, user_id)
        finally:
            _resolving.reset(token)
        waiting_shield_choice = area_weapon and area_ready_shield_binder(child.get('reaction_prompt'))
        if scoped and child.get('pending_counterspell') and not waiting_shield_choice:
            # The ray selector's HTTP response may have already hidden the
            # other member's prompt. Only the saved owner can hold this move.
            saved_prompt = movement_waiting_prompt(combat.turn_states, owner_id, combat=combat)
            waiting_shield_choice = area_ready_shield_binder(saved_prompt)
        if child.get('pending_counterspell') and not waiting_shield_choice:
            # The exact counter window owns this still-waiting child. Do not
            # normalize or advance the parent behind its saved identity.
            response = child
            prompt = child.get('reaction_prompt') or {}
            if prompt.get('area_push_feather_fall_counterspell'):
                from services.area_push_feather_fall_counterspell_service import remember_waiting_cast
                remember_waiting_cast(session, combat, req, child)
            elif source['family'] == 'area' and prompt.get('reaction_move_feather_fall_counterspell'):
                response = remember_nested_ready_fall_wait(session, combat, req, root, child)
        else:
            from services.combat_move_continuation_service import record_settled_movement_hit
            settled = (child.get('reaction_effect') or {}).get('incoming_attack')
            active_target = ((frame.get('ready_actions') or [{}])[-1].get('target_id')
                if frame.get('phase') == 'ready' else owner_id)
            if settled and str((settled.get('target_state') or {}).get('target_id')) == str(active_target):
                record_settled_movement_hit(combat, owner_id, settled)
            await refresh_movement_hit_state(db, combat, owner_id, req.character_id, child)
            from services.combat_movement_sweeping_service import resume_movement_sweeps
            from services.combat_movement_pushing_service import resume_movement_pushes
            from services.combat_movement_maneuvering_service import resume_movement_maneuvering
            await resume_movement_sweeps(db, session=session, combat=combat, owner_id=owner_id, settled=settled)
            await resume_movement_pushes(db, session=session, combat=combat, owner_id=owner_id)
            await resume_movement_maneuvering(db, session=session, combat=combat, owner_id=owner_id)
            frame = movement_frame(combat, owner_id)
            waiting = movement_waiting_prompt(await project_pending_reactions(db, combat), owner_id, combat=combat)
            _, root, _ = await advance_movement_chain(db, session=session, combat=combat,
                owner_id=owner_id, frame=frame, waiting=waiting, user_id=user_id)
            pending, cast_state = root['pending'], root['cast_state']
            source = root['source']
            from services.combat_ray_spell_service import remember_ray_choice
            from services.combat_command_service import combat_receipt
            for _, saved in chain:
                for origin in [*saved.get('child_receipts', []), *saved.get('protection_receipts', [])]:
                    record = combat_receipt(session, origin['key'])
                    remember_ray_choice(pending['area_sequence'], {**origin,
                        'effect': deepcopy((record.response or {}).get('reaction_effect', {})) if record else {}})
            context = {'pending': pending, 'cast_state': cast_state}
            if source['family'] == 'area_ai':
                parent['hit_resolution'] = pending
                if fall:
                    # This is the verified continuation of the original paid
                    # cast, including saves that predate its initial AI receipt.
                    from services.ai_counterspell_service import AI_AREA_FALL_RECEIPT_BOUND
                    parent[AI_AREA_FALL_RECEIPT_BOUND] = True
            elif source['family'] == 'area_ready_ai':
                context = pending
            elif source['family'] == 'area_ready':
                context = {**parent['context'], **context}
            reactor = await db.get(Character, req.character_id)
            response = await continue_ray_frame(db, session=session, combat=combat, character=reactor,
                req=req, origin=source, frame=parent, context=context, pending=pending,
                effect={**deepcopy(child.get('reaction_effect') or {}), 'area_push_child': True}, user_id=user_id)
            if source['family'] in {'area_ready', 'area_ready_ai'}:
                response = await finish_ready_area_movement(db, session=session, combat=combat,
                    ready=parent['ready_action'], pending=pending, req=req, user_id=user_id, response=response,
                    remember_fall_wait=bool(fall))
        if area_weapon:
            paused_owner, next_prompt = _area_waiting_child(combat, source)
            bind_shield = area_ready_shield_binder(next_prompt)
            if bind_shield:
                shield_prompt = next_prompt
            next_ray = ((next_prompt or {}).get('trigger') == 'ray_target_choice'
                and req.reaction_type in {'ready_spell', 'ray_target'})
            if next_ray:
                ray_prompt = next_prompt
            if (next_ray or bind_shield) and not counter_choice:
                # The canonical area command has now written this actual child receipt.
                current = {'key': f'reaction:{req.pending_reaction_id}', 'actor_id': str(req.character_id),
                    'payload': reaction_command_payload(req)}
                _save_area_child_receipts(combat, paused_owner, [current])
                if bind_shield:
                    bind_shield(session, combat, shield_prompt)
    from services.state_revision_service import commit_revisioned
    await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
    target_results = response.get('target_results') or []
    immediate_shield = (area_weapon and req.reaction_type in {'ready_attack', 'ready_spell'} and not response.get('pending_movement')
        and any(str(ready.get('actor_id')) == str(req.character_id)
            and (ready.get('reaction_effect') or {}).get('source') in {'enemy_ready_weapon', 'enemy_ready_spell'}
            for target in target_results for ready in (target.get('forced_movement') or {}).get('ready_action_results', [])))
    if shield_prompt or ray_prompt or immediate_shield:
        from api.combat._shared import _broadcast_combat
        from schemas.ws_events import CombatUpdate
        waiting = bool(shield_prompt or ray_prompt)
        event = CombatUpdate(action='reaction_prompt' if waiting else 'spell',
            actor_id=source['caster_id'], narration=response.get('narration'), reaction_prompt=shield_prompt or ray_prompt,
            player_can_react=waiting, entity_positions=deepcopy(combat.entity_positions), target_results=target_results,
            pending_movement=waiting, pending_counterspell=bool(shield_prompt), pending_defense=bool(shield_prompt),
            pending_save=bool(shield_prompt),
            combat_over=response.get('combat_over'), outcome=response.get('outcome'), log_id=response.get('log_id'),
            log_role=response.get('log_role'), dice_result=response.get('dice_result'))
        await _broadcast_combat(session, None if response.get('combat_over') else combat, event, db=db)
    active = response.get('reaction_prompt') or {}
    nested_fall_wait = bool(source['family'] == 'area' and active.get('reaction_move_feather_fall_counterspell'))
    fall_save = bool(fall and (is_hazard_control_prompt(incoming) or child.get('pending_after_damage')))
    if nested_fall_wait or (fall and active.get('area_push_feather_fall_counterspell')) or fall_save:
        from api.combat._shared import _broadcast_combat
        from schemas.ws_events import CombatUpdate

        await _broadcast_combat(session, combat, CombatUpdate(**response), db=db)
    if fall or area_weapon or nested_fall_wait:
        from api.combat._shared import _project_combat_event_for_user
        if shield_prompt or ray_prompt:
            response = {**response, 'reaction_prompt': shield_prompt or ray_prompt, 'player_can_react': True}
        return await _project_combat_event_for_user(db, session, user_id, response)
    return response
