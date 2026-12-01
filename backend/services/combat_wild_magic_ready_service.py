"""A paid Ready declaration owns its immediate Wild Fireball and original hold."""
from copy import deepcopy
from dataclasses import asdict

from fastapi import HTTPException

AI_READY_WILD_RECEIPT = 'ai_ready_wild_receipt'


def ai_ready_wild_turn(origin):
    if (origin or {}).get('source') == 'ready_wild_magic':
        return origin.get('ai_ready_turn_token')
    return None


async def close_ready_wild_hold(db, session, combat, caster, ready_parent):
    from services.concentration_identity_service import INSTANCE_KEY
    from services.combat_concentration_effect_service import set_concentration_with_cleanup
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    ready = ready_parent['ready']
    current = (caster.class_resources or {}).get(INSTANCE_KEY) or {}
    updates = []
    if current.get('id') == ready_parent['hold_id'] and caster.concentration == ready['concentration_spell_name']:
        updates = await set_concentration_with_cleanup(db, session, caster, None)
    state = get_turn_state(combat, caster.id)
    if state.get('ready_action') == ready:
        state.pop('ready_action')
        save_turn_state(combat, caster.id, state)
    return updates


def _ai_ready_response(combat, actor_id, response, prompt=None):
    from services.counterspell_cutting_words_service import CHECK_CHOICES
    result = {key: value for key, value in response.items() if key != 'combat'}
    prompt = prompt or result.get('reaction_prompt')
    result.update(action='ready_action', actor_id=actor_id, reaction_prompt=prompt,
        player_can_react=bool(prompt), next_turn_index=combat.current_turn_index, round_number=combat.round_number,
        entity_positions=deepcopy(combat.entity_positions),
        concentration_effect_updates=result.get('concentration_effect_updates') or [])
    if (prompt or {}).get('trigger') in {'spell_cast', *CHECK_CHOICES}:
        result['pending_counterspell'] = True
    return result


def replay_ai_ready_wild_wait(session, combat, record, token, binding):
    from services.combat_command_service import combat_receipt
    from services.combat_death_save_service import turn_token
    from services.combat_slow_spell_delay_service import player_spell_is_waiting

    key = binding.get('key') if isinstance(binding, dict) else None
    original = combat_receipt(session, key) if isinstance(key, str) and key.startswith('ready:') else None
    if (combat is None or not session.combat_active or str(combat.id) != record.combat_id
            or turn_token(combat) != token or not original or original.fingerprint != binding.get('fingerprint')
            or original.actor_character_id != record.actor_character_id or original.combat_id != record.combat_id
            or not original.response or not player_spell_is_waiting(original.response)):
        raise HTTPException(409, '原托管准备施法的涌动回执已经改变，请刷新。')
    return _ai_ready_response(combat, record.actor_character_id, original.response)


async def settle_ai_ready_wild(db, *, session, combat, caster, origin, response, event, closing=False):
    token = ai_ready_wild_turn(origin)
    if not token:
        return response, event
    from services.ai_counterspell_service import identity
    from services.combat_ai_ready_illusion_service import finish_ai_ready_declaration
    from services.combat_command_service import combat_command_fingerprint, combat_receipt
    from services.combat_death_save_service import turn_token
    from services.combat_slow_spell_delay_service import player_spell_is_waiting

    actor_id = str(caster.id)
    payload = origin['payload']
    if (token != payload.get('expected_turn_token') or actor_id != payload.get('entity_id')
            or str(combat.id) != payload.get('combat_id') or origin['receipt_key'] != f"ready:{payload.get('request_id')}"):
        raise HTTPException(409, '原托管准备施法的声明身份已经改变，请刷新。')
    old = combat_receipt(session, identity(str(combat.id), token))
    if old and old.response and old.response.get('ai_counter_complete'):
        return response, event  # A synchronously resolved return already finished this turn.
    waiting = (not closing and (player_spell_is_waiting(response) or bool(event and event.reaction_prompt)))
    adapted = _ai_ready_response(combat, actor_id, response, event.reaction_prompt if event else None)
    if waiting:
        adapted[AI_READY_WILD_RECEIPT] = {
            'key': origin['receipt_key'], 'fingerprint': combat_command_fingerprint(payload)}
    result = await finish_ai_ready_declaration(db, session, combat, caster, adapted,
        actor_id=actor_id, token=token, advance=not (waiting or adapted.get('combat_over') or closing)
        and session.combat_active and turn_token(combat) == token, closing=closing)
    if event:
        event = event.model_copy(update={key: value for key, value in result.items()
            if key in type(event).model_fields})
    # Only the machine-turn receipt needs a pointer to the declaration.
    result.pop(AI_READY_WILD_RECEIPT, None)
    return result, event


