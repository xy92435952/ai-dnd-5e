"""Resume Ready movement from its deepest child back to the original command."""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response, without_closed_move_spell_prompt,
)
from services.combat_movement_frame_service import movement_frame, save_movement_frame, take_movement_frame
from services.combat_move_continuation_service import public_move_state
from services.combat_movement_actor_service import load_movement_actor, movement_actor_state
from services.combat_turn_state_service import get_turn_state


async def parent_frames(db, session, combat, owner_id, frame):
    """Resolve exact parent depths; one creature can own several frames."""
    from services.combat_death_save_service import turn_token
    chain = [(owner_id, frame)]
    while frame.get('source', {}).get('kind') in {'ready', 'movement_hit'}:
        source = frame['source']
        owner_id = source['parent_owner_id']
        depth = source['parent_depth']
        if depth >= frame.get('depth', 0):
            raise HTTPException(409, '准备移动的父行动记录无效，请刷新。')
        frame = movement_frame(combat, owner_id, depth)
        if not frame:
            raise HTTPException(409, '准备移动的父行动记录已经失效，请刷新。')
        chain.append((owner_id, frame))
    for identity, saved in chain:
        from services.combat_banishment_service import is_banished
        live = (combat.entity_positions or {}).get(identity)
        absent = live is None and is_banished(await load_movement_actor(db, session, identity))
        if saved['turn_token'] != turn_token(combat) or (saved.get('kind') != 'banishment_return'
                and saved['origin'] != live and not absent):
            raise HTTPException(409, '准备移动的父行动位置或回合已经改变，请刷新。')
    return chain


def paused_normal_move(session, combat, owner_id, frame, prompt):
    from api.combat.schemas import MoveRequest
    from api.combat.movement import _build_movement_payload
    from services.combat_movement_rules_service import StandUpResult
    from services.combat_move_route_service import _merge
    req = MoveRequest(**frame['request'])
    state = get_turn_state(combat, owner_id)
    position = deepcopy(combat.entity_positions.get(owner_id) or frame['origin'])
    entered = frame['phase'] in {'ready', 'hazard'}
    movement = _build_movement_payload(entity_id=owner_id, entity_name='',
        start=frame['movement_start'], destination=position,
        moved_distance=frame['moved_distance'] if entered else 0,
        movement_cost=frame['movement_cost'] if entered else 0,
        movement_cost_breakdown=frame['movement_cost_breakdown'] if entered else {},
        movement_stop=None, stand_result=StandUpResult(turn_state=state, conditions=[],
            stood_up=frame['stand']['stood_up'], movement_cost=frame['stand']['movement_cost']),
        turn_state=state, grapple_drag=frame['grapple_drag'])
    receipt = combat_receipt(session, f'move:{req.request_id}') if req.request_id else None
    result = deepcopy(receipt.response) if receipt else {}
    result.update(entity_id=owner_id, **position, positions=deepcopy(combat.entity_positions),
        entity_positions=deepcopy(combat.entity_positions), pending_movement=True,
        pending_save=prompt.get('trigger') in {'failed_saving_throw', 'spell_save', 'reaction_saving_throw'},
        reaction_prompt=prompt, turn_state=public_move_state(state),
        movement_used=state['movement_used'], movement_max=state['movement_max'],
        movement={**movement, 'pending': True}, combat_over=False, outcome=None, hazard_result=None, hazard_results=[],
        grapple_drag=deepcopy(frame['grapple_drag']) if entered else None,
        opportunity_attacks=[{'attacker': entry['attacker'], 'target': entry['target'], **entry['result']}
            for entry in frame['opportunities']], ready_action_results=deepcopy(frame['ready_actions']))
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    control_wait = is_hazard_control_prompt(prompt)
    if control_wait or 'pending_after_damage' in result:
        result['pending_after_damage'] = control_wait
    if control_wait:
        result['pending_save'] = True
    return _merge(result, frame['route'], req) if frame.get('route') else result


