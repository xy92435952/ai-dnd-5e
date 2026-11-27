"""Settle a captured battlefield fall inside the original Banishment return."""
from types import SimpleNamespace

from fastapi import HTTPException

from models import GameLog
from services.combat_banishment_return_event_service import landing_position
from services.combat_banishment_return_hazard_service import (
    _current_turn, _events, event_for, event_turn, save_return_hazard, validate_return_choice,
)
from services.combat_banishment_return_ready_service import save_return_ready
from services.combat_banishment_service import is_banished
from services.combat_fall_move_service import (
    PRIVATE, TRIGGER, authored_drop_at, is_falling_under_protection, land_fall,
    offer_fall_reaction, project_fall_prompt,
)
from services.combat_hazard_decision_service import public_hazard_choices
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import load_movement_actor, movement_value
from services.combat_turn_state_service import get_turn_state


def _actual_fall(combat, fall):
    current = _current_turn(combat)
    token = f"{current['round']}:{current['index']}:{current['actor_id']}"
    cell = authored_drop_at(combat, fall['position'])
    return bool(fall['combat_id'] == str(combat.id) and fall['turn_token'] == token
        and (combat.entity_positions or {}).get(fall['target_id']) == fall['position']
        and cell and cell['landing_z_ft'] == fall['landing_z_ft'] and cell['label'] == fall['label'])


def validate_return_fall(combat, req, pending, *, wait_id=None):
    identity = pending.get('return_fall_event_id')
    event = event_for(combat, identity)
    fall = (pending.get(PRIVATE) or {}).get('event')
    continuation = (event or {}).get('fall_after')
    if (not event or not fall or event.get('fall') != fall or event.get('fall_result') is not None
            or pending.get('trigger') != TRIGGER or not continuation
            or event['target_id'] != fall['target_id'] or event['position'] != fall['position']
            or event_turn(event) != _current_turn(combat) or not _actual_fall(combat, fall)
            or event.get('fall_wait') != (wait_id or req.pending_reaction_id)
            or req.reaction_type not in {'feather_fall', 'decline'} or req.pending_spell_id
            or req.pending_reaction_id != pending.get('pending_reaction_id') or req.combat_id != str(combat.id)
            or req.character_id != pending.get('reactor_character_id')
            or req.target_id not in {None, event['target_id']}):
        raise HTTPException(409, '返场坠落的原位置、回合或反应已改变，请刷新。')
    return fall, event


def save_return_fall_wait(combat, return_event_id, wait_id):
    save_return_ready(combat, return_event_id, fall_wait=wait_id)


async def return_fall_target(db, session, target_id):
    target = await load_movement_actor(db, session, target_id)
    if target is None or is_banished(target):
        raise HTTPException(409, '原返场坠落目标已经离开战场。')
    return target


async def _waiting_prompt(db, session, combat, event):
    identity = event['fall_wait']
    target_state = get_turn_state(combat, event['target_id'])
    choice = target_state.get('pending_indomitable') or {}
    if choice.get('pending_reaction_id') == identity:
        target = await load_movement_actor(db, session, event['target_id'])
        if target is None:
            raise HTTPException(409, '原返场坠落目标已缺失，请恢复原目标。')
        validate_return_choice(combat, target, SimpleNamespace(pending_reaction_id=identity),
            choice.get('continuation') or {})
        return public_hazard_choices(choice)

    from services.instant_counterspell_service import windows
    window = windows(session).get(identity)
    if window is not None:
        from services.combat_banishment_return_fall_reaction_service import counter_prompt, parent_matches
        if not window.reactor_id or window.outcome is not None or not parent_matches(combat, window):
            raise HTTPException(409, '原返场羽落术的反制窗口已经改变，请刷新。')
        if window.cast_state.get('automatic_enemy'):
            from services.enemy_return_feather_fall_service import require_enemy_return_origin

            require_enemy_return_origin(session, combat, window)
        return await counter_prompt(db, session, combat, window)

    for actor_id, state in (combat.turn_states or {}).items():
        pending = state.get('pending_attack_reaction') or {}
        if (pending.get('pending_reaction_id') != identity
                or pending.get('return_fall_event_id') != event['id']):
            continue
        req = SimpleNamespace(combat_id=str(combat.id), character_id=actor_id, target_id=event['target_id'],
            pending_reaction_id=identity, reaction_type='decline', pending_spell_id=None)
        validate_return_fall(combat, req, pending)
        caster = await load_movement_actor(db, session, actor_id)
        if caster is None or isinstance(caster, dict):
            raise HTTPException(409, '原返场羽落术施法者已缺失，请恢复原角色。')
        return await project_fall_prompt(db, session, combat, caster, pending)
    raise HTTPException(409, '返场坠落的等待状态不一致，请恢复原选择。')


def _fall_result(target, fall, *, protected=False, cancelled=False):
    return {'trigger': TRIGGER, 'target_id': fall['target_id'], 'position': fall['position'],
        'target_name': movement_value(target, 'name', '坠落者'),
        'label': fall['label'], 'protected': protected, 'cancelled': cancelled}