def capture_ready_wild_magic(caster, ready):
    from services.combat_area_cast_service import is_supported_area_spell
    from services.spell_service import spell_service
    from services.cantrip_source_service import bind_spell, spell_derived, CAST_KEY
    if not is_supported_area_spell({'name_en': 'Fireball'}):
        return None
    spell = bind_spell(caster, spell_service.get(ready['spell_name']),
        spell_name=ready['spell_name'], saved=ready.get(CAST_KEY), paid=True)
    derived = spell_derived(caster, spell)
    return {'version': 1, 'spell': deepcopy(spell), 'derived': deepcopy(derived),
        'spell_level': ready['spell_level']}


async def begin_ready_wild_magic(db, *, session, combat, caster, ready, window):
    from services.combat_area_cast_service import is_supported_area_spell
    from services.combat_wild_magic_service import resolve_combat_wild_magic_for_cast
    from services.combat_wild_magic_continuation_service import is_fireball_surge, begin_wild_magic_fireball
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.dnd_rules import roll_dice, roll_wild_magic_surge
    snapshot = window.cast_state.get('wild_magic_declaration_snapshot')
    if not snapshot or not is_supported_area_spell({'name_en': 'Fireball'}) or ready.get('wild_magic_declared'):
        return None
    if (snapshot.get('version') != 1 or snapshot.get('spell_level') != ready['spell_level']
            or not isinstance(snapshot.get('spell'), dict) or not isinstance(snapshot.get('derived'), dict)):
        raise HTTPException(409, '原准备施法的狂野魔法快照已丢失，请刷新。')
    spell, derived = deepcopy(snapshot['spell']), deepcopy(snapshot['derived'])
    from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_SOURCE
    from_feat = (ready.get('disguise_cast') or {}).get('resource') == 'magic_initiate'
    wild = resolve_combat_wild_magic_for_cast(caster=caster, spell=spell,
        spell_level=ready['spell_level'], combat=combat, derived=derived,
        roll_dice=roll_dice, roll_wild_magic_surge=roll_wild_magic_surge,
        resource_source=MAGIC_INITIATE_RESOURCE_SOURCE if from_feat else None)
    if wild.updated_class_resources is not None:
        caster.class_resources = wild.updated_class_resources
    ready['wild_magic_declared'] = True
    if not is_fireball_surge(wild.surge):
        # This package changes only 07–08 execution. Preserve other outcomes
        # for the old release effect, while never drawing the table twice.
        saved = asdict(wild)
        saved['updated_class_resources'] = None
        ready['wild_magic_deferred_resolution'] = saved
    state = get_turn_state(combat, caster.id)
    state['ready_action'] = deepcopy(ready)
    save_turn_state(combat, caster.id, state)
    if not is_fireball_surge(wild.surge):
        return None

    from services.combat_pending_spell_service import build_pending_spell
    from services.combat_spell_application_service import SpellApplicationResult
    from services.combat_spell_resolution_service import build_spell_resolution_context
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    origin = {**deepcopy(window.cast_state['origin']), 'source': 'ready_wild_magic',
        'pending_spell_id': window.pending_spell_id}
    if window.cast_state.get('ai_ready_turn'):
        origin['ai_ready_turn_token'] = window.turn_token
    pending = build_pending_spell(caster_id=str(caster.id), spell_name=ready['spell_name'],
        spell_level=ready['spell_level'], target_ids=[], is_cantrip=False, is_aoe=False,
        spell_type='ready', action_cost='none')
    pending.update(pending_spell_id=window.pending_spell_id,
        wild_magic_cast_state={'origin': origin, 'spell': deepcopy(spell),
            'derived': deepcopy(derived), 'spell_context': build_spell_resolution_context(derived)},
        wild_magic_ready_parent={'ready': deepcopy(ready), 'hold_id': window.concentration_id,
            'counterspell_events': deepcopy(window.events)})
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_spell_save_phase_service import SpellSavePending
    from services.combat_banishment_return_ray_service import RayReturnPending, ray_return_event
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_command_service import remember_combat_response
    try:
        confirmed = await begin_wild_magic_fireball(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, application=SpellApplicationResult(), wild_magic=wild,
            spell_resource=None, concentration_effect_updates=window.cast_state.get('concentration_effect_updates', []),
            check_combat_outcome_func=check_and_cleanup_combat_outcome)
        response, event = build_confirmed_spell_response(db, session=session, combat=combat,
            caster=caster, confirmed=confirmed)
    except (SpellHitPending, SpellSavePending) as waiting:
        response, event = build_waiting_spell_response(session=session, combat=combat,
            caster=caster, pending=pending, prompt=waiting.prompt)
        if ai_ready_wild_turn(origin):
            response['concentration_effect_updates'] = deepcopy(window.cast_state.get('concentration_effect_updates', []))
    except RayReturnPending as waiting:
        response, event = waiting.response, ray_return_event(caster, waiting.response)
    response, event = await settle_ai_ready_wild(db, session=session, combat=combat,
        caster=caster, origin=origin, response=response, event=event)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=str(caster.id), payload=origin['payload'], response=response)
    return response, event


