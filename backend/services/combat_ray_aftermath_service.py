"""A paid spell injury owns its reactions across both actors and Ready parents."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from models import Character, CombatState
from services.combat_command_service import combat_receipt, remember_combat_response, replay_for_current_operator
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import project_pending_reactions, reaction_command_payload
from services.combat_turn_state_service import get_turn_state
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY, commit_revisioned

ORIGIN = 'ray_after_origin'
REACTION_FIELDS = ('reaction_type', 'pending_reaction_id', 'reaction_effect', 'dice_roll',
    'actor_state', 'target_state', 'remaining_slots', 'class_resources')


def ray_origin(prompt):
    continuation = prompt.get('continuation') or {}
    return prompt.get(ORIGIN) or continuation.get(ORIGIN) or (continuation.get('pending_hit') or {}).get(ORIGIN)


async def waiting_ray_prompt(db, combat, origin):
    for state in (await project_pending_reactions(db, combat)).values():
        for key in ('pending_attack_reaction', 'pending_indomitable', 'pending_reaction_save'):
            prompt = state.get(key) or {}
            if ray_origin(prompt) == origin:
                return prompt
    return None


async def advance_ray_aftermath(db, *, session, combat, checkpoint, application, origin, caster_name, spell_name,
        spell=None, attack_roll=None):
    from services.combat_incoming_attack_service import capture_incoming_hit, offer_after_incoming_damage
    from services.combat_ray_concentration_service import finish_ray_concentration
    target = await db.get(Character, origin['target_id'])
    after = checkpoint.get('aftermath')
    if after is None:
        origin = {**deepcopy(origin), 'event_id': uuid4().hex}
        after = checkpoint['aftermath'] = {'origin': origin}
        from services.combat_spell_damage_type_service import resolve_spell_damage_type
        from services.combat_spell_roll_service import spell_attack_is_ranged
        incoming = capture_incoming_hit(target, attacker_id=origin['caster_id'], attacker_name=caster_name,
            attack_roll=attack_roll or {'hit': True}, damage=application.target_state['damage'],
            damage_type=resolve_spell_damage_type(spell_name, spell) if spell else 'fire',
            is_ranged=spell_attack_is_ranged(spell) if spell else True)
        incoming.update({ORIGIN: origin, 'movement_owner_id': origin.get('movement_owner_id'),
            'damage_source': 'spell', 'spell_name': spell_name})
        if origin.get('family') in {'single', 'single_ready', 'single_ai', 'single_ready_ai'}:
            incoming['is_attack'] = True
        elif origin.get('family') in {'ready_damage', 'acid', 'acid_ready', 'acid_ai', 'acid_ready_ai',
                'area', 'area_ready', 'area_ai', 'area_ready_ai',
                'missile', 'missile_ready', 'missile_ai', 'missile_ready_ai'}:
            incoming['is_attack'] = bool(attack_roll)
        else:
            incoming['ray_progress'] = {'current': origin['ray_index'] + 1, 'total': origin['ray_total']}
        await offer_after_incoming_damage(db, session, combat, target, incoming, application.target_state['damage'])
    await finish_ray_concentration(db, session, combat, target, checkpoint, None, origin['caster_id'])
    application.target_state = deepcopy(checkpoint['application']['target_state'])
    application.target_new_hp = target.hp_current
    prompt = await waiting_ray_prompt(db, combat, after['origin'])
    if prompt:
        from services.combat_hazard_decision_service import public_hazard_choices
        return {**public_hazard_choices(prompt), 'ray_wait_kind': 'after_damage'}
    return None


async def refresh_ray_aftermath_receipts(db, session, combat, sequence, progress):
    """Refresh progress without substituting another actor's reaction dice."""
    from services.combat_temporary_hp_service import build_character_target_state
    rebuke = None
    for receipt in sequence.get('aftermath_receipts', []):
        stored = combat_receipt(session, receipt['key'])
        if not stored or not stored.response:
            continue
        answer = deepcopy(stored.response)
        answer.update(deepcopy(receipt.get('reaction_response') or {}))
        # The ordered server-owned command chain retains the cast key even
        # after public prompts have dropped their private continuations. Bind
        # only that cast's target-side save receipts, never a defense or a
        # second creature's return Rebuke, and retain each choice's own die.
        effect = answer.get('reaction_effect') or {}
        if receipt['payload'].get('reaction_type') == 'hellish_rebuke':
            rebuke = (deepcopy(answer) if stored.combat_id == str(combat.id)
                and stored.actor_character_id == receipt['actor_id']
                and effect.get('reaction_type') == 'hellish_rebuke' and effect.get('target_id') else None)
        elif (rebuke and stored.combat_id == str(combat.id)
                and stored.actor_character_id == receipt['actor_id'] == rebuke['reaction_effect']['target_id']
                and effect.get('reaction_type') == 'hellish_rebuke'
                and receipt['payload'].get('reaction_type') in {'bardic_reaction_save', 'indomitable', 'decline'}
                and receipt['payload'].get('target_id') in {None, receipt['actor_id']}):
            answer['reaction_effect'] = deepcopy(rebuke['reaction_effect'])
            answer['narration'] = rebuke.get('narration', answer.get('narration'))
        for key in ('pending_defense', 'pending_concentration', 'pending_after_damage', 'pending_save',
                'combat_over', 'outcome', 'target_results', 'caster_state', 'dice_detail', 'dice_result', 'damage',
                'return_spell', 'banishment_return'):
            if key in progress:
                answer[key] = deepcopy(progress[key])
        prompt = progress.get('reaction_prompt')
        if progress.get('return_spell'):
            from services.combat_banishment_return_spell_service import spell_return_fields
            answer.update(spell_return_fields(progress))
        else:
            answer['reaction_prompt'] = deepcopy(prompt) if (prompt or {}).get('reactor_character_id') == receipt['actor_id'] else None
        actor = await db.get(Character, receipt['actor_id'])
        if actor:
            answer.update(actor_id=str(actor.id), actor_name=actor.name,
                actor_state=build_character_target_state(actor), remaining_slots=dict(actor.spell_slots or {}),
                class_resources=dict(actor.class_resources or {}))
        target_id = (answer.get('target_state') or {}).get('target_id')
        target = await db.get(Character, target_id) if target_id else None
        if target:
            answer['target_state'].update(build_character_target_state(target))
        if target_id:
            answer['target_id'] = target_id
            answer['target_new_hp'] = answer['target_state'].get('hp_current', answer['target_state'].get('new_hp'))
        remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
            actor_id=receipt['actor_id'], payload=receipt['payload'], response=answer)


