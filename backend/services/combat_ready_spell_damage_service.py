"""Keep a paid single-target Ready result through concentration and arrivals."""
from copy import deepcopy
from types import SimpleNamespace

from fastapi import HTTPException
from models import Character
from services.combat_death_save_service import turn_token
from services.combat_ready_spell_hit_service import FRAME
from services.combat_turn_state_service import get_turn_state, save_turn_state


def supports_ready_damage(combat, ready, spell):
    from services.combat_banishment_return_ready_spell_service import ready_parent_durable
    if ((ready or {}).get('magic_missile_policy') or {}).get('version') == 2:
        return False  # The saved v2 engine owns each individual dart consequence.
    if (ready or {}).get('blight_spell_policy') == 1 or (ready or {}).get('toll_spell_policy') == 1:
        return False  # The single-target resolver owns the original effect and aftermath.
    if (ready or {}).get('single_spell_policy') == 1:
        from services.combat_single_spell_service import is_single_spell
        if is_single_spell(spell) or (spell.get('name_en') == 'Ray of Frost' and spell.get('ray_of_frost_damage_snapshot')):
            return False  # Its saved hit already owns concentration and aftermath.
    return bool(combat and spell.get('type') == 'damage' and not spell.get('aoe') and not spell.get('ray_count')
        and ready_parent_durable(combat, ready))


async def settle_ready_damage(db, *, session, combat, ready, spell, result, context=None, contact=None):
    from services.combat_acid_splash_service import is_acid_splash
    if is_acid_splash(spell) or (result.get('dice_detail') or {}).get('missiles'):
        # Its explicit-target engine has already completed each target's saved
        # concentration and aftermath before advancing to the next target.
        return result
    if not supports_ready_damage(combat, ready, spell) or (result.get('dice_detail') or {}).get('rays'):
        return result
    context = deepcopy(context or {})
    context['completed_ready_result'] = deepcopy(result)
    context.setdefault('damage_concentration', {'started': False})
    phase = context['damage_concentration']
    if 'target_concentration' not in phase:
        from services.concentration_identity_service import bind_concentration_check
        target = await db.get(Character, result['target_id'])
        identity = {'spell_name': target.concentration if target else None}
        if target and target.concentration:
            bind_concentration_check(target, identity)
        phase['target_concentration'] = identity
    context.setdefault('contact', deepcopy(contact))
    return await advance_ready_damage(db, session, combat, ready, spell, context)


async def finish_check(db, session, combat, ready, context, target, log):
    from services.combat_ray_concentration_service import finish_ray_concentration
    result = context['completed_ready_result']
    checkpoint = {'application': {'dice_detail': deepcopy(result.get('dice_detail') or {}),
        'target_state': deepcopy(result['target_state']), 'target_new_hp': target.hp_current}}
    await finish_ray_concentration(db, session, combat, target, checkpoint, log, ready['actor_id'])
    result.update(checkpoint['application'])
    for row in result.get('target_results') or []:
        if row.get('target_id') == target.id:
            row.update(deepcopy(result['target_state']))


