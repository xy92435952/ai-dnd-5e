"""Return consequences owned by a saved command, rather than a new turn.

The original effect is already applied. Only its captured arrivals and eventual
cleanup continue; neither a replay nor a child reaction executes that effect again.
"""
from copy import deepcopy
from contextlib import nullcontext

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_banishment_return_hazard_service import (
    _current_turn, _events, enemy_hazard_return_matches, event_turn,
    return_hazard_results, save_return_hazard, validate_return_choice,
)
from services.combat_banishment_return_ready_service import return_ready_results
from services.combat_command_service import remember_combat_response
from services.combat_turn_start_hazard_service import _begin_return_consequences, turn_start_wait_fields

FRAME = '_banishment_return_command'


def command_frame(combat):
    return deepcopy((combat.grid_data or {}).get(FRAME)) if combat else None


def save_command_frame(combat, frame):
    grid = deepcopy(combat.grid_data or {})
    if frame is None:
        grid.pop(FRAME, None)
    else:
        grid[FRAME] = deepcopy(frame)
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')


def track_return_child(combat, req):
    from services.combat_reaction_command_service import reaction_command_payload
    frame = command_frame(combat)
    if not frame:
        return
    rows = frame.setdefault('child_receipts', [])
    key = f'reaction:{req.pending_reaction_id}'
    if not any(row['key'] == key for row in rows):
        rows.append({'key': key, 'actor_id': str(req.character_id), 'payload': reaction_command_payload(req)})
    save_command_frame(combat, frame)


def start_return_command(combat, *, kind, actor_id, key, payload, response):
    if command_frame(combat):
        raise HTTPException(409, '请先完成上一次返场结算。')
    claim_unstarted_returns(combat)
    frame = {'id': payload.get('request_id') or key, 'kind': kind, 'actor_id': str(actor_id),
        'key': key, 'payload': deepcopy(payload), 'response': deepcopy(response),
        'turn': _current_turn(combat),
        'prior_completed_ids': [event['id'] for event in _events(combat) if event['status'] == 'complete']}
    save_command_frame(combat, frame)
    return frame


def claim_unstarted_returns(combat):
    """Recover older queued arrivals without changing the historical return fact."""
    from services.combat_banishment_return_ready_service import save_return_ready
    for event in _events(combat):
        if event['status'] == 'complete' or event_turn(event) == _current_turn(combat):
            continue
        if event.get('hazard_wait') or event.get('fall_wait') or event.get('ready_wait'):
            raise HTTPException(409, '仍有原返场选择待完成，不能替换它的父命令。')
        save_return_ready(combat, event['id'], execution_turn=_current_turn(combat))


def validate_return_command(combat, after):
    frame = command_frame(combat)
    if not frame or after.get('command_id') != frame['id'] or frame['turn'] != _current_turn(combat):
        raise HTTPException(409, '返场后果的原命令或回合已经改变，请刷新。')
    return frame


def enemy_hazard_parent_matches(combat, window):
    after = window.cast_state['continuation']['after']
    frame = command_frame(combat)
    return bool(frame and after.get('command_id') == frame['id'] and frame['turn'] == _current_turn(combat)
        and after.get('origin') == command_origin(frame)
        and enemy_hazard_return_matches(combat, window))


def command_origin(frame):
    return {key: deepcopy(frame[key]) for key in ('key', 'actor_id', 'payload')}


def require_enemy_hazard_origin(session, combat, window):
    from services.combat_command_service import combat_receipt, replay_combat_response

    frame = validate_return_command(combat, window.cast_state['continuation']['after'])
    receipt = combat_receipt(session, frame['key'])
    response = receipt.response if receipt else None
    returned = (response or {}).get('banishment_return') or {}
    prompt = (response or {}).get('reaction_prompt') or {}
    if (not response or receipt.combat_id != str(combat.id) or str(receipt.actor_character_id) != frame['actor_id']
            or returned.get('command_id') != frame['id'] or returned.get('pending_reaction_id') != window.pending_spell_id
            or prompt.get('instant_spell_id') != window.pending_spell_id or prompt.get('hazard_target_id') != window.caster_id):
        raise HTTPException(409, '原敌方返场危险所属命令回执已经改变，请刷新。')
    replay_combat_response(receipt, frame['payload'])


