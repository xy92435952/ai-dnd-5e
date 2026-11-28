"""Keep an enemy's original turn suspended around a paid Riposte."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.ai_counterspell_service import identity
from services.combat_command_service import combat_command_fingerprint, combat_receipt, remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_riposte_protection_service import FRAME, save_frame
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import (
    enemy_absorb_payment_choice, pay_enemy_absorb, reaction_weapon_absorb_effect, settle_reaction_weapon_absorb,
)
from services.enemy_shield_counterspell_service import _enemy, participants
from services.state_revision_service import combat_revision_after_commit, mark_session_revision_changed

KIND = 'enemy_riposte_weapon_absorb'
FLAG = 'enemy_riposte_absorb_counterspell'
SHIELD_KIND = 'enemy_riposte_weapon_shield'
SHIELD_FLAG = 'enemy_riposte_shield_counterspell'
PROMPT_FLAGS = {KIND: FLAG, SHIELD_KIND: SHIELD_FLAG}
KINDS = frozenset(PROMPT_FLAGS)
MISS = 'riposte_miss_id'
STALE = '原反击、敌方回合或防御回执已改变，请刷新。'


def _ai_payload(combat, token):
    return {'combat_id': str(combat.id), 'expected_turn_token': token}


def _actor(combat):
    order, index = combat.turn_order or [], combat.current_turn_index or 0
    current = order[index] if 0 <= index < len(order) else {}
    return str(current['character_id']) if current.get('is_enemy') else None


def _require_receipt(session, combat, actor_id, key, payload):
    receipt = combat_receipt(session, key)
    if (receipt is None or receipt.combat_id != str(combat.id) or receipt.actor_character_id != actor_id
            or receipt.fingerprint != combat_command_fingerprint(payload) or receipt.response is None):
        raise HTTPException(409, STALE)
    return receipt.response


def capture_parent(session, combat, character, pending, *, saved_weapon_dice=False):
    enemy = _actor(combat)
    if (enemy is None or pending['attacker_id'] != enemy
            or any(pending.get(key) for key in ('movement_owner_id', 'commanders_owner_id', 'active_miss_owner_id'))):
        return None
    token, target = turn_token(combat), str(character.id)
    state = get_turn_state(combat, enemy)
    continuation = state.get('ai_attack_continuation') or {}
    summary = continuation.get('incoming_summary') or {}
    if (state.get('ai_start_token') != token or continuation.get('target_id') != target
            or summary.get('actor_id') != enemy or summary.get('target_id') != target or summary.get('paid_hit')
            or (pending.get('attack') or {}).get('hit') is not False
            or summary.get('attack_result') != pending['attack']
            or not 0 < continuation['attacks_completed'] <= continuation['total_attacks']):
        return None
    event_id = pending['pending_reaction_id']
    key = identity(str(combat.id), token)
    if saved_miss := continuation.get(MISS):
        if saved_miss != event_id:
            raise HTTPException(409, STALE)
        original = _require_receipt(session, combat, enemy, key, _ai_payload(combat, token))
        prompt = original.get('reaction_prompt') or {}
        if (original.get('attack_result') != pending['attack'] or original.get('target_id') != target
                or (not saved_weapon_dice and prompt.get('pending_reaction_id') != event_id)):
            raise HTTPException(409, STALE)
    return {'actor_id': enemy, 'token': token, 'event_id': event_id, 'continuation': jsonable_encoder(continuation)}


def remember_ai_result(session, combat, parent, response):
    if parent is None:
        return
    from api.combat.ai_turn_attack import _flatten_opportunity_attacks
    from services.rebuke_counterspell_service import _public_attack

    actor_id, token = parent['actor_id'], parent['token']
    key, payload = identity(str(combat.id), token), _ai_payload(combat, token)
    record = combat_receipt(session, key)
    summary = parent['continuation']['incoming_summary']
    if record and record.response:
        result = deepcopy(record.response)
    else:
        result = _public_attack(combat, summary)
        result['opportunity_attacks'] = _flatten_opportunity_attacks(result.pop('opportunities', []))
    prompt = response.get('reaction_prompt')
    complete = bool(response.get('combat_over') or not session.combat_active or turn_token(combat) != token)
    if not prompt and not complete:
        state = get_turn_state(combat, actor_id)
        continuation = state.get('ai_attack_continuation')
        if continuation:
            continuation.pop(MISS, None)
            continuation.setdefault('return_summary', deepcopy(summary))
            state['ai_attack_continuation'] = continuation
            save_turn_state(combat, actor_id, state)
    result.update(reaction_prompt=deepcopy(prompt), player_can_react=bool(prompt), pending_save=bool(prompt),
        pending_defense=bool(response.get('pending_defense')), pending_damage=bool(response.get('pending_damage')),
        pending_counterspell=bool(response.get('pending_counterspell')), ai_counter_complete=complete,
        ai_turn_continues=not prompt and not complete, ai_turn_resumable=not prompt and not complete,
        combat_over=bool(response.get('combat_over')), outcome=response.get('outcome'),
        combat_revision=response.get('combat_revision'))
    if complete and response.get('combat_over'):
        result.update(combat=None, lair_action_prompt=None, legendary_action_prompt=None)
    remember_combat_response(session, key=key, combat_id=str(combat.id), actor_id=actor_id,
        payload=payload, response=result)


def _marker(window):
    root = window.stack[0]
    bound = {'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
        'hit': window.pending_snapshot, 'context': window.cast_state,
        'root': (root.id, root.caster_id, root.side, root.spell_name, root.spell_level)}
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint(bound)}


def parent_matches(combat, window):
    context = window.cast_state
    state = get_turn_state(combat, window.caster_id)
    if state.get('pending_defense_cast') != _marker(window):
        return False
    if boss_parent := context.get('boss_parent'):
        from services.legendary_defense_counterspell_service import parent_context_matches

        return boss_parent['parent_id'] == window.caster_id and parent_context_matches(combat, boss_parent)
    return (_actor(combat) == window.caster_id and state.get('ai_start_token') == window.turn_token
        and jsonable_encoder(state.get('ai_attack_continuation')) == context['ai_parent']['continuation'])


def require_origin_receipt(session, combat, window):
    from services.instant_counterspell_service import matches

    context, hit = window.cast_state, window.pending_snapshot
    if not matches(session, combat, window):
        raise HTTPException(409, STALE)
    actor_id = context['attacker_id']
    response = _require_receipt(session, combat, actor_id, context['reaction_key'], context['reaction_payload'])
    if boss_parent := context.get('boss_parent'):
        parent = _require_receipt(session, combat, window.caster_id, boss_parent['receipt_key'], boss_parent['payload'])
        original_roll = parent.get('attack')
    else:
        parent = _require_receipt(session, combat, window.caster_id, identity(window.combat_id, window.turn_token),
            _ai_payload(combat, window.turn_token))
        original_roll = parent.get('attack_result')
    enemy = _enemy(session, window.caster_id)
    effect = response.get('reaction_effect') or {}
    shield = context['parent_kind'] == SHIELD_KIND
    if (original_roll != hit['trigger_attack'] or parent.get('target_id') != actor_id
            or any(effect.get(key) != hit.get(key) for key in
                ('target_id', 'attack', 'trigger_attack', 'raw_damage', 'damage_components', 'damage_roll', 'riposte'))
            or (shield and (response.get('pending_damage') or effect.get('damage') is not None
                or effect.get('maneuver') != hit.get('maneuver')))
            or (not shield and not effect.get('awaiting_damage'))
            or not get_turn_state(combat, window.caster_id).get('reaction_used')
            or not get_turn_state(combat, actor_id).get('reaction_used')
            or (enemy is not None and (enemy.get('spell_slots') or {}).get(context['payment']['slot_used'])
                != context['slot_remaining'])):
        raise HTTPException(409, STALE)
    for result in (parent, response):
        prompt = result.get('reaction_prompt') or {}
        if (not result.get('pending_counterspell') or not prompt.get(PROMPT_FLAGS[context['parent_kind']])
                or prompt.get('instant_spell_id') != window.pending_spell_id
                or prompt.get('pending_reaction_id') != window.reaction_id):
            raise HTTPException(409, STALE)
    for choice in window.choices:
        _require_receipt(session, combat, choice['actor_id'], f"reaction:{choice['event_id']}", choice['payload'])
    return response


def require_ai_replay(session, combat, combat_id, token, response):
    from services.instant_counterspell_service import windows

    if combat is not None and str(combat.id) == combat_id and turn_token(combat) == token:
        state = get_turn_state(combat, _actor(combat))
        marker = state.get('pending_defense_cast') or {}
        window = windows(session).get(marker.get('counterspell_id'))
        waiting = bool(window and window.cast_state.get('parent_kind') in KINDS)
        if waiting:
            require_origin_receipt(session, combat, window)
        elif any(((response or {}).get('reaction_prompt') or {}).get(flag) for flag in PROMPT_FLAGS.values()):
            raise HTTPException(409, STALE)
        miss = (state.get('ai_attack_continuation') or {}).get(MISS)
        if miss and not (response or {}).get('reaction_prompt'):
            raise HTTPException(409, STALE)
        return bool(miss or waiting)
    return False


async def require_boss_replay(db, session, combat_id, key, response):
    from sqlalchemy import select
    from models import CombatState
    from services.instant_counterspell_service import windows

    prompt = response.get('reaction_prompt') or {}
    if not any(prompt.get(flag) for flag in PROMPT_FLAGS.values()):
        return
    window = windows(session).get(prompt.get('instant_spell_id'))
    parent = (window.cast_state.get('boss_parent') or {}) if window else {}
    if (not window or window.cast_state.get('parent_kind') not in KINDS
            or window.combat_id != combat_id or parent.get('receipt_key') != key):
        raise HTTPException(409, STALE)
    combat = await db.scalar(select(CombatState).where(CombatState.id == combat_id,
        CombatState.session_id == session.id))
    if combat is None:
        raise HTTPException(409, STALE)
    require_origin_receipt(session, combat, window)


async def _prompt(db, session, combat, window):
    from services.instant_counterspell_service import project, prompt

    actor = await db.get(Character, window.reactor_id)
    if not actor:
        raise HTTPException(409, STALE)
    return await project(db, session, combat, actor, prompt(window, actor))


async def _stage_defense(db, session, combat, character, req, hit, enemy, parent, boss_parent, *, kind, pay,
        weapon_frame=None):
    from services.instant_counterspell_service import advance, save

    target_id = str(enemy['id'])
    if get_turn_state(combat, target_id).get('pending_defense_cast'):
        raise HTTPException(409, STALE)
    mark_session_revision_changed(session)
    payment = pay()
    origin = {'boss_parent': jsonable_encoder(boss_parent)} if boss_parent else {'ai_parent': parent}
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        pending_spell_id=str(uuid4()), caster_id=target_id, pending_snapshot=jsonable_encoder(hit),
        cast_state={'parent_kind': kind, 'actor_name': enemy.get('name', '敌人'), 'attacker_id': str(character.id),
            **origin, 'payment': payment, 'slot_remaining': enemy['spell_slots'][payment['slot_used']],
            'reaction_key': f'reaction:{req.pending_reaction_id}', 'reaction_payload': reaction_command_payload(req),
            **({'weapon_frame': jsonable_encoder(weapon_frame)} if weapon_frame is not None else {})},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target_id, side='enemy',
            spell_name='护盾术' if kind == SHIELD_KIND else '吸收元素', spell_level=payment['slot_level'])])
    state = get_turn_state(combat, target_id)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, target_id, state)
    save(session, window)
    await advance(db, session, combat, window)
    return window


async def stage_absorb(db, session, combat, character, req, hit, enemy, parent, *, boss_parent=None):
    from services.spell_component_service import session_component_others

    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, hit['damage_components'], component_others=others)
    if not choice:
        return None
    window = await _stage_defense(db, session, combat, character, req, hit, enemy, parent, boss_parent, kind=KIND,
        pay=lambda: pay_enemy_absorb(session, combat, enemy, choice, component_others=others))
    if window.reactor_id:
        hit.update(damage=None, awaiting_damage=True, enemy_absorption=reaction_weapon_absorb_effect(window))
        return await _prompt(db, session, combat, window)
    settle_reaction_weapon_absorb(db, session, combat, window, _enemy(session, window.caster_id), hit)
    return None


class EnemyRiposteShieldPending(Exception):
    def __init__(self, effect, prompt, target_state, narration):
        super().__init__(narration)
        self.effect, self.prompt, self.target_state = effect, prompt, target_state


def _shield_effect(window):
    from services.enemy_shield_counterspell_service import _effect

    return {**_effect(window, outcome=window.outcome), 'source': SHIELD_KIND}


def _settle_shield(db, session, combat, window, enemy, roll):
    from services.enemy_shield_counterspell_service import _settle

    effect, narration = _settle(db, session, combat, window, {'attack_roll': roll}, enemy, outcome=window.outcome)
    if effect['cancelled']:
        roll.update(hit=False, is_crit=False, forced_crit=None)
    roll['defender_reaction'] = {**effect, 'source': SHIELD_KIND}
    return narration


async def confirm_riposte_hit(db, session, combat, character, req, hit, frame, context, roll, *, parent, boss_parent):
    from services.combat_enemy_damage_service import enemy_target_state
    from services.combat_reaction_service import character_knows_shield
    from services.enemy_shield_service import enemy_shield_payment_choice, pay_enemy_shield
    from services.spell_component_service import session_component_others

    if not context['target_is_enemy'] or not roll.get('hit'):
        return
    enemy = _enemy(session, context['target_id'])
    if enemy is None or not character_knows_shield(enemy):
        return
    others = await session_component_others(db, session)
    choice = enemy_shield_payment_choice(session, combat, enemy, roll, component_others=others)
    if choice is None:
        return
    snapshot = {**hit, 'attack': deepcopy(roll), 'damage': None, 'maneuver': frame['maneuver'],
        'superiority_dice_remaining': character.class_resources['superiority_dice_remaining']}
    window = await _stage_defense(db, session, combat, character, req, snapshot, enemy, parent, boss_parent,
        kind=SHIELD_KIND, weapon_frame={**frame, 'shield_context': context},
        pay=lambda: pay_enemy_shield(session, combat, enemy, choice, component_others=others))
    if window.reactor_id:
        effect = {**snapshot, 'enemy_shield': _shield_effect(window)}
        raise EnemyRiposteShieldPending(effect, await _prompt(db, session, combat, window), enemy_target_state(enemy),
            f'{enemy["name"]}施放护盾术，原反击等待反制。')
    _settle_shield(db, session, combat, window, _enemy(session, window.caster_id), roll)


def _remember_hit_choices(session, combat, window, response, frame):
    context = window.cast_state
    actor_id = context['attacker_id']
    if f"reaction:{(frame.get('request') or {}).get('pending_reaction_id')}" == context['reaction_key']:
        waiting = {key: response.get(key) for key in ('reaction_prompt', 'pending_save', 'pending_counterspell',
            'pending_damage', 'pending_defense', 'combat_revision', 'combat_over', 'outcome')}
        for item in frame['receipts']:
            if item['key'] == context['reaction_key']:
                continue
            previous = _require_receipt(session, combat, item['actor_id'], item['key'], item['payload'])
            updated = {**previous, **waiting, 'reaction_effect': deepcopy(response['reaction_effect']),
                'target_state': deepcopy(response['target_state'])}
            remember_combat_response(session, key=item['key'], combat_id=window.combat_id,
                actor_id=item['actor_id'], payload=item['payload'], response=updated)
    remember_combat_response(session, key=context['reaction_key'], combat_id=window.combat_id,
        actor_id=actor_id, payload=context['reaction_payload'], response=response)


async def continue_cast(db, session, combat, window):
    from services.instant_counterspell_service import matches
    from services.legendary_defense_counterspell_service import resume_saved_boss

    context = window.cast_state
    boss_parent = context.get('boss_parent')
    if boss_parent and not context.get('closing_combat') and matches(session, combat, window):
        async def resume():
            return await _continue_hit(db, session, combat, window)

        await resume_saved_boss(db, session, boss_parent, resume)
        record = combat_receipt(session, context['reaction_key'])
        response = deepcopy(record.response)
        response['_turn_state_owner_id'] = context['attacker_id']
        return response, CombatUpdate(**response)
    return await _continue_hit(db, session, combat, window)


async def _continue_hit(db, session, combat, window):
    from services.combat_enemy_damage_service import enemy_target_state
    from services.combat_move_continuation_service import public_move_state
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_riposte_service import resolve_riposte, settle_enemy_riposte
    from services.combat_service import CombatService
    from services.instant_counterspell_service import matches

    context, hit = window.cast_state, deepcopy(window.pending_snapshot)
    actor_id = context['attacker_id']
    shield = context['parent_kind'] == SHIELD_KIND
    attacker, enemy, present = await participants(db, session, window)
    closing = bool(context.get('closing_combat') or not session.combat_active)
    intact = matches(session, combat, window)
    record = combat_receipt(session, context['reaction_key'])
    response = deepcopy(record.response or {}) if record else {}
    pending = None
    frame = get_turn_state(combat, actor_id).get(FRAME) or {}
    target = enemy_target_state(enemy) if enemy is not None else None
    over, outcome = closing, None
    if window.reactor_id and intact and not closing:
        pending = await _prompt(db, session, combat, window)
        if shield:
            hit.update(enemy_shield=_shield_effect(window))
        else:
            hit.update(damage=None, awaiting_damage=True, enemy_absorption=reaction_weapon_absorb_effect(window))
        narration = response.get('narration')
    else:
        if not intact or not present or closing:
            window.outcome = 'cancelled'
        valid = intact and present and not closing
        if shield:
            narration = _settle_shield(db, session, combat, window, enemy, hit['attack'])
            if valid:
                from api.combat.schemas import ReactionRequest

                saved = deepcopy(context['weapon_frame'])
                saved.update(phase='enemy_shield_resolved', shield_attack_roll=hit['attack'])
                saved['receipts'].extend({'key': f"reaction:{choice['event_id']}",
                    'actor_id': choice['actor_id'], 'payload': choice['payload']} for choice in window.choices)
                response = await resolve_riposte(db, session=session, combat=combat, character=attacker,
                    req=ReactionRequest(**saved['request']), continuation=saved,
                    enemy_parents=(context.get('ai_parent'), context.get('boss_parent')))
                response['_turn_state_owner_id'] = actor_id
                return response, CombatUpdate(**response)
            hit.update(damage=0, cancelled=True, cancellation_reason='participant_absent',
                enemy_shield=hit['attack']['defender_reaction'])
        else:
            settle_reaction_weapon_absorb(db, session, combat, window, enemy, hit)
            narration = '原反击已结束，保留原骰和已付费用。'
        if valid:
            enemies = deepcopy((session.game_state or {}).get('enemies', []))
            target = await settle_enemy_riposte(db, session, combat, attacker, hit, enemies)
            narration = f'{attacker.name} 的反击造成 {hit["damage"]} 点伤害。'
        if f"reaction:{(frame.get('request') or {}).get('pending_reaction_id')}" == context['reaction_key']:
            save_frame(combat, actor_id, None)
        if intact and not closing and not context.get('boss_parent'):
            over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
                enemies=list((session.game_state or {}).get('enemies', [])),
                check_combat_over=CombatService().check_combat_over)
    response.update(action='reaction', actor_id=actor_id, reaction_effect=hit, dice_result=deepcopy(hit),
        target_state=target, narration=narration, reaction_prompt=pending, pending_save=bool(pending),
        pending_damage=bool(pending) and not shield, pending_defense=bool(pending), pending_counterspell=bool(pending),
        combat_over=over, outcome=outcome, combat_revision=combat_revision_after_commit(db, session),
        turn_state=public_move_state(get_turn_state(combat, actor_id)), _turn_state_owner_id=actor_id)
    if context.get('ai_parent'):
        response['ai_turn_resumable'] = not pending and not over and intact
    if intact or closing:
        _remember_hit_choices(session, combat, window, response, frame)
        remember_ai_result(session, combat, context.get('ai_parent'), response)
    return response, CombatUpdate(**response)
