"""Resolve character concentration after an already-applied non-ray AI spell."""
from copy import deepcopy
from dataclasses import asdict

from fastapi import HTTPException
from models import Character
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_banishment_return_hazard_service import has_unfinished_returns


async def record_check(db, session, combat, actor, resolution, phase, log, caster_id):
    if log:
        db.add(log)
        phase.setdefault('checks', []).append(deepcopy(log.dice_result))
        if log.dice_result.get('broke'):
            from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
            from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
            name = log.dice_result['spell_name']
            await clear_concentration_effects_for_caster(db, session, actor.id, spell_name=name)
            await clear_ready_spell_for_lost_concentration(db, session, actor,
                concentration_spell_name=name, reason='concentration_lost', triggered_by=caster_id)
    from services.combat_temporary_hp_service import build_character_target_state
    for row in [resolution.target_state, *(resolution.aoe_results or [])]:
        if row and str(row.get('target_id')) == str(actor.id):
            row.update(build_character_target_state(actor), concentration=actor.concentration)
    resolution.dice_detail = {**(resolution.dice_detail or {}), 'concentration_checks': deepcopy(phase.get('checks', []))}


async def advance_ai_spell_concentration(db, *, session, combat, actor_id, saved, resolution):
    from services.combat_acid_splash_service import is_acid_splash
    if (resolution.area_spell_complete or resolution.spell_data.get('type') != 'damage' or (resolution.dice_detail or {}).get('rays')
            or is_acid_splash(resolution.spell_data)
            or has_unfinished_returns(combat)):
        return None
    phase = saved.setdefault('damage_concentration', {'index': 0, 'targets': [
        {'target_id': row['target_id'], 'damage': row.get('damage', 0)}
        for row in (resolution.aoe_results or [resolution.target_state]) if row and row.get('target_id')]})
    from services.combat_concentration_service import do_concentration_check
    while phase['index'] < len(phase['targets']):
        row = phase['targets'][phase['index']]
        actor = await db.get(Character, row['target_id'])
        if actor and str(actor.session_id) == str(session.id):
            origin = {'source': 'ai_spell_damage', 'caster_id': actor_id, 'target_id': str(actor.id), 'index': phase['index']}
            log = await do_concentration_check(actor, row['damage'], str(session.id), session=session, combat=combat,
                continuation=origin, context=f'{resolution.spell_name}伤害后的专注豁免')
            pending = get_turn_state(combat, actor.id).get('pending_indomitable') or {}
            continuation = pending.get('continuation') or {}
            if all(continuation.get(key) == value for key, value in origin.items()):
                phase['waiting_id'] = pending['pending_reaction_id']
                pending.update(damage_applied=True, applied_damage=row['damage'])
                state = get_turn_state(combat, actor.id)
                state['pending_indomitable'] = pending
                save_turn_state(combat, actor.id, state)
                from services.combat_hazard_decision_service import public_hazard_choices
                return public_hazard_choices(pending)
            await record_check(db, session, combat, actor, resolution, phase, log, actor_id)
        phase['index'] += 1
        if has_unfinished_returns(combat):
            break
    return None


def require_ai_spell_concentration(combat, character, req, continuation):
    from services.combat_death_save_service import turn_token
    saved = deepcopy(get_turn_state(combat, continuation['caster_id']).get('ai_spell_continuation') or {})
    phase = saved.get('damage_concentration') or {}
    index = phase.get('index', -1)
    targets = phase.get('targets') or []
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or saved.get('turn_token') != turn_token(combat) or not saved.get('completed_resolution')
            or phase.get('waiting_id') != req.pending_reaction_id or index != continuation.get('index')
            or not 0 <= index < len(targets) or targets[index]['target_id'] != str(character.id)):
        raise HTTPException(409, 'AI法术伤害后的原专注选择已经改变，请刷新。')
    return saved


async def resume_ai_spell_concentration(db, *, session, combat, character, req, continuation, save, user_id):
    from services.combat_ai_spell_models import AiSpellResolution
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
    saved = require_ai_spell_concentration(combat, character, req, continuation)
    resolution = AiSpellResolution(**deepcopy(saved['completed_resolution']))
    phase = saved['damage_concentration']
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await record_check(db, session, combat, character, resolution, phase, log, continuation['caster_id'])
    phase['index'] += 1
    phase.pop('waiting_id', None)
    saved['completed_resolution'] = asdict(resolution)
    result = await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
        req=req, saved=saved, caster_id=continuation['caster_id'], user_id=user_id,
        effect={'concentration_check': deepcopy(log.dice_result)})
    from api.combat._shared import _project_combat_event_for_user
    return await _project_combat_event_for_user(db, session, user_id, result)
