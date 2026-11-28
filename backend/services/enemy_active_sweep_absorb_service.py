"""Resolve an enemy's defense against a paid secondary sweep."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from models import Character, CombatState, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_active_aftermath_service import FRAME, refresh_aftermath
from services.combat_command_service import combat_command_fingerprint, combat_receipt
from services.combat_death_save_service import turn_token
from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import (
    enemy_absorb_payment_choice, pay_enemy_absorb, reaction_weapon_absorb_effect, settle_reaction_weapon_absorb,
)
from services.enemy_shield_counterspell_service import _enemy, participants
from services.state_revision_service import mark_session_revision_changed

KIND = 'enemy_active_sweep_absorb'
SHIELD_KIND = 'enemy_active_sweep_shield'
PROMPT_FLAGS = {KIND: 'enemy_sweep_absorb_counterspell', SHIELD_KIND: 'enemy_sweep_shield_counterspell'}
_STALE = '原横扫目标、攻击或伤害回执已改变，请刷新。'


def primary_damage_facts(response):
    keys = ('target_id', 'total_damage', 'raw_damage', 'damage_roll', 'damage_components')
    return jsonable_encoder({key: response.get(key) for key in keys})


def _sweep_facts(summary):
    keys = ('target_id', 'target_is_enemy', 'target_ac', 'hit', 'attack_total',
        'damage_roll', 'damage_type', 'damage_before_resistance', 'magical')
    return jsonable_encoder({key: summary.get(key) for key in keys})


def _marker(window):
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint({
        'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
        'snapshot': window.pending_snapshot, 'context': window.cast_state,
        'root': (root.id, root.caster_id, root.side, root.spell_name, root.spell_level)})}


def _frame(combat, window):
    return get_turn_state(combat, window.cast_state['attacker_id']).get(FRAME) or {}


def parent_matches(combat, window):
    frame = _frame(combat, window)
    snapshot = window.pending_snapshot
    return (frame.get('combat_id') == window.combat_id and frame.get('turn_token') == window.turn_token
        and frame.get('sweep_spell_id') == window.pending_spell_id
        and jsonable_encoder(frame.get('pending')) == snapshot['attack']
        and _sweep_facts(frame.get('sweeping') or {}) == snapshot['sweep']
        and get_turn_state(combat, window.caster_id).get('pending_defense_cast') == _marker(window))


def _receipt(session, combat_id, actor_id, key, payload):
    row = combat_receipt(session, key)
    if (not row or row.combat_id != combat_id or row.actor_character_id != actor_id
            or row.fingerprint != combat_command_fingerprint(payload) or row.response is None):
        raise HTTPException(409, _STALE)
    return row.response


def _require_maneuver(session, combat_id, actor_id, pending):
    origin = pending.get('_sweeping_maneuver_origin')
    if origin is None:
        return  # Older pending sweeps already bound the choice to the saved attack.
    selection = _receipt(session, combat_id, actor_id, origin['key'], origin['payload'])
    initial = origin['attack']
    original = _receipt(session, combat_id, actor_id, initial['key'], initial['payload'])
    for result in (selection, original):
        if (result.get('pending_attack_id') != pending['pending_attack_id']
                or result.get('reaction_type') != 'sweeping_attack'
                or (result.get('maneuver') or {}).get('target_id') != pending['maneuver']['target_id']
                or result.get('d20') != pending['attack_roll']['d20']):
            raise HTTPException(409, _STALE)


def require_origin_receipt(session, combat, window):
    from services.instant_counterspell_service import matches

    context, snapshot = window.cast_state, window.pending_snapshot
    if not matches(session, combat, window):
        raise HTTPException(409, _STALE)
    attack = snapshot['attack']
    attack_id = attack['pending_attack_id']
    response = _receipt(session, window.combat_id, context['attacker_id'], f'damage:{attack_id}',
        {'pending_attack_id': attack_id})
    prompt = response.get('reaction_prompt') or {}
    sweep = response.get('sweeping_attack') or {}
    enemy = _enemy(session, window.caster_id)
    if (primary_damage_facts(response) != snapshot['primary']
            or _sweep_facts(sweep) != snapshot['sweep'] or not sweep.get('awaiting_damage')
            or not response.get('pending_counterspell') or not prompt.get(PROMPT_FLAGS[context['parent_kind']])
            or prompt.get('instant_spell_id') != window.pending_spell_id
            or prompt.get('pending_reaction_id') != window.reaction_id
            or not get_turn_state(combat, window.caster_id).get('reaction_used')
            or (enemy is not None and (enemy.get('spell_slots') or {}).get(context['payment']['slot_used'])
                != context['slot_remaining'])):
        raise HTTPException(409, _STALE)
    _require_maneuver(session, window.combat_id, context['attacker_id'], attack)
    for item in window.choices:
        _receipt(session, window.combat_id, item['actor_id'], f"reaction:{item['event_id']}", item['payload'])


async def require_waiting_replay(db, session, key, response):
    from services.instant_counterspell_service import windows

    prompt = response.get('reaction_prompt') or {}
    sweep = response.get('sweeping_attack') or {}
    shield, absorb = sweep.get('enemy_shield') or {}, sweep.get('enemy_absorption') or {}
    if not any(prompt.get(flag) for flag in PROMPT_FLAGS.values()) and not (
            sweep.get('awaiting_damage') and (shield.get('source') == SHIELD_KIND or absorb.get('source') == KIND)):
        return
    window = windows(session).get(prompt.get('instant_spell_id'))
    if (not window or window.cast_state.get('parent_kind') not in PROMPT_FLAGS
            or key != f"damage:{window.pending_snapshot['attack']['pending_attack_id']}"):
        raise HTTPException(409, _STALE)
    combat = await db.get(CombatState, window.combat_id)
    if combat is None:
        raise HTTPException(409, _STALE)
    require_origin_receipt(session, combat, window)


def _sweep_effect(window):
    if window.cast_state['parent_kind'] == SHIELD_KIND:
        from services.enemy_shield_counterspell_service import _effect as shield_effect

        return {**shield_effect(window, outcome=window.outcome), 'reaction_spent': True,
            'outcome': window.outcome, 'source': SHIELD_KIND}
    return reaction_weapon_absorb_effect(window)


def _waiting_summary(summary, window):
    shield = window.cast_state['parent_kind'] == SHIELD_KIND
    spell, key = ('护盾术', 'enemy_shield') if shield else ('吸收元素', 'enemy_absorption')
    return {**summary, 'total_damage': None, 'awaiting_damage': True, key: _sweep_effect(window),
        'narration': f"横扫攻击等待{window.cast_state['actor_name']}的{spell}结算。"}


def _settle_shield(db, session, combat, enemy, window, summary):
    from services.enemy_shield_counterspell_service import _clear_defense
    from services.enemy_shield_service import apply_enemy_shield
    from services.instant_counterspell_service import record_resolution, save

    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)
    effect = _sweep_effect(window)
    final = {**summary, **window.pending_snapshot['unblocked'], 'awaiting_damage': False, 'enemy_shield': effect}
    if window.outcome == 'resolved':
        apply_enemy_shield(session, combat, enemy, window.cast_state['payment']['slot_level'])
        final.update(target_ac=summary['target_ac'] + 5, hit=False, damage_before_resistance=0,
            total_damage=0, resistance_applied=False)
        effect['new_ac'] = final['target_ac']
    elif window.outcome == 'cancelled':
        final.update(hit=False, damage_before_resistance=0, total_damage=0, resistance_applied=False)
    return final, effect


async def _settle(db, session, combat, actor, enemy, frame, window):
    from services.combat_enemy_damage_service import enemy_target_state
    from services.combat_hit_maneuver_service import apply_sweeping_damage

    summary = frame['sweeping']
    if window.cast_state['parent_kind'] == SHIELD_KIND:
        final, effect = _settle_shield(db, session, combat, enemy, window, summary)
    else:
        hit = {'damage_components': window.pending_snapshot['damage_components']}
        settle_reaction_weapon_absorb(db, session, combat, window, enemy, hit)
        effect = hit['enemy_absorption']
        final = {**summary, 'total_damage': hit['damage'], 'awaiting_damage': False, 'enemy_absorption': effect}
        if window.outcome != 'cancelled':
            final.update(resistance_applied=any(part.get('resistance_applied')
                for part in hit['damage_resolution_components']),
                damage_resolution_components=hit['damage_resolution_components'])
    if window.outcome == 'cancelled':
        final.update(cancelled=True, resolution='interrupted', target_state=None,
            narration='原横扫次目标已离场或战斗已结束，保留已付费用。')
    else:
        final = await apply_sweeping_damage(db, session=session, combat=combat, character=actor,
            pending=frame['pending'], enemies=deepcopy((session.game_state or {}).get('enemies', [])), prepared=final)
        if window.cast_state['parent_kind'] == SHIELD_KIND:
            if effect['hit_blocked']:
                final.update(target_state=enemy_target_state(enemy),
                    narration=f"{summary['target_name']}施放护盾术，挡下横扫攻击。")
            else:
                final['narration'] = f"{summary['target_name']}的护盾术被反制。{final['narration']}"
    db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=final['narration'],
        dice_result={'type': 'sweeping_attack_resolution', 'sweeping_attack': deepcopy(final)}))
    frame['sweeping'] = final
    frame.pop('sweep_spell_id', None)
    return effect


async def stage_sweep_defense(db, *, session, combat, actor, frame):
    from services.combat_damage_service import normalize_damage_type
    from services.combat_enemy_damage_service import enemy_target_state
    from services.combat_hit_maneuver_service import ENEMY_SWEEP_SHIELD_POLICY
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.instant_counterspell_service import advance, project, prompt, save
    from services.spell_component_service import session_component_others

    summary, pending = frame['sweeping'], frame['pending']
    if not summary['hit'] or (pending.get('attack_origin') or {}).get('kind') is not None:
        return None
    damage_type = normalize_damage_type(summary['damage_type'])
    can_absorb = damage_type in ABSORB_ELEMENTS_DAMAGE_TYPES and summary['damage_before_resistance'] > 0
    if ENEMY_SWEEP_SHIELD_POLICY is not True and not can_absorb:
        return None
    target_id, owner = str(summary['target_id']), str(actor.id)
    enemy = _enemy(session, target_id)
    if enemy is None:
        return None
    components = [{'damage': summary['damage_before_resistance'], 'damage_type': damage_type,
        'magical': summary.get('magical')}]
    others = await session_component_others(db, session)
    choice = None
    kind, spell, pay = KIND, '吸收元素', pay_enemy_absorb
    if ENEMY_SWEEP_SHIELD_POLICY is True:
        roll = {**pending['attack_roll'], 'target_ac': summary['target_ac'], 'hit': summary['hit']}
        choice = enemy_shield_payment_choice(session, combat, enemy, roll, component_others=others)
        if choice is not None:
            kind, spell, pay = SHIELD_KIND, '护盾术', pay_enemy_shield
    if choice is None and can_absorb:
        choice = enemy_absorb_payment_choice(session, combat, enemy, components, component_others=others)
    if choice is None:
        return None
    primary = frame.get('sweep_primary')
    if primary is None:
        row = combat_receipt(session, f"damage:{pending['pending_attack_id']}")
        if not row or row.response is None:
            return None
        primary = primary_damage_facts(row.response)
    _require_maneuver(session, str(combat.id), owner, pending)
    state, defender = get_turn_state(combat, owner), get_turn_state(combat, target_id)
    if defender.get('pending_defense_cast'):
        raise HTTPException(409, _STALE)
    previous = state.get(FRAME)
    payment = pay(session, combat, enemy, choice, component_others=others)
    mark_session_revision_changed(session)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=target_id, pending_spell_id=str(uuid4()),
        pending_snapshot={'attack': jsonable_encoder(pending), 'primary': primary,
            'sweep': _sweep_facts(summary), 'damage_components': components,
            **({'unblocked': {'total_damage': summary['total_damage'],
                'resistance_applied': summary['resistance_applied']}} if kind == SHIELD_KIND else {})},
        cast_state={'parent_kind': kind, 'attacker_id': owner, 'actor_name': enemy['name'],
            'attack_id': pending['pending_attack_id'], 'payment': payment,
            'slot_remaining': enemy['spell_slots'][payment['slot_used']]},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target_id, side='enemy',
            spell_name=spell, spell_level=payment['slot_level'])])
    frame['sweep_spell_id'] = window.pending_spell_id
    frame['sweeping'] = {**_waiting_summary(summary, window), 'target_state': enemy_target_state(enemy)}
    state[FRAME] = deepcopy(frame)
    save_turn_state(combat, owner, state)
    defender = get_turn_state(combat, target_id)
    defender['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, target_id, defender)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        reactor = await db.get(Character, window.reactor_id)
        return {'reaction_prompt': await project(db, session, combat, reactor, prompt(window, reactor))}
    await _settle(db, session, combat, actor, _enemy(session, target_id), frame, window)
    state = get_turn_state(combat, owner)
    if previous is None:
        state.pop(FRAME, None)
    else:
        state[FRAME] = previous
    save_turn_state(combat, owner, state)
    return {'reaction_prompt': None}


async def continue_cast(db, session, combat, window):
    from services.combat_incoming_attack_service import incoming_damage_source
    from services.instant_counterspell_service import matches

    context, snapshot = window.cast_state, window.pending_snapshot
    owner, attack_id = context['attacker_id'], context['attack_id']
    source, enemy, present = await participants(db, session, window)
    frame = deepcopy(_frame(combat, window))
    intact = matches(session, combat, window)
    closing = bool(context.get('closing_combat') or not session.combat_active)
    if not intact or closing or source is None or str(source.session_id) != str(session.id):
        from services.enemy_shield_counterspell_service import _clear_defense
        from services.instant_counterspell_service import record_resolution, save

        window.outcome = 'cancelled'
        save(session, window, remove=True)
        _clear_defense(combat, window)
        record_resolution(db, session, window)
        result = {'action': 'reaction', 'actor_id': owner, 'reaction_effect': _sweep_effect(window),
            'combat_over': closing, 'narration': '原横扫已结束，保留已付费用。'}
        return result, CombatUpdate(**result)
    record = combat_receipt(session, f'damage:{attack_id}')
    root = deepcopy(record.response)
    if window.reactor_id:
        frame['sweeping'] = _waiting_summary(frame['sweeping'], window)
        effect = _sweep_effect(window)
    else:
        if not present:
            window.outcome = 'cancelled'
        effect = await _settle(db, session, combat, source, enemy, frame, window)
    target_id = snapshot['attack']['target_id']
    target = await incoming_damage_source(db, session, target_id)
    if target is None:
        target = {'id': target_id, 'name': root.get('target_name'), **root['target_state']}
    result = {'action': 'reaction', 'actor_id': owner, 'combat_id': window.combat_id,
        'attack_roll_resumed': True, 'reaction_effect': effect, 'target_state': frame['sweeping'].get('target_state'),
        'narration': frame['sweeping']['narration'], '_turn_state_owner_id': owner}
    result = await refresh_aftermath(db, session=session, combat=combat, character=source, req=None,
        source=source, target=target, frame=frame, root=root, response=result)
    return result, CombatUpdate(**result)