async def close_return_command(db, session, combat, frame):
    from services.state_revision_service import combat_revision_after_commit

    previous = frame.get('previous_returns') or {}
    root = {**turn_start_wait_fields(None), 'banishment_return': {'command_id': frame['id'],
        'hazards': deepcopy(previous.get('hazards') or []) + return_hazard_results(combat,
            exclude_ids=frame['prior_completed_ids'], current_turn_only=False),
        'ready_action_results': deepcopy(previous.get('ready_action_results') or []) + return_ready_results(combat,
            exclude_ids=frame['prior_completed_ids'], current_turn_only=False),
        'pending_reaction_id': None, 'pending_placement': False}, 'pending_return_placement': False,
        'combat': None, 'combat_over': True, 'outcome': None, 'entity_positions': deepcopy(combat.entity_positions),
        'combat_revision': combat_revision_after_commit(db, session)}
    save_command_frame(combat, None)
    await refresh_return_command_receipts(db, session, combat, frame['id'], root)
    return root


async def resume_enemy_hazard(db, *, session, combat, window, result, prompt):
    from services.combat_turn_start_hazard_service import enemy_hazard_choice_fields

    continuation = window.cast_state['continuation']
    after = continuation['after']
    frame = validate_return_command(combat, after)
    if result is not None:
        result = {**result, 'trigger': 'banishment_return'}
        save_return_hazard(db, session, combat, continuation['return_event_id'], result=result)
    if window.cast_state.get('closing_combat'):
        root = await close_return_command(db, session, combat, frame)
    else:
        root = await finish_return_command(db, session=session, combat=combat, after=after, waiting=prompt)
    choice = enemy_hazard_choice_fields(window, result, root.get('reaction_prompt'))
    for field in ('pending_movement', 'awaiting_attack', 'pending_save', 'pending_damage',
            'pending_defense', 'pending_counterspell'):
        if field in root:
            choice[field] = root[field]
    return {**root, **choice}


async def _finish_manual_end(db, session, combat, *, exit_origin):
    from models import GameLog
    from services.encounter_objectives import settle_objective
    from services.combat_rescue_service import clear_rescue_links
    from services.combat_source_maneuver_service import expire_source_maneuvers
    from services.combat_absorb_elements_service import clear_combat_absorb_elements
    encounter = await settle_objective(db, session, combat, aborted=True)
    await clear_rescue_links(db, session)
    await expire_source_maneuvers(db, session, combat, clear=True)
    await clear_combat_absorb_elements(db, session)
    from services.long_casting_clock_service import finish_combat_clock
    expiry = await finish_combat_clock(db, session, combat, exit_origin=exit_origin)
    await db.delete(combat)
    if not encounter:
        db.add(GameLog(session_id=session.id, role='system', content='⚔️ 战斗结束，队伍继续前进。', log_type='system'))
    return expiry


def refresh_actor_fields(response, actor):
    from services.combat_temporary_hp_service import build_character_target_state
    state = {'temporary_hp': 0, 'wild_shape_hp': 0, 'condition_durations': {}, 'class_resources': {},
        **build_character_target_state(actor)}
    for container in (response, response.get('dice_result'), response.get('special_action')):
        if not isinstance(container, dict):
            continue
        for field in ('actor_state', 'caster_state'):
            previous = container.get(field)
            if previous and str(previous.get('target_id') or previous.get('entity_id')) == str(actor.id):
                container[field] = {**previous, **deepcopy(state)}


