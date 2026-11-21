"""Keep a released Ready ray inside its movement parent across actual arrivals."""
from copy import deepcopy

from models import Character
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_ready_spell_hit_service import FRAME, ReadySpellHitPending


def ready_return_frame(combat, caster_id, ready):
    frame = get_turn_state(combat, caster_id).get(FRAME) or {}
    saved = frame.get('ready_action') or {}
    return frame if frame.get('return_wait') and all(saved.get(key) == ready.get(key)
        for key in ('_movement_owner_id', '_movement_depth', 'target_id')) else None


def ready_parent_durable(combat, ready):
    from services.combat_banishment_return_move_service import _ordinary_owner
    from services.combat_banishment_return_nested_move_service import _return_route_frames
    from services.combat_movement_frame_service import movement_frame
    owner, depth = (ready or {}).get('_movement_owner_id'), (ready or {}).get('_movement_depth', 0)
    parent = movement_frame(combat, owner, depth) if owner else None
    return bool(owner and (_ordinary_owner.get() == owner or (owner, depth) in _return_route_frames.get()
        or parent and (parent.get('route') or parent.get('kind') in {'reaction', 'pushing', 'area_push', 'banishment_return'}))
    )


async def stage_ready_ray_return(db, *, session, combat, caster_id, caster_name, ready,
        spell, context, engine, between=False):
    from services.combat_banishment_return_reaction_move_service import reaction_returns_pending
    if not ready or not ready_parent_durable(combat, ready) or not reaction_returns_pending(combat):
        return
    context = deepcopy(context)
    pending = context.get('pending') or context
    if engine == 'enemy':
        pending['return_between_rays'] = between
    from services.combat_ray_concentration_service import visible_ray_results
    from services.combat_ray_spell_service import ray_target_results
    area = bool(pending.get('area_sequence'))
    acid = bool(pending.get('acid_sequence'))
    darts = bool(pending.get('missile_sequence'))
    single = bool(pending.get('single_attack'))
    if area or acid or darts or single:
        from services.combat_ready_spell_hit_service import acid_ready_receipts
        context['ready_receipts'] = acid_ready_receipts(context)
        if area:
            from services.combat_area_spell_service import area_results, public_area_objects
            rows = area_results(pending)
            targets = rows
        elif single:
            from services.combat_banishment_return_ray_service import single_return_application
            from services.combat_single_spell_service import refresh_single_results
            await refresh_single_results(db, session=session, pending=pending,
                enemies=list((session.game_state or {}).get('enemies') or []))
            rows, dice_detail = single_return_application(pending)
        elif darts:
            from services.combat_magic_missile_service import missile_results, refresh_missile_results
            await refresh_missile_results(db, session=session, pending=pending,
                enemies=list((session.game_state or {}).get('enemies') or []))
            rows = missile_results(pending)
        else:
            from services.combat_acid_splash_service import acid_results
            rows = acid_results(pending)
        target_results = deepcopy(rows)
        dice_detail = {**(dice_detail if single else deepcopy(pending['area_sequence' if area else 'missile_sequence' if darts else 'acid_sequence']['shared_damage']['dice'])), 'target_results': target_results}
    else:
        seq = pending['ray_sequence']
        rows = visible_ray_results(seq, pending.get('ray_damage'), pending.get('attack_roll'))
        target_results, dice_detail = ray_target_results(rows), {'rays': rows}
    from services.combat_ready_spell_concentration_service import clear_ready_spell_concentration_hold
    if engine == 'character':
        actor = await db.get(Character, caster_id)
        actor_state = clear_ready_spell_concentration_hold(actor, ready)
    else:
        from services.combat_ready_action_service import _clear_enemy_ready_spell_concentration_hold
        from sqlalchemy.orm.attributes import flag_modified
        enemies = list((session.game_state or {}).get('enemies') or [])
        actor = next(e for e in enemies if str(e.get('id')) == caster_id)
        actor_state = _clear_enemy_ready_spell_concentration_hold(actor, caster_id, ready)
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    state = get_turn_state(combat, caster_id)
    state['reaction_used'] = True
    state.pop('ready_action', None)
    state['ready_action_resolved'] = {'action_type': 'spell', 'spell_name': ready['spell_name'],
        'target_id': ready['target_id'], 'damage': sum(r['damage'] for r in rows), 'awaiting_damage': True}
    from services.combat_move_continuation_service import public_move_state
    result = {'type': 'ready_action', 'action_type': 'spell', 'applied': True, 'trigger': ready['trigger'],
        'actor_id': caster_id, 'actor_name': caster_name, 'actor_is_enemy': engine == 'enemy',
        'target_id': ready['target_id'], 'target_name': ready.get('target_name'),
        'spell_name': ready['spell_name'], 'spell_level': ready.get('spell_level', 0),
        'damage': sum(r['damage'] for r in rows), 'heal': 0, 'awaiting_damage': True,
        'awaiting_return': True, 'pending_defense': False, 'pending_concentration': False,
        'pending_after_damage': False, 'reaction_prompt': None, 'turn_state': public_move_state(state),
        'target_results': target_results, 'dice_detail': dice_detail,
        'narration': f'{caster_name}的准备法术先完成放逐返场后果，再继续原法术与移动。'}
    if area:
        objects = public_area_objects(pending)
        result['object_results'] = objects
        result['damage'] += sum(row.get('damage', 0) for row in objects)
        result['dice_detail']['object_results'] = objects
    if actor_state:
        result.update(actor_state=actor_state, concentration_ended=True)
    state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'return_wait': True, 'target_id': ready['target_id'], 'ready_action': deepcopy(ready),
        'spell': deepcopy(spell), 'engine': engine, 'context': context, 'result': deepcopy(result)}
    save_turn_state(combat, caster_id, state)
    raise ReadySpellHitPending(result)


