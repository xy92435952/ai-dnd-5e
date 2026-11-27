"""Interrupt a new Rebuke while retaining its already-settled weapon parent."""
from contextlib import nullcontext
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_active_aftermath_service import FRAME, refresh_aftermath, public_state
from services.combat_command_service import combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_reaction_spell_timing_service import record_reaction_spell
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.retaliation_defense_counterspell_service import identity
from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
from services.hellish_rebuke_service import pay_rebuke, rebuke_save_dc, resolve_paid_enemy_rebuke
from services.combat_core_spell_service import field


def supports_incoming(incoming, combat):
    """Ordinary completed incoming hits; other saved parents need adapters."""
    if incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') not in {None, 'after_damage'}:
        return False
    if incoming.get('damage_source') not in {None, 'weapon'}:
        return False
    if any(key.endswith('_owner_id') or key.startswith(('movement_', 'active_', 'ready_', 'ray_', 'ai_return'))
            or key in {'continuation', 'deferred_hit_effects'} for key in incoming):
        return False
    return not any(state.get(key) for state in (combat.turn_states or {}).values()
        for key in (FRAME, 'pending_legendary_resolution', 'pending_riposte_resolution',
            'pending_commanders_resolution', 'ai_spell_continuation', 'pending_spell'))


def parent_matches(combat, window):
    context = window.cast_state
    if context.get('parent_kind') == 'ai_return_rebuke':
        from services.ai_return_rebuke_counterspell_service import parent_matches as ai_matches
        return ai_matches(combat, window)
    if context.get('parent_kind') == 'riposte_rebuke':
        from services.riposte_defense_counterspell_service import parent_matches as maneuver_matches
        return maneuver_matches(combat, window)
    if context.get('parent_kind') == 'commanders_rebuke':
        from services.commanders_defense_counterspell_service import parent_matches as maneuver_matches
        return maneuver_matches(combat, window)
    if context.get('parent_kind') == 'legendary_rebuke':
        from services.legendary_defense_counterspell_service import parent_matches as boss_matches
        return boss_matches(combat, window)
    if context.get('parent_kind') == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import parent_matches as ray_matches
        return ray_matches(combat, window)
    if context.get('parent_kind') == 'movement_rebuke':
        from services.movement_rebuke_counterspell_service import parent_matches as movement_matches
        return movement_matches(combat, window)
    if context.get('parent_kind') == 'incoming_rebuke':
        return supports_incoming(window.pending_snapshot, combat)
    return identity(get_turn_state(combat, context['parent_id']).get(FRAME)) == context['parent_frame']


def _ordinary_attack_origin(combat, incoming, caster_id):
    actor_id = incoming['attacker_id']
    token = turn_token(combat)
    state = get_turn_state(combat, actor_id)
    attack = state.get('ai_attack_continuation') or {}
    summary = attack.get('incoming_summary') or {}
    if (state.get('ai_start_token') == token and token.endswith(f':{actor_id}')
            and attack.get('target_id') == caster_id and summary.get('paid_hit')
            and summary.get('actor_id') == actor_id and summary.get('target_id') == caster_id):
        return {'actor_id': actor_id, 'turn_token': token, 'summary': deepcopy(summary)}
    return None


def _public_attack(combat, summary):
    public = {key: deepcopy(value) for key, value in summary.items() if key not in {'paid_hit', 'narrations'}}
    public.update(narration=' | '.join(summary['narrations']), next_turn_index=combat.current_turn_index,
        round_number=combat.round_number, entity_positions=deepcopy(combat.entity_positions or {}),
        player_targeted=True, ready_action_results=deepcopy(summary['ready_action_results']))
    return public


async def replay_unanswered_incoming_attack(db, session, combat, combat_id, token):
    from types import SimpleNamespace
    from services.combat_reaction_prompt_service import build_reaction_prompt
    from services.spell_component_service import session_component_others

    if (combat is None or not combat.turn_order or not session.combat_active
            or combat_id != str(combat.id) or token != turn_token(combat)):
        return None
    actor_id = str(combat.turn_order[combat.current_turn_index]['character_id'])
    if not combat.turn_order[combat.current_turn_index].get('is_enemy'):
        return None
    attack = get_turn_state(combat, actor_id).get('ai_attack_continuation') or {}
    caster_id = attack.get('target_id')
    if not caster_id:
        return None
    state = get_turn_state(combat, caster_id)
    incoming = state.get('pending_attack_reaction') or {}
    if incoming.get('attacker_id') != actor_id or not supports_incoming(incoming, combat):
        return None
    origin = _ordinary_attack_origin(combat, incoming, caster_id)
    caster = await db.get(Character, caster_id) if origin else None
    if not caster or str(caster.session_id) != str(session.id):
        return None
    _, available, prompt = build_reaction_prompt(caster, state, caster_id, incoming['attacker_name'],
        actor_id, incoming['incoming_damage'], SimpleNamespace(attack_roll=incoming['events'][0]),
        combat=combat, session=session, component_others=await session_component_others(db, session))
    if not available or not any(row.get('type') == 'hellish_rebuke' for row in prompt.get('options', [])):
        return None
    return {**_public_attack(combat, origin['summary']), 'combat_over': False, 'outcome': None,
        'player_can_react': True, 'reaction_prompt': {**prompt, 'combat_id': str(combat.id)}}