async def refresh_linked_effects(db, session, combat, response):
    """Linked state patches must not restore resources spent during the return."""
    from services.combat_core_spell_service import field
    from services.combat_banishment_hooks import public_banishments
    from services.concentration_identity_service import public_class_resources
    updates = []
    def collect(value):
        if not isinstance(value, dict):
            return
        updates.extend(value.get('concentration_effect_updates') or [])
        for name in ('actor_state', 'caster_state', 'dice_result', 'special_action'):
            collect(value.get(name))
    collect(response)
    entities = {str(e['id']): e for e in (session.game_state or {}).get('enemies', []) if e.get('id')}
    public = public_banishments(combat)
    for update in updates:
        identity = str(update.get('target_id') or '')
        if identity not in entities:
            actor = await db.get(Character, identity)
            entities[identity] = actor if actor and str(actor.session_id) == str(session.id) else None
        entity = entities[identity]
        if entity is None:
            continue
        for name, empty in (('conditions', []), ('condition_durations', {})):
            if name in update:
                update[name] = deepcopy(field(entity, name, empty) or empty)
        if 'class_resources' in update:
            update['class_resources'] = public_class_resources(entity)
            if isinstance(entity, dict):
                for private in ('native_plane', 'current_plane', 'current_location_id', 'condition_sources'):
                    update['class_resources'].pop(private, None)
        if 'banishment' in update:
            update['banishment'] = deepcopy(public.get(identity))


def refresh_class_feature_return_state(combat, response, actor):
    """A return may spend reactions or injure the original feature user."""
    from services.combat_temporary_hp_service import build_character_target_state
    from services.combat_move_continuation_service import public_move_state
    from services.combat_turn_state_service import get_turn_state
    from services.concentration_identity_service import public_class_resources
    state = {'temporary_hp': 0, 'wild_shape_hp': 0, 'condition_durations': {}, **build_character_target_state(actor)}
    turn = public_move_state(get_turn_state(combat, actor.id))
    for container in (response, response.get('dice_result'), response.get('special_action')):
        if not isinstance(container, dict):
            continue
        container.update(class_resources=public_class_resources(actor), turn_state=deepcopy(turn))
        for name in ('actor_state', 'caster_state', 'target_state'):
            previous = container.get(name)
            if previous and str(previous.get('target_id') or previous.get('entity_id')) == str(actor.id):
                container[name] = {**previous, **deepcopy(state)}
    response.update(hp_current=actor.hp_current, temporary_hp=state['temporary_hp'])


