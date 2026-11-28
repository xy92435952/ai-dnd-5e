"""Bind a dragged enemy's Feather Fall to a paid reaction movement step."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character, CombatState
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_grapple_rules_service import grapple_sources
from services.combat_movement_frame_service import movement_frame, movement_origin_matches, save_movement_frame, take_movement_frame
from services.combat_turn_state_service import get_turn_state
from services.enemy_feather_fall_counterspell_service import (
    begin_enemy_fall_window, enemy_fall_window_matches, finish_enemy_fall_spell,
    open_enemy_fall_counter, require_enemy_fall_payment,
)
from services.move_feather_fall_counterspell_service import counter_prompt, require_waiting_receipt
from services.reaction_move_feather_fall_counterspell_service import FLAG, KIND
from services.ready_weapon_shield_counterspell_service import _maneuver_parent_receipts


STALE = '原反应移动的拖带、坠落或回执已改变，请刷新。'
_PROGRESS = ('from', 'to', 'path', 'requested_path', 'distance_ft', 'cost_ft', 'hazards')
_ATTACK = ('d20', 'attack_result', 'total_damage', 'raw_damage', 'damage_roll', 'damage_rolls',
    'maneuver_damage', 'target_id', 'actor_id')


def _step_stamp(frame):
    step = frame['step']
    return combat_command_fingerprint({
        'source': frame['source'], 'plan': frame['plan'], 'cursor': frame['cursor'],
        'step': {key: step[key] for key in ('old', 'point', 'triggers', 'grapple_targets')},
        'progress': {key: frame['result'][key] for key in _PROGRESS},
    })


async def stage_enemy_fall(db, session, combat, enemy, event, *, owner, participant, movement,
        countered_casters=(), previous_choices=(), group_id=None, events=None, targets=None):
    participants = targets if group_id else [enemy]
    if (not movement or not participants or any(not isinstance(actor, dict)
            or owner not in grapple_sources(actor.get('condition_durations')) for actor in participants)):
        return None, None
    step = movement['step']
    target = event['target_id']
    if any(str(actor['id']) not in step.get('grapple_targets', ()) for actor in participants):
        return None, None
    source = movement['source']
    pending = {'movement_owner_id': owner, 'target_id': target, 'participant_index': participant,
        'resume_index': movement['ready_trigger_index']}
    parent = {'parent_kind': KIND, 'movement_owner_id': owner, 'opening': True,
        'step_stamp': _step_stamp(movement)}
    if ready := source.get('ready_move_origin'):
        release = ready['release']['payload']
        parent.update(ready_move=True, movement_depth=source['depth'],
            movement_request_id=release['pending_reaction_id'], root_move_receipt_key=ready['root']['key'])
    else:
        attack = source['prompt']['pending_attack_id']
        original = combat_receipt(session, f'damage:{attack}')
        if not original or not original.response:
            raise HTTPException(409, STALE)
        if source.get('ai_maneuver_origin'):
            from services.combat_ai_maneuver_turn_service import bind_automatic_maneuver_turn, require_paid_ai_attack

            paid = require_paid_ai_attack(session, combat, source)
            if source.get('automatic_ai_maneuver'):
                bind_automatic_maneuver_turn(session, combat, source, paid)
            parent['ai_maneuver'] = True
        parent.update(attack_id=attack, movement_request_id=source['request']['pending_reaction_id'],
            attack_stamp=_attack_stamp(original.response))
    last = None
    while True:
        window = await begin_enemy_fall_window(db, session, combat, enemy, event, pending=pending,
            parent={**parent, 'countered_casters': list(countered_casters),
                'previous_fall_choices': list(previous_choices)}, allow_ally=True, declined=countered_casters,
            group_id=group_id, events=events, targets=targets)
        if window is None:
            return last, None
        effect, prompt = await open_enemy_fall_counter(db, session, combat, enemy, window, targets=targets)
        if prompt or not effect.get('counterspelled'):
            return effect, prompt
        last = effect
        countered_casters = (*countered_casters, window.caster_id)


def _attack_stamp(response):
    return combat_command_fingerprint({key: response.get(key) for key in _ATTACK})


def _matches_source(combat, cast, frame):
    source = frame['source']
    if cast.get('ready_move'):
        from services.enemy_ready_drag_feather_fall_service import ready_parent_frame

        origin = source.get('ready_move_origin') or {}
        release = (origin.get('release') or {}).get('payload') or {}
        return (source.get('kind') == 'ready' and source.get('depth') == 1
            and release.get('pending_reaction_id') == cast['movement_request_id']
            and cast.get('root_move_receipt_key', (origin.get('root') or {}).get('key'))
                == (origin.get('root') or {}).get('key')
            and ready_parent_frame(combat, frame) is not None)
    from services.combat_reaction_movement_service import is_active_maneuver_move

    ai = cast.get('ai_maneuver')
    prompt = source.get('prompt') or {}
    active = (source.get('kind') == 'maneuver' and not frame['depth'] and prompt.get('ai_attack_followup')
        and bool(source.get('ai_maneuver_origin'))) if ai else is_active_maneuver_move(source)
    return (active and prompt['pending_attack_id'] == cast['attack_id']
        and source['request']['pending_reaction_id'] == cast['movement_request_id'])


def _group_events(window):
    snapshot = window.cast_state.get('fall_snapshot') or {}
    return snapshot.get('events') if snapshot.get('version') == 2 else None


def _matches_enemy_group(combat, group, frame, window, events):
    from services.combat_reaction_move_fall_service import _same_drop

    if not group or group['id'] != window.cast_state['fall_snapshot']['fall_id'] or len(events) < 2:
        return False
    enemies = {str(row.get('character_id')) for row in combat.turn_order or [] if row.get('is_enemy')}
    members = [row for row in group['members'] if row['stage'] == 'falling'
        and 'enemy_fall_effect' not in row and row['event']['target_id'] in enemies]
    if [row['event'] for row in members] != events:
        return False
    triggers = frame['step']['triggers']
    return all(0 < row['participant'] < len(triggers)
        and triggers[row['participant']]['target_id'] == event['target_id']
        and triggers[row['participant']]['to'] == event['position']
        and event['target_id'] in frame['step']['grapple_targets']
        and (combat.entity_positions or {}).get(event['target_id']) == event['position']
        and _same_drop(combat, event)
        for row, event in zip(members, events))


async def _enemy_targets(db, session, owner, events):
    from services.combat_reaction_move_fall_service import _target

    actors = []
    for event in events:
        enemy = await _target(db, session, event['target_id'])
        if (not isinstance(enemy, dict) or owner not in grapple_sources(enemy.get('condition_durations'))):
            raise HTTPException(409, STALE)
        actors.append(enemy)
    return actors


def _parent(combat, window):
    from services.combat_reaction_move_fall_service import GROUP, _same_drop
    cast, pending = window.cast_state, window.pending_snapshot
    event = (cast.get('fall_snapshot') or {}).get('event') or {}
    owner, target = cast.get('movement_owner_id'), event.get('target_id')
    events = _group_events(window)
    if (not owner or not target or owner == target or pending.get('movement_owner_id') != owner
            or pending.get('target_id') != target
            or not enemy_fall_window_matches(combat, window, event, allow_ally=True, events=events)
            or not _same_drop(combat, event)
            or (combat.entity_positions or {}).get(target) != event['position']):
        return None
    if cast.get('opening') is True:
        return owner, None
    depth = cast.get('movement_depth', 0)
    frame = movement_frame(combat, owner, depth)
    if not frame:
        return None
    try:
        step = frame['step']
        participant, resume = pending['participant_index'], pending['resume_index']
        triggers = step['triggers']
        if (frame['kind'] != 'reaction' or frame['phase'] != 'hazard' or frame['depth'] != depth
                or frame['turn_token'] != window.turn_token or frame['fall_wait'] != window.pending_spell_id
                or frame['fall_event'] != event or not step['fall_stops_route']
                or not _matches_source(combat, cast, frame)
                or not movement_origin_matches(combat, owner, frame)
                or not get_turn_state(combat, owner).get('reaction_used')
                or type(participant) is not int or not 0 < participant < len(triggers)
                or type(resume) is not int or not 0 <= resume <= participant
                or frame['ready_trigger_index'] != resume or frame['ready_triggers'] != triggers
                or triggers[0]['target_id'] != owner or triggers[0]['to'] != frame['origin']
                or triggers[participant]['target_id'] != target or triggers[participant]['to'] != event['position']
                or triggers[participant]['from'] == event['position'] or target not in step['grapple_targets']
                or _step_stamp(frame) != cast['step_stamp']):
            return None
        group = step.get(GROUP)
        if group:
            member = next((row for row in group['members'] if row['participant'] == participant), None)
            if group['phase'] != 'enemy' or not member or member['stage'] != 'falling' or member['event'] != event:
                return None
            if events is not None and not _matches_enemy_group(combat, group, frame, window, events):
                return None
        elif participant != resume or events is not None:
            return None
    except (KeyError, TypeError, ValueError):
        return None
    return owner, frame


def parent_matches(combat, window):
    return _parent(combat, window) is not None


async def require_origin_receipt(db, session, combat, window):
    parent = _parent(combat, window)
    if not parent or parent[1] is None:
        raise HTTPException(409, STALE)
    owner, frame = parent
    carrier = await db.get(Character, owner)
    if not carrier or str(carrier.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    await _enemy_targets(db, session, owner, _group_events(window) or [window.cast_state['fall_snapshot']['event']])
    if window.cast_state.get('ready_move'):
        from services.enemy_ready_drag_feather_fall_service import require_ready_move_origins

        root = require_ready_move_origins(session, combat, window, owner, frame)
        _require_ally_prompt(window, root.get('reaction_prompt') or {})
    else:
        _require_maneuver_origins(session, combat, window, owner, frame)
    for choice in window.cast_state.get('previous_fall_choices', ()):
        row = combat_receipt(session, f"reaction:{choice['event_id']}")
        if (not row or not row.response or row.combat_id != window.combat_id
                or row.actor_character_id != choice['actor_id']
                or row.fingerprint != combat_command_fingerprint(choice['payload'])):
            raise HTTPException(409, STALE)
    require_enemy_fall_payment(session, combat, window)


async def require_waiting_ally_replay(db, session, key, response):
    """Validate paid Ready-drag and allied fall windows on original command replay."""
    from services.instant_counterspell_service import windows

    prompt = response.get('reaction_prompt') or {}
    active = windows(session)
    window = next((candidate for candidate in active.values()
        if candidate.cast_state.get('parent_kind') == KIND and candidate.cast_state.get('automatic_enemy')
        and (candidate.cast_state.get('ready_move') or candidate.cast_state.get('ally_caster_position')
            or candidate.caster_id != candidate.pending_snapshot.get('target_id'))
        and (candidate.pending_spell_id == prompt.get('instant_spell_id')
            or key in (candidate.cast_state.get('root_move_receipt_key'),
                f"reaction:{candidate.cast_state.get('movement_request_id')}",
                f"damage:{candidate.cast_state.get('attack_id')}"))), None)
    if window is not None:
        if (not prompt.get(FLAG) or window.pending_spell_id != prompt.get('instant_spell_id')):
            raise HTTPException(409, STALE)
        combat = await db.get(CombatState, window.combat_id)
        await require_origin_receipt(db, session, combat, window)
    elif prompt.get(FLAG) and prompt.get('instant_spell_id') not in active:
        raise HTTPException(409, STALE)


def _require_ally_prompt(window, prompt):
    if (window.caster_id != window.pending_snapshot['target_id']
            and not window.bardic_check and not window.cutting_words_check
            and prompt.get('caster_id') != window.stack[-1].caster_id):
        raise HTTPException(409, STALE)


def _require_maneuver_origins(session, combat, window, owner, frame):
    ai = bool(window.cast_state.get('ai_maneuver'))
    if ai:
        from services.combat_ai_maneuver_turn_service import require_ai_maneuver_window

        require_ai_maneuver_window(session, combat, window, frame)
    origins = _maneuver_parent_receipts(combat, owner, frame, ai=ai)
    attack, move = [require_waiting_receipt(session, window, origin['key'], origin['actor_id'], origin['payload']).response
        for origin in origins]
    for receipt in (attack, move):
        prompt = receipt['reaction_prompt']
        _require_ally_prompt(window, prompt)
        if (prompt.get('pending_reaction_id') != window.reaction_id
                or prompt.get('reactor_character_id') != window.reactor_id):
            raise HTTPException(409, STALE)
    movement = move.get('reaction_effect') or {}
    points = move.get('entity_positions') or {}
    target = window.cast_state['fall_snapshot']['event']
    if (_attack_stamp(attack) != window.cast_state['attack_stamp'] or move.get('actor_id') != owner
            or points.get(owner) != frame['origin']
            or points.get(target['target_id']) != target['position']
            or any(movement.get(key) != frame['result'].get(key) for key in _PROGRESS)):
        raise HTTPException(409, STALE)


async def _closed_receipts(db, session, combat, window, response):
    owner = window.cast_state['movement_owner_id']
    depth = window.cast_state.get('movement_depth', 0)
    current = movement_frame(combat, owner, depth)
    if not current or current.get('fall_wait') != window.pending_spell_id:
        return response
    if window.cast_state.get('ready_move'):
        return await _closed_ready_receipts(db, session, combat, window, owner, current, response)
    ai = bool(window.cast_state.get('ai_maneuver'))
    origins = _maneuver_parent_receipts(combat, owner, current, ai=ai)
    movement = {**current['result'], 'pending_movement': False, 'reaction_prompt': None, 'stop_reason': 'combat_ended'}
    end = {'reaction_prompt': None, 'pending_movement': False, 'pending_counterspell': False,
        'pending_defense': False, 'pending_damage': False, 'pending_save': False, 'combat': None,
        'combat_over': True, 'cancelled': True, 'reaction_movement_result': movement,
        'combat_revision': response['combat_revision'], 'entity_positions': response['entity_positions']}
    take_movement_frame(combat, owner, 0)
    for origin in [*origins, *current.get('child_receipts', [])]:
        row = combat_receipt(session, origin['key'])
        if (not row or not row.response or row.combat_id != window.combat_id or row.actor_character_id != origin['actor_id']
                or row.fingerprint != combat_command_fingerprint(origin['payload'])):
            continue
        updated = {**row.response, **end}
        if origin['key'] == origins[1]['key']:
            updated.update(reaction_effect=movement, reaction_resolved=True)
        remember_combat_response(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=origin['actor_id'], payload=origin['payload'], response=updated,
            follow_spell_receipt=row.follow_spell_receipt)
    if ai:
        from services.combat_ai_maneuver_turn_service import sync_maneuver_turn

        sync_maneuver_turn(session, combat, current['source']['prompt'], {**end, 'ai_turn_resumable': False}, closed=True)
    return {**response, **end}


async def _closed_ready_receipts(db, session, combat, window, owner, child, response):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import remember_ai_move_fall_progress
    from services.combat_turn_state_service import save_turn_state

    saved = child['source']['ready_move_origin']
    root = saved['root']
    parent = movement_frame(combat, root['actor_id'], 0)
    if not parent:
        return response
    take_movement_frame(combat, owner, child['depth'])
    take_movement_frame(combat, root['actor_id'], 0)
    end = {'reaction_prompt': None, 'pending_movement': False, 'pending_counterspell': False,
        'pending_defense': False, 'pending_damage': False, 'pending_save': False, 'combat': None,
        'combat_over': True, 'cancelled': True, 'combat_revision': response['combat_revision'],
        'entity_positions': response['entity_positions']}
    root_receipt = combat_receipt(session, root['key'])
    if not root_receipt or not root_receipt.response:
        return {**response, **end}

    target = child['source']['summary']['target_id']
    narration = '战斗已结束，保留已完成的准备移动。'

    def close_ready_entry(entry):
        if (entry.get('actor_id') != owner or entry.get('action_type') != 'move'
                or entry.get('target_id') != target or not entry.get('pending_movement')):
            return entry
        return {**entry, 'pending_movement': False, 'reaction_prompt': None,
            'movement_stop': {'reason': 'combat_ended', 'to': entry.get('to')}}

    def close_ready_state(state):
        resolved = (state or {}).get('ready_action_resolved')
        if not resolved:
            return state
        finished = close_ready_entry(resolved)
        return {**state, 'ready_action_resolved': finished} if finished is not resolved else state

    state = get_turn_state(combat, owner)
    closed_state = close_ready_state(state)
    if closed_state is not state:
        save_turn_state(combat, owner, closed_state)
    stop = {'reason': 'combat_ended', 'to': parent['origin']}
    movement = {**root_receipt.response, **end, 'movement_stop': stop, 'narration': narration}
    if 'turn_state' in movement:
        movement['turn_state'] = close_ready_state(movement['turn_state'])
    for key in ('movement', 'dice_result', 'special_action'):
        detail = movement.get(key) or {}
        if detail.get('type') == 'movement' and detail.get('pending'):
            movement[key] = {**detail, 'pending': False, 'movement_stop': stop}
    ready_results = []
    for entry in movement.get('ready_action_results') or []:
        closed = close_ready_entry(entry)
        if closed is not entry:
            closed['narration'] = narration
            if 'turn_state' in closed:
                closed['turn_state'] = close_ready_state(closed['turn_state'])
        ready_results.append(closed)
    movement['ready_action_results'] = ready_results

    origins = list({origin['key']: origin for origin in [root, saved['release'],
        *parent.get('child_receipts', []), *child.get('child_receipts', [])]}.values())
    earlier_choices = {f"reaction:{choice['event_id']}"
        for choice in window.cast_state.get('previous_fall_choices', ())}
    for origin in origins:
        row = combat_receipt(session, origin['key'])
        if (not row or not row.response or row.combat_id != window.combat_id or row.actor_character_id != origin['actor_id']
                or row.fingerprint != combat_command_fingerprint(origin['payload'])):
            continue
        if origin['key'] == root['key']:
            updated = movement
        else:
            updated = {**row.response, **end, 'movement_result': movement}
            if 'turn_state' in updated:
                updated['turn_state'] = close_ready_state(updated['turn_state'])
            if origin['key'] == saved['release']['key']:
                updated['narration'] = narration
            elif (origin['key'] in earlier_choices
                    and (updated.get('reaction_effect') or {}).get('outcome') == 'countered'):
                updated['narration'] = f'羽落术已被反制。{narration}'
        remember_combat_response(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=origin['actor_id'], payload=origin['payload'], response=updated,
            follow_spell_receipt=row.follow_spell_receipt)
    request = MoveRequest.model_validate(parent['request'])
    await remember_ai_move_fall_progress(db, session, combat, root['actor_id'], request, movement)
    return {**response, **end, 'movement_result': movement}


async def continue_enemy_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.character_control_service import character_operator
    from services.combat_move_continuation_service import refresh_ordinary_move_counter_receipts
    from services.combat_reaction_move_continuation_service import finish_reaction_move_child
    from services.combat_reaction_move_fall_service import (
        GROUP, _land, _prompt_parent, _save_outcome, _target, record_enemy_group_fall,
    )
    from services.combat_fall_move_service import offer_fall_reaction
    from services.enemy_move_feather_fall_service import protected_enemy_fall
    from services.hazard_absorb_counterspell_service import refresh_waiting_receipts
    from services.instant_counterspell_service import matches
    from services.state_revision_service import combat_revision_after_commit

    cast, pending = window.cast_state, window.pending_snapshot
    event = cast['fall_snapshot']['event']
    target = event['target_id']
    response = {'action': 'reaction', 'target_id': target, 'actor_id': window.caster_id,
        'combat_revision': combat_revision_after_commit(db, session),
        'entity_positions': deepcopy(combat.entity_positions or {})}
    if cast.get('closing_combat') or window.outcome == 'cancelled':
        window.outcome = 'cancelled'
        response.update(reaction_effect=finish_enemy_fall_spell(db, session, combat, window, None),
            cancelled=True, narration='原敌方羽落术已失效，保留已支付的法术位和反应。')
        response = await _closed_receipts(db, session, combat, window, response)
        return response, CombatUpdate(**response)
    parent = _parent(combat, window)
    if not parent or parent[1] is None or not matches(session, combat, window) or not window.choices:
        raise HTTPException(409, STALE)
    owner, frame = parent
    if window.reactor_id:
        public = await counter_prompt(db, session, combat, window)
        if cast.get('ready_move'):
            root_owner = frame['source']['ready_move_origin']['root']['actor_id']
            await refresh_ordinary_move_counter_receipts(db, session, combat, window, public, root_owner)
        else:
            refresh_waiting_receipts(session, window, public)
        move_key = f"reaction:{cast['movement_request_id']}"
        original = combat_receipt(session, move_key).response
        if cast.get('ready_move'):
            response['movement_result'] = deepcopy(original['movement_result'])
        else:
            movement = deepcopy(original['reaction_effect'])
            movement['reaction_prompt'] = public
            response['reaction_movement_result'] = movement
        response.update(reaction_prompt=public, pending_movement=True,
            pending_counterspell=True, pending_damage=True, pending_defense=True,
            narration='敌方已支付羽落术费用，等待反制。')
        return response, CombatUpdate(**response)

    req = ReactionRequest.model_validate(window.choices[-1]['payload'])
    observer = await db.get(Character, req.character_id)
    events = _group_events(window)
    targets = await _enemy_targets(db, session, owner, events or [event])
    enemy = targets[0]
    if observer is None or str(observer.session_id) != str(session.id):
        raise HTTPException(409, STALE)
    effect = finish_enemy_fall_spell(db, session, combat, window, enemy, targets=targets)
    names = '、'.join(effect.get('target_names') or [enemy['name']])
    response.update(reaction_effect=effect, narration=(f"{cast['actor_name']}的羽落术被反制。"
        if effect.get('counterspelled') else f"{cast['actor_name']}施放羽落术，{names}开始缓慢下降。"))
    effective, successor = effect, None
    if effect.get('counterspelled'):
        targets = await _enemy_targets(db, session, owner, events or [event])
        enemy = targets[0]
        prior = (*cast.get('previous_fall_choices', ()), *window.choices)
        retry, successor = await stage_enemy_fall(db, session, combat, enemy, event,
            owner=owner, participant=pending['participant_index'], movement=frame,
            countered_casters=(*cast.get('countered_casters', ()), window.caster_id), previous_choices=prior,
            group_id=cast['fall_snapshot']['fall_id'] if events else None, events=events, targets=targets)
        effective = retry or effect

    group = frame['step'].get(GROUP)
    if successor:
        frame['fall_wait'] = successor['instant_spell_id']
        frame['child_receipts'] = list({row['key']: row for row in [
            *frame.get('child_receipts', []), *[
                {'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'], 'payload': choice['payload']}
                for choice in window.choices],
        ]}.values())
        save_movement_frame(combat, owner, frame)
        response.update(reaction_prompt=successor,
            narration=f"{cast['actor_name']}的羽落术被反制，等待另一位施法者的羽落术结算。")
    elif group:
        record_enemy_group_fall(group, events or [event], effective)
        frame.pop('fall_wait', None)
        frame.pop('fall_event', None)
        save_movement_frame(combat, owner, frame)
    else:
        prompt = None
        if effective.get('counterspelled'):
            enemy = await _target(db, session, target)
            prompt = await offer_fall_reaction(db, session, combat, event, enemy, parent=_prompt_parent(owner, frame['depth']))
            hazard = None
            if not prompt:
                hazard, prompt = await _land(db, session, combat, enemy, event,
                    owner_id=owner, depth=frame['depth'], participant=pending['participant_index'])
                hazard['feather_fall'] = deepcopy(effective)
                effect['hazard'] = deepcopy(hazard)
                response['dice_result'] = {'hazard': deepcopy(hazard)}
            else:
                frame['step']['enemy_fall_effect'] = deepcopy(effective)
        else:
            hazard = protected_enemy_fall(event, effective)
        _save_outcome(combat, frame, owner_id=owner, target_id=target, hazard=hazard, prompt=prompt)

    async def settled(_session_id, _req, _db, _user_id):
        return response

    operator = await character_operator(db, session, observer)
    result = await finish_reaction_move_child(db, session=session, combat=combat, frame=frame, owner_id=owner,
        req=req, user_id=operator or session.host_user_id or session.user_id, resolve_reaction=settled, publish=False)
    return result, CombatUpdate(**result)
