"""Adapt paid AI casts to the shared, persistent instantaneous reaction stack."""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import asdict
from uuid import uuid4

from fastapi import HTTPException

from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response, replay_combat_response,
)
from services.combat_core_spell_service import field
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import INSTANCE_KEY
from services.instant_counterspell_service import advance, save, prompt, record_resolution, root_pending, matches
from services.long_casting_counterspell_service import _actors, _side, counterspell_reason


AI_AREA_FALL_RECEIPT_BOUND = 'area_fall_ai_receipt_bound'
_AREA_FALL_MISMATCH = '原AI雷鸣波的坠落等待或回执已改变，请刷新。'
_AREA_FALL_WAIT = ('trigger', 'pending_reaction_id', 'reactor_character_id',
    'movement_owner_id', 'instant_spell_id')


class AiCounterspellPending(Exception):
    def __init__(self, window):
        self.window = window
        super().__init__('Waiting for a counterspell against a paid AI cast')


def identity(combat_id, token):
    return f'ai-counterspell:{combat_id}:{token}'


def is_ai_area_fall_prompt(prompt):
    return bool(prompt and prompt.get('area_push_pending')
        and (prompt.get('area_push_fall') or prompt.get('area_push_feather_fall_counterspell')))


def current_ai_area_fall_prompt(combat, actor_id, token):
    if combat is None:
        return None
    continuation = get_turn_state(combat, actor_id).get('ai_spell_continuation') or {}
    if continuation.get('turn_token') != token:
        return None
    sequence = (continuation.get('hit_resolution') or {}).get('area_sequence') or {}
    push = sequence.get('push_state') or {}
    index, targets = push.get('index'), push.get('targets') or []
    if (sequence.get('phase') != 'displacements' or push.get('family') != 'area_ai'
            or push.get('caster_id') != str(actor_id) or type(index) is not int or not 0 <= index < len(targets)):
        return None
    prompt = ((push.get('progress') or {}).get(targets[index]) or {}).get('waiting_prompt')
    return prompt if is_ai_area_fall_prompt(prompt) else None


async def require_ai_area_fall_wait(db, session, combat, actor_id, token, prompt):
    """Validate the current fall against the paid Thunderwave displacement."""
    from services.combat_area_push_continuation_service import require_area_push_parent
    from services.combat_area_push_fall_service import require_area_push_fall, require_area_push_fall_hazard
    from services.combat_area_spell_service import require_area_plan
    from services.combat_hazard_control_save_service import hazard_fall_save_key
    from services.combat_movement_frame_service import movement_frame

    def same_wait(candidate):
        return candidate and all(candidate.get(key) == prompt.get(key) for key in _AREA_FALL_WAIT)

    current = current_ai_area_fall_prompt(combat, actor_id, token)
    if not is_ai_area_fall_prompt(prompt) or not same_wait(current) or not session.combat_active:
        raise HTTPException(409, _AREA_FALL_MISMATCH)
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    if (not 0 <= index < len(order) or str(order[index].get('character_id')) != str(actor_id)
            or turn_token(combat) != token):
        raise HTTPException(409, _AREA_FALL_MISMATCH)
    owner, reactor = prompt.get('movement_owner_id'), prompt.get('reactor_character_id')
    if not owner or not reactor or not prompt.get('pending_reaction_id'):
        raise HTTPException(409, _AREA_FALL_MISMATCH)
    frame = movement_frame(combat, owner, 0)
    source = (frame or {}).get('source') or {}
    if (source.get('family') != 'area_ai' or source.get('caster_id') != str(actor_id)
            or not same_wait(frame.get('prompt'))):
        raise HTTPException(409, _AREA_FALL_MISMATCH)
    _, _, _, parent = await require_area_push_parent(db, session, combat, owner, frame)
    pending = frame['pending']
    if (frame['cast_state'].get('origin') != {'source': 'ai_spell'}
            or pending.get('area_spell_policy') != 1 or pending.get('ready_cast')
            or require_area_plan(pending).get('kind') != 'thunderwave'
            or not (pending.get('area_sequence') or {}).get('shared_damage')):
        raise HTTPException(409, _AREA_FALL_MISMATCH)
    state = get_turn_state(combat, reactor)
    if prompt.get('area_push_feather_fall_counterspell'):
        if not same_wait(state.get('pending_spell_reaction')):
            raise HTTPException(409, _AREA_FALL_MISMATCH)
    elif prompt.get('_area_push_fall_concentration'):
        saved = state.get(hazard_fall_save_key(prompt)) or {}
        if saved.get('pending_reaction_id') != prompt['pending_reaction_id'] or reactor != owner:
            raise HTTPException(409, _AREA_FALL_MISMATCH)
        origin = saved.get('continuation') or {}
        require_area_push_fall_hazard(combat, origin.get('hazard_parent', origin), wait_id=prompt['pending_reaction_id'])
    else:
        saved = state.get('pending_attack_reaction')
        if not same_wait(saved):
            raise HTTPException(409, _AREA_FALL_MISMATCH)
        require_area_push_fall(combat, saved)
    return parent


