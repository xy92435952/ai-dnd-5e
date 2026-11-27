"""Freeze a paid player/AI ray injury while its new Rebuke is countered."""
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
from schemas.ws_events import CombatUpdate
from services.ai_rebuke_paid_spell_service import paid_spell_fields, paid_spell_identity
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_ray_aftermath_service import ORIGIN
from services.combat_ray_concentration_service import load_ray_frame, visible_ray_results
from services.combat_ray_spell_service import is_ray_spell, ray_target_results
from services.state_revision_service import atomic_combat_batch, COMBAT_BATCH_KEY


def snapshot(combat, origin):
    # Bind the entire saved cast, including its roll and paid ray checkpoint.
    # The parent stays frozen until the counter stack has finished.
    if origin.get('family') not in {'character', 'ai', 'ready', 'ready_damage', 'acid', 'acid_ready', 'acid_ai', 'acid_ready_ai',
            'area', 'area_ready', 'area_ai', 'area_ready_ai', 'missile', 'missile_ready', 'missile_ai', 'missile_ready_ai', 'single', 'single_ready', 'single_ai', 'single_ready_ai'}:
        raise HTTPException(409, '本次反制尚不能恢复该射线来源。')
    frame, context, pending = load_ray_frame(combat, origin)
    ready_damage = origin['family'] == 'ready_damage'
    single = origin.get('family') in {'single', 'single_ready', 'single_ai', 'single_ready_ai'}
    area = origin.get('family') in {'area', 'area_ready', 'area_ai', 'area_ready_ai'}
    acid = origin.get('family') in {'acid', 'acid_ready', 'acid_ai', 'acid_ready_ai'}
    darts = origin.get('family') in {'missile', 'missile_ready', 'missile_ai', 'missile_ready_ai'}
    seq = pending.get('area_sequence' if area else 'single_attack' if single else 'missile_sequence' if darts else 'acid_sequence' if acid else 'ray_sequence') or {}
    damage = (context.get('damage_concentration') if ready_damage else pending.get('area_damage' if area else 'single_damage' if single else 'missile_damage' if darts else 'acid_damage' if acid else 'ray_damage')) or {}
    after = damage.get('aftermath') or {}
    if (not frame or frame.get('turn_token') != turn_token(combat)
            or frame.get('combat_id', str(combat.id)) != str(combat.id)
            or (not ready_damage and not single and seq.get('index') != origin['target_index' if area or acid or darts else 'ray_index']) or after.get('origin') != origin
            or (single and (not origin.get('hit_id') or seq.get('hit_id') != origin['hit_id']
                or seq.get('target_id') != origin['target_id']))
            or (ready_damage and (context.get('completed_ready_result') or {}).get('target_id') != origin['target_id'])
            or (damage.get('application') or {}).get('target_state', {}).get('target_id') != origin['target_id']):
        raise HTTPException(409, '地狱斥责所属射线伤害已经改变，请刷新。')
    saved = {'frame': frame, 'context': context, 'pending': pending}
    if origin['family'] in {'ready', 'ready_damage', 'acid_ready', 'acid_ready_ai', 'missile_ready', 'single_ready', 'missile_ready_ai', 'single_ready_ai', 'area_ready', 'area_ready_ai'}:
        from services.ready_ray_rebuke_counterspell_service import movement_context
        saved['movement'] = movement_context(combat, origin, frame)
    return saved


def supports(incoming, combat):
    origin = incoming.get(ORIGIN) or {}
    if (incoming.get('resolution_stage') != 'after_damage' or incoming.get('damage_source') != 'spell'
            or incoming.get('attacker_id') != origin.get('caster_id')
            or incoming.get('target_id') != origin.get('target_id')):
        return False
    try:
        snapshot(combat, origin)
    except HTTPException:
        return False
    return True


