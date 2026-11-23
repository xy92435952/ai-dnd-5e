"""Durable original Recharge event and its post-injury concentration choices."""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state

FRAME = 'pending_recharge_damage'


def get_recharge_frame(combat):
    frames = [state[FRAME] for state in (combat.turn_states or {}).values()
        if isinstance(state, dict) and isinstance(state.get(FRAME), dict)]
    if len(frames) > 1:
        raise HTTPException(409, '存在冲突的原充能伤害，请核实存档。')
    return frames[0] if frames else None


def save_recharge_frame(combat, frame):
    states = dict(combat.turn_states or {})
    owner = str(frame['source_id'])
    states[owner] = {**states.get(owner, {}), FRAME: frame}
    combat.turn_states = states
    if hasattr(combat, '_sa_instance_state'):
        flag_modified(combat, 'turn_states')


def clear_recharge_frame(combat, frame):
    states = dict(combat.turn_states or {})
    owner = str(frame['source_id'])
    state = dict(states.get(owner) or {})
    if (state.get(FRAME) or {}).get('id') != frame['id']:
        raise HTTPException(409, '原充能伤害已改变，请刷新。')
    state.pop(FRAME, None)
    states[owner] = state
    combat.turn_states = states
    if hasattr(combat, '_sa_instance_state'):
        flag_modified(combat, 'turn_states')