def remember_result(session, combat, actor_id, token, result, *, saved=None, allow_new_defense=False, complete=False):
    key = identity(str(combat.id), token)
    hazard_wait = (result.get('reaction_prompt') or {}).get('enemy_hazard_absorb_counterspell')
    if not (allow_new_defense or hazard_wait or (saved or {}).get(AI_AREA_FALL_RECEIPT_BOUND)
            or (saved or {}).get('counterspell_id') or combat_receipt(session, key)):
        return result
    answer = {**deepcopy(result), 'ai_counter_complete': bool(
        complete or not session.combat_active or turn_token(combat) != token)}
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
        payload={'combat_id': str(combat.id), 'expected_turn_token': token}, response=answer)
    # The private digest travels with the paid area frame. A preexisting frame
    # without this binding may have been saved before first receipts were written.
    if current_ai_area_fall_prompt(combat, actor_id, token) and is_ai_area_fall_prompt(answer.get('reaction_prompt')):
        state = get_turn_state(combat, actor_id)
        continuation = state['ai_spell_continuation']
        continuation[AI_AREA_FALL_RECEIPT_BOUND] = combat_command_fingerprint(answer)
        save_turn_state(combat, actor_id, state)
    if hazard_wait:
        from services.combat_area_enemy_hazard_ai_service import ai_area_hazard_prompt, bind_ai_area_hazard

        if ai_area_hazard_prompt(answer['reaction_prompt']):
            bind_ai_area_hazard(session, combat, answer['reaction_prompt'])
    if result.get('ai_turn_continues'):
        state = get_turn_state(combat, actor_id)
        state['ai_spell_return_prefix'] = {'turn_token': token, 'results': [deepcopy(result)]}
        save_turn_state(combat, actor_id, state)
    return result


