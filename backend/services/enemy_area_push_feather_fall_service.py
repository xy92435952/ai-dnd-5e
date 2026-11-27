"""A hostile creature's paid Feather Fall during a Thunderwave push."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from schemas.ws_events import CombatUpdate
from services.area_push_feather_fall_counterspell_service import KIND, _push_stamp
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_movement_frame_service import take_movement_frame
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.move_feather_fall_counterspell_service import counter_prompt, require_waiting_receipt


STALE = '雷鸣波原施法、推离或羽落回执已改变，请刷新。'


async def stage_enemy_area_fall(db, session, combat, enemy, event, continuation, progress, pending, cast_state):
    from services.combat_area_push_continuation_service import save_area_push_frame, supports_area_enemy_hazard
    from services.combat_area_enemy_hazard_ready_service import human_ready_wave_movement

    family = continuation['family']
    if family == 'area_ready' and human_ready_wave_movement(combat, cast_state['origin'].get('ready_action') or {}) is None:
        return None, None
    if (family not in {'area', 'area_ready', 'area_ai', 'area_ready_ai'}
            or not supports_area_enemy_hazard(session, combat, pending, cast_state, continuation)):
        return None, None
    owner = event['target_id']
    window = await begin_enemy_fall_window(db, session, combat, enemy, event,
        pending={'movement_owner_id': owner, 'target_id': owner}, parent={
            'parent_kind': KIND, 'movement_family': 'area', 'movement_owner_id': owner,
            'attack_id': _area_cast_id(pending), 'opening': True, 'area_family': family,
            'movement_depth': continuation['movement_depth'],
        })
    if window is None:
        return None, None
    progress.update(fall_event=deepcopy(event), fall_wait=window.pending_spell_id, fall_stops_route=True)
    progress['result']['to'] = deepcopy(event['position'])
    frame = save_area_push_frame(combat, pending, cast_state)
    window.cast_state['push_stamp'] = _push_stamp(frame, owner)
    effect, prompt = await open_enemy_fall_counter(db, session, combat, enemy, window)
    take_movement_frame(combat, owner, frame['depth'])
    return effect, prompt


def _area_cast_id(pending):
    return pending.get('pending_spell_id') or pending['area_sequence']['event_id']


def enemy_area_parent(combat, window):
    from services.combat_area_push_fall_service import _require_frame
    from services.combat_fall_move_service import _matches_drop

    cast, owner = window.cast_state, window.caster_id
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    if (cast.get('parent_kind') != KIND or cast.get('movement_owner_id') != owner
            or window.pending_snapshot != {'movement_owner_id': owner, 'target_id': owner}
            or not enemy_fall_window_matches(combat, window, event)):
        return None
    try:
        depth = cast.get('movement_depth', 0)
        saved, frame, _ = _require_frame(combat, owner, depth, wait_id=window.pending_spell_id, allow_absent=True)
        if (saved != event or frame['source']['family'] != cast.get('area_family', 'area')
                or frame['origin'] != event['position']
                or not _matches_drop(combat, event) or _area_cast_id(frame['pending']) != cast['attack_id']
                or _push_stamp(frame, owner) != cast.get('push_stamp')
                or not cast.get('opening') and (frame.get('prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
            return None
    except (HTTPException, KeyError, TypeError, ValueError):
        return None
    return event, frame


async def require_enemy_area_origin(db, session, combat, window):
    from services.combat_area_push_continuation_service import require_area_push_parent
    from services.combat_area_spell_service import area_results
    from services.ready_weapon_shield_counterspell_service import require_area_weapon_parent_receipts

    parent = enemy_area_parent(combat, window)
    if parent is None or window.cast_state.get('opening'):
        raise HTTPException(409, STALE)
    _, frame = parent
    owner = window.caster_id
    _, _, _, original = await require_area_push_parent(db, session, combat, owner, frame)
    if frame['source']['family'] in {'area_ready', 'area_ready_ai'}:
        from services.enemy_ready_area_feather_fall_service import require_ready_fall_origin
        await require_ready_fall_origin(db, session, combat, window, frame, original)
        require_enemy_fall_payment(session, combat, window)
        return
    if frame['source']['family'] == 'area_ai':
        from services.enemy_ai_area_feather_fall_service import require_ai_enemy_fall_origin
        require_ai_enemy_fall_origin(session, combat, window, frame, original)
        require_enemy_fall_payment(session, combat, window)
        return
    require_area_weapon_parent_receipts(session, combat, owner, frame)
    origin, pending = frame['cast_state']['origin'], frame['pending']
    row = require_waiting_receipt(session, window, origin['receipt_key'], frame['source']['caster_id'], origin['payload'])
    targets = area_results(pending)
    dice = row.response.get('dice_detail') or {}
    shared = pending['area_sequence']['shared_damage']['dice']
    if (row.response.get('pending_spell_id') != pending['pending_spell_id']
            or row.response.get('target_results') != targets or dice.get('target_results') != targets
            or any(dice.get(key) != value for key, value in shared.items())):
        raise HTTPException(409, STALE)
    require_enemy_fall_payment(session, combat, window)


def _closing_area_response(combat, frame, window, previous):
    from services.combat_area_spell_service import area_results

    pending = frame['pending']
    owner = window.caster_id
    sequence = pending['area_sequence']
    progress = sequence['push_state']['progress'][owner]
    target = sequence['checkpoints'][owner]['application']['target_state']
    target['forced_movement'] = {**progress['result'], 'pending_movement': False}
    take_movement_frame(combat, owner, frame['depth'])
    targets = area_results(pending)
    response = {**deepcopy(previous), 'action': 'spell', 'cancelled': True, 'combat_over': True,
        'combat': None, 'target_results': targets, 'pending_after_damage': False}
    for dice in (response.get('dice_detail'), (response.get('dice_result') or {}).get('dice')):
        if isinstance(dice, dict):
            dice['target_results'] = deepcopy(targets)
    return response


async def continue_enemy_area_fall(db, session, combat, window):
    from services.combat_area_push_fall_service import _target, finish_enemy_area_fall, set_area_push_fall_wait
    from services.combat_area_spell_continuation_service import advance_saved_area_spell
    from services.combat_banishment_return_ray_service import decorate_ray_return
    from services.combat_ray_spell_service import remember_ray_choice, sync_ray_choice_receipts
    from services.combat_spell_save_decision_service import remember_bardic_spell_response
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
    from services.state_revision_service import combat_revision_after_commit

    parent = enemy_area_parent(combat, window)
    if parent is None:
        raise HTTPException(409, STALE)
    event, frame = parent
    if frame['source']['family'] in {'area_ready', 'area_ready_ai'}:
        from services.enemy_ready_area_feather_fall_service import continue_ready_enemy_fall
        return await continue_ready_enemy_fall(db, session, combat, window, event, frame)
    if frame['source']['family'] == 'area_ai':
        from services.enemy_ai_area_feather_fall_service import continue_ai_enemy_fall
        return await continue_ai_enemy_fall(db, session, combat, window, event, frame)
    pending, cast = frame['pending'], frame['cast_state']
    owner, caster_id = window.caster_id, frame['source']['caster_id']
    caster = await db.get(Character, caster_id)
    if not caster or str(caster.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    origin = cast['origin']
    if window.reactor_id and not window.cast_state.get('closing_combat'):
        prompt = await counter_prompt(db, session, combat, window)
        set_area_push_fall_wait(combat, owner, frame, window.pending_spell_id, prompt=prompt)
        refresh_waiting_receipts(session, window, prompt)
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
        return response, CombatUpdate(**response)

    closing = bool(window.cast_state.get('closing_combat'))
    target = None if closing else await _target(db, session, owner)
    if target is None:
        window.outcome = 'cancelled'
    effect = finish_enemy_fall_spell(db, session, combat, window, target)
    sequence = pending['area_sequence']
    for choice in window.choices:
        remember_ray_choice(sequence, {'actor_id': choice['actor_id'], 'key': f"reaction:{choice['event_id']}",
            'payload': deepcopy(choice['payload']), 'pending_reaction_id': choice['event_id'],
            'effect': deepcopy(effect), 'kind': choice['kind']})
    if closing:
        previous = combat_receipt(session, origin['receipt_key']).response
        response = _closing_area_response(combat, frame, window, previous)
        prompt = None
    else:
        hazard, _ = await finish_enemy_area_fall(db, session, combat, event, frame, target, effect)
        if hazard:
            effect = {**effect, 'hazard': hazard}
        take_movement_frame(combat, owner, frame['depth'])
        response, update = await advance_saved_area_spell(db, session=session, combat=combat,
            caster=caster, pending=pending, cast_state=cast)
        prompt = update.reaction_prompt
    response.update(combat_revision=combat_revision_after_commit(db, session),
        entity_positions=deepcopy(combat.entity_positions or {}))
    if not prompt:
        response.update(pending_movement=False, pending_counterspell=False, pending_damage=False,
            pending_defense=False, pending_save=False, pending_concentration=False, reaction_prompt=None,
            player_can_react=False)
    response = await decorate_ray_return(db, session, combat, pending, response, prompt=prompt)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=caster_id, payload=origin['payload'], response=response)
    await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster, sequence=sequence,
        response=response, prompt=prompt, retain_viewer_prompt=True)
    await remember_bardic_spell_response(db, session=session, combat=combat, origin=origin,
        caster_response=response, prompt=prompt)
    answer = {**response, 'reaction_effect': effect, 'reaction_prompt': prompt, 'player_can_react': bool(prompt)}
    return answer, CombatUpdate(**answer)