async def advance_movement_chain(db, *, session, combat, owner_id, frame, waiting, user_id):
    from api.combat.movement import _execute_combat_move
    from api.combat.schemas import MoveRequest
    from services.combat_reaction_movement_service import execute_reaction_movement
    from services.combat_ready_movement_service import finish_character_ready_move
    from services.combat_confusion_opportunity_service import KIND as CONFUSION_OPPORTUNITY

    while True:
        if frame.get('kind') == CONFUSION_OPPORTUNITY:
            return owner_id, frame, {'reaction_prompt': waiting}
        actor = await load_movement_actor(db, session, owner_id)
        if frame.get('kind') == 'shove':
            from services.combat_shove_ready_service import publish_shove_ready_result, resume_shove_ready
            if waiting:
                result = await publish_shove_ready_result(db, session, combat, owner_id, frame, waiting)
            else:
                result, _ = await resume_shove_ready(db, session, combat, owner_id, frame)
            return owner_id, frame, result
        if frame.get('kind') == 'area_push':
            from services.combat_area_push_continuation_service import advance_area_push_frame
            result = await advance_area_push_frame(db, session, combat, owner_id, frame, waiting)
            return owner_id, frame, result
        if frame.get('kind') == 'pushing':
            from services.combat_pushing_move_continuation_service import advance_pushing_frame
            movement = await advance_pushing_frame(db, session, combat, owner_id, frame, waiting)
            if frame['source'].get('kind') == 'movement_hit':
                from services.combat_movement_pushing_service import attach_push_result, sync_push_parent_positions
                attach_push_result(combat, frame['pending'], movement)
                sync_push_parent_positions(combat, frame['pending'])
                source = frame['source']
                parent = movement_frame(combat, source['parent_owner_id'], source['parent_depth'])
                child = movement_frame(combat, owner_id, frame['depth'])
                waiting = child.get('prompt') if child else None
                owner_id, frame = source['parent_owner_id'], parent
                continue
            return owner_id, frame, movement
        if frame.get('kind') == 'banishment_return':
            from services.combat_banishment_return_ready_service import advance_return_ready
            result = await advance_return_ready(db, session, combat, owner_id, frame, waiting)
            return owner_id, frame, result
        if frame.get('kind') != 'reaction':
            if (waiting or {}).get('trigger') == 'return_checkpoint':
                from services.combat_banishment_return_move_service import begin_move_return
                movement = paused_normal_move(session, combat, owner_id, frame, waiting)
                return owner_id, frame, await begin_move_return(db, session, combat, owner_id, frame, movement)
            if waiting:
                movement = paused_normal_move(session, combat, owner_id, frame, waiting)
            else:
                take_movement_frame(combat, owner_id, frame.get('depth', 0))
                movement = await _execute_combat_move(str(session.id), MoveRequest(**frame['request']),
                    db, user_id, continuation=frame)
            return owner_id, frame, movement
        if actor is None:
            raise HTTPException(409, '原反应移动的角色已经失效，请刷新。')
        if waiting:
            movement = {**deepcopy(frame['result']), 'pending_movement': True, 'reaction_prompt': waiting,
                'ready_action_results': deepcopy(frame['ready_actions']),
                'opportunity_results': deepcopy(frame['opportunities']),
                'actor_state': {**movement_actor_state(actor),
                    'position': deepcopy(combat.entity_positions.get(owner_id))}}
        else:
            take_movement_frame(combat, owner_id, frame.get('depth', 0))
            movement = await execute_reaction_movement(db, session=session, combat=combat, actor=actor,
                path=frame['plan']['path'], protected_target_id=frame['protected_target_id'], continuation=frame)
        source = frame['source']
        if source.get('kind') == 'movement_hit':
            from api.combat.schemas import ReactionRequest
            from services.combat_maneuvering_service import finish_maneuver_movement
            await finish_maneuver_movement(db, session=session, combat=combat, character=actor,
                req=ReactionRequest(**source['request']), prompt=source['prompt'], movement=movement)
            waiting = movement.get('reaction_prompt') if movement.get('pending_movement') else None
            owner_id = source['parent_owner_id']
            frame = movement_frame(combat, owner_id, source['parent_depth'])
            continue
        if source.get('kind') != 'ready':
            return owner_id, frame, movement
        result = finish_character_ready_move(db, session=session, combat=combat, actor=actor,
            source=source, movement=movement)
        parent_id = source['parent_owner_id']
        parent = movement_frame(combat, parent_id, source['parent_depth'])
        entries = (parent or {}).get('ready_actions') or []
        if not entries or entries[-1].get('actor_id') != owner_id or entries[-1].get('action_type') != 'move':
            raise HTTPException(409, '准备移动与原行动不匹配，请刷新。')
        entries[-1] = result
        # Only the authorized child may advance its parent's own position.
        # The original trigger/route remains intact so it stops as displaced.
        position = (combat.entity_positions or {}).get(parent_id)
        if position is None:
            from services.combat_banishment_service import is_banished
            parent_actor = await load_movement_actor(db, session, parent_id)
            if not parent_actor or not is_banished(parent_actor):
                raise HTTPException(409, '原移动角色的位置已经改变，请刷新。')
            parent['banished_during_ready'] = True
        else:
            parent['origin'] = deepcopy(position)
        save_movement_frame(combat, parent_id, parent)
        waiting = movement.get('reaction_prompt') if movement.get('pending_movement') else None
        owner_id, frame = parent_id, parent


