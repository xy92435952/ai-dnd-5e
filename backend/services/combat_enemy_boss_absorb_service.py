"""Continue a paid enemy Absorb Elements during a legendary or lair save."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import CombatState
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_boss_save_damage_service import (
    BOSS_ABSORB, get_boss_frame, receipt_key, require_boss_receipt, resume, save_boss_frame,
)
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_damage_origin_service import magical_origin
from services.combat_reaction_spell_timing_service import OWN_TURN_CAST
from services.combat_recharge_absorb_service import (
    _counter_prompt, _frame_fingerprint, _original, _target_facts, is_enemy_boss_window,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import apply_enemy_absorb, enemy_absorb_payment_choice, pay_enemy_absorb
from services.enemy_shield_counterspell_service import _clear_defense
from services.enemy_shield_service import _saved_enemy
from services.instant_counterspell_service import advance, record_resolution, save, windows
from services.spell_component_service import session_component_others


_MARKER = 'enemy_boss_absorb'
_MISMATCH = '原传奇或巢穴伤害的受术者、费用或防御回执已改变，请刷新。'
_FINAL_OUTCOMES = {'resolved', 'countered', 'cancelled'}


def _marker(window):
    cast = window.cast_state
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id, _MARKER: True,
        'boss_receipt_key': cast['boss_receipt_key'],
        'fingerprint': combat_command_fingerprint({
            'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
            'checkpoint': window.pending_snapshot,
            'cast': {key: value for key, value in cast.items() if key != 'closing_combat'},
            'spell': {'id': root.id, 'caster_id': root.caster_id, 'side': root.side,
                'name': root.spell_name, 'level': root.spell_level},
        })}


def _parent(combat, window):
    if combat is None or window.engine != 'defense' or window.cast_state.get('parent_kind') != BOSS_ABSORB:
        return None
    try:
        frame, event = _original(combat, window.pending_snapshot)
        cast = window.cast_state
        state = get_turn_state(combat, window.caster_id)
        if (cast.get('automatic_enemy') is not True or window.combat_id != str(combat.id)
                or window.turn_token != frame['turn_token'] or cast['boss_receipt_key'] != receipt_key(frame)
                or event['target_type'] != 'enemy' or window.caster_id != str(event['target_id'])
                or cast['hp_before'] != event['hp_before']
                or cast['position'] != (combat.entity_positions or {}).get(window.caster_id)
                or state.get('pending_defense_cast') != _marker(window) or state.get('pending_attack_reaction')):
            return None
    except (HTTPException, TypeError, KeyError, IndexError, AttributeError):
        return None
    return frame, event


def parent_matches(combat, window):
    return _parent(combat, window) is not None


def _boss_cost_matches(session, frame):
    state = session.game_state or {}
    spent = frame['spent']
    if frame['kind'] == 'lair':
        return (type(spent.get('round_number')) is int
            and spent['round_number'] == state.get('lair_action_used_round'))
    sources = [enemy for enemy in state.get('enemies', []) if str(enemy.get('id')) == frame['source_id']]
    return (spent.get('spent') is True and type(spent.get('remaining')) is int and len(sources) == 1
        and spent['remaining'] == sources[0].get('legendary_action_uses_remaining'))


def _paid_enemy(session, combat, window, frame):
    cast = window.cast_state
    enemy = _saved_enemy(session, combat, window.caster_id)
    state = get_turn_state(combat, window.caster_id)
    if (enemy is None or not present_in_scene(enemy, session)
            or enemy.get('hp_current') != frame['targets'][frame['target_index']]['target_snapshot']['hp_current']
            or (enemy.get('spell_slots') or {}) != cast['remaining_slots']
            or state.get('reaction_used') is not True
            or state.get(OWN_TURN_CAST) != cast['own_turn_reaction_spell_cast']
            or not _boss_cost_matches(session, frame)):
        raise HTTPException(409, _MISMATCH)
    return enemy


def require_origin_receipt(session, window, *, combat):
    parent = _parent(combat, window)
    if parent is None or not window.reactor_id or not window.reaction_id:
        raise HTTPException(409, _MISMATCH)
    frame, _ = parent
    root = require_boss_receipt(session, frame, window.reaction_id)
    prompt = root.response.get('reaction_prompt') or {}
    if (root.response.get('pending_counterspell') is not True
            or prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('reactor_character_id') != window.reactor_id
            or (not window.bardic_check and not window.cutting_words_check
                and prompt.get('caster_id') != window.stack[-1].caster_id)):
        raise HTTPException(409, _MISMATCH)
    _paid_enemy(session, combat, window, frame)
    return root


async def require_waiting_enemy_replay(db, session, combat_id, key, response):
    """Authenticate a still-waiting boss replay before returning its stored prompt."""
    prompt = response.get('reaction_prompt') or {}
    spell_id = prompt.get('instant_spell_id')
    window = next((item for item in windows(session).values()
        if is_enemy_boss_window(item)
        and (item.cast_state.get('boss_receipt_key') == key or item.pending_spell_id == spell_id)), None)
    if window is None and not (response.get('pending_counterspell') or spell_id):
        return
    combat = await db.get(CombatState, combat_id)
    if window is not None:
        if (window.combat_id != str(combat_id) or window.cast_state.get('boss_receipt_key') != key
                or spell_id != window.pending_spell_id):
            raise HTTPException(409, _MISMATCH)
        require_origin_receipt(session, window, combat=combat)
    elif combat is not None:
        for state in (combat.turn_states or {}).values():
            marker = state.get('pending_defense_cast') or {}
            if marker.get(_MARKER) and (marker.get('boss_receipt_key') == key
                    or marker.get('counterspell_id') == spell_id):
                raise HTTPException(409, _MISMATCH)
        frame = get_boss_frame(combat)
        if frame and frame.get('phase') == 'defenses' and receipt_key(frame) == key:
            index, targets = frame['target_index'], frame['targets']
            if type(index) is int and 0 <= index < len(targets) and targets[index].get('target_type') == 'enemy':
                raise HTTPException(409, _MISMATCH)


def _effect(window):
    payment = deepcopy(window.cast_state['payment'])
    if window.outcome != 'resolved':
        payment.update(reduced_damage=payment['original_damage'], damage_prevented=0)
    return {**payment, 'type': 'absorb_elements',
        'caster_id': window.caster_id, 'reaction_spent': True, 'outcome': window.outcome,
        'counterspelled': window.outcome == 'countered', 'cancelled': window.outcome == 'cancelled',
        'counterspell_events': [{key: deepcopy(value) for key, value in event.items()
            if key not in {'frame_id', 'target_frame_id'}} for event in window.events]}


def _settle(db, session, combat, window, frame, event, enemy):
    if window.outcome not in _FINAL_OUTCOMES:
        raise HTTPException(409, '原吸收元素尚未完成反制。')
    effect = _effect(window)
    if window.outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
    _clear_defense(combat, window)
    save(session, window, remove=True)
    record_resolution(db, session, window)
    event.update(defense_resolved=True, absorb_elements=deepcopy(effect))
    save_boss_frame(combat, frame)
    return effect


async def offer_enemy_boss_absorb(db, session, combat, frame, target_event):
    """Hold original damage while this enemy pays for, and casts, its own defense."""
    caster_id = str(target_event['target_id'])
    state = get_turn_state(combat, caster_id)
    if marker := state.get('pending_defense_cast'):
        window = windows(session).get(marker.get('counterspell_id'))
        if window is None or not window.reactor_id or not parent_matches(combat, window):
            raise HTTPException(409, _MISMATCH)
        _paid_enemy(session, combat, window, frame)
        return await _counter_prompt(db, session, combat, window)

    enemy = _saved_enemy(session, combat, caster_id)
    if enemy is None or target_event['damage'] <= 0 or state.get('pending_attack_reaction'):
        return None
    component = {'damage': target_event['damage'], 'damage_type': target_event['damage_type'],
        'magical': magical_origin(frame['ability'])}
    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, [component], component_others=others)
    if choice is None:
        return None
    if not _boss_cost_matches(session, frame) or enemy.get('hp_current') != target_event['target_snapshot']['hp_current']:
        raise HTTPException(409, _MISMATCH)

    pending = {'target_id': caster_id, BOSS_ABSORB: {'version': 1, 'frame_id': frame['id'],
        'combat_id': str(combat.id), 'turn_token': frame['turn_token'], 'source_id': frame['source_id'],
        'target_index': frame['target_index'], 'target': _target_facts(target_event),
        'fingerprint': _frame_fingerprint(frame)}}
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    state = get_turn_state(combat, caster_id)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=frame['turn_token'],
        caster_id=caster_id, pending_spell_id=str(uuid4()), pending_snapshot=pending,
        cast_state={'parent_kind': BOSS_ABSORB, 'automatic_enemy': True,
            'actor_name': enemy.get('name') or '敌方施法者', 'boss_receipt_key': receipt_key(frame),
            'payment': payment, 'remaining_slots': deepcopy(enemy.get('spell_slots') or {}),
            'own_turn_reaction_spell_cast': state.get(OWN_TURN_CAST), 'hp_before': target_event['hp_before'],
            'position': deepcopy((combat.entity_positions or {}).get(caster_id))},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        return await _counter_prompt(db, session, combat, window)
    _settle(db, session, combat, window, frame, target_event, _paid_enemy(session, combat, window, frame))
    return None


def _close(db, session, combat, window):
    parent = _parent(combat, window)
    window.outcome = 'cancelled'
    _clear_defense(combat, window)
    save(session, window, remove=True)
    record_resolution(db, session, window)
    effect = _effect(window)
    key = window.cast_state['boss_receipt_key']
    root = combat_receipt(session, key)
    previous = root.response if root and root.response else {}
    response = {**deepcopy(previous), 'action': previous.get('action', 'combat_end'),
        'reaction_prompt': None, 'pending_counterspell': False, 'pending_save': False,
        'pending_defense': False, 'pending_damage': False, 'awaiting_reaction': False,
        'player_can_react': False, 'combat_over': True, 'reaction_effect': effect,
        'narration': '战斗结束，吸收元素失效，已付法术位和反应保留。'}
    if parent is not None:
        frame, _ = parent
        save_boss_frame(combat, frame, remove=True)
        payload = {'kind': frame['kind'], 'skip': False, **frame['request']}
        if (root and root.response and root.combat_id == window.combat_id
                and root.actor_character_id == frame['source_id']
                and root.fingerprint == combat_command_fingerprint(payload)
                and (previous.get('reaction_prompt') or {}).get('instant_spell_id') == window.pending_spell_id):
            for summary in ('special_action', 'dice_result', f"{frame['kind']}_action"):
                if isinstance(response.get(summary), dict):
                    response[summary]['awaiting_reaction'] = False
            remember_combat_response(session, key=key, combat_id=window.combat_id,
                actor_id=frame['source_id'], payload=payload, response=response)
    return response, CombatUpdate(**response)


async def continue_cast(db, session, combat, window):
    if window.cast_state.get('closing_combat') or not session.combat_active:
        return _close(db, session, combat, window)
    parent = _parent(combat, window)
    if parent is None:
        raise HTTPException(409, _MISMATCH)
    frame, event = parent
    enemy = _paid_enemy(session, combat, window, frame)
    if window.reactor_id:
        result = await resume(db, session, combat)
        return result, CombatUpdate(**result)
    effect = _settle(db, session, combat, window, frame, event, enemy)
    result = await resume(db, session, combat)
    return {**result, 'reaction_effect': effect}, CombatUpdate(**result)