async def replay_turn(db, session, combat, req, user_id):
    combat_id = req.combat_id or (str(combat.id) if combat else None)
    token = req.expected_turn_token or (turn_token(combat) if combat and combat.turn_order else None)
    record = combat_receipt(session, identity(combat_id, token)) if combat_id and token else None
    from services.enemy_riposte_weapon_absorb_service import require_ai_replay

    if record is None:
        require_ai_replay(session, combat, combat_id, token, None)
        from services.rebuke_counterspell_service import replay_unanswered_incoming_attack
        return await replay_unanswered_incoming_attack(db, session, combat, combat_id, token)
    active_area_fall = None
    if combat and str(combat.id) == combat_id:
        order, index = combat.turn_order or [], combat.current_turn_index or 0
        if 0 <= index < len(order) and turn_token(combat) == token:
            current_actor = str(order[index].get('character_id'))
            active_area_fall = current_ai_area_fall_prompt(combat, current_actor, token)
            if active_area_fall and record.actor_character_id != current_actor:
                raise HTTPException(409, _AREA_FALL_MISMATCH)
    from models import Character
    actor = await db.get(Character, record.actor_character_id)
    if actor:
        from api.deps import assert_can_act
        await assert_can_act(session, user_id, actor.id, db, require_current_turn=False, allow_incapacitated=True)
    if record.response is None:
        raise HTTPException(409, '该AI施法回合已处理，详细回执已过期；请刷新战斗状态。')
    if record.combat_id != combat_id:
        raise HTTPException(409, '原AI施法所属战斗已改变，请刷新。')
    response = replay_combat_response(record, {'combat_id': combat_id, 'expected_turn_token': token})
    from services.combat_wild_magic_ready_service import AI_READY_WILD_RECEIPT, replay_ai_ready_wild_wait
    if binding := response.get(AI_READY_WILD_RECEIPT):
        return replay_ai_ready_wild_wait(session, combat, record, token, binding)
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION, player_spell_is_waiting
    if response.get(MANUAL_AI_COMPLETION) and not player_spell_is_waiting(response):
        return None  # A completed player action is not the whole AI turn after another handoff.
    from services.enemy_allied_ai_weapon_absorb_service import require_waiting_replay
    await require_waiting_replay(db, session, combat, record, response)
    riposte_wait = require_ai_replay(session, combat, combat_id, token, response)
    if riposte_wait and not (req.combat_id and req.expected_turn_token):
        return None  # Token-less callers still resolve the blocking reaction before retrying.
    current_prompt = response.get('reaction_prompt') or {}
    continuation = (get_turn_state(combat, record.actor_character_id).get('ai_spell_continuation') or {}) if combat else {}
    area_fall = (active_area_fall
        or is_ai_area_fall_prompt(current_prompt) and continuation.get(AI_AREA_FALL_RECEIPT_BOUND))
    if area_fall:
        if (combat is None or str(combat.id) != combat_id or response.get('actor_id') != record.actor_character_id
                or response.get('ai_counter_complete') or not response.get('pending_movement')):
            raise HTTPException(409, _AREA_FALL_MISMATCH)
        parent = await require_ai_area_fall_wait(db, session, combat, record.actor_character_id, token, current_prompt)
        digest = parent.get(AI_AREA_FALL_RECEIPT_BOUND)
        if digest is not None and digest != combat_command_fingerprint(response):
            raise HTTPException(409, _AREA_FALL_MISMATCH)
        from services.ai_spell_enemy_shield_service import require_paid_ai_shield_receipts
        require_paid_ai_shield_receipts(session, combat, record.actor_character_id, parent)
        if current_prompt.get('area_push_feather_fall_counterspell'):
            from services.area_push_feather_fall_counterspell_service import require_origin_receipt
            from services.instant_counterspell_service import windows
            window = windows(session).get(current_prompt.get('instant_spell_id'))
            if window is None:
                raise HTTPException(409, _AREA_FALL_MISMATCH)
            await require_origin_receipt(db, session, window, combat=combat)
        return response
    if combat and combat.turn_order and not response.get('ai_counter_complete') and turn_token(combat) == token:
        from services.combat_slow_spell_delay_service import AI_PLAYER_COMPLETION
        player_completion = get_turn_state(combat, record.actor_character_id).get(AI_PLAYER_COMPLETION) or {}
        if player_completion.get('turn_token') == token:
            spell_receipt = combat_receipt(session, f"spell-confirm:{player_completion['pending_spell_id']}")
            if (not spell_receipt or spell_receipt.combat_id != combat_id
                    or spell_receipt.actor_character_id != record.actor_character_id or spell_receipt.response is None):
                raise HTTPException(409, '原玩家施法的AI接手回执已改变，请刷新。')
            if not player_spell_is_waiting(spell_receipt.response):
                return None
            return {**response, **deepcopy(spell_receipt.response)}
    if not response.get('ai_counter_complete') and response.get('ai_turn_continues'):
        return None
    from services.ai_spell_enemy_shield_service import (
        FLAGS as AI_SHIELD_FLAGS, KINDS as AI_SHIELDS, require_ai_shield_origin, require_paid_ai_shield_receipts,
    )
    from services.enemy_spell_shield_counterspell_service import ABSORB_EFFECTS, EFFECTS
    from services.combat_area_enemy_hazard_ai_service import ai_area_hazard_prompt
    if ai_area_hazard_prompt(current_prompt):
        from services.enemy_hazard_absorb_service import require_origin_receipt
        from services.instant_counterspell_service import windows

        window = windows(session).get(current_prompt.get('instant_spell_id'))
        if combat is None or window is None:
            raise HTTPException(409, '原AI雷鸣波的地格反制等待已改变，请刷新。')
        await require_origin_receipt(db, session, combat, window)
    elif current_prompt.get('return_feather_fall_counterspell') and current_prompt.get('hazard_target_id'):
        from services.enemy_return_feather_fall_service import require_enemy_return_origin
        from services.instant_counterspell_service import windows

        window = windows(session).get(current_prompt.get('instant_spell_id'))
        if combat is None or window is None:
            raise HTTPException(409, '原AI回合的返场羽落等待已改变，请刷新。')
        require_enemy_return_origin(session, combat, window)
    elif not AI_SHIELD_FLAGS.isdisjoint(current_prompt):
        from services.instant_counterspell_service import windows
        window = windows(session).get(current_prompt.get('instant_spell_id'))
        if combat is None or window is None:
            raise HTTPException(409, '原AI法术的敌方防御反制等待已改变，请刷新。')
        require_ai_shield_origin(session, combat, window)
    elif combat and session.combat_active and not response.get('ai_counter_complete') and current_prompt:
        saved = get_turn_state(combat, record.actor_character_id).get('ai_spell_continuation') or {}
        hit = saved.get('hit_resolution') or {}
        if any(effect.get('source') in AI_SHIELDS for key in (EFFECTS, ABSORB_EFFECTS) for effect in hit.get(key, [])):
            require_paid_ai_shield_receipts(session, combat, record.actor_character_id, saved)
    return response