async def finish_return_command(db, *, session, combat, after=None, waiting=None):
    from api.combat._shared import _build_combat_snapshot
    from services.state_revision_service import combat_revision_after_commit
    frame = validate_return_command(combat, after) if after else command_frame(combat)
    if not frame:
        raise HTTPException(409, '返场后果的原命令已失效，请刷新。')
    context = {'kind': 'banishment_command', 'command_id': frame['id']}
    prompt = waiting or await _begin_return_consequences(db, session=session, combat=combat,
        owner_id=frame['turn']['actor_id'], after=context)
    placement_pending, over, outcome = False, False, None
    followups, handed_off = {}, False
    if not prompt and frame['kind'] == 'boss_action':
        # The same cleanup loop drains arrivals created by victory ending a
        # different Banishment before deleting the battlefield.
        from services.combat_banishment_return_spell_service import finish_spell_return
        followups, prompt = await finish_spell_return(db, session=session, combat=combat, frame=frame)
        over, outcome = followups.get('combat_over', False), followups.get('outcome')
    if not prompt and frame['kind'] == 'spell':
        from services.combat_banishment_return_spell_service import finish_spell_return
        followups, prompt = await finish_spell_return(db, session=session, combat=combat, frame=frame)
        over, outcome = followups.get('combat_over', False), followups.get('outcome')
    if not prompt and frame['kind'] == 'ai_attack':
        from services.combat_banishment_return_ai_service import finish_ai_return
        followups, prompt, handed_off = await finish_ai_return(db, session=session, combat=combat, frame=frame)
        over, outcome = followups.get('combat_over', False), followups.get('outcome')
    if not prompt and frame['kind'] == 'active_attack':
        from services.combat_banishment_return_attack_service import finish_attack_return
        followups, prompt, handed_off = await finish_attack_return(db, session=session, combat=combat, frame=frame)
        over, outcome = followups.get('combat_over', False), followups.get('outcome')
    if not prompt and frame['kind'] == 'end_combat':
        from services.combat_banishment_service import finish_combat_banishments
        placed = await finish_combat_banishments(db, session=session, combat=combat)
        # A Ready spell can have started a new Banishment during the first drain.
        while any(event_turn(event) == _current_turn(combat) and event['status'] != 'complete' for event in _events(combat)):
            prompt = await _begin_return_consequences(db, session=session, combat=combat,
                owner_id=frame['turn']['actor_id'], after=context)
            if prompt:
                break
        placement_pending = not placed and not prompt
        if not prompt and not placement_pending:
            followups = await _finish_manual_end(db, session, combat, exit_origin={
                'key': frame['key'], 'combat_id': str(combat.id),
                'actor_id': frame['actor_id'], 'payload': frame['payload'],
            })
            over, outcome = True, 'ended'
    from services.combat_hazard_decision_service import hazard_wait_identity
    exclude = set(frame.get('prior_completed_ids') or [])
    aggregate = {'command_id': frame['id'],
        'hazards': return_hazard_results(combat, exclude_ids=exclude, current_turn_only=False),
        'ready_action_results': return_ready_results(combat, exclude_ids=exclude, current_turn_only=False),
        'pending_reaction_id': None if handed_off or not prompt else hazard_wait_identity(prompt),
        'pending_placement': placement_pending}
    for field in ('hazards', 'ready_action_results'):
        aggregate[field] = deepcopy((frame.get('previous_returns') or {}).get(field) or []) + aggregate[field]
    if handed_off or (not prompt and not placement_pending):
        save_command_frame(combat, None)
    else:
        frame['waiting_placement'] = placement_pending
        save_command_frame(combat, frame)
    if (frame['kind'] == 'boss_action' and frame['payload'].get('kind') == 'legendary'
            and not (over or prompt or placement_pending or handed_off)):
        from services.combat_legendary_turn_boundary_service import finish_legendary_turn_boundary
        start = await finish_legendary_turn_boundary(db, session, combat, frame['payload']['window_id'])
        followups.update(start)
        if start:
            over, outcome = start['combat_over'], start['outcome']
            prompt = start.get('reaction_prompt')
    positions = deepcopy(combat.entity_positions)
    for landed in followups.get('feather_fall_expiration_results', []):
        positions[landed['target_id']] = deepcopy(landed['position'])
    response = {**deepcopy(frame['response']), **turn_start_wait_fields(prompt), **followups,
        'banishment_return': aggregate, 'pending_return_placement': placement_pending,
        'entity_positions': positions, 'combat_over': over, 'outcome': outcome,
        'combat_revision': combat_revision_after_commit(db, session),
        'combat': None if over else await _build_combat_snapshot(db, session, combat, viewer_character_id=frame['actor_id'])}
    if placement_pending:
        response['narration'] = '专注已结束，仍有目标等待返场空格；请先腾出位置，再确认结束战斗。'
    actor = await db.get(Character, frame['actor_id'])
    if actor:
        refresh_actor_fields(response, actor)
        if frame['kind'] == 'class_feature':
            refresh_class_feature_return_state(combat, response, actor)
    if frame['kind'] == 'condition':
        from services.combat_condition_command_service import refresh_condition_return_state
        await refresh_condition_return_state(db, session, response)
    if frame['kind'] in {'spell', 'ray_spell', 'acid_spell', 'missile_spell', 'single_spell', 'area_spell', 'ai_spell'}:
        from services.combat_banishment_return_spell_service import refresh_spell_return_state
        response['action'] = 'reaction_prompt' if prompt else 'spell'
        await refresh_spell_return_state(db, session, combat, response, frame['actor_id'])
    if frame['kind'] in {'active_attack', 'ai_attack'}:
        if (frame.get('attack_aftermath') or {}).get('pushing'):
            response['pending_movement'] = True
        from services.combat_banishment_return_attack_service import refresh_attack_return_state
        await refresh_attack_return_state(db, session, combat, response, frame['actor_id'])
    await refresh_linked_effects(db, session, combat, response)
    if frame['kind'] == 'boss_action':
        from services.combat_banishment_return_boss_service import refresh_boss_return_state
        await refresh_boss_return_state(db, session, response)
    if frame['kind'] == 'ordinary_move':
        response['pending_movement'] = bool(prompt)
        response['movement'] = {**(response.get('movement') or {}), 'pending': bool(prompt)}
        from schemas.combat_responses import MoveResult
        response = MoveResult.model_validate(response).model_dump(mode='json')
    if frame['kind'] == 'reaction_move':
        response.update(pending_movement=bool(prompt), reaction_resolved=not prompt)
        if response.get('reaction_effect'):
            response['reaction_effect'].update(pending_movement=bool(prompt), reaction_prompt=deepcopy(prompt))
            response['dice_result']['movement'] = deepcopy(response['reaction_effect'])
        if 'ai_turn_resumable' in response:
            response['ai_turn_resumable'] = not prompt
        from schemas.combat_responses import CombatActionResult
        response = CombatActionResult.model_validate(response).model_dump(mode='json')
    remember_combat_response(session, key=frame['key'], combat_id=str(combat.id), actor_id=frame['actor_id'],
        payload=frame['payload'], response=response)
    if frame['kind'] == 'active_attack' and handed_off:
        from services.combat_pushing_hazard_service import bind_enemy_push_origin, is_enemy_push_prompt
        if is_enemy_push_prompt(prompt):
            bind_enemy_push_origin(session, combat, prompt)
    if frame['kind'] in {'spell', 'ray_spell', 'acid_spell', 'missile_spell', 'single_spell', 'area_spell'}:
        from services.combat_banishment_return_spell_service import sync_spell_return_receipts
        await sync_spell_return_receipts(db, session, combat, frame, response)
    if frame.get('ai_push'):
        from services.combat_banishment_return_push_service import sync_ai_push_return, pushing_return_fields
        response.update(pushing_return_fields(response))
        await sync_ai_push_return(db, session, combat, frame, response)
    from services.combat_banishment_return_nested_push_service import sync_push_nested_receipts
    await sync_push_nested_receipts(db, session, combat, frame, response)
    await refresh_return_command_receipts(db, session, combat, frame['id'], response)
    if frame['kind'] == 'ai_spell' and not prompt:
        from services.combat_banishment_return_ai_spell_service import resume_ai_spell_after_return
        from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            return await resume_ai_spell_after_return(db, session, combat, frame)
    if frame['kind'] in {'ray_spell', 'acid_spell', 'missile_spell', 'single_spell', 'area_spell'} and not prompt:
        from services.combat_banishment_return_ray_service import resume_ray_after_return
        from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
        with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
            return await resume_ray_after_return(db, session, combat, frame)
    if frame['kind'] == 'ordinary_move':
        from services.combat_banishment_return_move_service import link_move_return_receipts, resume_move_after_return
        await link_move_return_receipts(db, session, combat, frame, response)
        if not prompt:
            from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
            # Resumed route segments must not commit before this return choice's
            # final receipt. An existing parent batch remains the transaction owner.
            with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
                return await resume_move_after_return(db, session, combat, frame, response)
    if frame['kind'] == 'reaction_move':
        from services.combat_banishment_return_reaction_move_service import sync_reaction_return, resume_reaction_move_after_return
        await sync_reaction_return(db, session, combat, frame['movement_frame'], response, receipts=frame.get('movement_receipts', []))
        if not prompt:
            from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
            with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
                return await resume_reaction_move_after_return(db, session, combat, frame, response)
    return response


