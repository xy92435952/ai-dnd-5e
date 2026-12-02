"""Execute saved return contacts inside the owning command transaction.

A contact result never marks a still-queued Ready event fully complete. Turn
starts and explicit end commands supply their own continuation context.
"""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_banishment_return_event_service import arrival_position, landing_position
from services.combat_banishment_service import LEDGER_KEY, is_banished
from services.combat_hazard_decision_service import hazard_with_choice, public_hazard_choices, hazard_wait_identity
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_turn_state_service import get_turn_state


def _current_turn(combat):
    index = combat.current_turn_index or 0
    order = combat.turn_order or []
    row = order[index] if 0 <= index < len(order) else {}
    return {'round': combat.round_number or 1, 'index': index,
        'actor_id': str(row.get('character_id') or row.get('id') or '')}


def _events(combat):
    return sorted((record['return_event'] for cast in
        ((getattr(combat, 'grid_data', None) or {}).get(LEDGER_KEY) or {}).get('casts', {}).values()
        for record in cast['targets'].values() if record.get('return_event')),
        key=lambda event: event['sequence'])


def event_turn(event):
    return event.get('execution_turn') or event['at_turn']


def event_for(combat, identity):
    return next((event for event in _events(combat) if event['id'] == identity), None)


def has_waiting_return_hazard(combat):
    return any(event.get('hazard_wait') or event.get('fall_wait') for event in _events(combat))


def has_unfinished_returns(combat):
    return any(event.get('status') != 'complete' for event in _events(combat))


def public_return_hazard(result):
    # Return aggregation is public tactical feedback, not another character sheet.
    fields = {'trigger', 'cell', 'position', 'label', 'damage_dice', 'damage_type', 'magical', 'damage_roll',
        'rolled_damage', 'damage_after_save', 'damage', 'final_damage', 'applied', 'target_id',
        'target_name', 'target_type', 'hp_before', 'hp_after', 'temporary_hp_before', 'temporary_hp_after',
        'conditions', 'dead', 'saving_throw', 'save_success', 'cancelled', 'cancellation_reason',
        'fall_distance_ft', 'protected'}
    fields.update({'damage_before_resistance', 'damage_after_resistance', 'resistance_applied',
        'resistance_sources', 'concentration_choice_cancelled'})
    value = {key: deepcopy(item) for key, item in result.items() if key in fields}
    if isinstance(result.get('absorb_elements'), dict):
        value['absorb_elements'] = {key: deepcopy(item)
            for key, item in result['absorb_elements'].items()
            if key in {'slot_level', 'slot_used', 'damage_dice', 'damage_type',
                       'resistance_condition', 'reaction_spent', 'type', 'caster_id',
                       'outcome', 'counterspelled', 'cancelled', 'counterspell_events'}}
    if isinstance(result.get('feather_fall'), dict):
        value['feather_fall'] = {key: deepcopy(item) for key, item in result['feather_fall'].items()
            if key in {'type', 'caster_id', 'slot_level', 'slot_level_number', 'reaction_spent',
                       'outcome', 'counterspelled', 'counterspell_events'}}
    if result.get('concentration_check'):
        value['concentration_check'] = {key: deepcopy(item)
            for key, item in result['concentration_check'].items()
            if key in {'dc', 'damage', 'total', 'automatic', 'roll_result', 'broke', 'cancelled', 'reason'}}
    if control := result.get('condition_damage_save'):
        value['condition_damage_save'] = deepcopy(control)
    return value


def save_return_hazard(db, session, combat, identity, *, result=None, prompt=None, return_fall=False):
    # Re-read the ledger: concentration loss during this contact can add returns.
    grid = deepcopy(combat.grid_data)
    events = [record['return_event'] for cast in grid[LEDGER_KEY]['casts'].values()
        for record in cast['targets'].values() if record.get('return_event')]
    event = next(event for event in events if event['id'] == identity)
    result_key, wait_key = ('fall_result', 'fall_wait') if return_fall else ('hazard_result', 'hazard_wait')
    if event.get(result_key) is not None:
        return
    if prompt:
        event[wait_key] = hazard_wait_identity(prompt)
    else:
        event.pop(wait_key, None)
        if return_fall:
            result = {**result, 'trigger': 'fall_damage'}
            if not result.get('protected') and not result.get('cancelled'):
                result['position'] = landing_position(event['fall'])
                event['hazard'] = deepcopy(event.get('landing_hazard'))
        event[result_key] = deepcopy(result)
        if not event.get('ready_candidates') and (not return_fall or not event.get('hazard')):
            event['status'] = 'complete'
        if result and not result.get('protected'):
            narration = ('原返场坠落的位置已改变，关闭未结算的伤害。'
                if return_fall and result.get('cancelled') else hazard_result_to_log_text(public_return_hazard(result)))
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=narration, dice_result={'hazard': public_return_hazard(result)}))
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')