async def waiting_result(db, session, combat, window):
    actors = await _actors(db, session)
    actor = actors.get(window.reactor_id)
    from services.instant_counterspell_service import project
    current_prompt = await project(db, session, combat, actor, prompt(window, actor))
    context = window.cast_state['context']
    return {'action': 'reaction_prompt', 'pending_save': True, 'pending_counterspell': True,
        'actor_id': window.caster_id, 'actor_name': window.cast_state['actor_name'],
        'narration': f"{window.cast_state['actor_name']}正在施放{context['spell_name']}，等待反制法术选择。",
        'damage': 0, 'target_id': context['spell_target'], 'player_targeted': True,
        'player_can_react': True, 'reaction_prompt': current_prompt,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'combat_over': False, 'outcome': None, 'entity_positions': deepcopy(combat.entity_positions or {})}


async def cancelled_resolution(db, session, caster, window):
    from services.combat_ai_spell_models import AiSpellResolution
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    current = (field(caster, 'class_resources', {}) or {}).get(INSTANCE_KEY, {})
    if window.concentration_id and current.get('id') == window.concentration_id:
        await set_concentration_with_cleanup(db, session, caster, None, caster_id=window.caster_id)
        if isinstance(caster, dict):
            # Enemy actors are snapshots; persist only the transition, retaining
            # costs and effect cleanup written since this snapshot was read.
            state = session.game_state or {}
            enemies = deepcopy(state.get('enemies', []))
            for enemy in enemies:
                if str(enemy.get('id')) == window.caster_id:
                    enemy['concentration'] = None
                    enemy['class_resources'] = {**(enemy.get('class_resources') or {}),
                        INSTANCE_KEY: deepcopy(caster['class_resources'][INSTANCE_KEY])}
            session.game_state = {**state, 'enemies': enemies}
    context = window.cast_state['context']
    from services.artificer_initiate_service import AI_ACTION_SOURCE
    resource_text = '施法资源' if (window.pending_snapshot.get('decision') or {}).get(AI_ACTION_SOURCE) else '法术位及材料'
    message = (f'法术被反制，未产生效果；保留已付动作、{resource_text}。' if window.outcome == 'countered'
        else '原施法已失效，结束等待并保留已付资源。')
    return AiSpellResolution(spell_name=context['spell_name'], spell_level=context['spell_level'],
        spell_target=context['spell_target'], spell_data=deepcopy(context['spell_data']),
        is_cantrip=context['spell_data'].get('level', 0) == 0, mechanical_narration=message,
        dice_detail={'counterspelled': window.outcome == 'countered', 'cancelled': True,
            'counterspell_events': deepcopy(window.events)})


