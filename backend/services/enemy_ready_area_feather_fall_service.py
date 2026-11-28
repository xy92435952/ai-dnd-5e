"""Resume the actual movement that released a paid Ready Thunderwave."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character, CombatState
from schemas.ws_events import CombatUpdate
from services.area_push_feather_fall_counterspell_service import FLAG, KIND
from services.combat_area_enemy_hazard_ready_service import (
    close_ready_area_wait, human_ready_wave_movement, require_ready_area_defense_origin,
)
from services.combat_area_spell_service import area_results
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_movement_frame_service import movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_feather_fall_counterspell_service import _marker, finish_enemy_fall_spell


STALE = '原准备雷鸣波、移动或坠落回执已改变，请刷新。'


def ready_fall_origin(combat, ready):
    from services.combat_linked_pushing_ready_service import _borrowed_root

    mover = ready['_movement_owner_id']
    outer = movement_frame(combat, mover, 0) or _borrowed_root(combat, mover) or {}
    request = (outer.get('request') or {}).get('request_id')
    if not request:
        return {}
    release = (ready.get('_ready_release_origin') or {}).get('key')
    keys = [f'move:{request}']
    if release:
        keys.append(release)
    stamp = combat_command_fingerprint({key: outer.get(key) for key in (
        'request', 'segment_request', 'route', 'turn_token', 'movement_start', 'movement_cost', 'moved_distance')})
    return {'ready_fall_receipt_keys': keys, 'ready_fall_move_stamp': stamp}


async def require_waiting_ready_ally_origin(db, session, key, response):
    from services.enemy_area_push_feather_fall_service import require_enemy_area_origin
    from services.instant_counterspell_service import windows

    prompt = response.get('reaction_prompt') or {}
    waiting_id = prompt.get('instant_spell_id')
    active = windows(session)
    window = next((window for window in active.values()
        if window.cast_state.get('parent_kind') == KIND and window.cast_state.get('automatic_enemy')
        and (window.cast_state.get('area_family') in {'area_ready', 'area_ready_ai'}
            or 'ready_fall_receipt_keys' in window.cast_state)
        and ('ally_caster_position' in window.cast_state
            or window.caster_id != window.cast_state.get('movement_owner_id'))
        and (key in (window.cast_state.get('ready_fall_receipt_keys') or [])
            or window.pending_spell_id == waiting_id)), None)
    if window:
        if (window.cast_state.get('area_family') not in {'area_ready', 'area_ready_ai'}
                or key not in (window.cast_state.get('ready_fall_receipt_keys') or [])):
            raise HTTPException(409, STALE)
        combat = await db.get(CombatState, window.combat_id)
        await require_enemy_area_origin(db, session, combat, window)
    elif prompt.get(FLAG) and waiting_id not in active:
        raise HTTPException(409, STALE)


def bind_opening_npc_ready_ally_move(session, combat, prompt):
    """The first NPC release can occur before the outer route has a frame."""
    from services.instant_counterspell_service import save, windows

    window = windows(session).get(prompt.get('instant_spell_id'))
    if (not window or not window.cast_state.get('automatic_enemy')
            or window.cast_state.get('area_family') != 'area_ready_ai'
            or window.caster_id == window.cast_state.get('movement_owner_id')):
        return
    cast = window.cast_state
    frame = movement_frame(combat, cast['movement_owner_id'], cast['movement_depth']) or {}
    ready = ((frame.get('cast_state') or {}).get('origin') or {}).get('ready_action')
    origin = ready_fall_origin(combat, ready) if ready else {}
    state = get_turn_state(combat, window.caster_id)
    if (not origin or state.get('pending_defense_cast') != _marker(window)
            or any(key in cast and cast[key] != value for key, value in origin.items())):
        raise HTTPException(409, STALE)
    cast.update(origin)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, window.caster_id, state)
    save(session, window)


async def require_ready_fall_origin(db, session, combat, window, frame, parent):
    ready = frame['cast_state']['origin']['ready_action']
    mover_id = ready['_movement_owner_id']
    if frame['source']['family'] == 'area_ready_ai':
        from services.combat_area_enemy_hazard_npc_ready_service import require_npc_ready_area_origin

        response = require_npc_ready_area_origin(session, combat, window, frame, parent)
    else:
        response = await require_ready_area_defense_origin(db, session, combat, window, frame, parent)
        if human_ready_wave_movement(combat, ready) is None:
            from services.combat_ai_move_continuation_service import require_ai_move_fall_parent

            outer = movement_frame(combat, mover_id, 0)
            if not require_ai_move_fall_parent(session, combat, mover_id, outer):
                raise HTTPException(409, STALE)
    if not _matches_ready_move(combat, window, frame, mover_id, response):
        raise HTTPException(409, STALE)
    if window.caster_id != window.cast_state['movement_owner_id']:
        _require_allied_wait(combat, session, window, frame, ready, response)


def _matches_ready_move(combat, window, frame, mover_id, response):
    ready_results = response.get('ready_action_results') or []
    result = ready_results[-1] if ready_results else {}
    pending = frame['pending']
    targets = area_results(pending)
    dice = result.get('dice_detail') or {}
    shared = pending['area_sequence']['shared_damage']['dice']
    positions = response.get('entity_positions') or {}
    live = combat.entity_positions or {}
    mover = get_turn_state(combat, mover_id)
    return (result.get('actor_id') == frame['source']['caster_id'] and bool(result.get('awaiting_damage'))
        and result.get('target_results') == targets and dice.get('target_results') == targets
        and all(dice.get(key) == value for key, value in shared.items())
        and response.get('movement_used') == mover.get('movement_used')
        and positions.get(mover_id) == live.get(mover_id)
        and positions.get(window.cast_state['movement_owner_id']) == frame['origin'])


def _require_allied_wait(combat, session, window, frame, ready, response):
    origin = ready_fall_origin(combat, ready)
    if not origin or any(window.cast_state.get(key) != value for key, value in origin.items()):
        raise HTTPException(409, STALE)
    expected = {FLAG: True, 'instant_spell_id': window.pending_spell_id,
        'movement_owner_id': window.cast_state['movement_owner_id']}
    if not window.cast_state.get('closing_combat'):
        expected.update(pending_reaction_id=window.reaction_id, reactor_character_id=window.reactor_id)
        if not window.bardic_check and not window.cutting_words_check:
            expected['caster_id'] = window.stack[-1].caster_id
    keys = origin['ready_fall_receipt_keys']
    releases = [combat_receipt(session, key) for key in keys[1:]]
    releases = [row.response or {} for row in releases if row]
    movements = [view.get('movement_result') or {} for view in releases]
    views = [response, *releases]
    if (len(views) != len(keys)
            or any(not view.get('pending_movement') or not view.get('pending_counterspell')
                for view in [*views, *movements])
            or any(not _matches_ready_move(combat, window, frame, ready['_movement_owner_id'], move)
                for move in movements)
            or any((prompt or {}).get(key) != value
                for prompt in (frame.get('prompt'), *(view.get('reaction_prompt') for view in [*views, *movements]))
                for key, value in expected.items())):
        raise HTTPException(409, STALE)


async def _refresh_ready_wait(db, session, combat, window, frame, ready):
    from services.combat_area_push_continuation_service import pause_area_push
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_ready_spell_hit_service import ReadySpellHitPending
    from services.move_feather_fall_counterspell_service import counter_prompt

    caster_id = frame['source']['caster_id']
    if frame['source']['family'] == 'area_ready_ai':
        from services.enemy_shield_counterspell_service import _enemy

        caster = _enemy(session, caster_id)
    else:
        caster = await db.get(Character, caster_id)
        if caster is not None and str(caster.session_id) != str(session.id):
            raise HTTPException(409, STALE)
    outer = movement_frame(combat, ready['_movement_owner_id'], 0) or {}
    request_id = (outer.get('request') or {}).get('request_id')
    if caster is None or not request_id:
        raise HTTPException(409, STALE)
    prompt = await counter_prompt(db, session, combat, window)
    try:
        await pause_area_push(db, session=session, combat=combat, caster=caster,
            pending=frame['pending'], cast_state=frame['cast_state'], prompt=prompt)
    except ReadySpellHitPending as waiting:
        prompt = waiting.result['reaction_prompt']
    else:
        raise HTTPException(409, STALE)
    await refresh_ordinary_move_counter_receipts(db, session, combat, window, prompt, ready['_movement_owner_id'])
    row = combat_receipt(session, f'move:{request_id}')
    if row is None or row.response is None:
        raise HTTPException(409, STALE)
    response = {**row.response, 'action': 'reaction', 'reaction_prompt': prompt}
    return response, CombatUpdate(**response)


async def continue_ready_enemy_fall(db, session, combat, window, event, frame):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_area_push_continuation_service import finish_ready_area_movement
    from services.combat_area_push_fall_service import _target, finish_enemy_area_fall
    from services.combat_ray_concentration_service import continue_ray_frame
    from services.combat_ready_spell_hit_service import FRAME

    pending, cast = frame['pending'], frame['cast_state']
    ready = cast['origin']['ready_action']
    caster_id, owner = frame['source']['caster_id'], event['target_id']
    parent = deepcopy(get_turn_state(combat, caster_id).get(FRAME) or {})
    closing = bool(window.cast_state.get('closing_combat'))
    if not parent or parent.get('ready_action') != ready:
        raise HTTPException(409, STALE)
    if window.reactor_id and not closing:
        return await _refresh_ready_wait(db, session, combat, window, frame, ready)

    target = None if closing else await _target(db, session, owner)
    if target is None:
        window.outcome = 'cancelled'
    effect = finish_enemy_fall_spell(db, session, combat, window, target)
    if closing:
        sequence = pending['area_sequence']
        progress = sequence['push_state']['progress'][owner]
        applied = sequence['checkpoints'][owner]['application']['target_state']
        applied['forced_movement'] = {**progress['result'], 'pending_movement': False}
        response = close_ready_area_wait(db, session, combat, window, frame,
            {'action': 'reaction', 'reaction_effect': effect}, displaced_id=owner, targets=area_results(pending))
        return response, CombatUpdate(**response)

    if not window.choices:
        raise HTTPException(409, STALE)
    request = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, request.character_id)
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    operator = await character_operator(db, session, observer) or str(session.host_user_id or session.user_id)
    from services.enemy_area_push_feather_fall_service import retry_countered_area_fall
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts

    effective, backup, successor = await retry_countered_area_fall(db, session, combat, window, event, frame,
        target, effect)
    if successor:
        refresh_waiting_receipts(session, window, successor)
        response, _ = await _refresh_ready_wait(db, session, combat, backup, frame, ready)
        answer = {**response, 'reaction_effect': effect}
        return answer, CombatUpdate(**answer)
    hazard, _ = await finish_enemy_area_fall(db, session, combat, event, frame, target, effective)
    if hazard is not None:
        effect = {**effect, 'hazard': hazard}
    take_movement_frame(combat, owner, frame['depth'])
    context = pending if frame['source']['family'] == 'area_ready_ai' else {
        **parent['context'], 'pending': pending, 'cast_state': cast,
    }
    resumed = await continue_ray_frame(db, session=session, combat=combat, character=observer, req=request,
        effect={**effect, 'area_push_child': True}, frame=parent, context=context, pending=pending,
        origin=frame['source'], user_id=operator)
    response = await finish_ready_area_movement(db, session=session, combat=combat, ready=ready,
        pending=pending, req=request, user_id=operator, response=resumed, remember_fall_wait=True)
    answer = {**response, 'reaction_effect': effect}
    return answer, CombatUpdate(**answer)