async def refresh_return_command_receipts(db, session, combat, command_id, response):
    from services.gameplay_domain import read_gameplay_state, write_gameplay_state
    from services.combat_move_continuation_service import public_move_state
    from services.combat_turn_state_service import get_turn_state
    from services.concentration_identity_service import public_class_resources
    state = read_gameplay_state(session)
    fields = ('banishment_return', 'pending_return_placement', 'pending_save', 'pending_movement',
        'awaiting_attack', 'reaction_prompt', 'player_can_react', 'combat_over', 'outcome',
        'combat_revision', 'combat', 'entity_positions')
    changed = False
    for record in state.adjudication.combat_commands.values():
        previous = record.response
        if not previous or (previous.get('banishment_return') or {}).get('command_id') != command_id:
            continue
        old_prompt = previous.get('reaction_prompt') or {}
        old_wait = turn_start_wait_fields(old_prompt)
        was_counter = old_wait.get('pending_counterspell') or previous.get('pending_counterspell') is True
        previous.update({key: deepcopy(response.get(key)) for key in fields})
        if 'pending_after_damage' in previous or old_wait.get('pending_after_damage') or response.get('pending_after_damage'):
            previous['pending_after_damage'] = bool(response.get('pending_after_damage'))
        if previous.get('return_boss'):
            from services.combat_banishment_return_boss_service import boss_return_fields, refresh_boss_return_state
            previous.update(boss_return_fields(response))
            await refresh_boss_return_state(db, session, previous)
        if previous.get('return_spell'):
            from services.combat_banishment_return_spell_service import refresh_spell_return_state
            for key in ('pending_defense', 'pending_concentration', 'pending_after_damage'):
                previous[key] = bool(response.get(key))
            if previous.get('action') == 'reaction_prompt':
                previous['action'] = 'reaction_prompt' if response.get('reaction_prompt') else 'spell'
            await refresh_spell_return_state(db, session, combat, previous, str(record.actor_character_id))
        if previous.get('return_movement') and 'movement_result' in previous:
            previous['movement_result'] = deepcopy(response.get('movement_result') or response)
        if previous.get('return_reaction_movement') and 'reaction_movement_result' in previous:
            from services.combat_banishment_return_reaction_move_service import reaction_return_fields
            previous.update(reaction_return_fields(response))
        if previous.get('ai_return'):
            from services.combat_banishment_return_ai_service import ai_return_fields
            previous.update(ai_return_fields(response))
            from services.combat_banishment_return_attack_service import refresh_attack_return_state
            await refresh_attack_return_state(db, session, combat, previous, str(record.actor_character_id))
        if previous.get('return_attack'):
            from services.combat_banishment_return_push_service import pushing_return_fields
            previous.update(pushing_return_fields(response))
            if (previous.get('dice_result') or {}).get('maneuver_effect') and pushing_return_fields(response):
                previous['dice_result']['maneuver_effect'] = deepcopy(response['maneuver_effect'])
            from services.combat_banishment_return_attack_service import refresh_attack_return_state
            await refresh_attack_return_state(db, session, combat, previous, str(record.actor_character_id))
            if 'can_smite' in previous:
                previous['can_smite'] = response.get('can_smite', False)
        actor = await db.get(Character, str(record.actor_character_id))
        if actor:
            refresh_actor_fields(previous, actor)
            if previous.get('action') == 'class_feature':
                refresh_class_feature_return_state(combat, previous, actor)
            if 'class_resources' in previous:
                previous['class_resources'] = public_class_resources(actor)
            if 'turn_state' in previous:
                previous['turn_state'] = public_move_state(get_turn_state(combat, actor.id))
        if previous.get('action') in {'condition_add', 'condition_remove'}:
            from services.combat_condition_command_service import refresh_condition_return_state
            await refresh_condition_return_state(db, session, previous)
        prompt = previous.get('reaction_prompt') or {}
        wait = turn_start_wait_fields(prompt)
        ai_counter = bool(previous.get('ai_return') and response.get('ai_return')
            and response.get('pending_after_damage') and response.get('pending_counterspell')
            and prompt.get('instant_spell_id'))
        counter = bool(wait.get('pending_counterspell') or ai_counter)
        if old_wait['pending_damage'] or wait['pending_damage'] or was_counter or ai_counter:
            previous.update(pending_damage=wait['pending_damage'],
                pending_defense=wait['pending_defense'] or (ai_counter and bool(response.get('pending_defense'))))
        if was_counter or counter:
            previous['pending_counterspell'] = counter
        await refresh_linked_effects(db, session, combat, previous)
        record.response = deepcopy(previous)
        changed = True
    if changed:
        write_gameplay_state(session, state)