async def stage(db, *, session, combat, caster, actor_name, context, origin):
    from services.monster_spellcasting_service import grant_cast_is_observable
    from services.spell_component_service import subtle_spell_components
    spell = context['spell_data']
    if (context.get('metamagic') == 'subtle' and not subtle_spell_components(spell)
            or not grant_cast_is_observable(spell, context.get('_monster_spell_grant'))):
        return None
    caster_id = str(field(caster, 'id'))
    frame = LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side=_side(caster),
        spell_name=context['spell_name'], spell_level=context['spell_level'])
    actors = await _actors(db, session)
    if not any(identity != caster_id and not counterspell_reason(session, combat, actor, frame, actors)
            for identity, actor in actors.items()):
        return None
    counter_id = str(uuid4())
    origin['counterspell_id'] = counter_id
    origin['counter_resolution'] = deepcopy(context)
    token = turn_token(combat)
    window = InstantCounterWindow(engine='ai', combat_id=str(combat.id), turn_token=token,
        caster_id=caster_id, pending_spell_id=counter_id, pending_snapshot=deepcopy(origin),
        cast_state={'actor_name': actor_name, 'context': deepcopy(context),
            'origin': {'receipt_key': identity(str(combat.id), token),
                'payload': {'combat_id': str(combat.id), 'expected_turn_token': token}}},
        concentration_id=(field(caster, 'class_resources', {}) or {}).get(INSTANCE_KEY, {}).get('id')
            if context['spell_data'].get('concentration') and context.get('_slow_spell_roll', 0) <= 10 else None,
        stack=[frame])
    state = get_turn_state(combat, caster_id)
    from services.combat_spell_roll_service import spell_action_cost
    action = spell_action_cost(context['spell_data'])
    state['bonus_action_used' if action == 'bonus' else 'action_used'] = True
    if action == 'bonus':
        state['bonus_spell_cast'] = True
    elif context['spell_data'].get('level', 0):
        state['leveled_action_spell_cast'] = True
    state['ai_spell_continuation'] = deepcopy(origin)
    save_turn_state(combat, caster_id, state)
    await advance(db, session, combat, window)
    if window.reactor_id:
        raise AiCounterspellPending(window)
    save(session, window, remove=True)
    record_resolution(db, session, window)
    return await cancelled_resolution(db, session, caster, window) if window.outcome != 'resolved' else None


