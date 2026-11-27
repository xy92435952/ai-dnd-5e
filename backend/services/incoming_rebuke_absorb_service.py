"""A paid Rebuke waits for the enemy's fire defense before injury."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _clear_defense, _enemy

KIND = 'incoming_rebuke_absorb'
_MARKER = 'pending_rebuke_absorb'
_MISMATCH = '原地狱斥责或吸收元素回执已改变，请刷新。'


def _marker(window):
    return {'counterspell_id': window.pending_spell_id,
        'damage_fingerprint': combat_command_fingerprint(window.pending_snapshot)}


def supports(rebuke):
    parent_kind = rebuke.get('parent_kind')
    if parent_kind == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import supports_enemy_absorb

        return supports_enemy_absorb(rebuke)
    return parent_kind in {'incoming_rebuke', 'legendary_rebuke', 'ai_return_rebuke'}


def parent_matches(combat, window):
    party = window.cast_state['rebuke_caster_id']
    if (window.pending_snapshot.get('target_id') != window.caster_id
            or get_turn_state(combat, party).get(_MARKER) != _marker(window)):
        return False
    rebuke = window.cast_state['rebuke']
    parent_kind = rebuke.get('parent_kind')
    if parent_kind == 'legendary_rebuke':
        from services.legendary_defense_counterspell_service import parent_context_matches
    elif parent_kind == 'ai_return_rebuke':
        from services.ai_return_rebuke_counterspell_service import parent_context_matches
    elif parent_kind == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import parent_context_matches
    else:
        return True
    return parent_context_matches(combat, rebuke)


def receipt_matches(session, window):
    rebuke = window.cast_state['rebuke']
    parent_kind = rebuke.get('parent_kind')
    if parent_kind == 'legendary_rebuke':
        from services.legendary_rebuke_counterspell_service import receipt_context_matches
    elif parent_kind == 'ai_return_rebuke':
        from services.ai_return_rebuke_counterspell_service import receipt_context_matches
    elif parent_kind == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import receipt_context_matches
    else:
        return True
    return receipt_context_matches(session, rebuke)


async def resume_cast(db, session, combat, window):
    from services.instant_counterspell_service import matches

    cast = window.cast_state
    rebuke = cast['rebuke']
    parent_kind = rebuke.get('parent_kind')
    closing = bool(cast.get('closing_combat'))
    bound = matches(session, combat, window)

    async def resolve():
        return await continue_cast(db, session, combat, window)

    if parent_kind == 'ai_return_rebuke':
        from services.ai_return_rebuke_counterspell_service import resume_saved_ai

        return await resume_saved_ai(db, session, combat, rebuke, cast['rebuke_caster_id'], resolve,
            bound=bound, closing=closing)
    if bound and closing and parent_kind == 'ray_rebuke':
        from services.ray_rebuke_counterspell_service import close_saved_ai_spell

        return await close_saved_ai_spell(db, session, combat, rebuke, resolve)
    if bound and not closing:
        if parent_kind == 'legendary_rebuke':
            from services.legendary_defense_counterspell_service import resume_saved_boss

            return await resume_saved_boss(db, session, rebuke, resolve)
        if parent_kind == 'ray_rebuke':
            from services.ray_rebuke_counterspell_service import resume_saved_ray

            return await resume_saved_ray(db, session, combat, rebuke, cast['ray_incoming'], resolve,
                waiting=bool(window.reactor_id))
    return await resolve()


def require_origin_receipt(session, combat, window):
    from services.instant_counterspell_service import matches

    cast = window.cast_state
    origin = cast['origin']
    record = combat_receipt(session, origin['receipt_key'])
    response = record.response if record else None
    prompt = (response or {}).get('reaction_prompt') or {}
    if (not matches(session, combat, window) or not response
            or record.actor_character_id != cast['rebuke_caster_id'] or record.combat_id != window.combat_id
            or record.fingerprint != combat_command_fingerprint(origin['payload'])
            or response.get('reaction_type') != 'hellish_rebuke' or not response.get('pending_counterspell')
            or prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id):
        raise HTTPException(409, _MISMATCH)
    if attack := cast['rebuke'].get('ordinary_attack_origin'):
        from services.ai_counterspell_service import identity as ai_receipt_key

        token = attack['turn_token']
        parent = combat_receipt(session, ai_receipt_key(window.combat_id, token))
        saved = (parent.response or {}) if parent else {}
        summary = attack['summary']
        payload = {'combat_id': window.combat_id, 'expected_turn_token': token}
        if (not parent or parent.combat_id != window.combat_id or parent.actor_character_id != window.caster_id
                or parent.fingerprint != combat_command_fingerprint(payload)
                or any(saved.get(key) != summary.get(key) for key in ('attack_result', 'damage', 'target_id'))):
            raise HTTPException(409, _MISMATCH)
    for choice in cast['rebuke_counter_choices']:
        previous = combat_receipt(session, f"reaction:{choice['event_id']}")
        if (not previous or previous.actor_character_id != choice['actor_id']
                or previous.combat_id != window.combat_id
                or previous.follow_spell_receipt != origin['receipt_key']
                or previous.fingerprint != combat_command_fingerprint(choice['payload'])):
            raise HTTPException(409, _MISMATCH)
    return response


async def stage(db, session, combat, caster, enemy, rebuke, checkpoint, response):
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
    from services.instant_counterspell_service import advance, save
    from services.spell_component_service import session_component_others

    others = await session_component_others(db, session)
    components = [{'damage_type': 'fire', 'damage': checkpoint['damage_before_resistance'], 'magical': True}]
    choice = enemy_absorb_payment_choice(session, combat, enemy, components, component_others=others)
    if choice is None:
        return None
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    counter_id = str(uuid4())
    caster_id, enemy_id = str(caster.id), str(enemy['id'])
    window = InstantCounterWindow(engine='defense', combat_id=rebuke.combat_id, turn_token=rebuke.turn_token,
        caster_id=enemy_id, pending_spell_id=counter_id, pending_snapshot=deepcopy(checkpoint),
        cast_state={'parent_kind': KIND, 'origin': deepcopy(rebuke.cast_state['origin']),
            'rebuke': deepcopy(rebuke.cast_state), 'rebuke_caster_id': caster_id,
            'rebuke_counter_choices': deepcopy(rebuke.choices),
            'deferred_lair_action': deepcopy(rebuke.pending_snapshot.get('deferred_lair_action')),
            'base_response': deepcopy(response), 'actor_name': enemy['name'], 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=enemy_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    if rebuke.cast_state.get('parent_kind') == 'ray_rebuke':
        window.cast_state['ray_incoming'] = deepcopy(rebuke.pending_snapshot)
    for identity, key, value in ((enemy_id, 'pending_defense_cast', {'counterspell_id': counter_id}),
                                (caster_id, _MARKER, _marker(window))):
        state = get_turn_state(combat, identity)
        state[key] = value
        save_turn_state(combat, identity, state)
    save(session, window)
    await advance(db, session, combat, window)
    return await continue_cast(db, session, combat, window)


async def continue_cast(db, session, combat, window):
    from services.combat_enemy_damage_service import enemy_target_state
    from services.enemy_absorb_elements_service import apply_enemy_absorb
    from services.instant_counterspell_service import matches, project, prompt, record_resolution, save
    from services.rebuke_counterspell_service import apply_enemy_checkpoint, finish_incoming_outcome, remember_rebuke

    cast, checkpoint = window.cast_state, window.pending_snapshot
    caster_id = cast['rebuke_caster_id']
    response = deepcopy(cast['base_response'])
    if window.reactor_id:
        reactor = await db.get(Character, window.reactor_id)
        response.update(pending_counterspell=True, pending_save=True, pending_defense=True,
            reaction_prompt=await project(db, session, combat, reactor, prompt(window, reactor)),
            reaction_resolved=False,
            narration='敌方已施放吸收元素，等待反制。地狱斥责的原骰和豁免已保存。')
    else:
        caster = await db.get(Character, caster_id)
        enemy = _enemy(session, window.caster_id)
        bound = matches(session, combat, window) and not cast.get('closing_combat')
        valid = (bound and caster is not None and str(caster.session_id) == str(session.id)
            and present_in_scene(caster, session) and enemy is not None
            and enemy['hp_current'] > 0 and present_in_scene(enemy, session))
        outcome = window.outcome if valid else 'cancelled'
        window.outcome = outcome
        save(session, window, remove=True)
        record_resolution(db, session, window)
        _clear_defense(combat, window)
        state = get_turn_state(combat, caster_id)
        if (state.get(_MARKER) or {}).get('counterspell_id') == window.pending_spell_id:
            state.pop(_MARKER)
            save_turn_state(combat, caster_id, state)
        details = {'type': 'absorb_elements', 'target_id': window.caster_id,
            'spell_slot_level': cast['payment']['slot_level'], 'slot_used': cast['payment']['slot_used'],
            'damage_type': 'fire', 'counterspelled': outcome == 'countered', 'cancelled': outcome == 'cancelled',
            'counterspell_events': deepcopy(window.events)}
        if outcome == 'resolved':
            details.update(apply_enemy_absorb(session, combat, enemy, cast['payment']))
        if outcome in {'resolved', 'countered'}:
            await apply_enemy_checkpoint(db, session, caster, checkpoint, response)
        else:
            response['reaction_effect'].update(rolled_damage=checkpoint['damage_roll']['total'],
                damage_roll=deepcopy(checkpoint['damage_roll']), save=deepcopy(checkpoint['save']),
                save_success=checkpoint['save']['success'], cancelled=True)
            narration = ('战斗已结束，保留地狱斥责原骰和已付费用。' if cast.get('closing_combat')
                else '地狱斥责原目标已离场，保留原骰和已付费用。')
            response.update(narration=narration,
                target_state=enemy_target_state(enemy) if enemy else None)
            db.add(GameLog(session_id=session.id, role='system', log_type='combat',
                content=response['narration'], dice_result=deepcopy(response['reaction_effect'])))
        response['reaction_effect']['enemy_absorption'] = details
        response.update(pending_counterspell=False, pending_save=False, pending_defense=False,
            reaction_prompt=None, reaction_resolved=True, dice_result=deepcopy(response['reaction_effect']))
        if bound and cast['rebuke'].get('parent_kind') == 'incoming_rebuke':
            await finish_incoming_outcome(db, session, combat, response, cast['deferred_lair_action'])
    remember_rebuke(session, combat, caster_id, cast['rebuke'], response, closing=bool(cast.get('closing_combat')))
    return response, CombatUpdate(**response)
