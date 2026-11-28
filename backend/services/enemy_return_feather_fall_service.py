"""Continue a hostile creature's paid Feather Fall from its Banishment arrival."""
from copy import deepcopy

from fastapi import HTTPException
from models import CombatState

from schemas.ws_events import CombatUpdate
from services.combat_banishment_return_command_service import (
    close_return_command, command_origin, validate_return_command,
)
from services.combat_banishment_return_fall_reaction_service import KIND
from services.combat_banishment_return_fall_service import (
    _actual_fall, cancel_waiting_return_fall, return_fall_target, save_return_fall_wait, settle_return_fall,
)
from services.combat_banishment_return_hazard_service import (
    _current_turn, event_for, event_turn, public_return_hazard, return_hazard_results,
)
from services.combat_banishment_return_ready_service import finish_return_root
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.combat_movement_actor_service import load_movement_actor
from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
from services.move_feather_fall_counterspell_service import counter_prompt, require_waiting_receipt


STALE = '原敌方返场坠落的事件、位置或命令已经改变，请刷新。'


def _origin(combat, after):
    if after.get('kind') == 'banishment_command':
        return command_origin(validate_return_command(combat, after))
    return after.get('origin') or {}


async def stage_enemy_return_fall(db, session, combat, enemy, fall, event, *, countered_casters=()):
    origin = _origin(combat, event['fall_after'])
    if not (origin.get('key') and origin.get('actor_id') and isinstance(origin.get('payload'), dict)):
        return None, None
    previous_effect = None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, enemy, fall,
            pending={'return_fall_event_id': event['id'], 'target_id': event['target_id']},
            parent={'parent_kind': KIND, 'return_event_id': event['id'],
                'return_after': deepcopy(event['fall_after']), 'return_origin': deepcopy(origin),
                'countered_casters': list(countered_casters), 'opening': True},
            allow_ally=True, declined=countered_casters)
        if window is None:
            return previous_effect, None
        save_return_fall_wait(combat, event['id'], window.pending_spell_id)
        effect, prompt = await open_enemy_fall_counter(db, session, combat, enemy, window)
        if prompt or effect['outcome'] != 'countered':
            return effect, prompt
        previous_effect = effect
        countered_casters = (*countered_casters, window.caster_id)


def enemy_return_parent(combat, window):
    cast = window.cast_state
    identity = cast.get('return_event_id')
    event = event_for(combat, identity) if combat is not None and identity else None
    if not event or not event.get('fall') or event.get('fall_result') is not None:
        return None
    fall, after = event['fall'], event.get('fall_after')
    target_id = event.get('target_id')
    try:
        if (cast.get('parent_kind') != KIND or not after or after != cast.get('return_after')
                or _origin(combat, after) != cast.get('return_origin')
                or window.pending_snapshot != {'return_fall_event_id': identity, 'target_id': target_id}
                or target_id != fall['target_id'] or event['position'] != fall['position']
                or event_turn(event) != _current_turn(combat) or event.get('fall_wait') != window.pending_spell_id
                or not _actual_fall(combat, fall) or not enemy_fall_window_matches(combat, window, fall, allow_ally=True)):
            return None
    except (HTTPException, KeyError, TypeError, ValueError):
        return None
    return event


def require_enemy_return_origin(session, combat, window):
    event = enemy_return_parent(combat, window)
    if event is None or window.cast_state.get('opening'):
        raise HTTPException(409, STALE)
    after = event['fall_after']
    origin = window.cast_state['return_origin']
    row = require_waiting_receipt(session, window, origin['key'], origin['actor_id'], origin['payload'],
        waiting='pending_counterspell')
    response = row.response
    prompt = response.get('reaction_prompt') or {}
    target_id = event['target_id']
    if after.get('kind') == 'banishment_command':
        aggregate = response.get('banishment_return') or {}
        matches = aggregate.get('command_id') == after['command_id']
    else:
        aggregate = response.get('turn_start_hazard') or {}
        matches = aggregate.get('trigger') == 'banishment_returns' and aggregate.get('target_id') == target_id
    positions = response.get('entity_positions')
    if (not matches or aggregate.get('pending_reaction_id') != window.pending_spell_id
            or prompt.get('hazard_target_id') != target_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id
            or (window.caster_id != target_id and not window.bardic_check and not window.cutting_words_check
                and prompt.get('caster_id') != window.stack[-1].caster_id)
            or (after.get('kind') == 'banishment_command' or positions is not None)
                and (positions or {}).get(target_id) != event['position']):
        raise HTTPException(409, STALE)
    require_enemy_fall_payment(session, combat, window)