async def advance_ready_damage(db, session, combat, ready, spell, context):
    from services.combat_banishment_return_reaction_move_service import reaction_returns_pending
    from services.combat_concentration_service import do_concentration_check
    from services.combat_hazard_decision_service import public_hazard_choices
    from services.combat_move_continuation_service import public_move_state
    result = context['completed_ready_result']
    caster_id, target_id = str(ready['actor_id']), str(result['target_id'])
    target = await db.get(Character, target_id)
    phase = context['damage_concentration']
    from services.combat_ready_contact_service import advance_ready_contact
    prompt = await advance_ready_contact(db, session, combat, ready, context)
    if not prompt and not reaction_returns_pending(combat) and target and str(target.session_id) == str(session.id) and not phase['started']:
        phase['started'] = True
        damage = (result.get('target_state') or {}).get('damage', 0)
        origin = {'source': 'ready_spell_damage', 'caster_id': caster_id, 'target_id': target_id,
            'movement_owner_id': ready.get('_movement_owner_id') or target_id}
        from services.concentration_identity_service import saved_concentration_replaced
        identity = phase.get('target_concentration')
        still_same = (identity is None or identity.get('spell_name') == target.concentration
            and not saved_concentration_replaced(target, identity))
        log = (await do_concentration_check(target, damage, str(session.id), session=session,
            combat=combat, continuation=origin, context=f"{ready['spell_name']}伤害后的专注豁免")) if still_same else None
        if result.get('target_state'):
            await finish_check(db, session, combat, ready, context, target, log)
        pending = get_turn_state(combat, target_id).get('pending_indomitable') or {}
        saved = pending.get('continuation') or {}
        if all(saved.get(key) == value for key, value in origin.items()):
            pending.update(damage_applied=True, applied_damage=damage)
            state = get_turn_state(combat, target_id)
            state['pending_indomitable'] = pending
            save_turn_state(combat, target_id, state)
            prompt = public_hazard_choices(pending)
    waiting_return = not prompt and reaction_returns_pending(combat)
    aftermath = False
    if target and (result.get('target_state') or {}).get('damage', 0) > 0 and not prompt and not waiting_return:
        from services.combat_ray_aftermath_service import advance_ray_aftermath
        phase['application'] = {key: deepcopy(context['completed_ready_result'].get(key))
            for key in ('dice_detail', 'target_state', 'target_new_hp')}
        application = SimpleNamespace(**deepcopy(phase['application']))
        prompt = await advance_ray_aftermath(db, session=session, combat=combat,
            checkpoint=phase, application=application,
            origin={'family': 'ready_damage', 'caster_id': caster_id, 'target_id': target_id,
                'movement_owner_id': str(ready.get('_movement_owner_id') or target_id)},
            caster_name=result['actor_name'], spell_name=ready['spell_name'],
            spell=spell, attack_roll=result.get('attack_result'))
        context['completed_ready_result'].update(deepcopy(phase['application']))
        aftermath = bool(prompt)
        waiting_return = not prompt and reaction_returns_pending(combat)
    result = deepcopy(context['completed_ready_result'])
    result.update(awaiting_damage=bool(prompt or waiting_return), awaiting_return=bool(waiting_return),
        pending_defense=False, pending_concentration=bool(prompt) and not aftermath, pending_after_damage=aftermath,
        pending_save=bool(prompt or waiting_return), reaction_prompt=prompt)
    state = get_turn_state(combat, caster_id)
    state.pop(FRAME, None)
    if prompt or waiting_return:
        result['narration'] += ('；伤害已结算，等待伤后反应。' if aftermath else
            '；伤害已结算，等待专注选择。' if prompt else '；先处理放逐返场后果。')
        state['ready_action_resolved'] = {**state.get('ready_action_resolved', {}), 'awaiting_damage': True}
        state[FRAME] = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
            'pending_reaction_id': (prompt or {}).get('pending_reaction_id'), 'return_wait': bool(waiting_return),
            'target_id': target_id, 'ready_action': deepcopy(ready), 'spell': deepcopy(spell),
            'engine': 'enemy' if result.get('actor_is_enemy') else 'character', 'context': deepcopy(context),
            'result': deepcopy(result)}
    else:
        state['ready_action_resolved'] = {**state.get('ready_action_resolved', {}), 'awaiting_damage': False}
    save_turn_state(combat, caster_id, state)
    result['turn_state'] = public_move_state(state)
    return result


def require_ready_damage(combat, character, req, continuation):
    from services.combat_movement_frame_service import movement_frame
    frame = deepcopy(get_turn_state(combat, continuation['caster_id']).get(FRAME) or {})
    context = frame.get('context') or {}
    ready = frame.get('ready_action') or {}
    owner_id = str(ready.get('_movement_owner_id') or character.id)
    parent = movement_frame(combat, owner_id, ready.get('_movement_depth', 0)) or {}
    entries = parent.get('ready_actions') or []
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('target_id') != str(character.id) or not context.get('completed_ready_result')
            or continuation.get('movement_owner_id') != owner_id or parent.get('phase') != 'ready'
            or not entries or entries[-1].get('actor_id') != continuation['caster_id']
            or entries[-1].get('target_id') != str(character.id) or not entries[-1].get('pending_concentration')
            or not (context.get('damage_concentration') or {}).get('started')):
        raise HTTPException(409, '准备法术伤害后的原专注选择已经改变，请刷新。')
    return frame


async def resume_ready_damage(db, *, session, combat, character, req, continuation, save, user_id):
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ready_spell_hit_service import continue_ready_spell_choice
    frame = require_ready_damage(combat, character, req, continuation)
    context = frame['context']
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await finish_check(db, session, combat, frame['ready_action'], context, character, log)
    return await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
        req=req, effect={'concentration_check': deepcopy(log.dice_result)}, frame=frame,
        context=context, caster_id=continuation['caster_id'])
