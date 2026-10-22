"""Keep a settled active attack open until both participants finish their saves."""
from copy import deepcopy

from fastapi import HTTPException
from models import Character
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_concentration_service import finish_concentration_check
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


async def aftermath_prompts(db, combat, owner_id, attack_id):
    prompts = concentration_prompts(combat, owner_id, attack_id)
    for state in (await project_pending_reactions(db, combat)).values():
        pending = state.get('pending_attack_reaction') or {}
        if pending.get('active_aftermath_owner_id') == str(owner_id) and pending.get('pending_attack_id') == attack_id:
            prompts.append(pending)
    return prompts


def waiting_flags(prompts):
    return {'pending_save': bool(prompts),
        'pending_concentration': any(item.get('trigger') == 'failed_saving_throw' for item in prompts),
        'pending_retaliation': any(item.get('active_aftermath_owner_id') for item in prompts)}


async def stage_active_concentration(db, combat, actor, pending):
    prompts = await aftermath_prompts(db, combat, actor.id, pending['pending_attack_id'])
    if not prompts:
        return None
    state = get_turn_state(combat, actor.id)
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'pending': deepcopy(pending), 'receipts': []}
    state['pending_attack'] = {**deepcopy(pending), **waiting_flags(prompts)}
    save_turn_state(combat, actor.id, state)
    return prompts[0]


def track_active_defense(combat, owner_id, req):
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
            or req.pending_spell_id or character.concentration != continuation['check']['spell_name']):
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
        check = {**deepcopy(continuation['check']), 'roll_result': deepcopy(save), 'broke': not save['success']}
        log = finish_concentration_check(character, check, str(session.id))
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
    await _broadcast_combat(session, None if root.get('combat_over') else combat,
        CombatUpdate(action='saving_throw', actor_id=str(character.id), actor_name=character.name,
            target_id=str(character.id), target_state=updated, actor_state=updated, narration=log.content,
            concentration_check=log.dice_result, reaction_prompt=response['reaction_prompt'],
            pending_save=response['pending_save'], pending_concentration=response['pending_concentration'],
            pending_retaliation=response['pending_retaliation'], combat_over=root.get('combat_over', False), outcome=root.get('outcome')), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)


async def refresh_aftermath(db, *, session, combat, character, req, source, target, frame, root, response):
    from api.combat.attack_rolls import finish_attack_followups
    owner_id, pending = str(source.id), frame['pending']
    root_key = f'damage:{pending["pending_attack_id"]}'
    prompts = await aftermath_prompts(db, combat, owner_id, pending['pending_attack_id'])
    prompt = next((item for item in prompts if item.get('reactor_character_id') == str(character.id)), None)
    prompt = prompt or next(iter(prompts), None)
    state = get_turn_state(combat, owner_id)
    if prompts:
        state['pending_attack'] = {**deepcopy(pending), **waiting_flags(prompts)}
        save_turn_state(combat, owner_id, state)
    else:
        state.pop(FRAME, None)
        state.pop('pending_attack', None)
        save_turn_state(combat, owner_id, state)
        root.update(await finish_attack_followups(db, session=session, combat=combat, player=source, pending=pending))
        if root['combat_over']:
            from services.combat_source_maneuver_service import refresh_goading_snapshots
            await refresh_goading_snapshots(db, session, root['target_state'], root.get('target_results'))
    waiting = {**waiting_flags(prompts),
        'reaction_prompt': prompt, 'combat_revision': combat_revision_after_commit(db, session),
        'combat_over': root.get('combat_over', False), 'outcome': root.get('outcome')}
    root.update(**waiting, turn_state=public_state(combat, owner_id), class_resources=dict(source.class_resources or {}))
    remember_combat_response(session, key=root_key, combat_id=str(combat.id), actor_id=owner_id,
        payload={'pending_attack_id': pending['pending_attack_id']}, response=root)
    response.update(**waiting, pending_movement=root.get('pending_movement', False),
        turn_state=public_state(combat, character.id))
    key = f'reaction:{req.pending_reaction_id}'
    for origin in frame['receipts']:
        old = combat_receipt(session, origin['key'])
        if not old or old.response is None:
            continue
        actor = source if origin['actor_id'] == str(source.id) else target
        child = {**deepcopy(old.response), **waiting, 'actor_state': build_character_target_state(actor),
            'class_resources': dict(actor.class_resources or {}), 'turn_state': public_state(combat, actor.id)}
        child['target_state'] = {**(child.get('target_state') or {}), **deepcopy(
            root['target_state'] if (child.get('reaction_effect') or {}).get('incoming_attack') else build_character_target_state(actor))}
        if (child.get('reaction_effect') or {}).get('retaliation'):
            child['reaction_effect']['retaliation'] = deepcopy(root['target_state'].get('retaliation'))
        incoming = (child.get('reaction_effect') or {}).get('incoming_attack')
        if incoming:
            incoming['target_state'] = deepcopy(root['target_state'])
        # Receipt replays use dice_result when rendering the log. Keep its
        # saved consequences consistent with the current structured effect.
        for effect_key in ('incoming_attack', 'retaliation'):
            if effect_key in (child.get('dice_result') or {}) and effect_key in (child.get('reaction_effect') or {}):
                child['dice_result'][effect_key] = deepcopy(child['reaction_effect'][effect_key])
        remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
            actor_id=origin['actor_id'], payload=origin['payload'], response=child)
    frame['receipts'].append({'key': key, 'actor_id': str(character.id), 'payload': reaction_command_payload(req)})
    if prompts:
        state = get_turn_state(combat, owner_id)
        state['pending_attack'] = {**deepcopy(pending), **waiting_flags(prompts)}
        state[FRAME] = frame
        save_turn_state(combat, owner_id, state)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=str(character.id),
        payload=reaction_command_payload(req), response=response)
    return response