async def cancel_waiting_return_fall(db, session, combat, *, return_event_id, fall, wait_id):
    """Retire the exact original paid wait if its physical parent has gone stale."""
    if combat is None:
        return None
    event = event_for(combat, return_event_id)
    if (not event or event.get('fall') != fall or event.get('fall_wait') != wait_id
            or event.get('fall_result') is not None):
        return None
    target = await load_movement_actor(db, session, event['target_id'])
    result = {**_fall_result(target, fall, cancelled=True), 'damage': 0, 'final_damage': 0,
        'cancellation_reason': 'participant_displaced'}
    save_return_hazard(db, session, combat, event['id'], result=result, return_fall=True)
    return result


async def settle_return_fall(db, *, session, combat, caster, pending, fall, event, effect=None, receipt=None):
    target_id = fall['target_id']
    target = await return_fall_target(db, session, target_id)
    target_name = movement_value(target, 'name', '坠落者')
    after = event['fall_after']
    caster_name = movement_value(caster, 'name', target_name)
    enemy_cast = isinstance(caster, dict)
    protected = (effect is not None and not effect.get('counterspelled')
        and effect.get('outcome') != 'cancelled')
    if protected or is_falling_under_protection(session, combat, target_id):
        narration = (f'{caster_name}施放羽落术，{target_name}开始缓慢下降。' if protected
            else f'{target_name}仍在羽落术保护下缓慢下降。')
        if not enemy_cast:
            db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=narration))
        result = _fall_result(target, fall, protected=True)
        if enemy_cast:
            result.update(feather_fall=effect, damage=0, final_damage=0)
        save_return_hazard(db, session, combat, event['id'], result=result, return_fall=True)
        return result, None, narration

    declined = [*pending[PRIVATE]['declined'], str(caster.id)] if caster and not enemy_cast else []
    prompt = await offer_fall_reaction(db, session, combat, fall, target,
        parent={'return_fall_event_id': event['id']}, declined=declined)
    if prompt:
        save_return_fall_wait(combat, event['id'], prompt['pending_reaction_id'])
        return None, prompt, '等待可施放羽落术的角色决定。'

    continuation = {'source': 'banishment_return' if after.get('kind') == 'banishment_command' else 'turn_start',
        'return_event_id': event['id'], 'return_fall': fall['id'],
        'turn_start_owner_id': _current_turn(combat)['actor_id'], 'after': after}
    if receipt:
        continuation['hazard_receipts'] = [receipt]
    result, prompt = await land_fall(db, session, combat, target, fall, continuation=continuation)
    result = {**result, 'trigger': TRIGGER, 'position': landing_position(fall)}
    if enemy_cast:
        result['feather_fall'] = effect
    save_return_hazard(db, session, combat, event['id'], result=result, prompt=prompt, return_fall=True)
    narration = hazard_result_to_log_text(result)
    if effect is not None:
        reason = '已失效' if effect.get('outcome') == 'cancelled' else '被反制'
        narration = f'{caster_name}的羽落术{reason}。{narration}'
    return result, prompt, narration


async def begin_return_fall(db, *, session, combat, owner_id, after, event=None):
    current = _current_turn(combat)
    if current['actor_id'] != owner_id:
        raise HTTPException(409, '返场坠落的父回合已经改变，请刷新。')
    if event is None:
        event = next((row for row in _events(combat) if event_turn(row) == current
            and row.get('fall') and row.get('fall_result') is None), None)
    if event is None:
        return None
    if event.get('fall_wait'):
        if event.get('fall_after') != after:
            raise HTTPException(409, '原返场坠落的父命令已经改变，请刷新。')
        return await _waiting_prompt(db, session, combat, event)

    fall = event['fall']
    if event.get('execution_turn') == current:
        # The owner can claim an unstarted arrival as an existing return event.
        # Stamp its actual execution turn without recapturing any geometry.
        fall = {**fall, 'turn_token': f"{current['round']}:{current['index']}:{owner_id}"}
    target = await load_movement_actor(db, session, event['target_id'])
    if target is None:
        raise HTTPException(409, '返场坠落的目标已缺失，请恢复原目标。')
    if is_banished(target) or not _actual_fall(combat, fall):
        result = {**_fall_result(target, fall, cancelled=True), 'damage': 0, 'final_damage': 0,
            'cancellation_reason': 'participant_displaced'}
        save_return_hazard(db, session, combat, event['id'], result=result, return_fall=True)
        return None
    save_return_ready(combat, event['id'], fall_after=after, fall=fall)
    event = event_for(combat, event['id'])
    effect, caster = None, None
    if isinstance(target, dict) and not is_falling_under_protection(session, combat, event['target_id']):
        from services.enemy_return_feather_fall_service import stage_enemy_return_fall

        effect, prompt = await stage_enemy_return_fall(db, session, combat, target, fall, event)
        if prompt:
            return prompt
        if effect:
            caster = await load_movement_actor(db, session, effect.get('caster_id', event['target_id']))
    _, prompt, _ = await settle_return_fall(db, session=session, combat=combat,
        caster=caster, pending=None, fall=fall, event=event, effect=effect)
    return prompt