async def stage_ai_ray_returns(db, *, session, combat, caster_id, caster_name, context, between=False):
    ready = context.get('ready_cast')
    if ready:
        return await stage_ready_ray_return(db, session=session, combat=combat, caster_id=caster_id,
            caster_name=caster_name, ready=ready, spell=context['spell_data'],
            context=context, engine='enemy', between=between)
    from services.combat_banishment_return_ai_spell_service import stage_ai_ray_return
    stage_ai_ray_return(combat, context, between=between)


async def resume_ready_return(db, session, combat, caster_id, frame):
    from fastapi import HTTPException
    from services.combat_banishment_return_reaction_move_service import reaction_returns_pending
    if frame['combat_id'] != str(combat.id) or frame['turn_token'] != turn_token(combat):
        raise HTTPException(409, '准备法术的返场检查点已改变，请刷新。')
    if reaction_returns_pending(combat):
        return deepcopy(frame['result'])
    from services.combat_ready_spell_hit_service import _resume_ready_hit
    if (frame.get('context') or {}).get('completed_ready_result'):
        from types import SimpleNamespace
        # The spell is already paid and applied, even if its target left meanwhile.
        target = SimpleNamespace(id=frame['target_id'])
    else:
        target = await db.get(Character, frame['target_id'])
    if target is None:
        from types import SimpleNamespace
        enemy = next(e for e in (session.game_state or {}).get('enemies', []) if str(e.get('id')) == frame['target_id'])
        target = SimpleNamespace(id=enemy['id'])
    state = get_turn_state(combat, caster_id)
    state.pop(FRAME, None)
    save_turn_state(combat, caster_id, state)
    try:
        result = await _resume_ready_hit(db, session=session, combat=combat, character=target,
            req=None, effect={}, frame=frame, context=deepcopy(frame['context']), caster_id=caster_id)
    except ReadySpellHitPending as waiting:
        result = waiting.result
    await sync_ready_return_receipts(db, session, combat, frame, result)
    return result


async def sync_ready_return_receipts(db, session, combat, frame, result):
    from services.combat_command_service import combat_receipt, remember_combat_response
    context = frame['context']
    saved = context.get('pending') or context
    seq = saved.get('area_sequence') or saved.get('single_attack') or saved.get('missile_sequence') or saved.get('acid_sequence') or saved.get('ray_sequence') or {}
    receipts = seq.get('reactions', context.get('ready_receipts', []))
    if saved.get('area_sequence') or saved.get('acid_sequence') or saved.get('missile_sequence') or saved.get('single_attack'):
        from services.combat_ready_spell_hit_service import acid_ready_receipts
        # Acid's sequence owns damage choices while Ready owns its saved DEX/
        # CON choices, including older nested return frames. All references
        # belong to this same paid movement child.
        receipts = list({item['key']: item for item in
                         [*acid_ready_receipts(context), *seq.get('reactions', [])]}.values())
    for item in receipts:
        record = combat_receipt(session, item['key'])
        if not record or not record.response:
            continue
        value = deepcopy(record.response)
        for key in ('damage', 'target_state', 'target_new_hp', 'target_results', 'narration',
                'pending_defense', 'pending_concentration', 'pending_after_damage'):
            value[key] = (bool(result.get(key)) if key.startswith('pending_') else
                deepcopy(result.get(key) or []) if key == 'target_results' else deepcopy(result.get(key)))
        value['pending_save'] = bool(result.get('awaiting_damage'))
        value['dice_result'] = {**(value.get('dice_result') or {}), 'dice': deepcopy(result.get('dice_detail')),
            'damage': result['damage']}
        actor = await db.get(Character, item['actor_id'])
        if actor:
            value.update(remaining_slots=dict(actor.spell_slots or {}), class_resources=dict(actor.class_resources or {}))
        remember_combat_response(session, key=item['key'], combat_id=str(combat.id),
            actor_id=item['actor_id'], payload=item['payload'], response=value)
    if context.get('aftermath_receipts'):
        from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
        await refresh_ray_aftermath_receipts(db, session, combat, context,
            {**result, 'target_results': result.get('target_results') or [],
                'pending_save': bool(result.get('awaiting_damage'))})
    if saved.get('single_attack') and seq.get('aftermath_receipts'):
        from services.combat_ray_aftermath_service import refresh_ray_aftermath_receipts
        await refresh_ray_aftermath_receipts(db, session, combat, seq,
            {**result, 'target_results': result.get('target_results') or [],
                'pending_save': bool(result.get('awaiting_damage'))})


async def finish_absent_ready_returns(db, session, combat, owner_id, depth, results):
    """An absent mover stops its route, but must close already-paid ray frames."""
    from services.combat_banishment_service import is_banished
    from services.combat_movement_actor_service import load_movement_actor
    if not is_banished(await load_movement_actor(db, session, owner_id)):
        return results
    rows = deepcopy(results)
    for caster_id in list(combat.turn_states or {}):
        frame = ready_return_frame(combat, caster_id, {'_movement_owner_id': str(owner_id),
            '_movement_depth': depth, 'target_id': str(owner_id)})
        if not frame:
            continue
        result = await resume_ready_return(db, session, combat, caster_id, frame)
        if result.get('awaiting_damage') or result.get('reaction_prompt'):
            from fastapi import HTTPException
            raise HTTPException(409, '准备法术的已结算伤害仍有待处理结果，请恢复原选择。')
        rows = [row for row in rows if not (row.get('actor_id') == caster_id and row.get('awaiting_return'))]
        rows.append(result)
    return rows
