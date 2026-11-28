"""Resolve hostile Feather Fall on the original paid movement."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character, CombatState, GameLog
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state
from services.move_feather_fall_counterspell_service import FLAG, KIND, counter_prompt, require_waiting_receipt


_STALE = '原敌方羽落术、落差或移动回执已改变，请刷新。'


def drag_route_stamp(route):
    return combat_command_fingerprint({key: route[key] for key in ('start', 'legs', 'cursor', 'completed')})


def _drag_origin(combat, owner, event, motion):
    from services.combat_death_save_service import turn_token

    motion = motion or {}
    entry = (motion.get('targets') or {}).get(event['target_id'])
    if not entry:
        return None
    request = motion['request']
    point = (combat.entity_positions or {}).get(owner)
    if (not motion.get('route_stamp') or request.get('entity_id') != owner
            or request.get('combat_id') != str(combat.id) or request.get('expected_turn_token') != turn_token(combat)
            or not request.get('request_id') or request.get('jump_mode')
            or point != motion['owner_to'] or motion['owner_from'] == point
            or not entry.get('applied') or entry.get('rescue') or entry.get('to') != event['position']
            or entry.get('from') == event['position'] or entry.get('steps') != 1):
        return None
    origin = {**{key: deepcopy(motion[key]) for key in
        ('request', 'route_stamp', 'owner_from', 'owner_to', 'movement_cost', 'movement_used')}, 'entry': deepcopy(entry)}
    if motion.get('ai_move'):
        from services.combat_ai_move_continuation_service import is_pending_ai_move

        if not is_pending_ai_move(combat, owner, request['request_id']):
            return None
        origin['ai_move'] = True
    return origin


def _matches_drag_frame(combat, owner, frame, event, origin):
    route = frame.get('route') or {}
    drag = frame.get('grapple_drag') or {}
    try:
        from services.combat_ai_move_continuation_service import is_pending_ai_move

        ai_move = bool(origin.get('ai_move'))
        source = 'ai_drag_move' if ai_move else 'voluntary_drag_move'
        return (frame.get(source) is True
            and (not ai_move or is_pending_ai_move(combat, owner, frame['request']['request_id']))
            and frame.get('moved_distance') == 1
            and frame['request'] == origin['request'] and drag_route_stamp(route) == origin['route_stamp']
            and frame.get('movement_start') == origin['owner_from']
            and frame.get('origin') == origin['owner_to']
            and frame.get('movement_cost') == origin['movement_cost']
            and get_turn_state(combat, owner).get('movement_used') == origin['movement_used']
            and drag.get('applied') and drag.get('actor_id') == owner
            and origin['entry'] in (drag.get('targets') or [])
            and any(row.get('target_id') == event['target_id'] and row.get('from') == origin['entry']['from']
                and row.get('to') == event['position'] for row in (frame.get('ready_triggers') or [])))
    except (KeyError, TypeError, ValueError):
        return False


def _group_events(window):
    snapshot = window.cast_state.get('fall_snapshot') or {}
    return snapshot.get('events') if snapshot.get('version') == 2 else None


def _matches_enemy_group(combat, frame, owner, window, events, origin):
    from services.combat_fall_move_service import GROUP, _matches_move_participant, open_dragged_enemy_events

    group = frame.get(GROUP) or {}
    entries = origin.get('group_entries') or []
    return (len(events) >= 2 and len(entries) == len(events) and entries[0] == origin['entry']
        and group.get('phase') == 'enemy'
        and group.get('id') == window.cast_state['fall_snapshot']['fall_id']
        and events == open_dragged_enemy_events(combat, owner, group)
        and all(_matches_move_participant(combat, owner, frame, event)
            and _matches_drag_frame(combat, owner, frame, event, {**origin, 'entry': entry})
            for event, entry in zip(events, entries)))


def enemy_parent_matches(combat, window):
    from services.combat_fall_move_service import _matches_drop, _matches_move_participant

    cast = window.cast_state
    owner = cast.get('movement_owner_id')
    origin = cast.get('drag_origin')
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    target_id = event.get('target_id')
    events = _group_events(window)
    if (not owner or not target_id or bool(origin) != (owner != target_id)
            or (events is not None and not origin)
            or window.pending_snapshot != {'movement_owner_id': owner, 'target_id': target_id}
            or not enemy_fall_window_matches(combat, window, event, allow_ally=True, events=events)):
        return False
    positions = combat.entity_positions or {}
    if cast.get('opening') is True:
        return (all(positions.get(entry['target_id']) == entry['position'] and _matches_drop(combat, entry)
                for entry in (events or [event]))
            and (not origin or positions.get(owner) == origin['owner_to']))
    frame = movement_frame(combat, owner, 0)
    request = (frame or {}).get('request') or {}
    return bool(frame and frame.get('kind') is None and frame.get('phase') == 'hazard'
        and frame.get('fall_wait') == window.pending_spell_id and frame.get('origin') == positions.get(owner)
        and frame.get('turn_token') == window.turn_token and request.get('entity_id') == owner
        and request.get('request_id') == cast['movement_request_id']
        and _matches_move_participant(combat, owner, frame, event)
        and (not origin or _matches_drag_frame(combat, owner, frame, event, origin))
        and (events is None or _matches_enemy_group(combat, frame, owner, window, events, origin)))


def _require_drag_receipt(session, owner, window, frame, row):
    from services.combat_grapple_rules_service import grapple_sources

    saved, response = window.cast_state['drag_origin'], row.response
    positions = response.get('entity_positions') or {}
    prompt = response.get('reaction_prompt') or {}
    drag = response.get('grapple_drag') or (response.get('movement') or {}).get('grapple_drag') or {}
    expected_cost = saved['movement_cost'] + sum(piece['movement']['movement_cost']
        for piece in frame['route']['completed'])
    if (response.get('entity_id') != owner or response.get('movement_used') != saved['movement_used']
            or response.get('movement_cost') != expected_cost or positions.get(owner) != saved['owner_to']
            or drag.get('actor_id') != owner or not drag.get('applied')
            or prompt.get('movement_owner_id') != owner or prompt.get('pending_reaction_id') != window.reaction_id
            or prompt.get('reactor_character_id') != window.reactor_id):
        raise HTTPException(409, _STALE)
    enemies = {str(enemy.get('id')): enemy for enemy in (session.game_state or {}).get('enemies', [])}
    destinations = {entry['target_id']: entry.get('to') for entry in drag.get('targets', []) if entry.get('applied')}
    for entry in saved.get('group_entries') or [saved['entry']]:
        identity, point = entry['target_id'], entry['to']
        if (identity not in enemies or owner not in grapple_sources(enemies[identity].get('condition_durations'))
                or positions.get(identity) != point or destinations.get(identity) != point):
            raise HTTPException(409, _STALE)


def require_enemy_fall_origin(session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import require_ai_move_fall_parent
    from services.combat_evasive_service import move_command_payload

    cast = window.cast_state
    if cast.get('opening') or not enemy_parent_matches(combat, window):
        raise HTTPException(409, _STALE)
    owner = cast['movement_owner_id']
    frame = movement_frame(combat, owner, 0)
    request = MoveRequest(**frame['request'])
    row = require_waiting_receipt(session, window, f'move:{request.request_id}', owner, move_command_payload(request))
    drag = cast.get('drag_origin')
    ally = window.caster_id != window.pending_snapshot['target_id']
    if drag:
        _require_drag_receipt(session, owner, window, frame, row)
    if ally:
        prompt = row.response.get('reaction_prompt') or {}
        if (not window.bardic_check and not window.cutting_words_check
                and prompt.get('caster_id') != window.stack[-1].caster_id):
            raise HTTPException(409, _STALE)
        paid_state = row.response.get('turn_state') or {}
        current_state = get_turn_state(combat, owner)
        if ('movement_used' not in paid_state or paid_state['movement_used'] != current_state.get('movement_used')
                or any(paid_state.get(key, False) != current_state.get(key, False)
                    for key in ('action_used', 'bonus_action_used', 'disengaged'))):
            raise HTTPException(409, _STALE)
    if (not drag or drag.get('ai_move')) and not require_ai_move_fall_parent(
            session, combat, owner, frame, require_frame_stamp=ally):
        raise HTTPException(409, _STALE)
    require_enemy_fall_payment(session, combat, window)
    return row


async def require_waiting_ally_move(db, session, key, response):
    """A retried movement must still belong to the paid hostile rescue it shows."""
    from services.instant_counterspell_service import windows

    prompt = response.get('reaction_prompt') or {}
    waiting_id = prompt.get('instant_spell_id')
    active = windows(session)
    window = next((candidate for candidate in active.values()
        if candidate.cast_state.get('parent_kind') == KIND and candidate.cast_state.get('automatic_enemy')
        and (candidate.cast_state.get('ally_caster_position')
            or candidate.caster_id != candidate.pending_snapshot.get('target_id'))
        and (candidate.pending_spell_id == waiting_id or key == f"move:{candidate.cast_state.get('movement_request_id')}")), None)
    if window:
        if (window.pending_spell_id != waiting_id or not prompt.get(FLAG)
                or key != f"move:{window.cast_state.get('movement_request_id')}"):
            raise HTTPException(409, _STALE)
        combat = await db.get(CombatState, window.combat_id)
        require_enemy_fall_origin(session, combat, window)
    elif prompt.get(FLAG) and waiting_id not in active:
        raise HTTPException(409, _STALE)


async def stage_enemy_fall(db, session, combat, enemy, event, request_id, *, owner_id, drag_motion=None,
        countered_casters=(), group_id=None, events=None, targets=None):
    target_id = event['target_id']
    parent = {'parent_kind': KIND, 'opening': True, 'movement_owner_id': owner_id,
        'movement_request_id': request_id}
    if not request_id:
        return None, None
    if owner_id != target_id:
        origin = _drag_origin(combat, owner_id, event, drag_motion)
        if not origin:
            return None, None
        if events is not None:
            origins = [_drag_origin(combat, owner_id, entry, drag_motion) for entry in events]
            if not all(origins):
                return None, None
            origin['group_entries'] = [entry['entry'] for entry in origins]
        parent['drag_origin'] = origin
    else:
        from services.combat_ai_move_continuation_service import is_pending_ai_move

        if not is_pending_ai_move(combat, owner_id, request_id):
            return None, None
    allow_ally = owner_id != target_id or drag_motion is None
    previous_effect = None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, enemy, event,
            pending={'movement_owner_id': owner_id, 'target_id': target_id},
            parent={**parent, 'countered_casters': list(countered_casters)},
            allow_ally=allow_ally, declined=countered_casters, group_id=group_id, events=events, targets=targets)
        if window is None:
            return previous_effect, None
        effect, prompt = await open_enemy_fall_counter(db, session, combat, enemy, window, targets=targets)
        if prompt or not allow_ally or not effect.get('counterspelled'):
            return effect, prompt
        previous_effect = effect
        countered_casters = (*countered_casters, window.caster_id)


def record_dragged_fall_effect(group, events, effect):
    identities = {event['target_id'] for event in events}
    selected = set(effect.get('target_ids', ())) if effect else set()
    protected = bool(effect and effect.get('outcome') == 'resolved')
    if protected and (not selected or not selected <= identities):
        raise HTTPException(409, _STALE)
    for event in events:
        identity = event['target_id']
        if protected:
            if identity not in selected:
                continue  # The next caster may cover the rest of this step.
            group['protected'].append(identity)
        group['enemy_effects'][identity] = effect if identity in selected else None


def protected_enemy_fall(event, effect):
    from services.combat_fall_move_service import TRIGGER

    return {'trigger': TRIGGER, 'target_id': event['target_id'], 'protected': True, 'feather_fall': effect}


def _track_fall_choices(combat, window, frame):
    owner = window.cast_state['movement_owner_id']
    saved = movement_frame(combat, owner, 0)
    if saved:
        choices = [{'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': choice['payload']}
            for choice in window.choices]
        previous = frame.get('child_receipts') or []
        saved['child_receipts'] = list({entry['key']: entry for entry in [*previous, *choices]}.values())
        save_movement_frame(combat, owner, saved)


def _sync_fall_children(session, window, frame, moved, *, ai_resumable=None):
    for child in frame.get('child_receipts') or []:
        row = combat_receipt(session, child['key'])
        if row and row.response:
            if (row.combat_id != window.combat_id or row.actor_character_id != child['actor_id']
                    or row.fingerprint != combat_command_fingerprint(child['payload'])):
                raise HTTPException(409, _STALE)
            fields = ('reaction_prompt', 'combat', 'combat_revision', 'outcome', 'entity_positions')
            flags = ('pending_movement', 'pending_damage', 'pending_defense', 'pending_save',
                'pending_concentration', 'pending_counterspell', 'combat_over')
            answer = {**row.response, **{key: deepcopy(moved.get(key)) for key in fields},
                **{key: bool(moved.get(key)) for key in flags}, 'movement_result': moved}
            if ai_resumable is not None:
                answer['ai_turn_resumable'] = ai_resumable
            remember_combat_response(session, key=child['key'], combat_id=window.combat_id,
                actor_id=child['actor_id'], payload=child['payload'], response=answer,
                follow_spell_receipt=row.follow_spell_receipt)


async def continue_enemy_fall(db, session, combat, window):
    from api.combat.schemas import MoveRequest
    from services.character_control_service import character_operator, is_ai_controlled
    from services.combat_ai_control_service import ai_combat_driver_user_id
    from services.combat_ai_move_continuation_service import record_ai_move_result, remember_ai_move_fall_progress
    from services.combat_evasive_service import move_command_payload
    from services.combat_fall_move_service import GROUP, _falling_target, _ordinary_fall_origin, land_fall, offer_fall_reaction
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_hazard_service import hazard_result_to_log_text
    from services.instant_counterspell_service import matches
    from services.move_feather_fall_counterspell_service import _cancel
    from services.state_revision_service import combat_revision_after_commit

    cast = window.cast_state
    owner = cast['movement_owner_id']
    drag = cast.get('drag_origin') or {}
    dragged = bool(drag)
    ai_drag = bool(drag.get('ai_move'))
    snapshot = cast['fall_snapshot']
    event = snapshot['event']
    events = _group_events(window)
    target_id = event['target_id']
    frame = movement_frame(combat, owner, 0)
    if window.outcome == 'cancelled' or cast.get('closing_combat') or not matches(session, combat, window):
        response = await _cancel(db, session, combat, window)
        return response, CombatUpdate(**response)
    request = MoveRequest(**frame['request'])
    key = f'move:{request.request_id}'
    effect, resumable = None, False
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, owner)
        moved = deepcopy(combat_receipt(session, key).response)
    else:
        targets = [await _falling_target(db, session, entry['target_id']) for entry in (events or [event])]
        enemy = targets[0]
        effect = finish_enemy_fall_spell(db, session, combat, window, enemy, targets=targets)
        settled_effect, prompt = effect, None
        group = frame.get(GROUP) if dragged else None
        if effect.get('counterspelled') and (dragged or not (frame.get('grapple_drag') or {}).get('applied')):
            previous = (*cast.get('countered_casters', ()), window.caster_id)
            drag_motion = None
            if dragged:
                entries = drag.get('group_entries') or [drag['entry']]
                drag_motion = {**drag, 'targets': {entry['target_id']: entry for entry in entries}}
            backup_effect, prompt = await stage_enemy_fall(db, session, combat, enemy, event,
                request.request_id, owner_id=owner, drag_motion=drag_motion, countered_casters=previous,
                group_id=snapshot['fall_id'] if events else None, events=events, targets=targets if events else None)
            settled_effect = backup_effect or effect
        if not prompt:
            if group:
                record_dragged_fall_effect(group, events or [event], settled_effect)
            elif settled_effect.get('counterspelled'):
                prompt = await offer_fall_reaction(db, session, combat, event, enemy, parent={'movement_owner_id': owner})
        if prompt:
            counter = bool(prompt.get(FLAG))
            frame['fall_wait'] = prompt['instant_spell_id'] if counter else prompt['pending_reaction_id']
            save_movement_frame(combat, owner, frame)
            moved = deepcopy(combat_receipt(session, key).response)
            moved.update(reaction_prompt=prompt, pending_counterspell=counter, pending_defense=counter, pending_damage=True)
        else:
            take_movement_frame(combat, owner, 0)
            if not group and settled_effect.get('counterspelled'):
                hazard, _ = await land_fall(db, session, combat, enemy, event,
                    continuation=_ordinary_fall_origin(owner, request.request_id))
                hazard['feather_fall'] = settled_effect
                db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                    content=hazard_result_to_log_text(hazard), dice_result={'hazard': hazard}))
            elif not group:
                hazard = protected_enemy_fall(event, settled_effect)
            frame.pop('fall_wait')
            if not group:
                frame['hazard_results'][target_id] = hazard
            # Taking fall damage may itself remove the actor from the battlefield.
            if position := (combat.entity_positions or {}).get(owner):
                frame['origin'] = deepcopy(position)
            from api.combat.movement import _execute_combat_move
            if dragged:
                carrier = await db.get(Character, owner)
                operator = await character_operator(db, session, carrier) if carrier else None
                if operator is None:
                    raise HTTPException(409, _STALE)
            else:
                operator = await ai_combat_driver_user_id(db, session)
            moved = await _execute_combat_move(str(session.id), request, db, operator, continuation=frame)

        moved['combat_revision'] = combat_revision_after_commit(db, session)
        if moved.get('combat'):
            moved['combat']['combat_revision'] = moved['combat_revision']
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=owner,
            payload=move_command_payload(request), response=moved)
        if moved.get('pending_movement'):
            # Bind prior choices into the same frame before stamping its AI receipt.
            _track_fall_choices(combat, window, frame)
        if not dragged or ai_drag:
            if not moved.get('combat_over'):
                carrier = await db.get(Character, owner) if ai_drag else None
                record_ai_move_result(combat, owner, request, moved,
                    continue_attack=not ai_drag or bool(carrier and is_ai_controlled(session, carrier)))
            resumable = await remember_ai_move_fall_progress(db, session, combat, owner, request, moved)
        _sync_fall_children(session, window, frame, moved,
            ai_resumable=bool(resumable) if ai_drag else None)

    response = {'action': 'reaction', 'reaction_effect': effect, 'actor_id': window.caster_id,
        'target_id': target_id, 'movement_result': moved, 'narration': moved.get('narration'),
        **{key: moved.get(key) for key in ('combat', 'combat_revision', 'entity_positions', 'reaction_prompt', 'outcome')},
        **{key: bool(moved.get(key)) for key in ('pending_movement', 'pending_defense', 'pending_counterspell',
            'pending_damage', 'pending_save', 'pending_concentration', 'combat_over')}}
    if ai_drag:
        response['ai_turn_resumable'] = bool(resumable)
    return response, CombatUpdate(**response)
