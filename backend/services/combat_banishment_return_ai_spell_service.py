"""An AI cast owns arrivals before its next ray and before turn advancement."""
from copy import deepcopy
from dataclasses import asdict

from services.combat_banishment_return_hazard_service import has_unfinished_returns
from services.combat_banishment_return_ai_service import identity, update_ai_return_receipt, check_ai_outcome
from services.combat_command_service import combat_receipt
from services.combat_turn_state_service import get_turn_state, save_turn_state


def merge_spell_prefix(saved, result):
    from services.combat_ai_budget_service import merge_action_results
    return merge_action_results([*deepcopy(saved.get('return_prefix') or []), result])


def save_spell_prefix(combat, actor_id, prefix):
    """Retain earlier actions in both copies of a paused paid cast."""
    state = get_turn_state(combat, actor_id)
    if not state.get('ai_spell_continuation'):
        return
    state['ai_spell_continuation'] = {**state['ai_spell_continuation'], 'return_prefix': deepcopy(prefix)}
    save_turn_state(combat, actor_id, state)
    from services.combat_banishment_return_command_service import command_frame, save_command_frame
    frame = command_frame(combat)
    if frame and frame['kind'] == 'ai_spell' and frame['actor_id'] == actor_id:
        frame['ai_spell']['return_prefix'] = deepcopy(prefix)
        save_command_frame(combat, frame)


class AiSpellReturnPending(Exception):
    def __init__(self, context):
        self.context = deepcopy(context)
        super().__init__('The paid AI ray must finish its arrivals')


def stage_ai_ray_return(combat, context, *, between=False):
    if not context.get('ready_cast') and has_unfinished_returns(combat):
        saved = deepcopy(context)
        saved['return_between_rays'] = between
        raise AiSpellReturnPending(saved)


async def resolve_or_restore_ai_spell(db, *, resume_cast, **kwargs):
    if (resume_cast or {}).get('completed_resolution'):
        from services.combat_ai_spell_models import AiSpellResolution
        return AiSpellResolution(**deepcopy(resume_cast['completed_resolution']))
    from services.combat_ai_spell_service import resolve_ai_spell_action
    return await resolve_ai_spell_action(db, **kwargs)


async def begin_ai_spell_return(db, *, session, combat, actor_id, actor_name, saved, resolution=None, result=None):
    from services.combat_banishment_return_command_service import start_return_command, save_command_frame, finish_return_command
    from services.combat_ray_concentration_service import visible_ray_results
    from services.combat_ray_spell_service import ray_target_results
    key = identity(str(combat.id), saved['turn_token'])
    previous = combat_receipt(session, key)
    saved = deepcopy(saved)
    response = deepcopy(result or {})
    if resolution is not None:
        from api.combat.ai_turn_spell import _build_ai_spell_dice_result
        saved['completed_resolution'] = asdict(resolution)
        response.update(damage=resolution.damage, target_id=resolution.spell_target,
            target_state=deepcopy(resolution.target_state), target_results=deepcopy(resolution.target_results),
            dice_result=_build_ai_spell_dice_result(resolution, saved['decision']))
    elif not result:
        context = saved['hit_resolution']
        if context.get('area_sequence'):
            from services.combat_area_spell_service import area_results, public_area_objects
            rows, objects = area_results(context), public_area_objects(context)
            response.update(damage=sum(row.get('damage', 0) for row in [*rows, *objects]),
                target_results=rows, object_results=objects,
                dice_result={'type': 'ai_spell', 'dice': {
                    **deepcopy(context['area_sequence']['shared_damage']['dice']),
                    'target_results': rows, 'object_results': objects}})
        elif context.get('single_attack'):
            from services.combat_banishment_return_ray_service import single_return_application
            from services.combat_single_spell_service import refresh_single_results
            await refresh_single_results(db, session=session, pending=context,
                enemies=list((session.game_state or {}).get('enemies') or []))
            rows, dice_detail = single_return_application(context)
            response.update(damage=sum(row['damage'] for row in rows), target_results=rows,
                target_state=deepcopy(rows[0]) if rows else None,
                dice_result={'type': 'ai_spell', 'attack': deepcopy(context.get('attack_roll')),
                    'dice': {**dice_detail, 'target_results': rows}})
        elif context.get('acid_sequence') or context.get('missile_sequence'):
            if context.get('missile_sequence'):
                from services.combat_magic_missile_service import missile_results, refresh_missile_results
                await refresh_missile_results(db, session=session, pending=context,
                    enemies=list((session.game_state or {}).get('enemies') or []))
                rows = missile_results(context)
            else:
                from services.combat_acid_splash_service import acid_results
                rows = acid_results(context)
            sequence = context.get('missile_sequence') or context['acid_sequence']
            response.update(damage=sum(row['damage'] for row in rows), target_results=rows,
                dice_result={'type': 'ai_spell', 'dice': {
                    **deepcopy(sequence['shared_damage']['dice']), 'target_results': rows}})
        else:
            rows = visible_ray_results(context['ray_sequence'], context.get('ray_damage'), context.get('attack_roll'))
            response.update(damage=sum(row['damage'] for row in rows), target_results=ray_target_results(rows),
                dice_result={'type': 'ai_spell', 'dice': {'rays': rows, 'total': sum(row['raw_damage'] for row in rows)}})
    if not result:
        response = merge_spell_prefix(saved, response)
    state = get_turn_state(combat, actor_id)
    state['ai_spell_continuation'] = saved
    save_turn_state(combat, actor_id, state)
    frame = start_return_command(combat, kind='ai_spell', actor_id=actor_id, key=key,
        payload={'combat_id': str(combat.id), 'expected_turn_token': saved['turn_token']},
        response={**response, 'return_spell': True, 'ai_return': True, 'ai_return_complete': False,
            'ai_turn_resumable': False, 'actor_id': actor_id, 'actor_name': actor_name,
            'pending_defense': False, 'pending_concentration': False, 'pending_after_damage': False,
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
            'narration': f'{actor_name}的法术已付费，先完成放逐返场后果，再继续原施法与回合。'})
    frame.update(ai_spell=saved, previous_returns=deepcopy((previous.response or {}).get('banishment_return') or {}) if previous else {})
    save_command_frame(combat, frame)
    result = await finish_return_command(db, session=session, combat=combat)
    from services.combat_slow_spell_delay_service import remember_manual_ai_completion
    return remember_manual_ai_completion(db, session, combat, actor_id, saved, result)