async def capture_parent(db, session, combat, incoming, payload):
    origin = deepcopy(incoming[ORIGIN])
    saved = snapshot(combat, origin)
    if 'movement' in saved:
        from services.combat_movement_frame_service import movement_frame
        from services.combat_ready_move_continuation_service import parent_frames
        move = saved['movement']
        await parent_frames(db, session, combat, move['movement_owner_id'],
            movement_frame(combat, move['movement_owner_id'], move['movement_depth']))
        return {'parent_kind': 'ray_rebuke', 'ray_origin': origin, 'ray_parent': saved,
            'request': deepcopy(payload), **move}
    if origin['family'] in {'character', 'acid', 'single', 'area'}:
        root = saved['frame']['cast_state']['origin']
        receipt = {'key': root['receipt_key'], 'payload': deepcopy(root['payload'])}
    else:
        from services.ai_counterspell_service import identity
        receipt = {'key': identity(str(combat.id), turn_token(combat)),
            'payload': {'combat_id': str(combat.id), 'expected_turn_token': turn_token(combat)}}
    context = {'parent_kind': 'ray_rebuke', 'ray_origin': origin, 'ray_parent': saved,
        'parent_receipt': receipt, 'request': deepcopy(payload),
        'target_is_enemy': any(str(row.get('id')) == origin['caster_id']
            for row in (session.game_state or {}).get('enemies', []))}
    if supports_enemy_absorb(context):
        _bind_ai_spell_receipt(session, combat, context, incoming)
    return context


_AI_PAID_SPELL_FAMILIES = {'single_ai', 'acid_ai', 'missile_ai', 'area_ai'}


def supports_enemy_absorb(context):
    origin = context.get('ray_origin') or {}
    pending = (context.get('ray_parent') or {}).get('pending') or {}
    family = origin.get('family')
    return (context.get('target_is_enemy') is True
        and context.get('target_id', origin.get('caster_id')) == origin.get('caster_id')
        and (family in _AI_PAID_SPELL_FAMILIES or family == 'ai' and is_ray_spell(pending.get('spell_data') or {})))


def parent_context_matches(combat, context):
    try:
        return snapshot(combat, context['ray_origin']) == context['ray_parent']
    except HTTPException:
        return False


def parent_matches(combat, window):
    return parent_context_matches(combat, window.cast_state)


def _receipt_identity(record):
    if not record or record.response is None:
        return None
    response = record.response
    return {'combat_id': record.combat_id, 'actor_id': record.actor_character_id,
        'fingerprint': record.fingerprint, 'damage': response.get('damage'),
        'dice_result': deepcopy(response.get('dice_result')),
        'target_results': deepcopy(response.get('target_results')),
        'ray_progress': deepcopy(response.get('ray_progress'))}


def receipt_context_matches(session, context):
    saved = context.get('ray_receipt_identity')
    if saved is None:
        return True
    record = combat_receipt(session, context['parent_receipt']['key'])
    if _receipt_identity(record) != saved:
        return False
    paid = context.get('paid_ai_spell_identity')
    return paid is None or paid_spell_identity(record.response) == paid


def _bind_ai_spell_receipt(session, combat, context, incoming):
    actor_id = context['ray_origin']['caster_id']
    receipt = context['parent_receipt']
    record = combat_receipt(session, receipt['key'])
    if record is not None and (record.response is None or record.combat_id != str(combat.id)
            or record.actor_character_id != actor_id
            or record.fingerprint != combat_command_fingerprint(receipt['payload'])):
        raise HTTPException(409, '原AI法术回执已变化，请刷新。')
    if record is None:
        response = {'action': 'reaction_prompt', 'actor_id': actor_id,
            'actor_name': incoming['attacker_name'], 'player_targeted': True,
            'entity_positions': deepcopy(combat.entity_positions or {}),
            'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number}
    else:
        response = deepcopy(record.response)
    if context['ray_origin']['family'] in _AI_PAID_SPELL_FAMILIES:
        response.update(paid_spell_fields(context, record.response if record else {}))
        context['paid_ai_spell_identity'] = paid_spell_identity(response)
    else:
        pending = context['ray_parent']['pending']
        sequence = pending['ray_sequence']
        visible = visible_ray_results(sequence, pending['ray_damage'], pending.get('attack_roll'))
        saved_rays = ((response.get('dice_result') or {}).get('dice') or {}).get('rays')
        if saved_rays is not None and saved_rays != visible:
            raise HTTPException(409, '原AI射线已结算的伤害回执已变化，请刷新。')
        response.setdefault('damage', sum(row['damage'] for row in visible))
        response.setdefault('target_results', ray_target_results(visible))
        response.update(ray_progress={'current': sequence['index'] + 1, 'total': len(sequence['targets'])},
            dice_result={'type': 'ai_spell', 'dice': {'rays': visible,
                'total': sum(row['raw_damage'] for row in visible)}})
    remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id), actor_id=actor_id,
        payload=receipt['payload'], response=response)
    context['ray_receipt_identity'] = _receipt_identity(combat_receipt(session, receipt['key']))