async def continue_cast(db, session, combat, window):
    if window.reactor_id:
        result = await waiting_result(db, session, combat, window)
    else:
        from api.combat.ai_turn_context import build_ai_turn_context
        from api.combat.ai_turn_spell import handle_ai_spell_action
        from services.state_revision_service import COMBAT_BATCH_KEY, atomic_combat_batch
        actors = await _actors(db, session)
        caster = actors.get(window.caster_id)
        saved = deepcopy(root_pending(combat, window) or window.pending_snapshot)
        finish_turn = matches(session, combat, window) and caster is not None and not window.cast_state.get('closing_combat')
        context = window.cast_state['context']
        if window.outcome == 'resolved' and context.get('spell_target') and not context['spell_data'].get('aoe'):
            from services.banishment_world_service import present_in_scene
            from services.combat_acid_splash_service import is_acid_splash
            from services.metamagic_service import TWINNED_CURE_WOUNDS

            twinned = context['spell_data'].get(TWINNED_CURE_WOUNDS)
            # Legacy non-core Acid contexts stored an empty target_ids list;
            # only their original spell_target may supply that single target.
            targets = ((context.get('target_ids') or [context['spell_target']])
                if (twinned or is_acid_splash(context['spell_data'])
                    or (context.get('magic_missile_plan') or {}).get('version') == 2)
                else [context['spell_target']])
            if any(actors.get(str(identity)) is None or not present_in_scene(actors[str(identity)], session)
                    for identity in targets):
                window.outcome = 'cancelled'
            elif caster is not None:
                from services.combat_ai_cure_wounds_service import (
                    AI_DISTANT_CURE, paid_distant_target_valid, paid_twinned_targets_valid,
                )
                enemies = list((session.game_state or {}).get('enemies', []))
                if twinned and not await paid_twinned_targets_valid(db, session, combat, caster, context, enemies):
                    window.outcome = 'cancelled'
                elif context.get(AI_DISTANT_CURE) and not await paid_distant_target_valid(
                        db, session, combat, caster, context, enemies):
                    window.outcome = 'cancelled'
        save(session, window, remove=True)
        record_resolution(db, session, window)
        if window.outcome == 'cancelled' and not finish_turn:
            resolution = await cancelled_resolution(db, session, caster, window)
            state = get_turn_state(combat, window.caster_id)
            if (state.get('ai_spell_continuation') or {}).get('counterspell_id') == window.pending_spell_id:
                state.pop('ai_spell_continuation', None)
                save_turn_state(combat, window.caster_id, state)
            result = {'actor_id': window.caster_id, 'actor_name': window.cast_state['actor_name'],
                'damage': 0, 'narration': resolution.mechanical_narration, 'pending_save': False,
                'cancelled': True, 'dice_result': resolution.dice_detail,
                'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
                'combat_over': not session.combat_active, 'outcome': None}
        else:
            if window.outcome in {'countered', 'cancelled'}:
                saved['completed_resolution'] = asdict(await cancelled_resolution(db, session, caster, window))
            elif window.choices and (context['spell_data'].get('name_en') == 'Thunderwave'
                    or not isinstance(caster, dict) and context['spell_data'].get('name_en') in {
                        'Fire Bolt', 'Magic Missile', 'Scorching Ray'}):
                saved['original_counterspell_choices'] = deepcopy(window.choices)
            saved['counter_resolution'] = deepcopy(window.cast_state['context'])
            state = session.game_state or {}
            enemies = list(state.get('enemies', []))
            context = await build_ai_turn_context(db, session, combat, window.caster_id,
                window.cast_state['actor_name'], enemies)
            with (nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)):
                result = await handle_ai_spell_action(str(session.id), db, session, combat, combat.turn_order,
                    (combat.current_turn_index + 1) % len(combat.turn_order), window.caster_id,
                    window.cast_state['actor_name'], isinstance(caster, dict), context['ally_ref'],
                    saved['actor_derived'], saved['decided_target_id'], saved['decided_reason'], saved['decision'],
                    state, enemies, context['enemies_alive'], context['all_characters'],
                    enemy=context['enemy_ref'], resume_cast=saved)
            if result is None:
                raise HTTPException(409, '已付费的AI施法无法继续，请刷新原结果。')
    remember_result(session, combat, window.caster_id, window.turn_token, result, saved=window.pending_snapshot)
    return result, result
