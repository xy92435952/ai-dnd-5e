"""A child defense completes a saved, independently paid reaction movement."""
from copy import deepcopy
from contextlib import nullcontext
from services.state_revision_service import COMBAT_BATCH_KEY

from fastapi import HTTPException

from models import Character
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_move_continuation_service import (
    movement_waiting_prompt, public_move_state,
    record_settled_movement_hit, refresh_movement_hit_state,
)
from services.combat_reaction_command_service import reaction_command_payload, project_pending_reactions
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state
from services.combat_movement_frame_service import movement_frame, save_movement_frame
from services.combat_ready_move_continuation_service import (
    parent_frames, advance_movement_chain, finish_normal_root,
)
from services.state_revision_service import atomic_combat_batch, combat_revision_after_commit, commit_revisioned


def close_maneuver_fall_effect(response, movement, narration):
    result = {**response}
    if response.get('reaction_type') == 'maneuver_move':
        result.update(reaction_effect=movement, reaction_resolved=True, narration=narration)
        if 'movement' in (response.get('dice_result') or {}):
            result['dice_result'] = {**response['dice_result'], 'movement': movement}
    if effect := response.get('maneuver_effect'):
        result['maneuver_effect'] = {**effect, 'pending_movement': False, 'movement': movement,
            'narration': narration}
        suffix = f" {effect.get('narration')}"
        if result.get('narration', '').endswith(suffix):
            result['narration'] = result['narration'].removesuffix(suffix) + f' {narration}'
    return result