def remember_rebuke(session, combat, caster_id, context, response, *, closing=False):
    origin = context['origin']
    combat_id = str(combat.id)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=combat_id,
        actor_id=caster_id, payload=origin['payload'], response=deepcopy(response))
    if not (attack := context.get('ordinary_attack_origin')):
        return
    from services.ai_counterspell_service import identity as ai_receipt_key

    actor_id, token, summary = attack['actor_id'], attack['turn_token'], attack['summary']
    state = get_turn_state(combat, actor_id)
    continuation = state.get('ai_attack_continuation') or {}
    waiting = bool(response.get('reaction_prompt'))
    finished = bool(closing or response.get('combat_over') or not session.combat_active)
    if not finished and (turn_token(combat) != token or continuation.get('incoming_summary') != summary):
        return
    if not waiting and not finished:
        continuation['return_summary'] = deepcopy(summary)
        state['ai_attack_continuation'] = continuation
        save_turn_state(combat, actor_id, state)
    public = _public_attack(combat, summary)
    public.update(player_can_react=waiting, reaction_prompt=response.get('reaction_prompt'),
        pending_counterspell=bool(response.get('pending_counterspell')), pending_save=waiting,
        pending_defense=bool(response.get('pending_defense')), combat_over=bool(response.get('combat_over')),
        outcome=response.get('outcome'), ai_counter_complete=finished, ai_turn_continues=not waiting and not finished)
    remember_combat_response(session, key=ai_receipt_key(combat_id, token), combat_id=combat_id, actor_id=actor_id,
        payload={'combat_id': combat_id, 'expected_turn_token': token}, response=public)


async def apply_enemy_checkpoint(db, session, caster, checkpoint, response):
    from services.hellish_rebuke_service import apply_paid_enemy_rebuke

    damage, target_state, dice, narration = await apply_paid_enemy_rebuke(db, session, caster, checkpoint)
    response.update(reaction_effect={**response['reaction_effect'], **damage}, target_state=target_state,
        dice_roll=dice, narration=narration)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat',
        content=narration, dice_result=deepcopy(response['reaction_effect'])))


async def finish_incoming_outcome(db, session, combat, response, deferred_lair):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from api.combat._shared import svc

    over, outcome = await check_and_cleanup_combat_outcome(db, session=session,
        session_id=session.id, enemies=list((session.game_state or {}).get('enemies', [])),
        check_combat_over=svc.check_combat_over)
    response.update(combat_over=over, outcome=outcome)
    if not over:
        from api.combat.ai_turn_utils import build_deferred_lair_action_prompt
        response['lair_action_prompt'] = await build_deferred_lair_action_prompt(combat,
            session, db, combat.turn_order or [], deferred_lair)


