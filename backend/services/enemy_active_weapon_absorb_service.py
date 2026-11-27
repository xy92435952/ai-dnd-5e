"""Resume one committed weapon damage roll after an enemy's Absorb Elements."""
from copy import deepcopy
from dataclasses import asdict, replace
from uuid import uuid4

from fastapi import HTTPException

from models import Character, CombatState, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_attack_damage_service import AttackDamageResolution
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
from services.combat_resistance_service import resolve_typed_damage_resistance
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import apply_enemy_absorb, enemy_absorb_payment_choice, pay_enemy_absorb
from services.enemy_shield_counterspell_service import _clear_defense, _enemy, participants
from services.state_revision_service import combat_revision_after_commit, commit_revisioned

KIND = 'enemy_active_weapon_absorb'
_STALE = '原武器伤害、防御或操作回执已改变，请刷新。'


def _waiting_attack(window):
    return {**window.pending_snapshot['attack'], 'pending_save': True, 'pending_damage': True,
        'pending_defense': True, 'pending_counterspell': True}


def _marker(window):
    root = window.stack[0]
    stamp = {'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
        'snapshot': window.pending_snapshot, 'origin': window.cast_state['origin'],
        'attacker_id': window.cast_state['attacker_id'], 'payment': window.cast_state['payment'],
        'root': (root.id, root.caster_id, root.side, root.spell_name, root.spell_level)}
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint(stamp)}


def parent_matches(combat, window):
    attacker_state = get_turn_state(combat, window.cast_state['attacker_id'])
    defender_state = get_turn_state(combat, window.caster_id)
    return (attacker_state.get('pending_attack') == _waiting_attack(window)
        and defender_state.get('pending_defense_cast') == _marker(window))


def require_origin_receipt(session, combat, window):
    from services.instant_counterspell_service import matches

    origin = window.cast_state['origin']
    receipt = combat_receipt(session, origin['receipt_key'])
    response = (receipt.response or {}) if receipt else {}
    current = response.get('reaction_prompt') or {}
    if (not matches(session, combat, window) or receipt is None or receipt.combat_id != window.combat_id
            or receipt.actor_character_id != window.cast_state['attacker_id']
            or receipt.fingerprint != combat_command_fingerprint(origin['payload'])
            or response.get('pending_attack_id') != window.pending_snapshot['attack']['pending_attack_id']
            or not response.get('pending_counterspell')
            or current.get('instant_spell_id') != window.pending_spell_id
            or current.get('pending_reaction_id') != window.reaction_id):
        raise HTTPException(409, _STALE)


async def require_waiting_replay(db, session, key, response):
    from services.instant_counterspell_service import windows

    effect = response.get('reaction_effect') or {}
    if effect.get('source') != KIND or effect.get('outcome') is not None:
        return
    current = response.get('reaction_prompt') or {}
    window = windows(session).get(current.get('instant_spell_id'))
    if not window or window.cast_state.get('parent_kind') != KIND or window.cast_state['origin']['receipt_key'] != key:
        raise HTTPException(409, _STALE)
    combat = await db.get(CombatState, window.combat_id)
    if combat is None:
        raise HTTPException(409, _STALE)
    require_origin_receipt(session, combat, window)


def _effect(window):
    payment = window.cast_state['payment']
    return {**payment, 'type': 'absorb_elements', 'source': KIND, 'caster_id': window.caster_id,
        'reaction_spent': True, 'outcome': window.outcome, 'counterspelled': window.outcome == 'countered',
        'cancelled': window.outcome == 'cancelled', 'damage_prevented': 0, 'counterspell_events': deepcopy(window.events)}


async def _waiting_response(db, session, combat, window, attacker):
    from services.instant_counterspell_service import project, prompt

    reactor = await db.get(Character, window.reactor_id)
    if reactor is None:
        raise HTTPException(409, _STALE)
    resolution = window.pending_snapshot['damage']
    attack_id = window.pending_snapshot['attack']['pending_attack_id']
    attacker_id = window.cast_state['attacker_id']
    response = {'action': 'attack_damage_pending', 'actor_id': attacker_id, 'actor_name': attacker.name,
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'pending_attack_id': attack_id, 'pending_damage': True, 'pending_save': True,
        'pending_defense': True, 'pending_counterspell': True,
        'reaction_prompt': await project(db, session, combat, reactor, prompt(window, reactor)),
        'reaction_effect': _effect(window),
        'narration': f"{window.cast_state['actor_name']}施放吸收元素，等待反制，原伤害尚未扣除。",
        'raw_damage': resolution['raw_damage'], 'damage_components': list(resolution['damage_components']),
        'damage_dice': resolution['damage_dice_expr'], 'damage_rolls': resolution['damage_rolls'],
        'damage_roll': resolution['damage_roll_result'],
        'critical_damage_rolls': resolution['damage_roll_result'].get('critical_rolls', []),
        'target_id': window.caster_id, 'target_name': resolution['target_name'], 'is_crit': resolution['is_crit'],
        'turn_state': public_move_state(get_turn_state(combat, attacker_id)), '_turn_state_owner_id': attacker_id,
        'dice_result': {'type': 'attack_damage_pending', 'damage_rolled': True,
            'raw_damage': resolution['raw_damage'], 'damage': resolution['damage_roll_result']}}
    _remember(session, window, response)
    return response