async def finish_normal_root(db, *, session, combat, owner_id, frame, movement):
    from api.combat.schemas import MoveRequest
    from api.combat._shared import _build_combat_snapshot
    from schemas.combat_responses import MoveResult
    from services.combat_ai_move_continuation_service import record_ai_move_result, remember_ai_move_fall_progress
    from services.character_control_service import is_ai_controlled
    from services.combat_evasive_service import move_command_payload
    from services.state_revision_service import combat_revision_after_commit
    req = MoveRequest(**frame['request'])
    mover = await db.get(Character, owner_id)
    record_ai_move_result(combat, owner_id, req, movement,
        continue_attack=bool((mover and is_ai_controlled(session, mover)) or (not mover and any(
            str(enemy.get('id')) == owner_id for enemy in (session.game_state or {}).get('enemies', [])))))
    snapshot = None if movement.get('combat_over') else await _build_combat_snapshot(
        db, session, combat, viewer_character_id=owner_id)
    movement.update(combat_revision=combat_revision_after_commit(db, session), combat=snapshot)
    movement = MoveResult.model_validate(movement).model_dump(mode='json')
    if req.request_id:
        remember_combat_response(session, key=f'move:{req.request_id}', combat_id=str(combat.id),
            actor_id=owner_id, payload=move_command_payload(req), response=movement)
        ai_turn_resumable = await remember_ai_move_fall_progress(db, session, combat, owner_id, req, movement)
        if ai_turn_resumable is not None:
            return {**movement, 'ai_turn_resumable': ai_turn_resumable}
    return movement


READY_MOVE_ENDED = '战斗已结束，保留已完成的准备移动。'


def _closed_ready_move_entry(entry, owner, target):
    if (entry.get('actor_id') != owner or entry.get('action_type') != 'move'
            or entry.get('target_id') != target or not entry.get('pending_movement')):
        return entry
    return {**entry, 'pending_movement': False, 'reaction_prompt': None,
        'movement_stop': {'reason': 'combat_ended', 'to': entry.get('to')}}


def closed_ready_move_state(state, owner, target):
    resolved = (state or {}).get('ready_action_resolved')
    if not resolved:
        return state
    closed = _closed_ready_move_entry(resolved, owner, target)
    return {**state, 'ready_action_resolved': closed} if closed is not resolved else state


def close_ready_move_progress(combat, owner, target, entries):
    from services.combat_turn_state_service import save_turn_state

    state = get_turn_state(combat, owner)
    closed_state = closed_ready_move_state(state, owner, target)
    if closed_state is not state:
        save_turn_state(combat, owner, closed_state)
    results = []
    for entry in entries:
        closed = _closed_ready_move_entry(entry, owner, target)
        if closed is not entry:
            closed['narration'] = READY_MOVE_ENDED
            if 'turn_state' in closed:
                closed['turn_state'] = closed_ready_move_state(closed['turn_state'], owner, target)
        results.append(closed)
    return results


def _closed_ready_fall_move(previous, end, point):
    stop = {'reason': 'combat_ended', 'to': point}
    movement = {**previous, **end, 'movement_stop': stop, 'narration': READY_MOVE_ENDED}
    for key in ('movement', 'dice_result', 'special_action'):
        detail = movement.get(key) or {}
        if detail.get('type') == 'movement' and detail.get('pending'):
            movement[key] = {**detail, 'pending': False, 'movement_stop': stop}
    return without_closed_move_spell_prompt(movement)


async def close_paid_ready_fall_movement(db, session, combat, window, owner, child, response):
    from api.combat.schemas import MoveRequest
    from services.combat_ai_move_continuation_service import remember_ai_move_fall_progress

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
    if (not root_receipt or not root_receipt.response or root_receipt.combat_id != window.combat_id
            or root_receipt.actor_character_id != root['actor_id']
            or root_receipt.fingerprint != combat_command_fingerprint(root['payload'])):
        return {**response, **end}

    target = child['source']['summary']['target_id']
    narration = READY_MOVE_ENDED

    movement = _closed_ready_fall_move(root_receipt.response, end, parent['origin'])
    if 'turn_state' in movement:
        movement['turn_state'] = closed_ready_move_state(movement['turn_state'], owner, target)
    movement['ready_action_results'] = close_ready_move_progress(
        combat, owner, target, movement.get('ready_action_results') or [])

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
                updated['turn_state'] = closed_ready_move_state(updated['turn_state'], owner, target)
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