def validate_return_choice(combat, character, req, continuation):
    event = event_for(combat, continuation.get('return_event_id'))
    identity = continuation.get('hazard_absorption_paid', req.pending_reaction_id)
    return_fall = continuation.get('return_fall')
    result_key, wait_key = ('fall_result', 'fall_wait') if return_fall else ('hazard_result', 'hazard_wait')
    if (not isinstance(identity, str) or not identity or not event or event.get(wait_key) != identity
            or event['target_id'] != str(character.id)
            or event_turn(event) != _current_turn(combat)
            or event.get(result_key) is not None):
        raise HTTPException(409, '返场危险的原事件或等待阶段已经改变，请刷新。')
    position = arrival_position(event)
    if return_fall:
        fall = event.get('fall') or {}
        if (not fall or return_fall != fall['id'] or not continuation.get('completed_hazard')
                or continuation.get('after') != event.get('fall_after')
                or continuation.get('turn_start_owner_id') != event_turn(event)['actor_id']):
            raise HTTPException(409, '返场坠落的原事件或专注等待已经改变，请刷新。')
        position = landing_position(fall)
    if position != continuation.get('position'):
        raise HTTPException(409, '返场危险的原事件或等待阶段已经改变，请刷新。')
    return event


def waiting_return_save(combat, character, identity):
    from services.combat_control_damage_choice_service import KEYS
    from services.combat_hazard_control_save_service import is_hazard_control_prompt

    state = get_turn_state(combat, character.id)
    for key in (KEYS['bardic'], KEYS['indomitable']):
        prompt = state.get(key) or {}
        if prompt.get('pending_reaction_id') != identity:
            continue
        control = is_hazard_control_prompt(prompt)
        origin = prompt.get('continuation') or {}
        validate_return_choice(combat, character, SimpleNamespace(pending_reaction_id=identity),
            origin['hazard_parent'] if control else origin)
        return prompt if control else public_hazard_choices(prompt)
    return None


def enemy_hazard_return_matches(combat, window):
    continuation = window.cast_state['continuation']
    event = event_for(combat, continuation.get('return_event_id'))
    if not event or event['status'] == 'complete' or not event.get('hazard'):
        return False
    hazard = window.pending_snapshot['hazard']
    current = _current_turn(combat)
    return (event['target_id'] == window.caster_id
        and event_turn(event) == current
        and continuation.get('turn_start_owner_id') == current['actor_id']
        and event.get('hazard_wait') == window.pending_spell_id
        and event.get('hazard_result') is None
        and arrival_position(event) == hazard['position']
        and all(hazard.get(key) == value for key, value in event['hazard'].items()))


def return_hazard_results(combat, *, exclude_ids=(), current_turn_only=True):
    current = _current_turn(combat)
    return [public_return_hazard(result) for event in _events(combat)
        if event['id'] not in exclude_ids and (not current_turn_only or event_turn(event) == current)
        for result in (event.get('fall_result'), event.get('hazard_result')) if result is not None]


