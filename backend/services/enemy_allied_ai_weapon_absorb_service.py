"""Suspend an allied AI weapon hit while its enemy's defense spell resolves."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_enemy_damage_service import enemy_target_state
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
from services.combat_resistance_service import resolve_typed_damage_resistance
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import apply_enemy_absorb, enemy_absorb_payment_choice, pay_enemy_absorb
from services.enemy_shield_counterspell_service import _clear_defense, _enemy
from services.enemy_sweep_shield_service import choose_sweep_shield, sweep_shield_effect
from services.state_revision_service import combat_revision_after_commit, mark_session_revision_changed

KIND = 'enemy_allied_ai_weapon_absorb'
FLAG = 'enemy_allied_weapon_absorb_counterspell'
SHIELD_KIND = 'enemy_allied_ai_weapon_shield'
SHIELD_FLAG = 'enemy_allied_weapon_shield_counterspell'
PROMPT_FLAGS = {KIND: FLAG, SHIELD_KIND: SHIELD_FLAG}
KINDS = frozenset(PROMPT_FLAGS)
SHIELD_HIT = 'shielded_weapon_hit'
_WAIT = 'enemy_weapon_absorb_wait'
_STALE = '原托管武器命中、防御或回执已改变，请刷新。'


def _origin(combat_id, token):
    from services.ai_counterspell_service import identity

    return {'receipt_key': identity(combat_id, token),
        'payload': {'combat_id': combat_id, 'expected_turn_token': token}}


def _primary_shield(window):
    return (window.cast_state['parent_kind'] == SHIELD_KIND
        and not window.pending_snapshot['subattack'].get('sweep'))


def _marker(window):
    context, root = window.cast_state, window.stack[0]
    bound = {'combat_id': window.combat_id, 'turn_token': window.turn_token,
        'attacker_id': context['attacker_id'], 'target_id': window.caster_id,
        'origin': context['origin'], 'payment': context['payment'], 'slot_remaining': context['slot_remaining'],
        'snapshot': window.pending_snapshot,
        **({'sweep_defense': SHIELD_KIND} if context['parent_kind'] == SHIELD_KIND
            and window.pending_snapshot['subattack'].get('sweep') else {}),
        'root': (root.id, root.caster_id, root.side, root.spell_name, root.spell_level)}
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint(bound)}


def parent_matches(combat, window):
    try:
        attacker_id = window.cast_state['attacker_id']
        order, index = combat.turn_order or [], combat.current_turn_index or 0
        if not 0 <= index < len(order):
            return False
        current = order[index]
        state = get_turn_state(combat, attacker_id)
        saved = state.get('ai_attack_continuation') or {}
        continuation = window.pending_snapshot['continuation']
        marker = _marker(window)
        facts = {key: value for key, value in saved.items() if key not in {_WAIT, 'return_prefix'}}
        shot = window.pending_snapshot['subattack']
        if _primary_shield(window) and (
                shot.get('attack_index') != continuation['attacks_completed'] or not shot['attack_roll'].get('hit')):
            return False
        sweep = shot.get('sweep')
        bound_target = (str(sweep['target_id']) == window.caster_id and sweep['hit']
            and str(continuation['target_id']) != window.caster_id
            and str(shot['maneuver_pending']['maneuver']['target_id']) == window.caster_id
            if sweep else str(continuation['target_id']) == window.caster_id)
        return (str(combat.id) == window.combat_id and turn_token(combat) == window.turn_token
            and str(current['character_id']) == attacker_id and not current.get('is_enemy')
            and state.get('ai_start_token') == window.turn_token and saved.get(_WAIT) == marker
            and get_turn_state(combat, window.caster_id).get('pending_defense_cast') == marker
            and bound_target
            and combat_command_fingerprint(facts) == combat_command_fingerprint(continuation))
    except (AttributeError, IndexError, KeyError, TypeError):
        return False


async def participants(db, session, window):
    attacker = await db.get(Character, window.cast_state['attacker_id'])
    enemy = _enemy(session, window.caster_id)
    present = (attacker is not None and str(attacker.session_id) == str(session.id)
        and present_in_scene(attacker, session) and enemy is not None
        and int(enemy.get('hp_current') or 0) > 0 and present_in_scene(enemy, session))
    return attacker, enemy, present


def require_origin_receipt(session, combat, window):
    from services.instant_counterspell_service import matches

    context, snapshot = window.cast_state, window.pending_snapshot
    origin = _origin(window.combat_id, window.turn_token)
    receipt = combat_receipt(session, origin['receipt_key'])
    response = (receipt.response or {}) if receipt else {}
    current = response.get('reaction_prompt') or {}
    enemy = _enemy(session, window.caster_id)
    ally = get_turn_state(combat, context['attacker_id'])
    continuation = snapshot['continuation']
    paid = get_turn_state(combat, window.caster_id)
    shot = snapshot['subattack']
    sweep = shot.get('sweep')
    shield = context['parent_kind'] == SHIELD_KIND
    primary_shield = _primary_shield(window)
    expected_roll = shot['attack_roll'] if primary_shield else continuation['return_summary']['attack_result']
    if primary_shield:
        shot_matches = (response.get('target_id') == window.caster_id and not response.get('pending_damage')
            and response.get('damage_roll') is None)
    elif sweep:
        waiting = response.get('sweeping_attack') or {}
        saved_primary = continuation['return_summary']
        shot_matches = (waiting.get('target_id') == window.caster_id and waiting.get('awaiting_damage') is True
            and waiting.get('total_damage') is None and waiting.get('damage_roll') == shot['damage_roll']
            and waiting.get('damage_before_resistance') == sweep['damage_before_resistance']
            and waiting.get('attack_total') == sweep['attack_total'] and waiting.get('damage_type') == sweep['damage_type']
            and response.get('target_id') == continuation['target_id']
            and response.get('target_state') == saved_primary['target_state'])
        if shield:
            shot_matches = (shot_matches and waiting.get('enemy_shield') == _effect(window)
                and waiting.get('target_ac') == sweep['target_ac'] and waiting.get('hit') is True
                and response.get('pending_damage') is True and response.get('damage') == saved_primary['damage'])
    else:
        shot_matches = (response.get('target_id') == window.caster_id and response.get('damage_roll') == shot['damage_roll']
            and combat_command_fingerprint({'components': response.get('damage_components')})
                == combat_command_fingerprint({'components': shot['components']}))
    if (not matches(session, combat, window) or origin != context['origin'] or receipt is None
            or receipt.combat_id != window.combat_id or receipt.actor_character_id != context['attacker_id']
            or receipt.fingerprint != combat_command_fingerprint(origin['payload'])
            or response.get('actor_id') != context['attacker_id'] or not shot_matches
            or response.get('attack_result') != expected_roll
            or not response.get('pending_counterspell') or not current.get(PROMPT_FLAGS[context['parent_kind']])
            or current.get('instant_spell_id') != window.pending_spell_id
            or current.get('pending_reaction_id') != window.reaction_id or not paid.get('reaction_used')
            or (continuation['decision'].get('action_type') == 'attack'
                and ally.get('attacks_made') != continuation['attacks_completed'] + int(primary_shield))
            or (enemy is not None and (enemy.get('spell_slots') or {}).get(context['payment']['slot_used'])
                != context['slot_remaining'])):
        raise HTTPException(409, _STALE)
    for choice in [*snapshot.get('previous_choices', []), *window.choices]:
        child = combat_receipt(session, f"reaction:{choice['event_id']}")
        if (child is None or child.combat_id != window.combat_id or child.actor_character_id != choice['actor_id']
                or child.fingerprint != combat_command_fingerprint(choice['payload']) or child.response is None):
            raise HTTPException(409, _STALE)
    return response


async def require_waiting_replay(db, session, combat, record, response):
    from services.instant_counterspell_service import windows

    current, effect = response.get('reaction_prompt') or {}, response.get('reaction_effect') or {}
    state = (get_turn_state(combat, record.actor_character_id)
        if combat is not None and str(combat.id) == record.combat_id else {})
    continuation = state.get('ai_attack_continuation') or {}
    marker = continuation.get(_WAIT) or {}
    token = state.get('ai_start_token')
    live_root = marker and token and record.fingerprint == combat_command_fingerprint(
        _origin(record.combat_id, token)['payload'])
    if not (any(current.get(flag) for flag in PROMPT_FLAGS.values())
            or (effect.get('source') in KINDS and effect.get('outcome') is None) or live_root):
        return
    window = windows(session).get(current.get('instant_spell_id'))
    if (combat is None or window is None or window.cast_state.get('parent_kind') not in KINDS
            or window.cast_state['attacker_id'] != record.actor_character_id or window.combat_id != record.combat_id):
        raise HTTPException(409, _STALE)
    require_origin_receipt(session, combat, window)


def _remember(session, window, result):
    origin = window.cast_state['origin']
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.cast_state['attacker_id'], payload=origin['payload'], response=result)


def _public_summary(combat, window):
    continuation = window.pending_snapshot['continuation']
    result = _public_attack(deepcopy(continuation['return_summary']))
    return {**result, 'combat_id': window.combat_id, 'next_turn_index': combat.current_turn_index,
        'round_number': combat.round_number, 'entity_positions': deepcopy(combat.entity_positions or {})}


def _public_attack(result):
    from api.combat.ai_turn_attack import _flatten_opportunity_attacks

    result.pop('narrations', None)
    if 'opportunities' in result:
        result['opportunity_attacks'] = _flatten_opportunity_attacks(result.pop('opportunities'))
    return result


def _effect(window):
    snapshot = window.pending_snapshot
    attack = snapshot['subattack']
    if window.cast_state['parent_kind'] == SHIELD_KIND:
        effect = sweep_shield_effect(window)
        if sweep := attack.get('sweep'):
            return {**effect, 'attack_index': snapshot['continuation']['attacks_completed'] - 1,
                'original_ac': sweep['target_ac'], 'damage_stage': 'sweeping'}
        return {**effect, 'attack_index': attack['attack_index'], 'original_ac': attack['attack_roll']['target_ac']}
    return {**window.cast_state['payment'], 'type': 'absorb_elements', 'source': KIND,
        'caster_id': window.caster_id, 'reaction_spent': True, 'outcome': window.outcome,
        'attack_index': snapshot['continuation']['attacks_completed'] - 1,
        **({'damage_stage': 'sweeping'} if attack.get('sweep') else {}),
        'damage_roll': deepcopy(attack['damage_roll']), 'damage_components': deepcopy(list(attack['components'])),
        'counterspelled': window.outcome == 'countered', 'cancelled': window.outcome == 'cancelled',
        'counterspell_events': deepcopy(window.events)}


async def _waiting(db, session, combat, window, enemy):
    from services.instant_counterspell_service import project, prompt

    reactor = await db.get(Character, window.reactor_id)
    if reactor is None:
        raise HTTPException(409, _STALE)
    attacker_id = window.cast_state['attacker_id']
    shot = window.pending_snapshot['subattack']
    summary = _public_summary(combat, window)
    target = enemy_target_state(enemy) if enemy is not None else None
    shield = window.cast_state['parent_kind'] == SHIELD_KIND
    primary_shield = _primary_shield(window)
    name = '护盾术' if shield else '吸收元素'
    if primary_shield:
        summary.update(attack_result=deepcopy(shot['attack_roll']), target_state=target,
            target_new_hp=enemy.get('hp_current') if enemy is not None else None)
    elif sweep := shot.get('sweep'):
        from services.combat_ai_sweeping_service import attach_sweep

        key = 'enemy_shield' if shield else 'enemy_absorption'
        waiting = {**sweep, 'total_damage': None, 'awaiting_damage': True, 'target_state': target,
            key: _effect(window), 'narration': f'横扫次目标的{name}等待反制。'}
        attach_sweep(summary, window.pending_snapshot['continuation']['attacks_completed'] - 1, waiting, waiting=True)
        summary['target_results'] = [target] if target is not None else []
    else:
        summary.update(target_state=target, target_new_hp=enemy.get('hp_current') if enemy is not None else None,
            damage_roll=deepcopy(shot['damage_roll']), damage_components=deepcopy(shot['components']))
    hit = '横扫次目标' if shot.get('sweep') else '原武器'
    result = {**summary, 'action': 'reaction_prompt',
        'combat_revision': combat_revision_after_commit(db, session),
        'pending_save': True, 'pending_counterspell': True, 'pending_defense': True, 'pending_damage': not primary_shield,
        'player_can_react': True, 'ai_counter_complete': False, 'ai_turn_continues': False,
        'ai_turn_resumable': False, 'reaction_effect': _effect(window),
        'reaction_prompt': await project(db, session, combat, reactor, prompt(window, reactor)),
        'turn_state': public_move_state(get_turn_state(combat, attacker_id)), '_turn_state_owner_id': attacker_id,
        'narration': f"{window.cast_state['actor_name']}已施放{name}，等待反制；{hit}伤害尚未结算。"}
    _remember(session, window, result)
    return result


def _settle(db, session, combat, window, enemy):
    from services.instant_counterspell_service import record_resolution, save

    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)
    effect = _effect(window)
    if window.cast_state['parent_kind'] == SHIELD_KIND:
        from services.enemy_shield_service import apply_enemy_shield

        if window.outcome == 'resolved':
            apply_enemy_shield(session, combat, enemy, effect['slot_level'])
            effect['new_ac'] = effect['original_ac'] + 5
        return effect
    if window.outcome == 'cancelled':
        return {**effect, 'damage_prevented': 0, 'reduced_damage': effect['original_damage'],
            'damage_resolution_components': []}
    components = window.pending_snapshot['subattack']['components']
    original = resolve_typed_damage_resistance(enemy, components)
    settled = original
    if window.outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, window.cast_state['payment']))
        settled = resolve_typed_damage_resistance(enemy, components)
    return {**effect, 'original_damage': original['damage'], 'reduced_damage': settled['damage'],
        'damage_prevented': original['damage'] - settled['damage'],
        'damage_resolution_components': deepcopy(settled['components'])}


async def stage_allied_weapon_absorb(db, *, session, combat, attacker, enemy, continuation, subattack,
        previous_choices=()):
    from services.spell_component_service import session_component_others

    if not any(part['damage_type'] in ABSORB_ELEMENTS_DAMAGE_TYPES and part['damage'] > 0
            for part in subattack['components']):
        return None, None
    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, subattack['components'], component_others=others)
    if choice is None:
        return None, None
    return await _stage_allied_weapon_defense(db, session, combat, attacker, enemy, continuation, subattack,
        kind=KIND, choice=choice, others=others, previous_choices=previous_choices)


async def stage_allied_weapon_shield(db, *, session, combat, attacker, enemy, continuation, shot):
    from services.combat_reaction_service import character_knows_shield
    from services.enemy_shield_service import enemy_shield_payment_choice
    from services.spell_component_service import session_component_others

    if not enemy or not shot['attack_roll'].get('hit') or not character_knows_shield(enemy):
        return None, None
    others = await session_component_others(db, session)
    choice = enemy_shield_payment_choice(session, combat, enemy, shot['attack_roll'], component_others=others)
    if choice is None:
        return None, None
    return await _stage_allied_weapon_defense(db, session, combat, attacker, enemy, continuation, shot,
        kind=SHIELD_KIND, choice=choice, others=others)


async def stage_allied_sweep_shield(db, *, session, combat, attacker, enemy, continuation, subattack,
        previous_choices=()):
    from services.combat_hit_maneuver_service import ENEMY_SWEEP_SHIELD_POLICY
    from services.spell_component_service import session_component_others

    if ENEMY_SWEEP_SHIELD_POLICY is not True:
        return None, None
    others = await session_component_others(db, session)
    choice = choose_sweep_shield(session, combat, enemy, subattack['maneuver_pending']['attack_roll'],
        subattack['sweep'], component_others=others)
    if choice is None:
        return None, None
    return await _stage_allied_weapon_defense(db, session, combat, attacker, enemy, continuation, subattack,
        kind=SHIELD_KIND, choice=choice, others=others, previous_choices=previous_choices)


async def _stage_allied_weapon_defense(db, session, combat, attacker, enemy, continuation, subattack, *,
        kind, choice, others, previous_choices=()):
    from services.eldritch_knight_ai_service import record_ai_attack_budget
    from services.enemy_shield_service import pay_enemy_shield
    from services.instant_counterspell_service import advance, save

    shield = kind == SHIELD_KIND
    attacker_id, target_id, token = str(attacker.id), str(enemy['id']), turn_token(combat)
    state = get_turn_state(combat, attacker_id)
    prior_continuation = state.get('ai_attack_continuation')
    if prior_continuation or get_turn_state(combat, target_id).get('pending_defense_cast'):
        raise HTTPException(409, _STALE)
    mark_session_revision_changed(session)
    pay = pay_enemy_shield if shield else pay_enemy_absorb
    payment = pay(session, combat, enemy, choice, component_others=others)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=token,
        caster_id=target_id, pending_spell_id=str(uuid4()),
        pending_snapshot={'continuation': deepcopy({key: value for key, value in continuation.items() if key != 'return_prefix'}),
            'subattack': deepcopy(subattack), **({'previous_choices': deepcopy(list(previous_choices))} if previous_choices else {})},
        cast_state={'parent_kind': kind, 'attacker_id': attacker_id, 'actor_name': enemy['name'],
            'origin': _origin(str(combat.id), token), 'payment': payment,
            'slot_remaining': enemy['spell_slots'][payment['slot_used']]},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target_id, side='enemy',
            spell_name='护盾术' if shield else '吸收元素', spell_level=payment['slot_level'])])
    marker = _marker(window)
    state['ai_attack_continuation'] = {**deepcopy(continuation), _WAIT: marker}
    save_turn_state(combat, attacker_id, state)
    defender = get_turn_state(combat, target_id)
    defender['pending_defense_cast'] = marker
    save_turn_state(combat, target_id, defender)
    save(session, window)
    await advance(db, session, combat, window)
    state = get_turn_state(combat, attacker_id)
    if window.reactor_id:
        record_ai_attack_budget(state, continuation['decision'],
            continuation['attacks_completed'] + int(_primary_shield(window)))
        save_turn_state(combat, attacker_id, state)
        return await _waiting(db, session, combat, window, enemy), None
    state.pop('ai_attack_continuation', None)
    save_turn_state(combat, attacker_id, state)
    return None, _settle(db, session, combat, window, enemy)


async def continue_cast(db, session, combat, window):
    from api.combat.ai_turn_attack import finish_saved_ai_weapon_hit
    from services.combat_ai_exit_receipt_service import remember_ai_exit
    from services.instant_counterspell_service import matches

    attacker, enemy, present = await participants(db, session, window)
    if window.reactor_id:
        result = await _waiting(db, session, combat, window, enemy)
        return result, CombatUpdate(**result)

    attacker_id = window.cast_state['attacker_id']
    closing = bool(window.cast_state.get('closing_combat') or not session.combat_active)
    intact = matches(session, combat, window)
    if not intact or not present or closing:
        window.outcome = 'cancelled'
    effect = _settle(db, session, combat, window, enemy)
    snapshot = window.pending_snapshot
    continuation = deepcopy(snapshot['continuation'])
    state = get_turn_state(combat, attacker_id)
    saved = state.get('ai_attack_continuation') or {}
    owns_wait = saved.get(_WAIT) == _marker(window)
    if owns_wait:
        state.pop('ai_attack_continuation', None)
        if 'return_prefix' in saved:
            continuation['return_prefix'] = deepcopy(saved['return_prefix'])
        save_turn_state(combat, attacker_id, state)
    settle_hit = not closing and intact and owns_wait and attacker is not None and str(attacker.session_id) == str(session.id)
    if settle_hit:
        live_enemy = _enemy(session, window.caster_id) if present else None
        subattack = deepcopy(snapshot['subattack'])
        if _primary_shield(window):
            result = _resume_shielded_weapon_hit(combat, attacker, live_enemy, continuation, subattack, effect)
        elif subattack.get('sweep'):
            from services.combat_ai_sweeping_service import finish_saved_ai_sweep

            result = await finish_saved_ai_sweep(db, session=session, combat=combat, actor=attacker,
                continuation=continuation, subattack=subattack, effect=effect)
        else:
            result = await finish_saved_ai_weapon_hit(db, session=session, combat=combat, attacker=attacker,
                enemy=live_enemy, continuation=continuation, subattack=subattack, effect=effect,
                previous_choices=window.choices)
        result = _public_attack(result)
    else:
        result = {**_public_summary(combat, window), 'cancelled': True, 'combat_over': closing,
            'narration': '原托管武器命中已结束，保留已付反应和法术位。'}
    over = bool(result.get('combat_over') or not session.combat_active)
    finished = over or not settle_hit or turn_token(combat) != window.turn_token
    waiting = bool(result.get('reaction_prompt') or result.get('pending_movement') or result.get('pending_save'))
    resumable = not finished and not waiting
    result.update(reaction_effect=effect, pending_counterspell=bool(
        (result.get('reaction_prompt') or {}).get('instant_spell_id')), ai_counter_complete=finished,
        ai_turn_continues=resumable, ai_turn_resumable=resumable, _turn_state_owner_id=attacker_id)
    if over:
        result.update(combat_over=True, combat=None)
        remember_ai_exit(session, combat, attacker_id, window.turn_token, result)
    if owns_wait:
        _remember(session, window, result)
        _refresh_previous_choices(session, window, result)
    return result, CombatUpdate(**result)


def apply_shielded_roll(roll, effect):
    if effect['hit_blocked']:
        roll.update(target_ac=effect['new_ac'], hit=False, is_crit=False, forced_crit=None)
    elif effect['cancelled']:
        roll.update(hit=False, is_crit=False, forced_crit=None)
    roll['defender_reaction'] = deepcopy(effect)


def _resume_shielded_weapon_hit(combat, attacker, enemy, continuation, shot, effect):
    summary = continuation['return_summary']
    attack = deepcopy(shot['attack_roll'])
    apply_shielded_roll(attack, effect)
    if effect['cancelled'] or enemy is None:
        continuation['return_stage'] = 'before_end'
        summary['attack_result'] = summary.get('attack_result') or attack
        summary.setdefault('enemy_weapon_shields', []).append(deepcopy(effect))
        summary['narrations'].append('原护盾术或武器攻击的参与者已离场，保留已付资源。')
    else:
        continuation[SHIELD_HIT] = {**shot, 'attack_roll': attack, 'effect': deepcopy(effect)}
    state = get_turn_state(combat, attacker.id)
    state['ai_attack_continuation'] = continuation
    save_turn_state(combat, attacker.id, state)
    if effect['hit_blocked']:
        text = '护盾术挡下原攻击。'
    elif effect['counterspelled']:
        text = '护盾术被反制，恢复原攻击的命中。'
    else:
        text = '原攻击已取消。'
    return {**deepcopy(summary), 'attack_result': attack, 'reaction_prompt': None,
        'pending_save': False, 'pending_damage': False, 'pending_defense': False, 'player_can_react': False,
        'narration': text}


def _refresh_previous_choices(session, window, result):
    fields = ('combat_revision', 'sweeping_attack', 'maneuver_results', 'target_results', 'target_id', 'target_state',
        'target_new_hp', 'attack_result', 'damage', 'entity_positions', 'reaction_prompt', 'pending_counterspell',
        'pending_defense', 'pending_damage', 'pending_save', 'ai_counter_complete', 'ai_turn_continues',
        'ai_turn_resumable', 'combat', 'combat_over', 'outcome', 'player_can_react')
    for item in window.pending_snapshot.get('previous_choices', []):
        key = f"reaction:{item['event_id']}"
        child = combat_receipt(session, key)
        if (child is None or child.response is None or child.combat_id != window.combat_id
                or child.actor_character_id != item['actor_id']
                or child.fingerprint != combat_command_fingerprint(item['payload'])):
            continue
        previous = deepcopy(child.response)
        previous.update({field: deepcopy(result[field]) for field in fields if field in result})
        remember_combat_response(session, key=key, combat_id=window.combat_id, actor_id=item['actor_id'],
            payload=item['payload'], response=previous)