async def finish_ray_aftermath(db, *, session_id, req, user_id, resolve_reaction, resolve_other, saved_rebuke=None):
    from api.deps import get_session_or_404, assert_session_access
    from api.combat._shared import _project_combat_event_for_user, _broadcast_combat
    from api.combat.schemas import ReactionRequest
    from schemas.ws_events import CombatUpdate
    from services.combat_ray_concentration_service import load_ray_frame, continue_ray_frame
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
    state = get_turn_state(combat, req.character_id) if combat else {}
    selected = next((state[name] for name in ('pending_attack_reaction', 'pending_indomitable', 'pending_reaction_save')
        if req.pending_reaction_id and (state.get(name) or {}).get('pending_reaction_id') == req.pending_reaction_id), {})
    if saved_rebuke is not None:
        selected = deepcopy(saved_rebuke.pending_snapshot)
    origin = ray_origin(selected)
    if not origin:
        return await resolve_other(session_id, req, db, user_id)
    payload, key = reaction_command_payload(req), f'reaction:{req.pending_reaction_id}'
    replay = None if saved_rebuke is not None else await replay_for_current_operator(db, session, user_id, key, payload)
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)
    frame, context, pending = load_ray_frame(combat, origin)
    ready_damage = origin.get('family') == 'ready_damage'
    area = origin.get('family') in {'area', 'area_ready', 'area_ai', 'area_ready_ai'}
    acid = origin.get('family') in {'acid', 'acid_ready', 'acid_ai', 'acid_ready_ai'}
    darts = origin.get('family') in {'missile', 'missile_ready', 'missile_ai', 'missile_ready_ai'}
    single = origin.get('family') in {'single', 'single_ready', 'single_ai', 'single_ready_ai'}
    seq = context if ready_damage else pending.get('area_sequence' if area else 'single_attack' if single else 'missile_sequence' if darts else 'acid_sequence' if acid else 'ray_sequence') or {}
    checkpoint = (context.get('damage_concentration') if ready_damage else pending.get('area_damage' if area else 'single_damage' if single else 'missile_damage' if darts else 'acid_damage' if acid else 'ray_damage')) or {}
    after = checkpoint.get('aftermath') or {}
    if (req.pending_spell_id or req.combat_id != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('combat_id', str(combat.id)) != str(combat.id)
            or (not ready_damage and not single and seq.get('index') != origin['target_index' if area or acid or darts else 'ray_index'])
            or (single and (not origin.get('hit_id') or seq.get('hit_id') != origin['hit_id']
                or seq.get('target_id') != origin['target_id']))
            or (ready_damage and (context.get('completed_ready_result') or {}).get('target_id') != origin['target_id'])
            or after.get('origin') != origin):
        raise HTTPException(409, '伤后反应所属法术已经改变，请刷新。')
    if saved_rebuke is None and selected.get('resolution_stage') in {'before_damage', 'after_damage'} and req.reaction_type != 'decline':
        projected = (await project_pending_reactions(db, combat))[req.character_id]['pending_attack_reaction']
        if (projected.get('cancellation_reason') != 'participant_absent'
                and req.reaction_type not in {option['type'] for option in projected.get('options', [])}):
            raise HTTPException(409, '该反应不适用于当前伤害，可放弃后继续。')
    if saved_rebuke is None and req.reaction_type == 'hellish_rebuke':
        from services.ray_rebuke_counterspell_service import supports
        # An absent participant cancels the unstarted reaction through the
        # original ray finisher; it never creates a new paid counter window.
        if supports(selected, combat) and projected.get('cancellation_reason') != 'participant_absent':
            return await resolve_reaction(session_id, req, db, user_id, ray_after_damage=True)
    primary = await db.get(Character, origin['target_id'])
    if not primary or str(primary.session_id) != str(session.id):
        raise HTTPException(409, '原射线目标已离场，请刷新。')
    after.setdefault('request', req.model_dump())
    root_req = ReactionRequest(**after['request'])
    receipts = seq.setdefault('aftermath_receipts', [])
    if not any(receipt['key'] == key for receipt in receipts):
        receipts.append({'key': key, 'actor_id': req.character_id, 'payload': payload})
    with (nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)):
        child = await resolve_reaction(session_id, req.model_copy(deep=True), db, user_id, ray_after_damage=True)
        if saved_rebuke is not None and child.get('pending_counterspell'):
            # A second, independently paid spell still owns this injury.
            # Keep the ray cursor and all later attacks in the saved frame.
            return child
        event = selected.get('ray_rebuke_event')
        settled = (child.get('reaction_effect') or {}).get('incoming_attack')
        if event and settled:
            from services.combat_reaction_spell_save_service import finish_rebuke_damage
            actor = await db.get(Character, req.character_id)
            if req.reaction_type == 'cutting_words_damage' and not settled.get('cancelled'):
                from services.combat_evasion_service import resolve_save_damage
                event = deepcopy(event)
                rolled = max(0, event['damage_roll']['total'] - child['reaction_effect']['damage_prevented'])
                event['save_damage'] = resolve_save_damage(rolled, save_result=event['save'], save_ability='dex', half_on_save=True, target=actor)
            await finish_rebuke_damage(db, session, combat, actor, event,
                {**deepcopy(settled), 'reaction_prompt': child.get('reaction_prompt')})
        # Resuming the parent updates its ray receipts. Preserve each child's
        # own target and dice, including updates from its newly settled save.
        for receipt in receipts:
            stored = combat_receipt(session, receipt['key'])
            if stored and stored.response:
                receipt['reaction_response'] = {k: deepcopy(stored.response[k])
                    for k in REACTION_FIELDS if k in stored.response}
        root_record = combat_receipt(session, f'reaction:{root_req.pending_reaction_id}')
        effect = {**deepcopy(root_record.response.get('reaction_effect') or {}), 'hit_blocked': False}
        progress = await continue_ray_frame(db, session=session, combat=combat, character=primary, req=root_req,
            origin=origin, frame=frame, context=context, pending=pending, effect=effect, user_id=user_id)
        answer = {**progress, **{k: deepcopy(child[k]) for k in REACTION_FIELDS if k in child},
            'narration': child.get('narration', '') + '\n' + progress.get('narration', '')}
        remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=req.character_id,
            payload=payload, response=answer)
        await refresh_ray_aftermath_receipts(db, session, combat, seq, progress)
        answer = combat_receipt(session, key).response
    await commit_revisioned(db, session, session_changed=bool(answer.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=req.character_id,
        reaction_type=req.reaction_type, narration=answer.get('narration'), reaction_effect=answer.get('reaction_effect'),
        actor_state=answer.get('actor_state'), caster_state=answer.get('caster_state'), target_state=answer.get('target_state'),
        target_results=answer.get('target_results', []), reaction_prompt=progress.get('reaction_prompt'),
        pending_save=answer.get('pending_save', False), combat_over=answer.get('combat_over', False), outcome=answer.get('outcome')), db=db)
    return await _project_combat_event_for_user(db, session, user_id, answer)