async def require_waiting_ally_return(db, session, key, response):
    """Keep original return replays bound to the actual paid ally and fall."""
    from services.instant_counterspell_service import windows

    prompt = response.get('reaction_prompt') or {}
    wait_id = prompt.get('instant_spell_id')
    active = windows(session)
    window = next((item for item in active.values() if item.cast_state.get('parent_kind') == KIND
        and item.cast_state.get('automatic_enemy')
        and (item.cast_state.get('ally_caster_position') or item.caster_id != item.pending_snapshot.get('target_id'))
        and (item.cast_state.get('return_origin') or {}).get('key') == key), None)
    if window is not None:
        if not prompt.get('return_feather_fall_counterspell') or wait_id != window.pending_spell_id:
            raise HTTPException(409, STALE)
        combat = await db.get(CombatState, window.combat_id)
        require_enemy_return_origin(session, combat, window)
    elif (prompt.get('return_feather_fall_counterspell') and prompt.get('hazard_target_id')
            and wait_id not in active):
        raise HTTPException(409, STALE)


async def _close_return_fall(db, session, combat, window):
    from services.combat_turn_start_hazard_service import _refresh_origin_receipts, turn_start_wait_fields
    from services.state_revision_service import combat_revision_after_commit

    cast = window.cast_state
    after = cast['return_after']
    frame = validate_return_command(combat, after) if after.get('kind') == 'banishment_command' else None
    window.outcome = 'cancelled'
    effect = finish_enemy_fall_spell(db, session, combat, window, None)
    result = await cancel_waiting_return_fall(db, session, combat, return_event_id=cast['return_event_id'],
        fall=cast['fall_snapshot']['event'], wait_id=window.pending_spell_id)
    if frame is not None:
        root = await close_return_command(db, session, combat, frame)
    else:
        root = {**turn_start_wait_fields(None), 'combat': None, 'combat_over': True, 'outcome': None,
            'turn_start_hazard': {'trigger': 'banishment_returns', 'return_hazards': return_hazard_results(combat)},
            'entity_positions': deepcopy(combat.entity_positions),
            'combat_revision': combat_revision_after_commit(db, session)}
        _refresh_origin_receipts(session, window.pending_spell_id, root, combat_id=window.combat_id)
    return {**root, 'action': 'reaction', 'target_id': cast['fall_snapshot']['event']['target_id'],
        'reaction_effect': {**effect, **({'hazard': public_return_hazard(result)} if result else {})},
        'pending_counterspell': False, 'cancelled': True}


async def continue_enemy_return_fall(db, session, combat, window):
    from api.combat._shared import _build_combat_snapshot
    from services.combat_turn_start_hazard_service import _refresh_origin_receipts, turn_start_wait_fields
    from services.state_revision_service import combat_revision_after_commit

    if window.cast_state.get('closing_combat'):
        response = await _close_return_fall(db, session, combat, window)
        return response, CombatUpdate(**response)
    event = enemy_return_parent(combat, window)
    if event is None:
        raise HTTPException(409, STALE)
    after = event['fall_after']
    effect, result, narration = None, None, ''
    if window.reactor_id:
        prompt = await counter_prompt(db, session, combat, window)
        refresh_waiting_receipts(session, window, prompt)
    else:
        target = await return_fall_target(db, session, event['target_id'])
        effect = finish_enemy_fall_spell(db, session, combat, window, target)
        settled_effect, prompt = effect, None
        if window.outcome == 'countered':
            previous = (*window.cast_state.get('countered_casters', ()), window.caster_id)
            backup_effect, prompt = await stage_enemy_return_fall(
                db, session, combat, target, event['fall'], event, countered_casters=previous)
            settled_effect = backup_effect or effect
        if not prompt:
            caster_id = settled_effect.get('caster_id') or window.caster_id
            caster = await load_movement_actor(db, session, caster_id)
            result, prompt, narration = await settle_return_fall(db, session=session, combat=combat,
                caster=caster, pending=None, fall=event['fall'], event=event, effect=settled_effect)
    root = await finish_return_root(db, session=session, combat=combat,
        frame={'after': after, 'turn_start_owner_id': event_turn(event)['actor_id']},
        movement={'reaction_prompt': prompt})
    active = root.get('reaction_prompt')
    response = {**root, 'action': 'reaction', 'actor_id': window.caster_id,
        'actor_name': window.cast_state['actor_name'], 'target_id': event['target_id'],
        'narration': narration, 'pending_counterspell': False, **turn_start_wait_fields(active)}
    if effect is not None:
        response['reaction_effect'] = {**effect, **({'hazard': public_return_hazard(result)} if result else {})}
    if result and result.get('target_state'):
        response['target_state'] = result['target_state']
        response['dice_result'] = {'hazard': public_return_hazard(result)}
    if after.get('kind') != 'banishment_command':
        response.update(entity_positions=deepcopy(combat.entity_positions),
            combat_revision=combat_revision_after_commit(db, session), combat=None if root['combat_over']
            else await _build_combat_snapshot(db, session, combat,
                viewer_character_id=window.cast_state['return_origin']['actor_id']))
        _refresh_origin_receipts(session, window.pending_spell_id, response, combat_id=window.combat_id)
    return response, CombatUpdate(**response)