async def resume_return_command_hazard(db, *, session, combat, character, req, continuation, save):
    from services.combat_hazard_absence_service import hazard_position_matches, clear_absent_hazard_position
    from services.combat_hazard_concentration_service import apply_hazard_with_concentration, refresh_hazard_receipts
    from services.combat_hazard_decision_service import hazard_choice_response
    from services.combat_hazard_service import hazard_result_to_log_text
    from services.combat_reaction_command_service import reaction_command_payload
    from services.state_revision_service import commit_revisioned
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    frame = validate_return_command(combat, continuation['after'])
    validate_return_choice(combat, character, req, continuation)
    if not hazard_position_matches(combat, character, continuation):
        raise HTTPException(409, '返场危险的位置已经改变，请刷新。')
    clear_absent_hazard_position(combat, character, session=session)
    paid_identity = continuation.get('hazard_absorption_paid')
    result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
        character=character, continuation=continuation, save=save, req=req)
    save_return_hazard(db, session, combat, continuation['return_event_id'], result=result, prompt=prompt,
        return_fall=bool(continuation.get('return_fall')))
    track_return_child(combat, req)
    root = await finish_return_command(db, session=session, combat=combat, after=continuation['after'], waiting=prompt)
    narration = hazard_result_to_log_text(result)
    response = {**hazard_choice_response(character, req, result, save, narration,
        prompt=root['reaction_prompt'], concentration=bool(continuation.get('completed_hazard')),
        control_damage='hazard_control_checkpoint' in continuation),
        **{key: deepcopy(root[key]) for key in ('banishment_return', 'pending_return_placement',
            'combat', 'combat_revision', 'combat_over', 'outcome', 'entity_positions')},
        **turn_start_wait_fields(root['reaction_prompt'])}
    if prompt is None and root['reaction_prompt']:
        # This injury has finished. A later return/Ready prompt is not another
        # concentration choice for the damage described in this receipt.
        response['narration'] = narration
    if paid_identity:
        response.setdefault('pending_counterspell', False)
    from services.combat_banishment_return_attack_service import return_attack_fields
    response.update(return_attack_fields(root))
    await refresh_return_command_receipts(db, session, combat, frame['id'], response)
    refresh_hazard_receipts(session, combat, continuation, response)
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    await commit_revisioned(db, session, session_changed=root['combat_over'], combat_changed=True)
    if root['combat_over']:
        from api.combat._shared import _release_turn_advance_lock
        _release_turn_advance_lock(str(session.id))
    await _broadcast_combat(session, None if root['combat_over'] else combat,
        CombatUpdate(action='saving_throw', actor_id=str(character.id), narration=narration,
            target_state=response['target_state'], dice_result=response['dice_result'],
            reaction_prompt=root['reaction_prompt'], pending_save=response['pending_save'],
            pending_after_damage=response.get('pending_after_damage'),
            banishment_return=root['banishment_return'], combat_over=root['combat_over'], outcome=root['outcome'],
            **({name: root.get(name) for name in ('return_boss', 'awaiting_attack', 'awaiting_reaction',
                'legendary_action', 'lair_action')} if root.get('return_boss') else {})), db=db)
    return response