async def decorate_ai_spell_return(db, *, session, combat, actor_id, token, result):
    from services.ai_counterspell_service import remember_result
    remember_result(session, combat, actor_id, token, result)
    old = combat_receipt(session, identity(str(combat.id), token))
    if not old or not (old.response or {}).get('return_spell'):
        return result
    result = deepcopy(result)
    result['return_spell'] = True
    if not result.get('banishment_return'):
        result['banishment_return'] = {**deepcopy(old.response['banishment_return']), 'pending_reaction_id': None}
    for key in ('pending_defense', 'pending_concentration', 'pending_after_damage'):
        result[key] = bool(result.get(key))
    result.setdefault('outcome', None)
    result.setdefault('combat_over', False)
    from services.combat_banishment_return_spell_service import refresh_spell_return_state
    await refresh_spell_return_state(db, session, combat, result, actor_id)
    return await update_ai_return_receipt(db, session=session, combat=combat, actor_id=actor_id, token=token, result=result)


async def finish_ai_spell_turn(db, *, session, combat, actor_id, actor_name, saved, result):
    """The cast log, costs and end ticks are already applied; advance only once."""
    saved = {**deepcopy(saved), 'completed_result': deepcopy(result)}
    state = get_turn_state(combat, actor_id)
    state.pop('ai_spell_continuation', None)
    save_turn_state(combat, actor_id, state)
    if has_unfinished_returns(combat):
        return await begin_ai_spell_return(db, session=session, combat=combat, actor_id=actor_id,
            actor_name=actor_name, saved=saved, result=result)
    over, outcome = await check_ai_outcome(db, session, combat)
    if has_unfinished_returns(combat):
        return await begin_ai_spell_return(db, session=session, combat=combat, actor_id=actor_id,
            actor_name=actor_name, saved=saved, result=result)
    from services.combat_slow_spell_delay_service import MANUAL_AI_COMPLETION, remember_manual_ai_completion
    advance = {}
    if not over and not saved.get(MANUAL_AI_COMPLETION):
        from api.combat.ai_turn_utils import advance_ai_turn
        advance = await advance_ai_turn(combat, session, db, combat.turn_order,
            (combat.current_turn_index + 1) % len(combat.turn_order)) or {}
    result = {**deepcopy(result), **advance, 'combat_over': over, 'outcome': outcome,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'entity_positions': deepcopy(combat.entity_positions)}
    old = combat_receipt(session, identity(str(combat.id), saved['turn_token']))
    if old and (old.response or {}).get('return_spell'):
        state = get_turn_state(combat, actor_id)
        state.pop('ai_spell_return_prefix', None)
        if result.get('ai_turn_continues'):
            state['ai_spell_return_prefix'] = {'turn_token': saved['turn_token'], 'results': [deepcopy(result)]}
        save_turn_state(combat, actor_id, state)
    from services.combat_banishment_return_spell_service import refresh_spell_return_state
    await refresh_spell_return_state(db, session, combat, result, actor_id)
    result = await decorate_ai_spell_return(db, session=session, combat=combat, actor_id=actor_id,
        token=saved['turn_token'], result=result)
    return remember_manual_ai_completion(db, session, combat, actor_id, saved, result)


async def resume_ai_spell_after_return(db, session, combat, frame):
    from api.combat.ai_turn_context import build_ai_turn_context
    from api.combat.ai_turn_spell import handle_ai_spell_action
    saved, actor_id = deepcopy(frame['ai_spell']), frame['actor_id']
    actor_name = frame['response']['actor_name']
    if saved.get('completed_result'):
        result = await finish_ai_spell_turn(db, session=session, combat=combat, actor_id=actor_id,
            actor_name=actor_name, saved=saved, result=saved['completed_result'])
    else:
        state = session.game_state or {}
        enemies = list(state.get('enemies') or [])
        context = await build_ai_turn_context(db, session, combat, actor_id, actor_name, enemies)
        result = await handle_ai_spell_action(str(session.id), db, session, combat, combat.turn_order,
            (combat.current_turn_index + 1) % len(combat.turn_order), actor_id, actor_name,
            context['enemy_ref'] is not None, context['ally_ref'], saved['actor_derived'],
            saved['decided_target_id'], saved['decided_reason'], saved['decision'], state, enemies,
            context['enemies_alive'], context['all_characters'], enemy=context['enemy_ref'], resume_cast=saved)
    result = await decorate_ai_spell_return(db, session=session, combat=combat, actor_id=actor_id,
        token=saved['turn_token'], result=result)
    from services.combat_ai_spell_save_decision_service import sync_ai_spell_choices
    await sync_ai_spell_choices(db, session=session, combat=combat, saved=saved, result=result)
    return result
