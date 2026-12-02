"""Keep a settled active attack open until its saves and damage reactions finish."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_concentration_absence_service import cancelled_damage_concentration, finish_saved_damage_concentration
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload, project_pending_reactions
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned, combat_revision_after_commit

FRAME = 'pending_active_aftermath'


def concentration_prompts(combat, owner_id, attack_id):
    prompts = []
    for state in (combat.turn_states or {}).values():
        prompt = state.get('pending_indomitable') or {}
        saved = prompt.get('continuation') or {}
        if (saved.get('source') == 'active_attack' and saved.get('owner_id') == str(owner_id)
                and saved.get('pending_attack_id') == attack_id):
            prompts.append(prompt)
    return prompts


def public_state(combat, actor_id):
    from services.combat_move_continuation_service import public_move_state
    return public_move_state(get_turn_state(combat, actor_id))


def live_target_state(character):
    if isinstance(character, dict):
        from api.combat.legendary_actions import _enemy_target_state
        return _enemy_target_state(character)
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    # These are replacement snapshots merged into older receipts. Explicit
    # zero/empty values clear a buffer or effect consumed by a later reaction.
    return {**build_character_target_state(character),
        'temporary_hp': get_temporary_hp(character), 'wild_shape_hp': get_wild_shape_hp(character),
        'condition_durations': dict(character.condition_durations or {}),
        'class_resources': dict(character.class_resources or {})}


async def aftermath_prompts(db, combat, owner_id, attack_id):
    from services.combat_active_after_damage_service import active_after_prompts
    from services.combat_pushing_move_continuation_service import pushing_prompts
    prompts = concentration_prompts(combat, owner_id, attack_id) + pushing_prompts(combat, owner_id, attack_id)
    from services.combat_control_damage_choice_service import KEYS as CONTROL_SAVE_KEYS
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    for state in (combat.turn_states or {}).values():
        for key in CONTROL_SAVE_KEYS.values():
            prompt = state.get(key) or {}
            saved = prompt.get('continuation') or {}
            if is_hazard_control_prompt(prompt):
                hazard = saved['hazard_parent']
                if (hazard.get('source') == 'pushing' and hazard.get('movement_depth') is None
                        and hazard.get('owner_id') == str(owner_id) and hazard.get('pending_attack_id') == attack_id):
                    prompts.append({**prompt, 'pending_pushing': True})
            elif (key == CONTROL_SAVE_KEYS['indomitable'] and saved.get('source') == 'pushing'
                    and saved.get('owner_id') == str(owner_id) and saved.get('pending_attack_id') == attack_id):
                prompts.append(prompt)
    counter_windows = None
    for actor_id, state in (await project_pending_reactions(db, combat)).items():
        for key in ('pending_attack_reaction', 'pending_spell_reaction'):
            pending = state.get(key) or {}
            if pending.get('active_aftermath_owner_id') == str(owner_id) and pending.get('pending_attack_id') == attack_id:
                prompts.append(pending)
            if key == 'pending_attack_reaction' and pending.get('trigger') == 'hazard_absorb':
                saved = get_turn_state(combat, actor_id).get(key) or {}
                hazard = (saved.get('hazard_absorb') or {}).get('continuation') or {}
                if (hazard.get('source') == 'pushing' and hazard.get('movement_depth') is None
                        and hazard.get('owner_id') == str(owner_id) and hazard.get('pending_attack_id') == attack_id):
                    prompts.append({**pending, 'pending_pushing': True})
            if (key == 'pending_spell_reaction' and pending.get('hazard_absorb_counterspell')
                    and not pending.get('enemy_hazard_absorb_counterspell')):
                if counter_windows is None:
                    from models import Session
                    from services.instant_counterspell_service import windows
                    counter_windows = windows(await db.get(Session, combat.session_id))
                window = counter_windows.get(pending.get('instant_spell_id'))
                if window:
                    hazard = window.pending_snapshot['hazard_absorb']['continuation']
                    if (hazard.get('source') == 'pushing' and hazard.get('movement_depth') is None
                            and hazard.get('owner_id') == str(owner_id) and hazard.get('pending_attack_id') == attack_id):
                        prompts.append({**pending, 'pending_pushing': True})
    return prompts + await active_after_prompts(db, combat, owner_id, attack_id)


def _pushing_fall_counter(prompt):
    return bool(prompt.get('pushing_feather_fall_counterspell')
        or prompt.get('reaction_move_feather_fall_counterspell') and prompt.get('pending_pushing'))


def is_sweep_counter(prompt):
    pending = prompt or {}
    return bool(pending.get('enemy_sweep_absorb_counterspell') or pending.get('enemy_sweep_shield_counterspell'))


def waiting_flags(prompts):
    from services.combat_active_after_damage_service import after_context, OWNER
    from services.combat_control_damage_choice_service import KIND as CONTROL_DAMAGE_SAVE
    from services.combat_hazard_control_save_service import is_hazard_control_prompt
    from services.combat_pushing_move_continuation_service import pushing_ready_shield_binder
    from services.combat_pushing_hazard_service import is_enemy_push_prompt

    enemy_hazard = any(is_enemy_push_prompt(item) for item in prompts)
    fall_counter = any(_pushing_fall_counter(item) for item in prompts)
    sweep_counter = any(is_sweep_counter(item) for item in prompts)
    return {'pending_save': any(item.get('trigger') not in {'hazard_absorb', 'fall_damage'}
            and not (item.get('hazard_absorb_counterspell') or _pushing_fall_counter(item)
                or is_enemy_push_prompt(item)) for item in prompts),
        'pending_counterspell': any(item.get('instant_spell_id') for item in prompts),
        **({'pending_damage': True} if enemy_hazard or fall_counter or sweep_counter else {}),
        **({'pending_defense': True} if enemy_hazard or fall_counter or sweep_counter
            or any(pushing_ready_shield_binder(item) for item in prompts) else {}),
        'pending_pushing': any(item.get('pending_pushing') or
            (item.get('continuation') or {}).get('source') == 'pushing' for item in prompts),
        'pending_concentration': any(item.get('trigger') == 'failed_saving_throw'
            and (item.get('continuation') or {}).get('kind') != CONTROL_DAMAGE_SAVE
            and ((item.get('continuation') or {}).get('source') != 'pushing'
                or (item.get('continuation') or {}).get('hazard_concentration')) for item in prompts),
        'pending_retaliation': any(item.get('active_aftermath_owner_id') and not (
            item.get('trigger') == 'fall_damage' or _pushing_fall_counter(item)
            or is_enemy_push_prompt(item)) for item in prompts),
        'pending_after_damage': any(after_context(item).get(OWNER) or is_hazard_control_prompt(item) for item in prompts)}


async def stage_active_aftermath(db, combat, actor, pending, *, session, damage, retaliation, hp_before,
        sweep_primary=None, control_checkpoint=None, target_state=None):
    from services.combat_active_after_damage_service import after_events, advance_after_events
    pushing = pending.pop('pushing_progress', None)
    frame = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'pending': deepcopy(pending), 'receipts': [],
        'after_damage_events': after_events(actor.id, pending, damage, retaliation, hp_before, control_checkpoint)}
    if sweep_primary is not None:
        frame['sweep_primary'] = sweep_primary
    if pushing:
        frame['pushing'] = deepcopy(pushing)
    prompts = await aftermath_prompts(db, combat, actor.id, pending['pending_attack_id'])
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    returns_first = has_unfinished_returns(combat) and (
        (pending.get('attack_origin') or {}).get('kind') != 'ai_attack' or (pending.get('maneuver') or {}).get('name') == 'pushing')
    if not prompts and not returns_first:
        root = {'target_state': target_state} if target_state is not None else None
        prompt = await advance_after_events(db, session, combat, actor, frame, root)
        if prompt:
            prompts = [prompt]
    from services.combat_active_sweeping_service import sweep_result
    pending['sweeping_result'] = await sweep_result(db, session, frame)
    if not prompts and not returns_first:
        return None
    state = get_turn_state(combat, actor.id)
    state[FRAME] = frame
    state['pending_attack'] = {**deepcopy(frame['pending']), **waiting_flags(prompts)}
    save_turn_state(combat, actor.id, state)
    return prompts[0] if prompts else None


def track_active_defense(combat, owner_id, req):
    from services.combat_banishment_return_command_service import command_frame, track_return_child
    returning = command_frame(combat)
    if returning and returning['kind'] == 'active_attack' and returning['actor_id'] == str(owner_id):
        track_return_child(combat, req)
    state = get_turn_state(combat, owner_id)
    if not state.get(FRAME):
        return
    frame = deepcopy(state[FRAME])
    frame['receipts'].append({'key': f'reaction:{req.pending_reaction_id}',
        'actor_id': str(req.character_id), 'payload': reaction_command_payload(req)})
    state[FRAME] = frame
    save_turn_state(combat, owner_id, state)


async def resume_active_concentration(db, *, session, combat, character, req, continuation, save, user_id):
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    owner_id = continuation.get('owner_id')
    frame = deepcopy(get_turn_state(combat, owner_id).get(FRAME) or {})
    pending = frame.get('pending') or {}
    if (frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or pending.get('pending_attack_id') != continuation.get('pending_attack_id')
            or str(character.id) not in {str(owner_id), str(pending.get('target_id'))}
            or (req.target_id is not None and str(req.target_id) != str(character.id))
            or req.pending_spell_id or (character.concentration != continuation['check']['spell_name']
                and not cancelled_damage_concentration(character, continuation))):
        raise HTTPException(409, '原攻击的专注选择已经改变，请刷新。')
    source = await db.get(Character, owner_id)
    target = await db.get(Character, pending['target_id'])
    if not source or not target or any(str(actor.session_id) != str(session.id) for actor in (source, target)):
        raise HTTPException(409, '原攻击参与者已经变化，请刷新。')
    root_key = f'damage:{pending["pending_attack_id"]}'
    record = combat_receipt(session, root_key)
    if not record or record.response is None:
        raise HTTPException(409, '原伤害回执不存在，请刷新。')
    root = deepcopy(record.response)
    with atomic_combat_batch(db):
        check, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
        db.add(log)
        updated = {}
        if check['broke']:
            effects = await clear_concentration_effects_for_caster(db, session, character.id, spell_name=check['spell_name'])
            cleared = await clear_ready_spell_for_lost_concentration(db, session, character,
                concentration_spell_name=check['spell_name'], reason='concentration_lost',
                triggered_by=continuation.get('damage_source_id'))
            if effects:
                updated['concentration_effect_updates'] = effects
            if cleared and cleared.ready_action_failed:
                updated['ready_action_failed'] = cleared.ready_action_failed
        updated = {**build_character_target_state(character), **updated}
        root['target_state'] = {**(root.get('target_state') or {}), **build_character_target_state(target)}
        root['actor_state'] = build_character_target_state(source)
        if str(character.id) == str(target.id):
            root['target_state'].update(updated)
            root['concentration_check'] = log.dice_result
        else:
            root['actor_state'].update(updated)
        retaliation = root['target_state'].get('retaliation')
        if retaliation:
            retaliation.update(target_new_hp=source.hp_current, target_state=deepcopy(root['actor_state']))
            if str(character.id) == str(source.id):
                retaliation['concentration_check'] = log.dice_result
        response = {'action': 'saving_throw', 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
            'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True, 'attack_roll_resumed': True,
            'narration': log.content, 'target_id': str(character.id), 'target_state': updated, 'actor_state': updated,
            'class_resources': dict(character.class_resources or {}), 'turn_state': public_state(combat, character.id),
            'concentration_check': log.dice_result, 'dice_result': log.dice_result,
            'reaction_effect': {'save': save, 'concentration_check': log.dice_result},
            'pending_movement': root.get('pending_movement', False), 'combat_id': str(combat.id)}
        if save.get('indomitable'):
            response['dice_roll'] = {'faces': 20, 'result': save['indomitable'].get('rolled_result', save['d20']),
                'rolls': save['indomitable']['rolls'], 'count': len(save['indomitable']['rolls']), 'label': '不屈：专注豁免'}
        response = await refresh_aftermath(db, session=session, combat=combat, character=character, req=req,
            source=source, target=target, frame=frame, root=root, response=response)
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    ready_shield_flags = (
        {key: response[key] for key in ('pending_counterspell', 'pending_defense')}
        if 'pending_defense' in response else {}
    )
    await _broadcast_combat(session, None if root.get('combat_over') else combat,
        CombatUpdate(action='saving_throw', actor_id=str(character.id), actor_name=character.name,
            target_id=str(character.id), target_state=updated, actor_state=updated, narration=log.content,
            concentration_check=log.dice_result, reaction_prompt=response['reaction_prompt'],
            pending_save=response['pending_save'], pending_concentration=response['pending_concentration'],
            pending_pushing=response['pending_pushing'], pending_movement=response.get('pending_movement', False),
            pending_after_damage=response['pending_after_damage'],
            pending_retaliation=response['pending_retaliation'], combat_over=root.get('combat_over', False),
            outcome=root.get('outcome'), **ready_shield_flags), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def refresh_aftermath(db, *, session, combat, character, req, source, target, frame, root, response,
        receipt_context=None, defer_spell_shield_binding=False, continuation_receipts=()):
    from api.combat.attack_rolls import finish_attack_followups
    from services.combat_active_after_damage_service import advance_after_events
    from services.combat_pushing_move_continuation_service import pushing_ready_shield_binder
    from services.combat_pushing_hazard_service import is_enemy_push_prompt
    owner_id, pending = str(source.id), frame['pending']
    character_id = str(character['id'] if isinstance(character, dict) else character.id)
    own_receipt = {'key': f'reaction:{req.pending_reaction_id}', 'actor_id': character_id,
        'payload': reaction_command_payload(req), **(receipt_context or {})} if req else None
    new_receipts = [*continuation_receipts, *([own_receipt] if own_receipt else [])]
    ai_pushing_fall = ((pending.get('attack_origin') or {}).get('kind') == 'ai_attack'
        and (frame.get('pushing') or {}).get('drop_entered'))
    root_key = f'damage:{pending["pending_attack_id"]}'
    # Later reaction spells may damage either original participant. Refresh
    # live HP without replacing the dice/check recorded for an earlier event.
    target_identity = str(target['id'] if isinstance(target, dict) else target.id)
    root['target_new_hp'] = live_target_state(target)['hp_current']
    root['target_state'] = {**root['target_state'], **live_target_state(target)}
    root['actor_state'] = {**(root.get('actor_state') or {}), **live_target_state(source)}
    retaliation = root['target_state'].get('retaliation')
    if retaliation:
        retaliation.update(target_new_hp=source.hp_current,
            target_state={**retaliation.get('target_state', {}), **live_target_state(source)})
    prompts = await aftermath_prompts(db, combat, owner_id, pending['pending_attack_id'])
    from services.combat_banishment_return_hazard_service import has_unfinished_returns
    returns_first = has_unfinished_returns(combat) and (
        (pending.get('attack_origin') or {}).get('kind') != 'ai_attack' or (pending.get('maneuver') or {}).get('name') == 'pushing')
    if not prompts and frame.get('pushing') and not returns_first:
        offered = await advance_after_events(db, session, combat, source, frame, root, control_only=True)
        if offered:
            prompts = [offered]
        else:
            from services.combat_pushing_hazard_service import advance_saved_push
            await advance_saved_push(db, session=session, combat=combat, frame=frame, root=root)
            prompts = await aftermath_prompts(db, combat, owner_id, pending['pending_attack_id'])
    returns_first = has_unfinished_returns(combat) and (
        (pending.get('attack_origin') or {}).get('kind') != 'ai_attack' or (pending.get('maneuver') or {}).get('name') == 'pushing')
    if not prompts and not returns_first:
        offered = await advance_after_events(db, session, combat, source, frame, root)
        if offered:
            prompts = [offered]
    from services.combat_active_sweeping_service import sweep_result, attach_sweep
    sweeping = await sweep_result(db, session, frame)
    attach_sweep(root, sweeping)
    # Starting the second hit can also reflect damage onto the original actor.
    root['actor_state'] = {**(root.get('actor_state') or {}), **live_target_state(source)}
    prompt = next((item for item in prompts if item.get('reactor_character_id') == character_id), None)
    prompt = prompt or next(iter(prompts), None)
    bind_shield = pushing_ready_shield_binder(prompt)
    state = get_turn_state(combat, owner_id)
    if prompts:
        state['pending_attack'] = {**deepcopy(pending), **waiting_flags(prompts)}
        save_turn_state(combat, owner_id, state)
    else:
        state.pop(FRAME, None)
        state.pop('pending_attack', None)
        save_turn_state(combat, owner_id, state)
        if (pending.get('attack_origin') or {}).get('kind') == 'ai_attack':
            # The original AI turn performs its own turn-end and victory checks
            # after this paid attack's displacement has finished.
            root.update(combat_over=False, outcome=None, pending_movement=False)
        else:
            root.update(await finish_attack_followups(db, session=session, combat=combat, player=source, pending=pending))
        if root['combat_over']:
            from services.combat_source_maneuver_service import refresh_goading_snapshots
            await refresh_goading_snapshots(db, session, root['target_state'], root.get('target_results'))
    waiting = {**waiting_flags(prompts),
        'awaiting_attack': (prompt or {}).get('resolution_stage') == 'before_attack',
        'reaction_prompt': prompt, 'combat_revision': combat_revision_after_commit(db, session),
        'combat_over': root.get('combat_over', False), 'outcome': root.get('outcome')}
    if 'pending_defense' in root and 'pending_defense' not in waiting:
        waiting['pending_defense'] = False
    old_prompt = root.get('reaction_prompt') or {}
    if is_sweep_counter(old_prompt) and 'pending_damage' not in waiting:
        waiting['pending_damage'] = False
    previous_fall_counter = _pushing_fall_counter({**old_prompt, 'pending_pushing': root.get('pending_pushing')})
    if (is_enemy_push_prompt(old_prompt) or previous_fall_counter) and 'pending_damage' not in waiting:
        waiting['pending_damage'] = any(item.get('trigger') == 'fall_damage' for item in prompts)
    if bind_shield or _pushing_fall_counter(prompt or {}):
        root['pending_movement'] = True
    if (pending.get('attack_origin') or {}).get('kind') == 'ai_attack':
        waiting['ai_turn_resumable'] = not prompts
    if (root.get('maneuver_effect') or {}).get('name') == 'pushing':
        from services.combat_pushing_hazard_service import refresh_pushing_states
        await refresh_pushing_states(db, session, combat, source, target, root)
        if ai_pushing_fall:
            from services.combat_ai_aftermath_service import synchronize_maneuver_effect
            synchronize_maneuver_effect(root, include_attack_result=True)
    if (pending.get('attack_origin') or {}).get('kind') == 'ai_attack' and root.get('pending_damage'):
        waiting['pending_damage'] = any(item.get('trigger') == 'fall_damage'
            or _pushing_fall_counter(item) for item in prompts)
    root.update(**waiting, turn_state=public_state(combat, owner_id), class_resources=dict(source.class_resources or {}))
    from services.combat_banishment_return_attack_service import begin_attack_return, return_attack_fields
    if not prompts:
        if has_unfinished_returns(combat):
            frame['receipts'].extend(new_receipts)
        if (pending.get('attack_origin') or {}).get('kind') == 'ai_attack' and returns_first:
            from services.combat_banishment_return_push_service import begin_ai_push_return
            root.update(await begin_ai_push_return(db, session, combat, source, frame, root))
        else:
            root.update(await begin_attack_return(db, session=session, combat=combat,
                player=source, pending=pending, response=root, aftermath=frame))
    if root.get('return_attack') or root.get('ai_return'):
        from api.combat._shared import _build_combat_snapshot
        root.update(entity_positions=deepcopy(combat.entity_positions), combat=None if root['combat_over'] else
            await _build_combat_snapshot(db, session, combat, viewer_character_id=owner_id))
        waiting.update(return_attack_fields(root))
    remember_combat_response(session, key=root_key, combat_id=str(combat.id), actor_id=owner_id,
        payload={'pending_attack_id': pending['pending_attack_id']}, response=root)
    if ((pending.get('attack_origin') or {}).get('kind') == 'ai_attack'
            and (pending.get('maneuver') or {}).get('name') == 'pushing'):
        from services.combat_ai_maneuver_turn_service import pushing_turn_bound, sync_pushing_turn

        if any(_pushing_fall_counter(item) for item in prompts) or pending.get('_ai_pushing_fall') or pushing_turn_bound(
                session, combat, owner_id, pending['pending_attack_id']):
            sync_pushing_turn(session, combat, pending, root, closed=bool(root.get('combat_over')))
    response.update({**waiting, 'pending_movement': root.get('pending_movement', False),
        'turn_state': public_state(combat, character_id)})
    attach_sweep(response, sweeping)
    response['actor_state'] = {**(response.get('actor_state') or {}), **live_target_state(character)}
    response_target_id = (response.get('target_state') or {}).get('target_id')
    async def current_entity(identity):
        if not identity:
            return None
        if identity == str(source.id):
            return source
        if identity == target_identity and not isinstance(target, dict):
            return target
        enemy = next((item for item in (session.game_state or {}).get('enemies', [])
            if str(item.get('id')) == str(identity)), None)
        return enemy if enemy is not None else await db.get(Character, identity)

    response_target = await current_entity(response_target_id)
    if response_target:
        response['target_state'] = {**response['target_state'], **live_target_state(response_target)}
        if (response.get('reaction_effect') or {}).get('type') == 'condition_damage_save_choice':
            damage_save = root['target_state'].get('condition_damage_save')
            if damage_save and response_target_id == target_identity:
                response['target_state']['condition_damage_save'] = deepcopy(damage_save)
    if (root.get('maneuver_effect') or {}).get('name') == 'pushing':
        response.update(maneuver_effect=deepcopy(root['maneuver_effect']),
            target_results=deepcopy(root.get('target_results', [])), entity_positions=deepcopy(combat.entity_positions))
        response['narration'] += ' ' + root['maneuver_effect']['narration']
        response['dice_result'] = {**(response.get('dice_result') or {}), 'maneuver_effect': deepcopy(root['maneuver_effect'])}
        for field in ('actor_state', 'target_state'):
            state = response.get(field) or {}
            if state.get('target_id') in combat.entity_positions:
                state['position'] = deepcopy(combat.entity_positions[state['target_id']])
    for origin in frame['receipts']:
        old = combat_receipt(session, origin['key'])
        if not old or old.response is None:
            continue
        actor = await db.get(Character, origin['actor_id'])
        if actor is None or str(actor.session_id) != str(session.id):
            continue
        child = {**deepcopy(old.response), **waiting, 'actor_state': live_target_state(actor),
            'class_resources': dict(actor.class_resources or {}), 'turn_state': public_state(combat, actor.id)}
        attach_sweep(child, sweeping)
        if (root.get('maneuver_effect') or {}).get('name') == 'pushing':
            child.update(maneuver_effect=deepcopy(root['maneuver_effect']),
                target_results=deepcopy(root.get('target_results', [])),
                entity_positions=deepcopy(combat.entity_positions), pending_movement=bool(root.get('pending_movement')))
            if (child.get('dice_result') or {}).get('maneuver_effect'):
                child['dice_result']['maneuver_effect'] = deepcopy(root['maneuver_effect'])
            _refresh_child_fall(child, root['maneuver_effect'])
        target_id = (child.get('target_state') or {}).get('target_id')
        current_target = await current_entity(target_id) or actor
        child['target_state'] = {**(child.get('target_state') or {}), **live_target_state(current_target)}
        if (root.get('maneuver_effect') or {}).get('name') == 'pushing':
            for field in ('actor_state', 'target_state'):
                state = child.get(field) or {}
                if state.get('target_id') in combat.entity_positions:
                    state['position'] = deepcopy(combat.entity_positions[state['target_id']])
        if 'target_new_hp' in child:
            child['target_new_hp'] = live_target_state(current_target)['hp_current']
        if (child.get('reaction_effect') or {}).get('retaliation'):
            child['reaction_effect']['retaliation'] = deepcopy(root['target_state'].get('retaliation'))
        incoming = (child.get('reaction_effect') or {}).get('incoming_attack')
        if incoming and origin.get('movement_hit'):
            from services.combat_reaction_move_continuation_service import _movement_attacks
            context = origin['movement_hit']
            matching = next((entry for entry in _movement_attacks(root.get('maneuver_effect') or {})
                if entry.get('actor_id') == context['actor_id'] and entry.get('target_id') == context['target_id']
                and entry.get('incoming_attack')), None)
            if matching:
                incoming = deepcopy(matching['incoming_attack'])
                child['reaction_effect']['incoming_attack'] = incoming
        if incoming:
            incoming_id = (incoming.get('target_state') or {}).get('target_id')
            incoming_target = await current_entity(incoming_id)
            if incoming_target is not None:
                incoming['target_state'] = {**(incoming.get('target_state') or {}), **deepcopy(
                    live_target_state(incoming_target))}
            reflected = incoming['target_state'].get('retaliation')
            root_reflected = root['target_state'].get('retaliation')
            if reflected and root_reflected and reflected.get('target_id') == root_reflected.get('target_id'):
                incoming['target_state']['retaliation'] = deepcopy(root_reflected)
        # Receipt replays use dice_result when rendering the log. Keep its
        # saved consequences consistent with the current structured effect.
        for effect_key in ('incoming_attack', 'retaliation'):
            for log_key in ('dice_result', 'special_action'):
                if effect_key in (child.get(log_key) or {}) and effect_key in (child.get('reaction_effect') or {}):
                    child[log_key][effect_key] = deepcopy(child['reaction_effect'][effect_key])
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=origin['actor_id'], payload=origin['payload'], response=child)
    recorded_keys = {row['key'] for row in frame['receipts']}
    frame['receipts'].extend(row for row in new_receipts if row['key'] not in recorded_keys)
    if prompts:
        state = get_turn_state(combat, owner_id)
        state['pending_attack'] = {**deepcopy(pending), **waiting_flags(prompts)}
        state[FRAME] = frame
        save_turn_state(combat, owner_id, state)
    if own_receipt:
        remember_combat_response(session, key=own_receipt['key'], combat_id=str(combat.id), actor_id=character_id,
            payload=own_receipt['payload'], response=response)
    if bind_shield and not defer_spell_shield_binding:
        bind_shield(session, combat, prompt)
    if is_enemy_push_prompt(prompt):
        from services.combat_pushing_hazard_service import bind_enemy_push_origin
        bind_enemy_push_origin(session, combat, prompt)
    if (prompt or {}).get('pushing_feather_fall_counterspell'):
        from services.pushing_feather_fall_counterspell_service import bind_enemy_pushing_fall_damage
        bind_enemy_pushing_fall_damage(session, combat, prompt)
    if root.get('ai_return'):
        from services.combat_banishment_return_ai_service import update_ai_return_receipt
        await update_ai_return_receipt(db, session=session, combat=combat, actor_id=owner_id,
            token=get_turn_state(combat, owner_id)['ai_start_token'], result=root)
    return response


def _refresh_child_fall(child, pushing):
    effect = child.get('reaction_effect') or {}
    original = effect.get('hazard') or {}
    if original.get('trigger') != 'fall_damage':
        return
    hazard = next((item for item in reversed(pushing.get('hazards') or [])
        if item.get('trigger') == 'fall_damage' and item.get('target_id') == original.get('target_id')), None)
    if hazard:
        effect['hazard'] = deepcopy(hazard)
        if (child.get('dice_result') or {}).get('hazard'):
            child['dice_result']['hazard'] = deepcopy(hazard)
