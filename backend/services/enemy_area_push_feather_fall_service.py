"""A paid hostile Feather Fall during a Thunderwave push."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character, CombatState
from schemas.ws_events import CombatUpdate
from services.area_push_feather_fall_counterspell_service import FLAG, KIND, _push_stamp
from services.combat_command_service import combat_receipt, remember_combat_response, replay_combat_response
from services.combat_movement_frame_service import take_movement_frame
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.move_feather_fall_counterspell_service import counter_prompt, require_waiting_receipt


STALE = '雷鸣波原施法、推离或羽落回执已改变，请刷新。'


async def stage_enemy_area_fall(db, session, combat, enemy, event, continuation, progress, pending, cast_state):
    from services.combat_area_push_continuation_service import save_area_push_frame, supports_area_enemy_hazard
    family = continuation['family']
    if (family not in {'area', 'area_ready', 'area_ai', 'area_ready_ai'}
            or not supports_area_enemy_hazard(session, combat, pending, cast_state, continuation)):
        return None, None
    owner = event['target_id']
    parent = {'parent_kind': KIND, 'movement_family': 'area', 'movement_owner_id': owner,
        'attack_id': _area_cast_id(pending), 'opening': True, 'area_family': family,
        'movement_depth': continuation['movement_depth']}
    if family in {'area_ready', 'area_ready_ai'}:
        from services.enemy_ready_area_feather_fall_service import ready_fall_origin

        parent.update(ready_fall_origin(combat, cast_state['origin']['ready_action']))
    excluded = continuation['caster_id'] if family == 'area_ready_ai' else None
    tried, last_effect = (), None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, enemy, event,
            pending={'movement_owner_id': owner, 'target_id': owner},
            parent={**parent, 'countered_casters': list(tried)}, allow_ally=True,
            excluded_caster_id=excluded, declined=tried)
        if window is None:
            return last_effect, None
        progress.update(fall_event=deepcopy(event), fall_wait=window.pending_spell_id, fall_stops_route=True)
        progress['result']['to'] = deepcopy(event['position'])
        frame = save_area_push_frame(combat, pending, cast_state)
        window.cast_state['push_stamp'] = _push_stamp(frame, owner)
        effect, prompt = await open_enemy_fall_counter(db, session, combat, enemy, window)
        take_movement_frame(combat, owner, frame['depth'])
        if prompt or effect['outcome'] != 'countered':
            return effect, prompt
        tried, last_effect = (*tried, window.caster_id), effect


async def retry_countered_area_fall(db, session, combat, window, event, frame, target, effect):
    """Offer the unchanged displacement to another eligible enemy spellcaster."""
    from services.combat_area_push_fall_service import set_area_push_fall_wait

    if effect['outcome'] != 'countered':
        return effect, None, None

    owner = event['target_id']
    cast = window.cast_state
    source = frame['source']
    parent = {key: cast[key] for key in (
        'parent_kind', 'movement_family', 'movement_owner_id', 'attack_id', 'area_family', 'movement_depth',
    )}
    if source['family'] in {'area_ready', 'area_ready_ai'}:
        from services.enemy_ready_area_feather_fall_service import ready_fall_origin

        parent.update(ready_fall_origin(combat, frame['cast_state']['origin']['ready_action']))
    tried = (*cast.get('countered_casters', ()), window.caster_id)
    prior_choices = [*cast.get('previous_fall_choices', ()), *window.choices]
    excluded = source['caster_id'] if source['family'] == 'area_ready_ai' else None
    while True:
        backup = await begin_enemy_fall_window(db, session, combat, target, event,
            pending=window.pending_snapshot, parent={**parent, 'opening': True,
                'countered_casters': list(tried), 'previous_fall_choices': deepcopy(prior_choices),
                'push_stamp': _push_stamp(frame, owner)},
            allow_ally=True, excluded_caster_id=excluded, declined=tried)
        if backup is None:
            return effect, None, None
        set_area_push_fall_wait(combat, owner, frame, backup.pending_spell_id)
        settled, prompt = await open_enemy_fall_counter(db, session, combat, target, backup)
        if prompt:
            set_area_push_fall_wait(combat, owner, frame, backup.pending_spell_id, prompt=prompt)
            return effect, backup, prompt
        if settled['outcome'] != 'countered':
            return settled, None, None
        tried, effect = (*tried, backup.caster_id), settled


def _prior_fall_receipts(session, window):
    for choice in window.cast_state.get('previous_fall_choices', ()):
        key = f"reaction:{choice['event_id']}"
        row = combat_receipt(session, key)
        if not row or row.combat_id != window.combat_id or row.actor_character_id != choice['actor_id']:
            raise HTTPException(409, STALE)
        replay_combat_response(row, choice['payload'])
        yield key, row, choice


def _refresh_prior_fall_receipts(session, window, response):
    shared = {key: deepcopy(response[key]) for key in (
        'combat', 'combat_revision', 'entity_positions', 'target_results', 'ready_action_results',
        'movement_result', 'dice_detail', 'dice_result', 'pending_movement', 'pending_damage',
        'pending_defense', 'pending_counterspell', 'pending_save', 'pending_concentration', 'reaction_prompt',
        'player_can_react', 'combat_over', 'outcome',
    ) if key in response}
    hazard = (response.get('reaction_effect') or {}).get('hazard')
    for key, row, choice in list(_prior_fall_receipts(session, window)):
        saved = {**row.response, **shared}
        if not response.get('reaction_prompt'):
            saved.update(reaction_prompt=None, player_can_react=False, pending_counterspell=False)
        if hazard and saved.get('reaction_effect'):
            saved['reaction_effect'] = {**saved['reaction_effect'], 'hazard': deepcopy(hazard)}
        remember_combat_response(session, key=key, combat_id=window.combat_id,
            actor_id=choice['actor_id'], payload=choice['payload'], response=saved,
            follow_spell_receipt=row.follow_spell_receipt)


def _area_cast_id(pending):
    return pending.get('pending_spell_id') or pending['area_sequence']['event_id']


def enemy_area_parent(combat, window):
    from services.combat_area_push_fall_service import _require_frame
    from services.combat_fall_move_service import _matches_drop

    cast = window.cast_state
    owner = cast.get('movement_owner_id')
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    family = cast.get('area_family', 'area')
    if (cast.get('parent_kind') != KIND or not owner or owner != event.get('target_id')
            or window.pending_snapshot != {'movement_owner_id': owner, 'target_id': owner}
            or not enemy_fall_window_matches(combat, window, event, allow_ally=True)):
        return None
    try:
        depth = cast.get('movement_depth', 0)
        saved, frame, _ = _require_frame(combat, owner, depth, wait_id=window.pending_spell_id, allow_absent=True)
        if (saved != event or frame['source']['family'] != family
                or frame['origin'] != event['position']
                or not _matches_drop(combat, event) or _area_cast_id(frame['pending']) != cast['attack_id']
                or _push_stamp(frame, owner) != cast.get('push_stamp')
                or not cast.get('opening') and (frame.get('prompt') or {}).get('instant_spell_id') != window.pending_spell_id):
            return None
    except (HTTPException, KeyError, TypeError, ValueError):
        return None
    return event, frame


async def require_waiting_direct_ally_origin(db, session, pending_spell_id):
    from services.instant_counterspell_service import windows

    receipt = combat_receipt(session, f'spell-confirm:{pending_spell_id}')
    saved_response = (receipt.response or {}) if receipt else {}
    saved_prompt = saved_response.get('reaction_prompt') or {}
    waiting_id = saved_prompt.get('instant_spell_id')
    active = windows(session)
    window = next((window for window in active.values()
        if window.cast_state.get('parent_kind') == KIND
        and window.cast_state.get('automatic_enemy')
        and ('ally_caster_position' in window.cast_state
            or window.caster_id != window.cast_state.get('movement_owner_id'))
        and (window.cast_state.get('attack_id') == pending_spell_id or window.pending_spell_id == waiting_id)), None)
    if window:
        if window.cast_state.get('attack_id') != pending_spell_id or window.cast_state.get('area_family') != 'area':
            raise HTTPException(409, STALE)
        combat = await db.get(CombatState, window.combat_id)
        await require_enemy_area_origin(db, session, combat, window)
    elif saved_prompt.get(FLAG) and waiting_id not in active:
        raise HTTPException(409, STALE)


async def require_enemy_area_origin(db, session, combat, window):
    from services.combat_area_push_continuation_service import require_area_push_parent
    from services.combat_area_spell_service import area_results
    from services.ready_weapon_shield_counterspell_service import require_area_weapon_parent_receipts

    parent = enemy_area_parent(combat, window)
    if parent is None or window.cast_state.get('opening'):
        raise HTTPException(409, STALE)
    _, frame = parent
    list(_prior_fall_receipts(session, window))
    owner = window.cast_state['movement_owner_id']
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
    if window.caster_id != owner:
        _require_ally_area_wait(window, frame, row.response, targets, shared)
    require_enemy_fall_payment(session, combat, window)


def _require_ally_area_wait(window, frame, response, targets, shared):
    from services.combat_area_spell_service import public_area_objects

    owner = window.cast_state['movement_owner_id']
    objects = public_area_objects(frame['pending'])
    total = sum(row.get('damage', 0) for row in [*targets, *objects])
    dice_result = response.get('dice_result') or {}
    dice = dice_result.get('dice') or {}
    expected_prompt = {FLAG: True, 'instant_spell_id': window.pending_spell_id, 'movement_owner_id': owner}
    if not window.cast_state.get('closing_combat'):
        expected_prompt.update(pending_reaction_id=window.reaction_id, reactor_character_id=window.reactor_id)
        if not window.bardic_check and not window.cutting_words_check:
            expected_prompt['caster_id'] = window.stack[-1].caster_id
    if (not response.get('pending_counterspell') or not response.get('pending_damage')
            or response.get('damage') != total or dice_result.get('damage') != total
            or dice.get('target_results') != targets or dice.get('object_results') != objects
            or any(dice.get(key) != value for key, value in shared.items())
            or any((prompt or {}).get(key) != value
                for prompt in (frame.get('prompt'), response.get('reaction_prompt'))
                for key, value in expected_prompt.items())):
        raise HTTPException(409, STALE)


def _closing_area_response(combat, frame, window, previous):
    from services.combat_area_spell_service import area_results

    pending = frame['pending']
    owner = window.cast_state['movement_owner_id']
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
        response, update = await continue_ready_enemy_fall(db, session, combat, window, event, frame)
        _refresh_prior_fall_receipts(session, window, response)
        return response, update
    if frame['source']['family'] == 'area_ai':
        from services.enemy_ai_area_feather_fall_service import continue_ai_enemy_fall

        response, update = await continue_ai_enemy_fall(db, session, combat, window, event, frame)
        _refresh_prior_fall_receipts(session, window, response)
        return response, update
    pending, cast = frame['pending'], frame['cast_state']
    owner, caster_id = event['target_id'], frame['source']['caster_id']
    caster = await db.get(Character, caster_id)
    if not caster or str(caster.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    origin = cast['origin']
    if window.reactor_id and not window.cast_state.get('closing_combat'):
        prompt = await counter_prompt(db, session, combat, window)
        set_area_push_fall_wait(combat, owner, frame, window.pending_spell_id, prompt=prompt)
        refresh_waiting_receipts(session, window, prompt)
        response = deepcopy(combat_receipt(session, origin['receipt_key']).response)
        _refresh_prior_fall_receipts(session, window, response)
        return response, CombatUpdate(**response)

    closing = bool(window.cast_state.get('closing_combat'))
    target = None if closing else await _target(db, session, owner)
    if target is None:
        window.outcome = 'cancelled'
    effect = finish_enemy_fall_spell(db, session, combat, window, target)
    effective, _, successor = await retry_countered_area_fall(db, session, combat, window, event, frame, target, effect)
    if successor:
        refresh_waiting_receipts(session, window, successor)
        response = {**combat_receipt(session, origin['receipt_key']).response,
            'reaction_prompt': successor, 'pending_counterspell': True, 'pending_damage': True}
        remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
            actor_id=caster_id, payload=origin['payload'], response=response)
        answer = {**response, 'reaction_effect': effect}
        _refresh_prior_fall_receipts(session, window, answer)
        return answer, CombatUpdate(**answer)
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
        hazard, _ = await finish_enemy_area_fall(db, session, combat, event, frame, target, effective)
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
    _refresh_prior_fall_receipts(session, window, answer)
    return answer, CombatUpdate(**answer)