def _remember(session, window, response):
    origin = window.cast_state['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.cast_state['attacker_id'], payload=origin['payload'], response=response)


async def stage_active_weapon_absorb(db, *, session, combat, attacker, pending, resolution, origin):
    from api.combat._shared import _broadcast_combat
    from services.instant_counterspell_service import advance, save
    from services.spell_component_service import session_component_others

    components = resolution.damage_components
    if not any(part['damage_type'] in ABSORB_ELEMENTS_DAMAGE_TYPES and part['damage'] > 0 for part in components):
        return None
    enemy = _enemy(session, resolution.target_id)
    if enemy is None:
        return None
    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, components, component_others=others)
    if choice is None:
        return None
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    attacker_id, caster_id = str(attacker.id), str(enemy['id'])
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=str(uuid4()),
        pending_snapshot={'attack': deepcopy(pending), 'damage': asdict(resolution)},
        cast_state={'parent_kind': KIND, 'attacker_id': attacker_id,
            'actor_name': enemy['name'], 'payment': payment,
            'origin': {'receipt_key': origin['key'], 'payload': deepcopy(origin['payload'])}},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    attacker_state = get_turn_state(combat, attacker_id)
    attacker_state['pending_attack'] = _waiting_attack(window)
    save_turn_state(combat, attacker_id, attacker_state)
    defender_state = get_turn_state(combat, caster_id)
    defender_state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, defender_state)
    save(session, window)
    await advance(db, session, combat, window)
    if not window.reactor_id:
        response, event = await continue_cast(db, session, combat, window)
        if response['reaction_effect']['cancelled']:
            await commit_revisioned(db, session, session_changed=False, combat_changed=True)
            await _broadcast_combat(session, combat, event, db=db)
        return response
    response = await _waiting_response(db, session, combat, window, attacker)
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=response['narration'], dice_result=response['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(**response), db=db)
    return response


async def continue_cast(db, session, combat, window):
    from api.combat.attack_rolls import finish_attack_damage
    from services.combat_attack_absence_service import cancel_unavailable_attack
    from services.instant_counterspell_service import matches, record_resolution, save

    attacker, enemy, present = await participants(db, session, window)
    if window.reactor_id:
        response = await _waiting_response(db, session, combat, window, attacker)
        return response, CombatUpdate(**response)

    attacker_id = window.cast_state['attacker_id']
    pending = deepcopy(window.pending_snapshot['attack'])
    intact = matches(session, combat, window)
    if not present or not intact or window.cast_state.get('closing_combat'):
        window.outcome = 'cancelled'
    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)
    effect = _effect(window)
    if window.outcome == 'cancelled':
        state = get_turn_state(combat, attacker_id)
        if attacker is not None and state.get('pending_attack') == _waiting_attack(window):
            response = cancel_unavailable_attack(db, session, combat, attacker, pending, damage_rolled=True)
        else:
            response = {'action': 'attack_cancelled', 'resolution': 'interrupted', 'actor_id': attacker_id,
                'target_id': window.caster_id, 'total_damage': 0, 'combat_id': window.combat_id,
                'combat_revision': combat_revision_after_commit(db, session),
                'narration': '原武器伤害已取消，保留吸收元素已支付的资源。'}
        response.update(reaction_effect=effect, pending_defense=False, pending_counterspell=False,
            combat_over=bool(window.cast_state.get('closing_combat') or not session.combat_active))
        _remember(session, window, response)
        return response, CombatUpdate(**{**response, 'action': 'attack_cancelled'})

    resolution = AttackDamageResolution(**window.pending_snapshot['damage'])
    original = resolve_typed_damage_resistance(enemy, resolution.damage_components)
    if window.outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
        settled = resolve_typed_damage_resistance(enemy, resolution.damage_components)
    else:
        settled = original
    effect.update(original_damage=original['damage'], reduced_damage=settled['damage'],
        damage_prevented=original['damage'] - settled['damage'])
    resolution = replace(resolution, total_damage=settled['damage'],
        damage_before_resistance=settled['raw_damage'], damage_after_resistance=settled['damage'],
        resistance_applied=settled['resistance_applied'], resistance_sources=tuple(settled['resistance_sources']),
        damage_resolution_components=tuple(settled['components']))
    state = get_turn_state(combat, attacker_id)
    state['pending_attack'] = pending
    save_turn_state(combat, attacker_id, state)
    response = await finish_attack_damage(db, session=session, combat=combat, player=attacker,
        pending=pending, damage_resolution=resolution, enemy_absorb=effect)
    return response, CombatUpdate(**response, damage=response['damage_total'])
