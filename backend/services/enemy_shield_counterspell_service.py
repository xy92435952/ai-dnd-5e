"""Keep the original attack suspended while an enemy's paid Shield is countered."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save
from services.state_revision_service import combat_revision_after_commit

KIND = 'enemy_weapon_shield'


def _enemy(session, identity):
    rows = [row for row in (session.game_state or {}).get('enemies', []) if str(row.get('id')) == str(identity)]
    return rows[0] if len(rows) == 1 else None


def parent_matches(combat, window):
    context = window.cast_state
    return get_turn_state(combat, context['attacker_id']).get('pending_attack') == window.pending_snapshot


async def participants(db, session, window):
    attacker = await db.get(Character, window.cast_state['attacker_id'])
    enemy = _enemy(session, window.caster_id)
    present = (attacker is not None and str(attacker.session_id) == str(session.id)
        and present_in_scene(attacker, session) and enemy is not None
        and int(enemy.get('hp_current') or 0) > 0 and present_in_scene(enemy, session))
    return attacker, enemy, present


def _receipt_origins(window):
    cast = window.cast_state
    return [cast['origin'], *cast['related_origins']]


def _receipt(session, window, origin):
    row = combat_receipt(session, origin['receipt_key'])
    if (row and row.combat_id == window.combat_id and row.actor_character_id == window.cast_state['attacker_id']
            and row.fingerprint == combat_command_fingerprint(origin['payload']) and row.response is not None
            and row.response.get('pending_attack_id') == window.pending_snapshot['pending_attack_id']):
        return row.response
    return None


def require_origin_receipt(session, window):
    original = _receipt_origins(window)
    for origin in original:
        saved = _receipt(session, window, origin)
        current = (saved or {}).get('reaction_prompt') or {}
        if (not saved or not saved.get('pending_counterspell') or current.get('instant_spell_id') != window.pending_spell_id
                or current.get('pending_reaction_id') != window.reaction_id):
            raise HTTPException(409, '原武器攻击的敌方护盾术反制回执已改变，请刷新。')


def _clear_defense(combat, window):
    state = get_turn_state(combat, window.caster_id)
    if (state.get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id:
        state.pop('pending_defense_cast')
        save_turn_state(combat, window.caster_id, state)


def _effect(window, *, outcome):
    return {**window.cast_state['payment'], 'type': 'shield', 'caster_id': window.caster_id,
        'hit_blocked': outcome == 'resolved', 'counterspelled': outcome == 'countered',
        'cancelled': outcome == 'cancelled', 'counterspell_events': deepcopy(window.events)}


def _settle(db, session, combat, window, pending, enemy, *, outcome):
    from services.enemy_shield_service import apply_enemy_shield

    save(session, window, remove=True)
    _clear_defense(combat, window)
    window.outcome = outcome
    record_resolution(db, session, window)
    effect = _effect(window, outcome=outcome)
    for key in ('pending_save', 'pending_defense', 'pending_counterspell'):
        pending.pop(key, None)
    if outcome == 'resolved':
        level = window.cast_state['payment']['slot_level']
        apply_enemy_shield(session, combat, enemy, level)
        roll = pending['attack_roll']
        roll.update(target_ac=roll['target_ac']+5, hit=False, is_crit=False, forced_crit=None)
        pending.update(hit=False, is_crit=False)
        effect['new_ac'] = roll['target_ac']
    display = window.cast_state['actor_name']
    narration = (f'{display}施放护盾术，挡下原攻击。' if outcome == 'resolved' else
        f'{display}的护盾术被反制，恢复原攻击的命中。' if outcome == 'countered' else
        '原武器攻击或施法者已经离场，结束等待并保留已付资源。')
    db.add(GameLog(session_id=session.id, role='system', content=narration, log_type='combat',
        dice_result={'type': 'reaction', 'reaction_type': 'shield', 'reaction_effect': effect,
            'attack': deepcopy(pending['attack_roll'])}))
    return effect, narration


async def stage_enemy_weapon_shield(db, session, combat, attacker, pending, *, origin, receipts=()):
    from services.combat_reaction_service import character_knows_shield
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.spell_component_service import session_component_others

    enemy = _enemy(session, pending['target_id'])
    if enemy is None or not character_knows_shield(enemy):
        return None
    component_others = await session_component_others(db, session)
    choice = enemy_shield_payment_choice(session, combat, enemy, pending['attack_roll'],
        component_others=component_others)
    if choice is None or not present_in_scene(attacker, session):
        return None
    payment = pay_enemy_shield(session, combat, enemy, choice, component_others=component_others)
    attacker_id, caster_id, identity = str(attacker.id), str(enemy['id']), str(uuid4())
    pending.update(pending_save=True, pending_defense=True, pending_counterspell=True)
    attacker_state = get_turn_state(combat, attacker_id)
    attacker_state['pending_attack'] = deepcopy(pending)
    save_turn_state(combat, attacker_id, attacker_state)
    defender_state = get_turn_state(combat, caster_id)
    defender_state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, caster_id, defender_state)
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=identity, pending_snapshot=deepcopy(pending),
        cast_state={'parent_kind': KIND, 'attacker_id': attacker_id, 'actor_name': enemy['name'],
            'payment': payment, 'origin': {'receipt_key': origin['key'], 'payload': deepcopy(origin['payload'])},
            'related_origins': [{'receipt_key': row['key'], 'payload': deepcopy(row['payload'])} for row in receipts]},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='护盾术', spell_level=payment['slot_level'])])
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        return await project(db, session, combat, actor, prompt(window, actor))
    effect, narration = _settle(db, session, combat, window, pending, _enemy(session, caster_id),
        outcome=window.outcome)
    pending['_enemy_shield_effect'] = effect
    pending['_enemy_shield_narration'] = narration
    return None


async def continue_cast(db, session, combat, window):
    from services.combat_active_hit_service import resume_enemy_weapon_shield
    from services.combat_move_continuation_service import public_move_state

    cast = window.cast_state
    attacker_id = cast['attacker_id']
    attacker, enemy, present = await participants(db, session, window)
    pending = deepcopy(window.pending_snapshot)
    root_intact = parent_matches(combat, window)
    unresolved = bool(window.reactor_id)
    next_prompt = None
    if unresolved:
        actor = await db.get(Character, window.reactor_id)
        next_prompt = await project(db, session, combat, actor, prompt(window, actor))
        effect, narration = _effect(window, outcome=None), f"{cast['actor_name']}施放护盾术，等待反制。"
    else:
        valid = present and matches(session, combat, window) and not cast.get('closing_combat')
        outcome = window.outcome if valid else 'cancelled'
        effect, narration = _settle(db, session, combat, window, pending, enemy, outcome=outcome)
        if root_intact:
            origin = cast['origin']
            next_prompt = await resume_enemy_weapon_shield(db, session, combat, attacker, pending,
                {'key': origin['receipt_key'], 'payload': origin['payload']}, effect=effect,
                cancelled=outcome == 'cancelled')

    turn_state = public_move_state(get_turn_state(combat, attacker_id))
    attack = pending['attack_roll']
    response = {'action': 'attack_roll', 'actor_id': attacker_id, 'combat_id': window.combat_id,
        'combat_revision': combat_revision_after_commit(db, session), **deepcopy(attack),
        'pending_attack_id': None if effect['cancelled'] else pending['pending_attack_id'],
        'pending_save': unresolved, 'pending_defense': unresolved, 'pending_counterspell': unresolved,
        'pending_maneuver': bool(next_prompt and not unresolved), 'reaction_prompt': next_prompt,
        'reaction_effect': effect, 'turn_state': turn_state, 'narration': narration,
        'attack_roll_resumed': not unresolved, 'combat_over': bool(cast.get('closing_combat') or not session.combat_active),
        'dice_result': {'type': 'attack_hit_confirmation', 'attack': deepcopy(attack), 'reaction_effect': effect}}
    if effect['cancelled']:
        response.update(hit=False, is_crit=False, resolution='interrupted')
    for origin in _receipt_origins(window):
        previous = _receipt(session, window, origin)
        if previous is None:
            continue
        updated = {**deepcopy(previous), **response}
        if isinstance(updated.get('special_action'), dict):
            updated['special_action'].update(attack=deepcopy(attack), hit=response['hit'], is_crit=response['is_crit'])
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=attacker_id, payload=origin['payload'], response=updated)
        if origin is cast['origin']:
            response = updated
    return response, CombatUpdate(**response)