async def stage(db, session, combat, caster, target, req, incoming, payload):
    from services.instant_counterspell_service import advance, save
    from services.movement_rebuke_counterspell_service import supports, capture_parent
    movement = {}
    if supports(incoming, combat):
        from services.combat_move_continuation_service import refresh_movement_hit_state
        # Normalize the saved settled-hit projection before binding its identity.
        await refresh_movement_hit_state(db, combat, incoming['movement_owner_id'], caster.id, {})
        movement = await capture_parent(db, session, combat, incoming, payload)
    from services.ray_rebuke_counterspell_service import supports as supports_ray, capture_parent as capture_ray
    if supports_ray(incoming, combat):
        movement = await capture_ray(db, session, combat, incoming, payload)
    from services.legendary_rebuke_counterspell_service import supports as supports_boss, capture_parent as capture_boss
    if supports_boss(incoming, combat):
        movement = capture_boss(session, combat, incoming, payload)
    from services.maneuver_rebuke_counterspell_service import supports as supports_maneuver, capture_parent as capture_maneuver
    if supports_maneuver(incoming, combat):
        movement = capture_maneuver(session, combat, incoming, payload)
    from services.ai_return_rebuke_counterspell_service import owns as owns_ai, capture_parent as capture_ai
    if owns_ai(incoming):
        movement = capture_ai(session, combat, incoming)
    owner = incoming.get('active_after_damage_owner_id')
    frame = (get_turn_state(combat, owner).get(FRAME) or {}) if owner else {}
    if owner and (incoming.get('resolution_stage') != 'after_damage'
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or incoming.get('pending_attack_id') != (frame.get('pending') or {}).get('pending_attack_id')
            or str(field(target, 'id')) != incoming.get('attacker_id')):
        raise HTTPException(409, '地狱斥责所属原攻击已经改变，请刷新。')
    if not owner and not movement and not supports_incoming(incoming, combat):
        raise HTTPException(409, '地狱斥责所属伤害流程已改变，请刷新。')
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        mode = getattr(req, 'metamagic', None)
        metamagic = {'metamagic': mode, 'session': session} if mode is not None else {}
        payment = pay_rebuke(caster, req.spell_slot_level, source=req.rebuke_source, **metamagic)
        cast_id = str(uuid4())
        window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
            caster_id=str(caster.id), pending_spell_id=cast_id, pending_snapshot=deepcopy(incoming),
            cast_state={'parent_kind': 'active_rebuke' if owner else 'incoming_rebuke',
                'parent_id': owner, 'parent_frame': identity(frame), 'payment': payment,
                'target_is_enemy': isinstance(target, dict),
                'actor_name': caster.name, 'target_id': str(field(target, 'id')), 'request': req.model_dump(),
                'spell_save_dc': rebuke_save_dc(caster, payment),
                'origin': {'receipt_key': f'reaction:{req.pending_reaction_id}', 'payload': deepcopy(payload)}, **movement},
            stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
                spell_name='Hellish Rebuke', spell_level=payment['slot_level'],
                metamagic=payment.get('metamagic'))])
        if window.cast_state['parent_kind'] == 'incoming_rebuke' and isinstance(target, dict):
            attack = _ordinary_attack_origin(combat, incoming, str(caster.id))
            if attack:
                window.cast_state['ordinary_attack_origin'] = attack
        state = get_turn_state(combat, caster.id)
        record_reaction_spell(combat, caster.id, state)
        state.pop('pending_attack_reaction', None)
        state['pending_defense_cast'] = {'counterspell_id': cast_id}
        save_turn_state(combat, caster.id, state)
        save(session, window)
        await advance(db, session, combat, window)
        response, _ = await continue_cast(db, session, combat, window, initial=True)
    return response