def _force_ready_terminal_area(combat, frame, root_owner, results):
    from services.combat_area_spell_service import area_results, summarize_area_application
    from services.combat_turn_state_service import save_turn_state

    pending = frame['pending']
    rows = area_results(pending)
    for row in rows:
        if row['target_id'] == root_owner:
            movement = row['forced_movement']
            movement.update(pending_movement=False, blocked_by='combat_ended', reaction_prompt=None,
                ready_action_results=results)
    summary = summarize_area_application(pending, rows, mechanical_summary=READY_MOVE_ENDED)
    detail = summary.dice_detail
    dice = {'dice': detail, 'total': summary.result_damage, 'damage': summary.result_damage,
        'aoe': rows, 'target_results': rows, 'target_state': summary.target_state,
        'save_result': (summary.target_state or {}).get('save')}
    caster = frame['source']['caster_id']
    state = get_turn_state(combat, caster)
    state.pop('pending_spell_hit', None)
    state.pop('pending_spell', None)
    save_turn_state(combat, caster, state)
    return {'target_results': rows, 'aoe_results': rows, 'damage': summary.result_damage,
        'dice_detail': detail, 'dice_result': dice, 'log_dice_result': dice,
        'turn_state': public_move_state(state)}


def ready_fall_receipt(session, combat_id, origin):
    row = combat_receipt(session, origin['key'])
    if (row and row.response is not None and row.combat_id == combat_id
            and row.actor_character_id == str(origin['actor_id'])
            and row.fingerprint == combat_command_fingerprint(origin['payload'])):
        return row
    return None


def require_direct_area_ready_origin(session, combat, frame):
    from services.combat_area_spell_continuation_service import require_area_ready_confirmed_receipts

    pending, saved = frame['pending'], frame['cast_state']['origin']
    caster = frame['source']['caster_id']
    key = f"spell-confirm:{pending['pending_spell_id']}"
    if (saved.get('source') != 'spell_confirm' or saved.get('receipt_key') != key
            or (saved.get('payload') or {}).get('pending_spell_id') != pending['pending_spell_id']):
        raise HTTPException(409, '准备移动的原区域施法请求已改变，请刷新。')
    require_area_ready_confirmed_receipts(session, combat, caster, pending, saved)
    origin = {'key': key, 'actor_id': caster, 'payload': saved['payload']}
    receipt = ready_fall_receipt(session, str(combat.id), origin)
    if not receipt or not receipt.response.get('pending_movement'):
        raise HTTPException(409, '准备移动的原区域施法回执已改变，请刷新。')
    return origin, receipt


def _finish_ready_push_state(combat, actor_id, attack):
    from services.combat_active_aftermath_service import FRAME, public_state
    from services.combat_turn_state_service import save_turn_state

    state = get_turn_state(combat, actor_id)
    state.pop(FRAME, None)
    if (state.get('pending_attack') or {}).get('pending_attack_id') == attack:
        state.pop('pending_attack')
    save_turn_state(combat, actor_id, state)
    return public_state(combat, actor_id)


def _project_closed_push(result):
    from services.combat_ai_aftermath_service import synchronize_maneuver_effect

    copied = deepcopy(result)
    effect = copied['maneuver_effect']
    for field in ('dice_result', 'special_action'):
        if (copied.get(field) or {}).get('maneuver_effect'):
            copied[field]['maneuver_effect'] = deepcopy(effect)
    synchronize_maneuver_effect(copied, include_attack_result=True)
    return copied