def _remember_ray_wait(session, combat, context, response):
    receipt = context['parent_receipt']
    record = combat_receipt(session, receipt['key'])
    parent = deepcopy(record.response) if record and record.response else {}
    parent.update(pending_counterspell=True, pending_after_damage=True, pending_save=True,
        pending_defense=bool(response.get('pending_defense')),
        reaction_prompt=deepcopy(response['reaction_prompt']),
        narration=response['narration'], player_can_react=True)
    remember_combat_response(session, key=receipt['key'], combat_id=str(combat.id),
        actor_id=context['ray_origin']['caster_id'], payload=receipt['payload'], response=parent)
    # Retain the root's visible dice while the Rebuke's effect and choice
    # identity remain owned by the reaction receipt.
    return {**parent, **response, 'pending_after_damage': True}


def _remember_ray_rebuke(session, combat, context, response):
    origin = context['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=context['request']['character_id'], payload=origin['payload'], response=response)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('movement_owner_id'):
        from services.ready_ray_rebuke_counterspell_service import continue_cast as continue_ready
        return await continue_ready(db, session, combat, window)
    from services.instant_counterspell_service import matches
    from services.rebuke_counterspell_service import resolve_cast
    context = window.cast_state

    async def resolve():
        return await resolve_cast(db, session, combat, window)

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if matches(session, combat, window) and not context.get('closing_combat'):
            if supports_enemy_absorb(context) and 'ray_receipt_identity' not in context:
                _bind_ai_spell_receipt(session, combat, context, window.pending_snapshot)
            return await resume_saved_ray(db, session, combat, context, window.pending_snapshot,
                resolve, waiting=bool(window.reactor_id))
        response, event = await resolve()
        _remember_ray_rebuke(session, combat, context, response)
        return response, event


async def resume_saved_ray(db, session, combat, context, incoming, resolve, *, waiting):
    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        if waiting:
            response, _ = await resolve()
        else:
            response = await _finish_saved_ray(db, session, context, incoming, resolve)
        if response.get('pending_counterspell'):
            response = _remember_ray_wait(session, combat, context, response)
        _remember_ray_rebuke(session, combat, context, response)
    return response, CombatUpdate(**response)


async def close_saved_ai_spell(db, session, combat, context, resolve):
    from services.ai_counterspell_service import remember_result
    from services.combat_turn_state_service import get_turn_state, save_turn_state

    with nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db):
        response, event = await resolve()
        receipt = context['parent_receipt']
        actor_id = context['ray_origin']['caster_id']
        root = deepcopy(combat_receipt(session, receipt['key']).response)
        root.update(pending_counterspell=False, pending_after_damage=False, pending_defense=False,
            pending_save=False, reaction_prompt=None, player_can_react=False, ai_turn_continues=False,
            narration=response['narration'])
        state = get_turn_state(combat, actor_id)
        state.pop('ai_spell_continuation', None)
        save_turn_state(combat, actor_id, state)
        remember_result(session, combat, actor_id, receipt['payload']['expected_turn_token'], root, complete=True)
    return response, event


async def _finish_saved_ray(db, session, context, incoming, resolve):
    from api.combat.schemas import ReactionRequest
    from services.combat_ray_aftermath_service import finish_ray_aftermath

    async def resume_saved(_session_id, _request, _db, _user_id, **_flags):
        response, _ = await resolve()
        return response

    await finish_ray_aftermath(db, session_id=str(session.id), req=ReactionRequest(**context['request']),
        user_id=session.host_user_id or session.user_id, resolve_reaction=resume_saved,
        resolve_other=resume_saved, saved_rebuke=SimpleNamespace(pending_snapshot=incoming))
    response = deepcopy(combat_receipt(session, context['origin']['receipt_key']).response)
    response.setdefault('pending_counterspell', False)
    return response


async def resume_ray(db, session, combat, window):
    from services.rebuke_counterspell_service import resolve_cast

    async def resolve():
        return await resolve_cast(db, session, combat, window)

    return await _finish_saved_ray(db, session, window.cast_state, window.pending_snapshot, resolve)