async def continue_cast(db, session, combat, window, *, initial=False):
    if window.cast_state.get('parent_kind') == 'ai_return_rebuke':
        from services.ai_return_rebuke_counterspell_service import continue_cast as continue_ai
        return await continue_ai(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'riposte_rebuke':
        from services.riposte_defense_counterspell_service import continue_cast as continue_maneuver
        return await continue_maneuver(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'commanders_rebuke':
        from services.commanders_defense_counterspell_service import continue_cast as continue_maneuver
        return await continue_maneuver(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'legendary_rebuke':
        from services.legendary_defense_counterspell_service import continue_cast as continue_boss
        return await continue_boss(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import continue_cast as continue_ray
        return await continue_ray(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'movement_rebuke':
        from services.movement_rebuke_counterspell_service import continue_cast as continue_movement
        return await continue_movement(db, session, combat, window)
    return await resolve_cast(db, session, combat, window, initial=initial)


async def resolve_cast(db, session, combat, window, *, initial=False):
    from api.combat.schemas import ReactionRequest
    from services.instant_counterspell_service import matches, project, prompt, record_resolution, save
    from services.combat_reaction_spell_save_service import resolve_paid_character_rebuke
    from services.combat_banishment_service import is_banished
    from services.combat_incoming_attack_service import incoming_damage_source
    from services.incoming_rebuke_absorb_service import supports as supports_absorb
    context, incoming = window.cast_state, window.pending_snapshot
    caster = await db.get(Character, window.caster_id)
    target = await incoming_damage_source(db, session, context['target_id'])
    enemy = bool(context.get('target_is_enemy'))
    caster_owned = bool(caster and str(caster.session_id) == str(session.id))
    target_owned = bool(target and (isinstance(target, dict) if enemy else
        isinstance(target, Character) and str(target.session_id) == str(session.id)))
    valid = bool(caster_owned and target_owned
        and matches(session, combat, window) and not context.get('closing_combat'))
    waiting = bool(window.reactor_id)
    req, origin = ReactionRequest(**context['request']), context['origin']
    payment = context.get('payment') or {'slot_used': '1st', 'slot_level': 1}
    effect = {'type': 'reaction', 'reaction_type': 'hellish_rebuke', 'target_id': context['target_id'],
        **payment, 'damage_dealt': 0}
    response = {'action': 'reaction', 'actor_id': window.caster_id, 'actor_name': context['actor_name'],
        'combat_id': str(combat.id), 'reaction_type': 'hellish_rebuke', 'pending_reaction_id': req.pending_reaction_id,
        'reaction_resolved': not waiting, 'pending_counterspell': waiting, 'pending_save': waiting,
        'reaction_prompt': None, 'reaction_effect': effect, 'dice_result': deepcopy(effect), 'dice_roll': None,
        'turn_state': public_state(combat, window.caster_id),
        'actor_state': build_character_target_state(caster) if caster_owned else None,
        'target_state': build_character_target_state(target) if target_owned and not enemy else None,
        'remaining_slots': dict(caster.spell_slots or {}) if caster_owned else {},
        'narration': '地狱斥责已施放，等待反制；原伤害保留，尚未掷反伤与豁免骰。'}
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if waiting:
            actor = await db.get(Character, window.reactor_id)
            response['reaction_prompt'] = await project(db, session, combat, actor, prompt(window, actor))
        else:
            save(session, window, remove=True)
            if not valid or not target or is_banished(target) or int(field(target, 'hp_current', 0) or 0) <= 0:
                window.outcome = 'cancelled'
            record_resolution(db, session, window)
            state = get_turn_state(combat, window.caster_id)
            if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
                state.pop('pending_defense_cast', None)
                save_turn_state(combat, window.caster_id, state)
            if valid and window.outcome == 'resolved':
                if enemy and supports_absorb(context):
                    from services.hellish_rebuke_service import roll_paid_enemy_rebuke
                    from services.incoming_rebuke_absorb_service import stage as stage_absorb

                    checkpoint = roll_paid_enemy_rebuke(session, context['target_id'],
                        slot_level=payment['slot_level'], spell_save_dc=context['spell_save_dc'])
                    effect.update(counterspelled=False, cancelled=False, counterspell_events=deepcopy(window.events))
                    response['turn_state'] = public_state(combat, window.caster_id)
                    absorbed = await stage_absorb(db, session, combat, caster, target, window, checkpoint, response)
                    if absorbed is not None:
                        return absorbed
                    await apply_enemy_checkpoint(db, session, caster, checkpoint, response)
                elif enemy:
                    damage, target_state, dice, narration = await resolve_paid_enemy_rebuke(db, session, caster,
                        context['target_id'], slot_level=payment['slot_level'], spell_save_dc=context['spell_save_dc'])
                    response.update(reaction_effect={**effect, **damage}, target_state=target_state,
                        dice_roll=dice, narration=narration)
                    db.add(GameLog(session_id=session.id, role='player', log_type='combat',
                        content=narration, dice_result=response['reaction_effect']))
                else:
                    response = await resolve_paid_character_rebuke(db, session=session, combat=combat,
                        caster=caster, target=target, req=req, pending=incoming, command_payload=origin['payload'],
                        spell_save_dc=context['spell_save_dc'], payment=payment)
            else:
                response['narration'] = ('地狱斥责被反制，未产生伤害；保留已付反应与施法资源。'
                    if window.outcome == 'countered' else '地狱斥责已失效，结束本次等待；保留已付资源。')
                db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=response['narration'],
                    dice_result={**effect, 'counterspelled': window.outcome == 'countered', 'cancelled': window.outcome == 'cancelled'}))
            response.update(pending_counterspell=False, turn_state=public_state(combat, window.caster_id))
            response['reaction_effect'].update(counterspelled=window.outcome == 'countered',
                cancelled=window.outcome == 'cancelled', counterspell_events=deepcopy(window.events))
            response['dice_result'] = deepcopy(response['reaction_effect'])
            if context.get('parent_kind') == 'incoming_rebuke' and valid:
                await finish_incoming_outcome(db, session, combat, response, incoming.get('deferred_lair_action'))
        if valid and not initial and context.get('parent_kind') == 'active_rebuke':
            source = await db.get(Character, context['parent_id'])
            frame = deepcopy(get_turn_state(combat, context['parent_id'])[FRAME])
            from services.combat_incoming_attack_service import incoming_damage_source
            original_target = await incoming_damage_source(db, session, frame['pending']['target_id'])
            record = combat_receipt(session, f"damage:{frame['pending']['pending_attack_id']}")
            if not record or record.response is None or source is None or original_target is None:
                raise HTTPException(409, '原攻击回执或参与者已变化，请刷新。')
            response = await refresh_aftermath(db, session=session, combat=combat, character=caster, req=req,
                source=source, target=original_target, frame=frame, root=deepcopy(record.response), response=response)
        remember_rebuke(session, combat, window.caster_id, context, response,
            closing=bool(context.get('closing_combat')))
    return response, CombatUpdate(**response)