def bind_maneuver_shield_after_choices(session, combat, prompt, choices):
    from services.combat_maneuvering_service import maneuver_shield_binder
    from services.combat_reaction_movement_service import is_active_maneuver_move

    bind = maneuver_shield_binder(prompt)
    if not bind:
        return
    owner_id = prompt['movement_owner_id']
    frame = movement_frame(combat, owner_id, 0)
    if not frame or frame.get('kind') != 'reaction' or not is_active_maneuver_move(frame.get('source')):
        raise HTTPException(409, '护盾术的原机动移动已经改变，请刷新。')
    tracked = {origin['key']: origin for origin in frame.get('bound_parent_receipts', [])}
    for choice in choices:
        key = f"reaction:{choice['event_id']}"
        tracked[key] = {'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
    frame['bound_parent_receipts'] = list(tracked.values())
    save_movement_frame(combat, owner_id, frame)
    bind(session, combat, prompt)


def bind_linked_pushing_shield_after_choices(session, combat, prompt, choices):
    from services.ready_enemy_spell_shield_counterspell_service import FLAG, bind_movement

    if not (prompt or {}).get(FLAG) or not prompt.get('linked_pushing_ready_pending'):
        return
    owner_id = prompt['movement_owner_id']
    frame = movement_frame(combat, owner_id)
    if not frame or frame.get('kind') != 'pushing' or (frame.get('source') or {}).get('kind') != 'movement_hit':
        raise HTTPException(409, '护盾术的原准备攻击推离已经改变，请刷新。')
    tracked = {origin['key']: origin for origin in frame.get('bound_parent_receipts', [])}
    for choice in choices:
        key = f"reaction:{choice['event_id']}"
        tracked[key] = {'key': key, 'actor_id': choice['actor_id'], 'payload': deepcopy(choice['payload'])}
    frame['bound_parent_receipts'] = list(tracked.values())
    save_movement_frame(combat, owner_id, frame)
    bind_movement(session, combat, prompt)


async def finish_reaction_move_child(db, *, session, combat, frame, owner_id, req, user_id,
        resolve_reaction, riposte_origin=None, protection_trigger=None, saved_defense=False, publish=True):
    from api.combat.schemas import ReactionRequest
    from api.combat._shared import _build_combat_snapshot, _broadcast_combat, _project_ai_control_prompts_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_maneuvering_service import finish_maneuver_movement, maneuver_shield_binder
    from services.combat_reaction_movement_service import is_active_maneuver_move
    from services.combat_ready_spell_hit_service import FRAME as READY_SPELL_HIT
    from services.combat_ready_trigger_service import held_ordinary_ready_area, maneuver_drag_ready_spell
    from services.combat_linked_pushing_ready_service import linked_pushing_ready_spell
    from services.ready_enemy_spell_shield_counterspell_service import (
        FLAG as SPELL_SHIELD, bind_movement as bind_spell_shield, require_ready_spell_origin,
    )
    from services.ready_enemy_weapon_shield_service import resuming_ready_movement
    from services.combat_confusion_opportunity_service import (
        KIND as CONFUSION_OPPORTUNITY, require_confusion_movement_wait, resume_confusion_movement_boundary,
    )

    chain = await parent_frames(db, session, combat, owner_id, frame)
    root_owner, root_frame = chain[-1]
    confusion = root_frame.get('kind') == CONFUSION_OPPORTUNITY
    if confusion:
        require_confusion_movement_wait(session, combat, root_frame, req, saved_defense=saved_defense)
    if root_frame.get('kind') == 'shove':
        from services.combat_shove_ready_continuation_service import finish_shove_ready_child
        return await finish_shove_ready_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            saved_defense=saved_defense)
    if root_frame.get('kind') == 'area_push':
        from services.combat_area_push_continuation_service import finish_area_push_child
        return await finish_area_push_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            riposte_origin=riposte_origin, protection_trigger=protection_trigger)
    if root_frame.get('kind') == 'pushing':
        from services.combat_pushing_move_continuation_service import finish_pushing_move_child
        return await finish_pushing_move_child(db, session=session, combat=combat, frame=frame,
            owner_id=owner_id, req=req, user_id=user_id, resolve_reaction=resolve_reaction,
            riposte_origin=riposte_origin, protection_trigger=protection_trigger)
    source = root_frame.get('source') or {}
    returning = root_frame.get('kind') == 'banishment_return'
    return_command = returning and (root_frame.get('after') or {}).get('kind') == 'banishment_command'
    return_wait_id = (root_frame.get('prompt') or {}).get('pending_reaction_id')
    normal = root_frame.get('kind') not in {'reaction', 'banishment_return', CONFUSION_OPPORTUNITY}
    if not normal and not returning and not confusion and source.get('kind') != 'maneuver':
        raise HTTPException(409, '原反应移动已经失效，请刷新。')
    active_maneuver = root_frame.get('kind') == 'reaction' and is_active_maneuver_move(source)
    linked_pushing = (normal and frame.get('kind') == 'pushing'
        and (frame.get('source') or {}).get('kind') == 'movement_hit')
    if active_maneuver:
        from services.ready_weapon_shield_counterspell_service import require_maneuver_parent_receipts
        require_maneuver_parent_receipts(session, combat, root_owner, root_frame)
    ready = {}
    entries = frame.get('ready_actions') or []
    depth = frame.get('depth', 0)
    if (((active_maneuver and owner_id == root_owner and depth == 0) or linked_pushing)
            and frame.get('phase') == 'ready' and entries):
        reactor_id, caster_id = str(req.character_id), entries[-1].get('actor_id')
        incoming = get_turn_state(combat, reactor_id).get('pending_attack_reaction') or {}
        spell = get_turn_state(combat, caster_id).get(READY_SPELL_HIT) or {}
        held = spell.get('ready_action') or {}
        if (incoming.get('movement_owner_id') == owner_id
                and incoming.get('pending_reaction_id') == spell.get('pending_reaction_id') == req.pending_reaction_id):
            if (req.reaction_type == 'ray_target' and reactor_id == caster_id
                    and incoming.get('trigger') == 'ray_target_choice'
                    and incoming.get('reactor_character_id') == reactor_id):
                ready = held
            elif (incoming.get('trigger') == 'incoming_attack' and incoming.get('resolution_stage') == 'before_damage'
                    and incoming.get('ready_spell_hit_owner_id') == caster_id
                    and incoming.get('target_id') == spell.get('target_id') == reactor_id
                    and held_ordinary_ready_area(held)):
                ready = held
    origins = [origin for _, saved in chain for origin in saved.get('child_receipts', [])]
    origins += [origin for _, saved in chain for origin in saved.get('protection_receipts', [])]
    if linked_pushing:
        origins += frame.get('bound_parent_receipts', [])
    origins = list({origin['key']: origin for origin in origins}.values())
    key, payload = f'reaction:{req.pending_reaction_id}', reaction_command_payload(req)
    fall = frame.get('fall_event') or (frame.get('progress') or {}).get('fall_event')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        scoped = ready and (linked_pushing_ready_spell(combat, ready) if linked_pushing
            else maneuver_drag_ready_spell(combat, ready))
        with resuming_ready_movement(session, combat, owner_id, depth) if scoped else nullcontext():
            if scoped:
                require_ready_spell_origin(session, combat, ready, ready['target_id'], required=True)
            response = await resolve_reaction(str(session.id), req, db, user_id)
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        if settled:
            entries = frame.get('ready_actions') or []
            target_id = entries[-1].get('target_id') if frame['phase'] == 'ready' and entries else owner_id
            if str((settled.get('target_state') or {}).get('target_id')) == str(target_id):
                record_settled_movement_hit(combat, owner_id, settled)
        await refresh_movement_hit_state(db, combat, owner_id, req.character_id, response)
        from services.combat_movement_sweeping_service import resume_movement_sweeps
        await resume_movement_sweeps(db, session=session, combat=combat, owner_id=owner_id, settled=settled)
        from services.combat_movement_pushing_service import resume_movement_pushes
        await resume_movement_pushes(db, session=session, combat=combat, owner_id=owner_id)
        from services.combat_movement_maneuvering_service import resume_movement_maneuvering
        await resume_movement_maneuvering(db, session=session, combat=combat, owner_id=owner_id)
        frame = movement_frame(combat, owner_id)
        frame['child_receipts'] = list({row['key']: row for row in [*frame.get('child_receipts', []), *origins,
            {'key': key, 'actor_id': str(req.character_id), 'payload': payload}]}.values())
        save_movement_frame(combat, owner_id, frame)
        projected = await project_pending_reactions(db, combat)
        waiting = movement_waiting_prompt(projected, owner_id, combat=combat)
        if active_maneuver or linked_pushing:
            raw = movement_waiting_prompt(combat.turn_states or {}, owner_id, combat=combat)
            if (raw and waiting and raw.get('pending_reaction_id') == waiting.get('pending_reaction_id')
                    and (raw.get('maneuver_drag_pending') or raw.get('linked_pushing_ready_pending')
                        or raw.get('trigger') == 'ray_target_choice')):
                waiting = {**raw, **waiting}
                frame['prompt'] = deepcopy(waiting)
                save_movement_frame(combat, owner_id, frame)
        root_owner, root_frame, movement = await advance_movement_chain(db, session=session, combat=combat,
            owner_id=owner_id, frame=frame, waiting=waiting, user_id=user_id)
        if returning:
            from services.combat_banishment_return_ready_service import finish_return_root
            if return_command:
                from services.combat_banishment_return_command_service import track_return_child
                track_return_child(combat, req)
            root = await finish_return_root(db, session=session, combat=combat, frame=root_frame, movement=movement)
            result_field = 'banishment_return' if return_command else 'turn_start_hazard'
            result_value = deepcopy(root[result_field])
        elif confusion:
            root = await resume_confusion_movement_boundary(db, session=session, combat=combat,
                owner_id=root_owner, frame=root_frame, pending=movement.get('reaction_prompt'))
            result_field, result_value = 'turn_start_hazard', deepcopy(root['turn_start_hazard'])
        elif normal:
            if any((movement.get('reaction_prompt') or {}).get(flag) for flag in (
                    'enemy_hazard_absorb_counterspell', 'linked_pushing_feather_fall_counterspell',
                    'reaction_move_feather_fall_counterspell')):
                movement.update(pending_counterspell=True, pending_defense=True, pending_damage=True)
            if linked_pushing:
                active = movement.get('reaction_prompt') or {}
                waiting_for_shield = bool(active.get(SPELL_SHIELD) and active.get('linked_pushing_ready_pending'))
                observed_shield = (response.get('reaction_effect') or {}).get('source') == 'enemy_ready_spell'
                if waiting_for_shield or observed_shield or scoped:
                    movement.update(pending_counterspell=waiting_for_shield, pending_defense=waiting_for_shield,
                        pending_damage=False, pending_save=waiting_for_shield or bool(movement.get('pending_save')))
            root = await finish_normal_root(db, session=session, combat=combat,
                owner_id=root_owner, frame=root_frame, movement=movement)
            result_field, result_value = 'movement_result', deepcopy(root)
        else:
            root_actor = await db.get(Character, root_owner)
            root = await finish_maneuver_movement(db, session=session, combat=combat, character=root_actor,
                req=ReactionRequest(**source['request']), prompt=source['prompt'], movement=movement)
            result_field, result_value = 'reaction_movement_result', deepcopy(root['reaction_effect'])
        stamp = combat_revision_after_commit(db, session)
        reactor = await db.get(Character, req.character_id)
        snapshot = None if root['combat_over'] else await _build_combat_snapshot(
            db, session, combat, viewer_character_id=str(req.character_id))
        if normal:
            result_value['combat'] = deepcopy(snapshot)
        response[result_field] = result_value
        response.update(combat_revision=stamp, combat=snapshot,
            actor_id=req.character_id, actor_state=build_character_target_state(reactor),
            turn_state=public_move_state(get_turn_state(combat, req.character_id)),
            entity_positions=deepcopy(combat.entity_positions),
            pending_movement=root['pending_movement'], reaction_prompt=root['reaction_prompt'],
            pending_save=bool(root['reaction_prompt']) and root['reaction_prompt'].get('trigger') in {
                'failed_saving_throw', 'spell_save', 'reaction_saving_throw', 'maneuver_saving_throw'},
            awaiting_attack=(root['reaction_prompt'] or {}).get('resolution_stage') in {'before_attack', 'before_ready_action', 'before_attack_effect'},
            combat_over=root['combat_over'], outcome=root['outcome'])
        active = root['reaction_prompt'] or {}
        from services.combat_hazard_control_save_service import is_hazard_control_prompt
        control_wait = is_hazard_control_prompt(active)
        if control_wait or 'pending_after_damage' in response:
            response['pending_after_damage'] = control_wait
        landed = next((hazard for hazard in movement.get('hazards', [])
            if fall and hazard.get('trigger') == 'fall_damage' and hazard.get('target_id') == fall['target_id']), None)
        if landed:
            _refresh_fall_hazard(response, landed)
        countering = bool(active.get('reaction_move_feather_fall_counterspell')
            or active.get('linked_pushing_feather_fall_counterspell'))
        awaiting_fall = bool(active.get('trigger') == 'fall_damage'
            and (active.get('linked_pushing_fall') or active.get('reaction_move_fall')) or countering)
        if fall or awaiting_fall:
            response.update(pending_counterspell=countering, pending_defense=awaiting_fall, pending_damage=awaiting_fall)
        enemy_hazard_wait = bool(active.get('enemy_hazard_absorb_counterspell'))
        enemy_hazard_resolved = bool((response.get('reaction_effect') or {}).get('absorb_elements')
            and response.get('hazard'))
        if enemy_hazard_wait or enemy_hazard_resolved:
            response.update(pending_counterspell=enemy_hazard_wait, pending_defense=enemy_hazard_wait,
                pending_damage=enemy_hazard_wait)
        bind = maneuver_shield_binder(active) if active_maneuver else None
        if linked_pushing and active.get(SPELL_SHIELD) and active.get('linked_pushing_ready_pending'):
            bind = bind_spell_shield
        shield_waiting = bool(bind)
        shield_resolved = (active_maneuver or linked_pushing) and (response.get('reaction_effect') or {}).get('source') in {
            'enemy_ready_weapon', 'enemy_ready_spell'}
        if shield_waiting or shield_resolved:
            response.update({field: root[field] for field in ('pending_counterspell', 'pending_defense',
                'pending_damage', 'pending_save') if field in root})
        if returning:
            from services.combat_turn_start_hazard_service import _refresh_origin_receipts, turn_start_wait_fields
            if return_command:
                # Keep this child's reactor, dice and defense state. The saved
                # parent can belong to a different character ending concentration.
                response.update({field: deepcopy(root[field]) for field in (
                    'banishment_return', 'pending_return_placement', 'combat',
                    'combat_revision', 'entity_positions', 'combat_over', 'outcome')})
            else:
                response.update(root)
            response.update(turn_start_wait_fields(root['reaction_prompt']))
            if return_command:
                from services.combat_banishment_return_attack_service import return_attack_fields
                response.update(return_attack_fields(root))
                from services.combat_banishment_return_command_service import refresh_return_command_receipts
                await refresh_return_command_receipts(db, session, combat, root_frame['after']['command_id'], response)
            else:
                _refresh_origin_receipts(session, return_wait_id, response)
        if confusion:
            from services.combat_turn_start_hazard_service import _refresh_origin_receipts

            response.update(root)
            _refresh_origin_receipts(session, return_wait_id, response, combat_id=str(combat.id))
        if 'ai_turn_resumable' in root:
            response['ai_turn_resumable'] = root['ai_turn_resumable']
        if root.get('return_reaction_movement'):
            from services.combat_banishment_return_reaction_move_service import reaction_return_fields
            response.update(reaction_return_fields(root))
        if root.get('return_movement'):
            from services.combat_banishment_return_attack_service import return_attack_fields
            response.update(return_attack_fields(root))
        if protection_trigger and protection_trigger.get('parent_kind') != 'riposte':
            attacks = _movement_attacks(movement)
            triggered = next((entry for entry in attacks if entry.get('actor_id') == protection_trigger['attacker_id']
                and entry.get('attack_result')), None)
            if triggered:
                attack = deepcopy(triggered['attack_result'])
                response['dice_result'] = {**(response.get('dice_result') or {}), 'attack': attack}
                response['narration'] = f'{response.get("narration", "")} {triggered.get("narration", "")}'.strip()
                rolls = [attack['d20']] + ([attack['other_roll']] if attack.get('other_roll') is not None else [])
                response['dice_roll'] = {'faces': 20, 'result': attack['d20'], 'rolls': rolls,
                    'count': len(rolls), 'label': '反应移动触发的攻击'}
        origins = [origin for origin in origins if origin['key'] != key]
        origins.append({'key': key, 'actor_id': req.character_id, 'payload': payload})
        saved = movement_frame(combat, root_owner, root_frame.get('depth', 0))
        if saved:
            saved['child_receipts'] = deepcopy(origins)
            save_movement_frame(combat, root_owner, saved)
        # Every completed child now points to the same current parent result.
        # This includes Protection followed by Shield or a concentration save.
        for origin in origins[:-1]:
            record = combat_receipt(session, origin['key'])
            if record and record.response:
                previous = deepcopy(record.response)
                previous.update({field: deepcopy(response[field]) for field in (
                    'combat_revision', 'entity_positions', result_field, 'pending_movement',
                    'pending_save', 'awaiting_attack', 'reaction_prompt', 'combat_over', 'outcome')})
                if 'pending_after_damage' in previous or 'pending_after_damage' in response:
                    previous['pending_after_damage'] = bool(response.get('pending_after_damage'))
                if return_command:
                    previous['pending_return_placement'] = response['pending_return_placement']
                    previous['player_can_react'] = response['player_can_react']
                elif returning or confusion:
                    previous.update({field: deepcopy(response.get(field)) for field in (
                        'turn_start_hazard', 'turn_start_hazard_log', 'confusion_turn', 'player_can_react',
                        'lair_action_prompt', 'legendary_action_prompt')})
                if landed:
                    _refresh_fall_hazard(previous, landed)
                if fall or any((record.response.get('reaction_prompt') or {}).get(flag) for flag in (
                        'reaction_move_feather_fall_counterspell', 'linked_pushing_feather_fall_counterspell',
                        'enemy_hazard_absorb_counterspell')):
                    previous.update({flag: bool(response.get(flag)) for flag in
                        ('pending_counterspell', 'pending_defense', 'pending_damage')})
                if (active_maneuver or linked_pushing) and (shield_waiting or shield_resolved
                        or maneuver_shield_binder(record.response.get('reaction_prompt'))
                        or (record.response.get('reaction_prompt') or {}).get('linked_pushing_ready_pending')):
                    previous.update({field: response[field] for field in ('pending_counterspell',
                        'pending_defense', 'pending_damage') if field in response})
                previous['turn_state'] = public_move_state(get_turn_state(combat, origin['actor_id']))
                if 'ai_turn_resumable' in response:
                    previous['ai_turn_resumable'] = response['ai_turn_resumable']
                if root.get('return_movement'):
                    from services.combat_banishment_return_attack_service import return_attack_fields
                    previous.update(return_attack_fields(root))
                previous['combat'] = None if root['combat_over'] else await _build_combat_snapshot(
                    db, session, combat, viewer_character_id=str(origin['actor_id']))
                if normal:
                    previous[result_field]['combat'] = deepcopy(previous['combat'])
                previous_actor = await db.get(Character, origin['actor_id'])
                previous['actor_state'] = build_character_target_state(previous_actor) if previous_actor else None
                remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                    actor_id=origin['actor_id'], payload=origin['payload'], response=previous,
                    follow_spell_receipt=record.follow_spell_receipt)
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=req.character_id,
            payload=payload, response=response)
        if active.get('linked_pushing_feather_fall_counterspell'):
            from services.linked_pushing_feather_fall_counterspell_service import bind_linked_enemy_fall
            bind_linked_enemy_fall(session, combat, active)
        if riposte_origin and not response['awaiting_attack']:
            from services.combat_riposte_service import refresh_riposte_receipt
            await refresh_riposte_receipt(db, session, combat, riposte_origin,
                reactor_id=req.character_id, concentration_check=response.get('concentration_check'))
        if bind and (not saved_defense or scoped
                or not (active.get('maneuver_drag_pending') or active.get('linked_pushing_ready_pending'))):
            bind(session, combat, active)
    if not publish:
        return response
    await commit_revisioned(db, session, session_changed=bool(response['combat_over']), combat_changed=True)
    if return_command and response['combat_over']:
        from api.combat._shared import _release_turn_advance_lock
        _release_turn_advance_lock(str(session.id))
    await _broadcast_combat(session, None if response['combat_over'] else combat,
        CombatUpdate(actor_id=req.character_id, action='reaction', narration=response.get('narration'),
            reaction_prompt=response.get('reaction_prompt'), reaction_type=req.reaction_type,
            reaction_effect=response.get('reaction_effect'), entity_positions=response['entity_positions'],
            dice_result=response.get('dice_result'), combat_over=response['combat_over'], outcome=response['outcome'],
            **({field: response[field] for field in ('pending_counterspell', 'pending_defense',
                'pending_damage', 'pending_save', 'pending_movement') if field in response}
                if shield_waiting or shield_resolved or enemy_hazard_wait or enemy_hazard_resolved or awaiting_fall else {}),
            **({'pending_after_damage': response['pending_after_damage']} if 'pending_after_damage' in response else {}),
            **({'banishment_return': response['banishment_return'], 'pending_save': response['pending_save'],
                **({name: response.get(name) for name in ('return_boss', 'awaiting_attack', 'awaiting_reaction',
                    'legendary_action', 'lair_action')} if response.get('return_boss') else {}),
                'pending_return_placement': response['pending_return_placement']} if return_command else
                {field: response.get(field) for field in ('turn_start_hazard', 'turn_start_hazard_log',
                'confusion_turn', 'next_turn_index', 'round_number', 'pending_save',
                'lair_action_prompt', 'legendary_action_prompt')} if returning or confusion else {})), db=db)
    return await _project_ai_control_prompts_for_user(db, session, user_id, response)


def _refresh_fall_hazard(response, landed):
    for field in ('reaction_effect', 'dice_result'):
        effect = response.get(field) or {}
        old = effect.get('hazard') or {}
        if old.get('trigger') == 'fall_damage' and old.get('target_id') == landed['target_id']:
            effect['hazard'] = deepcopy(landed)


def _movement_attacks(movement):
    attacks = [*[entry['result'] for entry in movement.get('opportunity_results', [])],
        *movement.get('opportunity_attacks', [])]
    for ready in movement.get('ready_action_results', []):
        attacks.append(ready)
        attacks.extend(_movement_attacks(ready))
    return attacks