async def begin_return_hazards(db, *, session, combat, owner_id, after):
    """Drain contact damage only; pending Ready declarations remain in the event."""
    from services.combat_banishment_return_fall_service import begin_return_fall

    current = _current_turn(combat)
    if current['actor_id'] != owner_id:
        raise HTTPException(409, '返场危险的父回合已经改变，请刷新。')
    while True:
        event = next((event for event in _events(combat)
            if event_turn(event) == current and ((event.get('fall') and event.get('fall_result') is None)
                or (event.get('hazard') and event.get('hazard_result') is None))), None)
        if event is None:
            return None
        if event.get('fall') and event.get('fall_result') is None:
            prompt = await begin_return_fall(db, session=session, combat=combat, owner_id=owner_id,
                after=after, event=event)
            if prompt:
                return prompt
            continue
        identity, target_id = event['id'], event['target_id']
        window = None
        if event.get('hazard_wait'):
            from services.instant_counterspell_service import windows
            window = windows(session).get(event['hazard_wait'])
        if window is not None and window.cast_state.get('parent_kind') == 'enemy_hazard_absorb':
            from services.enemy_hazard_absorb_service import counter_prompt, require_origin_receipt
            if not window.reactor_id or window.outcome is not None or not enemy_hazard_return_matches(combat, window):
                raise HTTPException(409, '原敌方返场危险等候的反制已经改变，请刷新。')
            await require_origin_receipt(db, session, combat, window)
            return await counter_prompt(db, session, combat, window)
        actor = await db.get(Character, target_id)
        if actor is None:
            actor = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                if str(enemy.get('id')) == target_id), None)
        if actor is None:
            raise HTTPException(409, '返场危险的目标已缺失，请恢复原目标。')
        if event.get('hazard_wait'):
            state = get_turn_state(combat, target_id)
            if not isinstance(actor, dict) and (prompt := waiting_return_save(combat, actor, event['hazard_wait'])):
                return prompt
            if window is not None:
                from services.combat_death_save_service import turn_token
                continuation = (window.pending_snapshot.get('hazard_absorb') or {}).get('continuation') or {}
                if (window.engine != 'defense' or window.cast_state.get('parent_kind') != 'hazard_absorb'
                        or window.combat_id != str(combat.id) or window.turn_token != turn_token(combat)
                        or window.caster_id != target_id or not window.reactor_id or window.outcome is not None
                        or continuation.get('return_event_id') != identity
                        or (state.get('pending_defense_cast') or {}).get('counterspell_id') != window.pending_spell_id):
                    raise HTTPException(409, '返场危险的反制施法或原事件已经改变，请刷新。')
                validate_return_choice(combat, actor,
                    SimpleNamespace(pending_reaction_id=window.pending_snapshot.get('pending_reaction_id')),
                    {**continuation, 'hazard_absorption_paid': window.pending_spell_id})
                from services.hazard_absorb_counterspell_service import counter_prompt
                return await counter_prompt(db, session, combat, window)
            pending = state.get('pending_attack_reaction') or {}
            continuation = (pending.get('hazard_absorb') or {}).get('continuation') or {}
            if (pending.get('trigger') != 'hazard_absorb'
                    or pending.get('pending_reaction_id') != event['hazard_wait']
                    or continuation.get('return_event_id') != identity):
                raise HTTPException(409, '返场危险的选择状态不一致，请恢复原等待。')
            validate_return_choice(combat, actor,
                SimpleNamespace(pending_reaction_id=pending['pending_reaction_id']), continuation)
            from services.combat_hazard_absorb_service import project_hazard_absorption
            from services.spell_component_service import session_component_others
            return project_hazard_absorption(actor, combat, pending, session=session,
                component_others=await session_component_others(db, session))
        position = arrival_position(event)
        if is_banished(actor) or (combat.entity_positions or {}).get(target_id) != position:
            result = {**deepcopy(event['hazard']), 'trigger': 'banishment_return',
                'target_id': target_id, 'target_name': actor.get('name') if isinstance(actor, dict) else actor.name,
                'applied': False, 'cancelled': True, 'cancellation_reason': 'participant_displaced',
                'damage': 0, 'final_damage': 0}
            save_return_hazard(db, session, combat, identity, result=result)
            continue
        source = 'banishment_return' if after.get('kind') == 'banishment_command' else 'turn_start'
        context = deepcopy(after)
        if source == 'banishment_return' and isinstance(actor, dict):
            from services.combat_banishment_return_command_service import command_origin, validate_return_command
            context['origin'] = command_origin(validate_return_command(combat, after))
        result, prompt = await hazard_with_choice(db, session=session, combat=combat,
            entity_id=target_id, position=position, hazard_descriptor=deepcopy(event['hazard']),
            continuation={'source': source, 'return_event_id': identity,
                'turn_start_owner_id': owner_id, 'after': context})
        if result:
            result['trigger'] = 'banishment_return'
        save_return_hazard(db, session, combat, identity, result=result, prompt=prompt)
        if prompt:
            return prompt