async def close_forced_ready_fall(db, session, combat, window, chain, response):
    """Close a paid Ready fall without executing the suspended displacement."""
    owner, child = chain[0]
    root_owner, frame = chain[-1]
    area = frame['kind'] == 'area_push'
    pushing = frame['kind'] == 'pushing'
    if area:
        from services.combat_area_push_continuation_service import require_area_push_parent

        await require_area_push_parent(db, session, combat, root_owner, frame)
        root, original = require_direct_area_ready_origin(session, combat, frame)
        choices = frame['pending']['area_sequence'].get('reactions', [])
    elif pushing:
        from services.combat_pushing_move_continuation_service import pushing_parent_context

        _, _, source, aftermath, pending, original, _ = await pushing_parent_context(
            db, session, combat, root_owner, frame)
        attack = pending['pending_attack_id']
        root = {'key': f'damage:{attack}', 'actor_id': source['owner_id'], 'payload': {'pending_attack_id': attack}}
        choices = aftermath['receipts']
        ai = (pending.get('attack_origin') or {}).get('kind') == 'ai_attack'
        if ai:
            from services.combat_ai_maneuver_turn_service import require_paid_push_result

            require_paid_push_result(session, combat, root['actor_id'], attack)
    else:
        from services.combat_shove_ready_service import shove_ready_origin

        root = shove_ready_origin(session, combat, frame)
        original = ready_fall_receipt(session, window.combat_id, root)
        choices = ()
    if not original or not original.response.get('pending_movement'):
        return response

    target = child['source']['summary']['target_id']
    # Clear the exact movement frames first so the terminal public turn states
    # cannot carry a saved continuation back into a finished receipt.
    origins = [*choices]
    for actor, saved in chain:
        take_movement_frame(combat, actor, saved.get('depth', 0))
        for field in ('child_receipts', 'protection_receipts', 'bound_parent_receipts'):
            origins.extend(saved.get(field, []))

    results = close_ready_move_progress(combat, owner, target, frame['ready_actions'])
    end = {**dict.fromkeys(('pending_movement', 'pending_damage', 'pending_defense', 'pending_counterspell',
        'pending_save', 'pending_concentration', 'pending_after_damage', 'awaiting_attack', 'player_can_react'), False),
        'reaction_prompt': None, 'combat': None, 'combat_over': True, 'cancelled': True,
        'combat_revision': response['combat_revision'], 'entity_positions': response['entity_positions']}
    if area:
        resolved = _force_ready_terminal_area(combat, frame, root_owner, results)
        root_response = {**original.response, **end, **resolved, 'action': 'spell', 'narration': READY_MOVE_ENDED}
        child_fields = {key: value for key, value in resolved.items() if key != 'turn_state'}
    elif pushing:
        end.update(pending_pushing=False, pending_retaliation=False, can_smite=False)
        if ai:
            end.update(ai_turn_resumable=False, ai_turn_continues=False)
        child_fields = {'maneuver_effect': {**original.response['maneuver_effect'],
            'pending_movement': False, 'reaction_prompt': None, 'blocked_by': 'combat_ended',
            'ready_action_results': results, 'narration': READY_MOVE_ENDED}}
        previous_narration = original.response['maneuver_effect'].get('narration')
        narration = original.response.get('narration') or ''
        if previous_narration:
            narration = narration.removesuffix(' ' + previous_narration)
        narration = f'{narration} {READY_MOVE_ENDED}'.strip()
        source_state = _finish_ready_push_state(combat, root['actor_id'], attack)
        root_response = _project_closed_push({**original.response, **end, **child_fields,
            'turn_state': source_state, 'narration': narration})
    else:
        root_response = {**original.response, **end, 'ready_action_results': results,
            'turn_state': closed_ready_move_state(original.response.get('turn_state'), owner, target)}
        child_fields = {'shove_result': root_response, 'ready_action_results': results}
    remember_combat_response(session, combat_id=window.combat_id, response=root_response,
        follow_spell_receipt=original.follow_spell_receipt, **root)
    if pushing and ai:
        from services.combat_ai_maneuver_turn_service import sync_pushing_turn
        from services.combat_turn_state_service import save_turn_state

        sync_pushing_turn(session, combat, pending, root_response, closed=True)
        state = get_turn_state(combat, root['actor_id'])
        if (state.get('ai_attack_continuation') or {}).get('ai_aftermath_id') == attack:
            state.pop('ai_attack_continuation')
            save_turn_state(combat, root['actor_id'], state)
    shared = {**end, **child_fields}
    for key, origin in {item['key']: item for item in origins if item.get('key')}.items():
        if key == window.cast_state['origin']['receipt_key']:
            continue
        previous = ready_fall_receipt(session, window.combat_id, origin)
        if previous is None:
            continue
        updated = {**previous.response, **shared}
        if pushing:
            updated = _project_closed_push(updated)
        for field in ('turn_state', 'caster_turn_state'):
            if field in updated:
                updated[field] = closed_ready_move_state(updated[field], owner, target)
        if updated.get('reaction_type') == 'ready_move':
            updated['reaction_resolved'] = True
            updated['narration'] = READY_MOVE_ENDED
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=origin['actor_id'],
            payload=origin['payload'], response=updated, follow_spell_receipt=previous.follow_spell_receipt)
    terminal = {**response, **shared}
    return _project_closed_push(terminal) if pushing else terminal