def recharge_fingerprint(frame):
    frozen = {key: deepcopy(frame.get(key)) for key in (
        'id', 'version', 'combat_id', 'turn_token', 'source_id', 'ability', 'damage_roll',
        'base_damage', 'turn_order', 'next_index')}
    frozen['targets'] = [{key: deepcopy(event.get(key)) for key in (
        'target_id', 'target_type', 'target_snapshot', 'damage_type', 'damage', 'save_result')}
        for event in frame.get('targets') or []]
    return sha256(json.dumps(frozen, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode()).hexdigest()


def require_recharge_frame(combat):
    frame = get_recharge_frame(combat)
    if (not frame or frame.get('version') != 1 or frame.get('combat_id') != str(combat.id)
            or frame.get('turn_token') != turn_token(combat)
            or frame.get('fingerprint') != recharge_fingerprint(frame)
            or frame.get('phase') not in {'defenses', 'injuries', 'aftermath', 'finish'}
            or not isinstance(frame.get('targets'), list) or not frame['targets']
            or type(frame.get('target_index')) is not int
            or not 0 <= frame['target_index'] <= len(frame['targets'])
            or frame.get('source_id') != str(combat.turn_order[combat.current_turn_index]['character_id'])):
        raise HTTPException(409, '原充能伤害的目标、骰或回合已改变，请刷新。')
    return frame


def _save_damage_frame(combat, frame, source):
    if source == 'boss_save_damage':
        from services.combat_boss_save_damage_service import save_boss_frame
        save_boss_frame(combat, frame)
    else:
        save_recharge_frame(combat, frame)


async def record_recharge_concentration(db, session, combat, frame, event, character, log, *, source='ai_recharge_damage'):
    if log:
        db.add(log)
        detail = deepcopy(log.dice_result)
        event['result']['concentration_check'] = detail
        frame.setdefault('concentration_checks', []).append(detail)
        if detail.get('broke'):
            from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
            from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
            name = detail['spell_name']
            updates = await clear_concentration_effects_for_caster(db, session, character.id, spell_name=name)
            event['result']['concentration_effect_updates'] = updates
            await clear_ready_spell_for_lost_concentration(db, session, character,
                concentration_spell_name=name, reason='concentration_lost', triggered_by=frame['source_id'])
    from services.combat_temporary_hp_service import build_character_target_state
    state = {**event['result']['target_state'], **build_character_target_state(character),
        'concentration': character.concentration}
    event['result'].update(state, target_state=state, target_new_hp=character.hp_current)
    _save_damage_frame(combat, frame, source)


async def advance_recharge_concentration(db, session, combat, frame, event, *, source='ai_recharge_damage'):
    if event.get('concentration_done'):
        return None
    character = await db.get(Character, event['target_id'])
    if character is None:
        event['concentration_done'] = True
        return None
    if event.get('concentration_waiting_id'):
        pending = get_turn_state(combat, character.id).get('pending_indomitable') or {}
        if pending.get('pending_reaction_id') != event['concentration_waiting_id']:
            raise HTTPException(409, '原充能伤害的专注选择已改变，请刷新。')
        from services.combat_hazard_decision_service import public_hazard_choices
        return public_hazard_choices(pending)
    from services.combat_concentration_service import do_concentration_check
    origin = {'source': source, 'caster_id': frame['source_id'],
        ('boss_damage_id' if source == 'boss_save_damage' else 'recharge_id'): frame['id'],
        'target_id': event['target_id'], 'index': frame['target_index']}
    log = await do_concentration_check(character, event['result']['damage'], str(session.id),
        session=session, combat=combat, continuation=origin,
        context=f"{frame['ability'].get('name', '充能能力')}伤害后的专注豁免")
    pending = get_turn_state(combat, character.id).get('pending_indomitable') or {}
    if pending and all((pending.get('continuation') or {}).get(k) == v for k, v in origin.items()):
        event['concentration_waiting_id'] = pending['pending_reaction_id']
        pending.update(damage_applied=True, applied_damage=event['result']['damage'])
        state = dict(combat.turn_states.get(str(character.id)) or {})
        state['pending_indomitable'] = pending
        combat.turn_states = {**combat.turn_states, str(character.id): state}
        _save_damage_frame(combat, frame, source)
        from services.combat_hazard_decision_service import public_hazard_choices
        return public_hazard_choices(pending)
    await record_recharge_concentration(db, session, combat, frame, event, character, log, source=source)
    event['concentration_done'] = True
    return None


def require_recharge_concentration(combat, character, req, continuation):
    frame = require_recharge_frame(combat)
    return _require_saved_concentration(frame, character, req, continuation, 'recharge_id')


def require_boss_concentration(combat, character, req, continuation):
    from services.combat_boss_save_damage_service import require_boss_frame
    frame = require_boss_frame(combat)
    return _require_saved_concentration(frame, character, req, continuation, 'boss_damage_id')


def _require_saved_concentration(frame, character, req, continuation, identity_key):
    index = frame['target_index']
    if (frame['phase'] != 'aftermath' or index >= len(frame['targets'])
            or continuation.get(identity_key) != frame['id']
            or continuation.get('caster_id') != frame['source_id']
            or continuation.get('index') != index
            or continuation.get('target_id') != str(character.id)
            or frame['targets'][index]['target_id'] != str(character.id)
            or frame['targets'][index].get('concentration_waiting_id') != req.pending_reaction_id
            or req.pending_spell_id or req.target_id not in {None, str(character.id)}):
        raise HTTPException(409, '原充能伤害的专注事件不匹配，请刷新。')
    return frame


async def resume_recharge_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from api.combat.ai_turn_special import resume
    frame = require_recharge_concentration(combat, character, req, continuation)
    event = frame['targets'][frame['target_index']]
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await record_recharge_concentration(db, session, combat, frame, event, character, log)
    event['concentration_done'] = True
    event.pop('concentration_waiting_id', None)
    save_recharge_frame(combat, frame)
    result = await resume(db, session, combat)
    result.update(reaction_type=req.reaction_type, pending_reaction_id=req.pending_reaction_id,
        reaction_resolved=True, reaction_effect={'concentration_check': deepcopy(log.dice_result)})
    if save.get('indomitable'):
        reroll = save['indomitable']
        result['dice_roll'] = {'faces': 20, 'result': reroll['rolled_result'],
            'rolls': reroll['rolls'], 'count': len(reroll['rolls']), 'label': '不屈：专注豁免'}
    return result


async def resume_boss_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_boss_save_damage_service import resume
    frame = require_boss_concentration(combat, character, req, continuation)
    event = frame['targets'][frame['target_index']]
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await record_recharge_concentration(db, session, combat, frame, event, character, log,
        source='boss_save_damage')
    event['concentration_done'] = True
    event.pop('concentration_waiting_id', None)
    _save_damage_frame(combat, frame, 'boss_save_damage')
    result = await resume(db, session, combat, user_id=user_id)
    result.update(reaction_type=req.reaction_type, pending_reaction_id=req.pending_reaction_id,
        reaction_resolved=True, reaction_effect={'concentration_check': deepcopy(log.dice_result)})
    if save.get('indomitable'):
        reroll = save['indomitable']
        result['dice_roll'] = {'faces': 20, 'result': reroll['rolled_result'],
            'rolls': reroll['rolls'], 'count': len(reroll['rolls']), 'label': '不屈：专注豁免'}
    return result
