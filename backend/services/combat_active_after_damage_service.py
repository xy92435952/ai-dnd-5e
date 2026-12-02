"""Post-damage reactions owned by one settled active weapon attack."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_control_damage_choice_service import (
    KEYS as CONTROL_DAMAGE_KEYS, KIND as CONTROL_DAMAGE_SAVE, accept_control_damage_choice, advance_control_damage_choice,
)
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload, project_pending_reactions
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned

OWNER = 'active_after_damage_owner_id'


def after_context(prompt):
    if prompt.get(OWNER):
        return prompt
    continuation = prompt.get('continuation') or {}
    return continuation if continuation.get(OWNER) else continuation.get('pending_hit') or {}


async def active_after_prompts(db, combat, owner_id, attack_id):
    prompts = []
    for state in (await project_pending_reactions(db, combat)).values():
        for name in ('pending_attack_reaction', 'pending_reaction_save', CONTROL_DAMAGE_KEYS['indomitable'],
                'pending_spell_reaction', CONTROL_DAMAGE_KEYS['bardic']):
            prompt = state.get(name) or {}
            context = after_context(prompt)
            if context.get(OWNER) == str(owner_id) and context.get('pending_attack_id') == attack_id:
                prompts.append(prompt)
    return prompts


def after_events(owner_id, pending, damage, retaliation, hp_before, control_checkpoint=None):
    events = []
    if not pending.get('target_is_enemy') and damage > 0:
        events.append({'target_id': pending['target_id'], 'source_id': str(owner_id),
            'damage': damage, 'damage_source': 'weapon', 'is_ranged': bool(pending.get('is_ranged')),
            'hp_before': hp_before.get(pending['target_id']), **(control_checkpoint or {})})
    if retaliation:
        events.append({'target_id': str(owner_id), 'source_id': pending['target_id'],
            'damage': retaliation.get('damage'), 'damage_source': 'armor_of_agathys', 'is_ranged': False,
            'hp_before': hp_before.get(str(owner_id))})
    return events


async def advance_weapon_control_save(db, *, session, combat, owner_id, pending, target, checkpoint, target_state):
    from services.combat_active_aftermath_service import live_target_state
    prompt = await advance_control_damage_choice(db, session=session, combat=combat, character=target,
        checkpoint=checkpoint, target_state=target_state, origin={OWNER: str(owner_id),
            'pending_attack_id': pending['pending_attack_id'], 'target_id': str(target.id)})
    if not prompt:
        target_state.update(live_target_state(target))
    return prompt


async def advance_after_events(db, session, combat, owner, frame, root=None, *, control_only=False):
    """Called only after earlier damage, defense and save prompts have finished."""
    from services.combat_incoming_attack_service import capture_incoming_hit, offer_after_incoming_damage
    for event in frame.get('after_damage_events', []):
        if event.get('processed') or (control_only and not event.get('control_save_pending')):
            continue
        if event['damage'] is None:
            event['damage'] = ((root or {}).get('target_state') or {}).get('retaliation', {}).get('damage')
        if event['damage'] is None:
            raise HTTPException(409, '原反伤仍未结算，请先完成反伤选择。')
        target, source = await db.get(Character, event['target_id']), await db.get(Character, event['source_id'])
        if not target or not source or any(str(actor.session_id) != str(session.id) for actor in (target, source)):
            raise HTTPException(409, '原伤害参与角色已不属于当前战役。')
        if event.get('control_save_pending'):
            prompt = await advance_weapon_control_save(db, session=session, combat=combat, owner_id=owner.id,
                pending=frame['pending'], target=target, checkpoint=event, target_state=root['target_state'])
            if prompt:
                return prompt
        if control_only:
            continue
        event['processed'] = True
        if event['damage'] <= 0:
            continue
        incoming = capture_incoming_hit(target, attacker_id=source.id, attacker_name=source.name,
            attack_roll={'hit': True}, damage=event['damage'], damage_type=None, is_ranged=event['is_ranged'])
        if event.get('hp_before') is not None:
            incoming['events'][0]['hp_before'] = event['hp_before']
        incoming.update({OWNER: str(owner.id), 'pending_attack_id': frame['pending']['pending_attack_id'],
            'is_attack': event['damage_source'] == 'weapon', 'damage_source': event['damage_source']})
        prompt = await offer_after_incoming_damage(db, session, combat, target, incoming, event['damage'])
        if prompt:
            return (await project_pending_reactions(db, combat))[str(target.id)]['pending_attack_reaction']
    if control_only:
        return None
    from services.combat_active_sweeping_service import advance_active_sweep
    return await advance_active_sweep(db, session, combat, owner, frame)


async def _resolve_control_save(db, session, combat, character, req, user_id, frame, selected):
    from api.deps import assert_can_act
    from services.combat_active_aftermath_service import live_target_state

    identity = str(character.id)
    await assert_can_act(session, user_id, identity, db, require_current_turn=False, allow_incapacitated=True)
    saved = selected['continuation']
    if (saved['turn_token'] != turn_token(combat) or saved['target_id'] != identity
            or str(frame['pending']['target_id']) != identity
            or (req.target_id is not None and str(req.target_id) != identity)):
        raise HTTPException(409, '原受伤豁免目标已改变，请刷新。')
    checkpoint = next((event for event in frame['after_damage_events'] if event['target_id'] == identity
        and (event.get('control_save_phase') or {}).get('waiting', {}).get('id') == req.pending_reaction_id), None)
    if checkpoint is None:
        raise HTTPException(409, '原受伤豁免选择已改变，请刷新。')
    save = accept_control_damage_choice(combat, character, req, checkpoint, selected)
    return {'action': 'saving_throw', 'actor_id': identity, 'actor_name': character.name,
        'target_id': identity, 'target_state': live_target_state(character), 'combat_id': str(combat.id),
        'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id, 'reaction_resolved': True,
        'class_resources': dict(character.class_resources or {}),
        'reaction_effect': {'type': 'condition_damage_save_choice', 'save': deepcopy(save)},
        'narration': f'{character.name}已确认受伤豁免选择。'}


async def finish_active_after_damage(db, *, session_id, req, user_id, resolve_reaction, resolve_other):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _broadcast_combat, _project_combat_event_for_user
    from schemas.ws_events import CombatUpdate
    from services.combat_active_aftermath_service import FRAME, refresh_aftermath, live_target_state
    from services.combat_temporary_hp_service import build_character_target_state
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    state = get_turn_state(combat, req.character_id) if combat else {}
    keys = ('pending_attack_reaction', CONTROL_DAMAGE_KEYS['indomitable'], 'pending_reaction_save', CONTROL_DAMAGE_KEYS['bardic'])
    selected = next((state[name] for name in keys
        if req.pending_reaction_id and (state.get(name) or {}).get('pending_reaction_id') == req.pending_reaction_id), {})
    context = after_context(selected)
    if not context.get(OWNER):
        return await resolve_other(session_id, req, db, user_id)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return replay
    owner_id = context[OWNER]
    frame = deepcopy(get_turn_state(combat, owner_id).get(FRAME) or {})
    pending = frame.get('pending') or {}
    if (req.pending_spell_id or req.combat_id != str(combat.id) or frame.get('combat_id') != str(combat.id)
            or frame.get('turn_token') != turn_token(combat)
            or context.get('pending_attack_id') != pending.get('pending_attack_id')):
        raise HTTPException(409, '伤后反应所属原攻击已经改变，请刷新。')
    character, source = [await db.get(Character, identity) for identity in (req.character_id, owner_id)]
    from services.combat_incoming_attack_service import incoming_damage_source
    target = await incoming_damage_source(db, session, pending['target_id'])
    if target is None or any(actor is None or str(actor.session_id) != str(session.id) for actor in (character, source)):
        raise HTTPException(409, '伤后反应参与角色已不属于当前战役。')
    if selected.get('resolution_stage') in {'before_damage', 'after_damage'} and req.reaction_type != 'decline':
        projected = (await project_pending_reactions(db, combat))[str(character.id)]['pending_attack_reaction']
        if (projected.get('cancellation_reason') != 'participant_absent'
                and req.reaction_type not in {option['type'] for option in projected.get('options', [])}):
            raise HTTPException(409, '该反应不适用于当前伤害，可放弃后继续。')
    continuation = selected.get('continuation') or {}
    with atomic_combat_batch(db):
        if continuation.get('kind') == CONTROL_DAMAGE_SAVE:
            response = await _resolve_control_save(db, session, combat, character, req, user_id, frame, selected)
        else:
            # The inner endpoint owns authorization and the saved trigger. Its
            # normalized target must not change the caller's idempotency payload.
            response = await resolve_reaction(session_id, req.model_copy(deep=True), db, user_id, active_after_damage=True)
        origin = continuation.get('receipt')
        if continuation.get('kind') == 'concentration' and origin:
            record = combat_receipt(session, origin['key'])
            if record and record.response:
                child = deepcopy(record.response)
                incoming = (child.get('reaction_effect') or {}).get('incoming_attack')
                if incoming:
                    incoming['concentration_check'] = deepcopy(response['concentration_check'])
                    remember_combat_response(session, key=origin['key'], combat_id=str(combat.id),
                        actor_id=str(character.id), payload=origin['payload'], response=child)
        event = selected.get('active_rebuke_event')
        settled = (response.get('reaction_effect') or {}).get('incoming_attack')
        from services.combat_active_sweeping_service import record_sweep_damage, record_sweep_concentration
        record_sweep_damage(frame, settled)
        record_sweep_concentration(frame, context, response.get('concentration_check'))
        if event and settled:
            from services.combat_reaction_spell_save_service import finish_rebuke_damage
            if req.reaction_type == 'cutting_words_damage' and not settled.get('cancelled'):
                from services.combat_evasion_service import resolve_save_damage
                event = deepcopy(event)
                rolled = max(0, event['damage_roll']['total'] - response['reaction_effect']['damage_prevented'])
                event['save_damage'] = resolve_save_damage(rolled, save_result=event['save'], save_ability='dex',
                    half_on_save=True, target=character)
            await finish_rebuke_damage(db, session, combat, character, event,
                {**deepcopy(settled), 'reaction_prompt': response.get('reaction_prompt')})
        record = combat_receipt(session, f'damage:{pending["pending_attack_id"]}')
        if not record or record.response is None:
            raise HTTPException(409, '原伤害回执不存在，请刷新。')
        root = deepcopy(record.response)
        root['actor_state'] = build_character_target_state(source)
        root['target_state'] = {**root['target_state'], **live_target_state(target)}
        response['attack_roll_resumed'] = True
        response = await refresh_aftermath(db, session=session, combat=combat, character=character, req=req,
            source=source, target=target, frame=frame, root=root, response=response)
    await commit_revisioned(db, session, session_changed=bool(root.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, None if root.get('combat_over') else combat, CombatUpdate(action='reaction',
        actor_id=req.character_id, reaction_type=req.reaction_type, narration=response.get('narration'),
        target_state=response.get('target_state'), actor_state=response.get('actor_state'),
        reaction_effect=response.get('reaction_effect'), dice_result=response.get('dice_result'),
        sweeping_attack=response.get('sweeping_attack'), target_results=response.get('target_results', []),
        reaction_prompt=response.get('reaction_prompt'), pending_save=response['pending_save'],
        pending_after_damage=response['pending_after_damage'], pending_concentration=response['pending_concentration'],
        pending_retaliation=response['pending_retaliation'], combat_over=root.get('combat_over'), outcome=root.get('outcome')), db=db)
    return await _project_combat_event_for_user(db, session, user_id, response)
