"""Preserve a commanded hit while its enemy casts Absorb Elements."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_resistance_service import resolve_typed_damage_resistance
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import apply_enemy_absorb, enemy_absorb_payment_choice, pay_enemy_absorb
from services.enemy_shield_counterspell_service import _clear_defense, _enemy, participants
from services.state_revision_service import mark_session_revision_changed

KIND = 'enemy_commanders_weapon_absorb'
STALE = '原指挥攻击或敌方吸收元素回执已改变，请刷新。'


def _marker(window):
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint({
        'combat_id': window.combat_id, 'turn_token': window.turn_token, 'target_id': window.caster_id,
        'context': window.cast_state, 'hit': window.pending_snapshot,
        'root': (root.id, root.caster_id, root.side, root.spell_name, root.spell_level)})}


def _frame(combat, window):
    from services.combat_commanders_service import FRAME

    return get_turn_state(combat, window.cast_state['parent_id']).get(FRAME) or {}


def parent_matches(combat, window):
    from services.commanders_defense_counterspell_service import identity

    context = window.cast_state
    source = get_turn_state(combat, context['parent_id'])
    return (identity(_frame(combat, window)) == context['parent_frame']
        and source.get('ai_attack_continuation') == context.get('ai_attack')
        and get_turn_state(combat, window.caster_id).get('pending_defense_cast') == _marker(window))


def _receipt(session, window, origin, actor_id):
    record = combat_receipt(session, origin['key'])
    if (record is None or record.combat_id != window.combat_id or record.actor_character_id != actor_id
            or record.fingerprint != combat_command_fingerprint(origin['payload']) or record.response is None):
        raise HTTPException(409, STALE)
    return record.response


def require_origin_receipt(session, combat, window):
    from services.instant_counterspell_service import matches

    context, hit = window.cast_state, window.pending_snapshot
    frame = _frame(combat, window)
    if not matches(session, combat, window):
        raise HTTPException(409, STALE)
    response = _receipt(session, window, {'key': frame['reaction_key'], 'payload': frame['reaction_payload']},
        context['attacker_id'])
    effect = response.get('reaction_effect') or {}
    current = response.get('reaction_prompt') or {}
    enemy = _enemy(session, window.caster_id)
    if (any(effect.get(key) != hit.get(key)
            for key in ('target_id', 'attack', 'raw_damage', 'damage_components', 'damage_roll', 'maneuver_damage'))
            or not effect.get('awaiting_damage') or not response.get('pending_counterspell')
            or current.get('instant_spell_id') != window.pending_spell_id
            or current.get('pending_reaction_id') != window.reaction_id
            or not get_turn_state(combat, window.caster_id).get('reaction_used')
            or (enemy is not None and (enemy.get('spell_slots') or {}).get(context['payment']['slot_used'])
                != context['slot_remaining'])):
        raise HTTPException(409, STALE)
    if frame.get('maneuver_origin'):
        _receipt(session, window, frame['maneuver_origin'], context['parent_id'])
    for choice in window.choices:
        _receipt(session, window, {'key': f"reaction:{choice['event_id']}", 'payload': choice['payload']}, choice['actor_id'])
    return response


def _effect(window):
    return {**window.cast_state['payment'], 'type': 'absorb_elements', 'source': KIND,
        'caster_id': window.caster_id, 'reaction_spent': True, 'outcome': window.outcome,
        'counterspelled': window.outcome == 'countered', 'counterspell_events': deepcopy(window.events)}


def _settle(db, session, combat, window, enemy, hit):
    from services.instant_counterspell_service import record_resolution, save

    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)
    effect = _effect(window)
    if window.outcome == 'cancelled':
        effect.update(reduced_damage=0, damage_prevented=0)
        hit.update(damage=0, awaiting_damage=False, cancelled=True, resolution='participant_absent',
            enemy_absorption=effect)
        return
    components = hit['damage_components']
    original = resolve_typed_damage_resistance(enemy, components)
    settled = original
    if window.outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
        settled = resolve_typed_damage_resistance(enemy, components)
    effect.update(original_damage=original['damage'], reduced_damage=settled['damage'],
        damage_prevented=original['damage'] - settled['damage'])
    hit.update(damage=settled['damage'], awaiting_damage=False, enemy_absorption=effect,
        damage_resolution_components=deepcopy(settled['components']))


async def _prompt(db, session, combat, window):
    from models import Character
    from services.instant_counterspell_service import project, prompt

    reactor = await db.get(Character, window.reactor_id)
    if reactor is None:
        raise HTTPException(409, STALE)
    return await project(db, session, combat, reactor, prompt(window, reactor))


async def stage_enemy_absorb(db, session, combat, attacker, frame, req, hit, enemy):
    from services.combat_commanders_service import FRAME
    from services.commanders_defense_counterspell_service import identity
    from services.instant_counterspell_service import advance, save
    from services.spell_component_service import session_component_others

    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, hit['damage_components'], component_others=others)
    if choice is None:
        return None
    target_id, source_id = str(enemy['id']), frame['source_id']
    if get_turn_state(combat, target_id).get('pending_defense_cast'):
        raise HTTPException(409, STALE)
    source = get_turn_state(combat, source_id)
    mark_session_revision_changed(session)
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    spell_id = str(uuid4())
    frame.update(phase='enemy_absorb', target_id=target_id, target_is_enemy=True, enemy_absorb_id=spell_id,
        reaction_key=f'reaction:{req.pending_reaction_id}', reaction_payload=reaction_command_payload(req))
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=target_id, pending_spell_id=spell_id, pending_snapshot=jsonable_encoder(hit),
        cast_state=jsonable_encoder({
            'parent_kind': KIND, 'parent_id': source_id, 'parent_frame': identity(frame),
            'ai_attack': source.get('ai_attack_continuation'), 'attacker_id': str(attacker.id),
            'actor_name': enemy.get('name', '敌人'), 'request': req.model_dump(), 'payment': payment,
            'slot_remaining': enemy['spell_slots'][payment['slot_used']]}),
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    source[FRAME] = frame
    save_turn_state(combat, source_id, source)
    defender = get_turn_state(combat, target_id)
    defender['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, target_id, defender)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        hit.update(damage=None, awaiting_damage=True, enemy_absorption=_effect(window))
        return await _prompt(db, session, combat, window)
    _settle(db, session, combat, window, _enemy(session, target_id), hit)
    frame['phase'] = 'effects'
    return None


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_commanders_service import finish_commanders_reaction, record_commanded_attack, settle_commanded_enemy_hit
    from services.instant_counterspell_service import matches

    context = window.cast_state
    attacker, enemy, present = await participants(db, session, window)
    closing = context.get('closing_combat') or not session.combat_active
    if not matches(session, combat, window) or closing or attacker is None or str(attacker.session_id) != str(session.id):
        window.outcome = 'cancelled'
        hit = deepcopy(window.pending_snapshot)
        _settle(db, session, combat, window, enemy, hit)
        result = {'actor_id': context['attacker_id'], 'reaction_effect': hit, 'combat_over': bool(closing),
            'pending_counterspell': False, 'pending_damage': False, 'narration': '原指挥攻击已结束，保留已付费用。'}
        return result, CombatUpdate(**result)

    original = ReactionRequest(**context['request'])

    async def resume(_session_id, _req, _db, _user_id):
        frame = deepcopy(_frame(combat, window))
        if window.reactor_id:
            from services.combat_enemy_damage_service import enemy_target_state
            receipt = combat_receipt(session, frame['reaction_key'])
            result = deepcopy(receipt.response)
            result['reaction_prompt'] = await _prompt(db, session, combat, window)
            result['reaction_effect']['enemy_absorption'] = _effect(window)
            result['target_state'] = enemy_target_state(enemy) if enemy is not None else None
            from services.combat_command_service import remember_combat_response
            remember_combat_response(session, key=frame['reaction_key'], combat_id=window.combat_id,
                actor_id=context['attacker_id'], payload=frame['reaction_payload'], response=result)
            return result
        hit = deepcopy(window.pending_snapshot)
        if not present:
            window.outcome = 'cancelled'
        _settle(db, session, combat, window, enemy, hit)
        result_target = None
        if present:
            enemies = deepcopy((session.game_state or {}).get('enemies', []))
            result_target = await settle_commanded_enemy_hit(db, session, combat, attacker, original, hit, enemies)
        narration = (f'{attacker.name}的指挥攻击造成{hit["damage"]}点伤害。' if present else
            f'{attacker.name}的指挥攻击参与者已离场，保留原骰点和已付成本。')
        return record_commanded_attack(db, session, combat, attacker, frame, original, hit, None,
            result_target, narration, record_log=False)

    result = await finish_commanders_reaction(db, session_id=str(session.id), req=original,
        user_id=session.host_user_id or session.user_id, resolve_reaction=resume, internal=True, saved_defense=True)
    result['_turn_state_owner_id'] = context['attacker_id']
    return result, CombatUpdate(**result)