async def finish_ready_wild_magic(db, *, session, combat, caster, pending, wild_magic,
        application, concentration_effect_updates, check_combat_outcome_func):
    from services.combat_spell_confirm_service import ConfirmedSpellResult
    from services.combat_pending_spell_service import complete_pending_spell
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_ready_spell_concentration_service import build_ready_spell_actor_state
    from services.concentration_identity_service import INSTANCE_KEY
    from services.combat_service import CombatService
    saved = pending['wild_magic_ready_parent']
    ready = saved['ready']
    state = complete_pending_spell(combat, str(caster.id), is_cantrip=False, action_cost='none')
    held = bool(caster.concentration == ready['concentration_spell_name']
        and (caster.class_resources or {}).get(INSTANCE_KEY, {}).get('id') == saved['hold_id'])
    # Never restore a lost hold or overwrite a newer Ready declaration.
    if not held and state.get('ready_action') == ready:
        state.pop('ready_action', None)
        save_turn_state(combat, caster.id, state)
    held = held and state.get('ready_action') == ready
    over, outcome = False, None
    if check_combat_outcome_func:
        over, outcome = await check_combat_outcome_func(db, session=session, session_id=str(session.id),
            enemies=list((session.game_state or {}).get('enemies', [])),
            check_combat_over=CombatService().check_combat_over)
    held = held and bool(get_turn_state(combat, caster.id).get('ready_action') == ready
        and caster.concentration == ready['concentration_spell_name']
        and (caster.class_resources or {}).get(INSTANCE_KEY, {}).get('id') == saved['hold_id'])
    actor = build_ready_spell_actor_state(caster)
    from services.combat_disguise_service import subtle_disguise_ready_visibility
    if subtle_disguise_ready_visibility(ready, caster.id):
        text = f'{caster.name}触发了狂野魔法。'
    else:
        text = f"{caster.name}准备{ready['spell_name']}时触发狂野魔法。" + (
            '原法术仍保持准备，可在触发时释放。' if held else '原准备专注已结束，不能再释放。')
    dice = {'type': 'ready_action_declared', 'ready_action': deepcopy(ready) if held else None,
        'wild_magic_fireball': deepcopy(application.dice_detail.get('wild_magic_fireball')),
        'counterspell_events': deepcopy(saved['counterspell_events'])}
    from models import GameLog
    logs = [GameLog(session_id=str(session.id), role='system', log_type='system',
        content=wild_magic.log_content, dice_result=wild_magic.log_dice_result)] if wild_magic.log_content else []
    result = ConfirmedSpellResult(narration=text, mechanical_narration=text,
        wild_magic_narration_append=wild_magic.narration_append, spell_target='', damage=application.result_damage,
        heal=0, target_id=None, target_new_hp=None, target_state=None,
        aoe_results=application.aoe_results, target_results=deepcopy(application.aoe_results),
        resurrection_results=[], remaining_slots=dict(caster.spell_slots or {}), dice_detail=application.dice_detail,
        turn_state=get_turn_state(combat, caster.id), is_concentration=held, is_aoe=True,
        combat_over=over, outcome=outcome, wild_magic_surge=wild_magic.surge, wild_magic_check=wild_magic.check,
        log_dice_result={**dice, 'dice': deepcopy(application.dice_detail), 'damage': application.result_damage,
            'target_results': deepcopy(application.aoe_results)},
        caster_state=actor, concentration_logs=application.concentration_logs, wild_magic_logs=logs,
        concentration_effect_updates=concentration_effect_updates)
    result.ready_declaration_state = {'action': 'ready_action', 'ready_action': deepcopy(ready) if held else None,
        'concentration_started': held, 'concentration_ended': not held,
        'concentration_spell_name': ready['concentration_spell_name'], 'pending_save': False,
        'pending_counterspell': False, 'pending_defense': False, 'reaction_prompt': None}
    return result
