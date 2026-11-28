"""Preserve a commanded attack while its target casts a defense spell."""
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
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_absorb_elements_service import (
    enemy_absorb_payment_choice, pay_enemy_absorb, reaction_weapon_absorb_effect, settle_reaction_weapon_absorb,
)
from services.enemy_shield_counterspell_service import _enemy, participants
from services.state_revision_service import mark_session_revision_changed

KIND = 'enemy_commanders_weapon_absorb'
SHIELD_KIND = 'enemy_commanders_weapon_shield'
KINDS = frozenset({KIND, SHIELD_KIND})
STALE = '原指挥攻击或敌方防御回执已改变，请刷新。'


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
    shield = context['parent_kind'] == SHIELD_KIND
    if (any(effect.get(key) != hit.get(key)
            for key in ('target_id', 'attack', 'raw_damage', 'damage_components', 'damage_roll', 'maneuver_damage'))
            or (shield and (response.get('pending_damage') or effect.get('damage') is not None
                or not get_turn_state(combat, context['attacker_id']).get('reaction_used')))
            or (not shield and not effect.get('awaiting_damage')) or not response.get('pending_counterspell')
            or current.get('instant_spell_id') != window.pending_spell_id
            or current.get('pending_reaction_id') != window.reaction_id
            or not get_turn_state(combat, window.caster_id).get('reaction_used')
            or (enemy is not None and (enemy.get('spell_slots') or {}).get(context['payment']['slot_used'])
                != context['slot_remaining'])):
        raise HTTPException(409, STALE)
    if frame.get('maneuver_origin'):
        declaration = _receipt(session, window, frame['maneuver_origin'], context['parent_id'])
        declared_window = declaration.get('reaction_prompt') or {}
        if shield and (not declaration.get('pending_counterspell')
                or declared_window.get('pending_reaction_id') != window.reaction_id
                or declared_window.get('instant_spell_id') != window.pending_spell_id):
            raise HTTPException(409, STALE)
    for choice in window.choices:
        _receipt(session, window, {'key': f"reaction:{choice['event_id']}", 'payload': choice['payload']}, choice['actor_id'])
    return response


async def _prompt(db, session, combat, window):
    from models import Character
    from services.instant_counterspell_service import project, prompt

    reactor = await db.get(Character, window.reactor_id)
    if reactor is None:
        raise HTTPException(409, STALE)
    return await project(db, session, combat, reactor, prompt(window, reactor))


async def _stage_defense(db, session, combat, attacker, frame, req, hit, enemy, *, kind, pay):
    from services.combat_commanders_service import FRAME
    from services.commanders_defense_counterspell_service import identity
    from services.instant_counterspell_service import advance, save

    shield = kind == SHIELD_KIND
    target_id, source_id = str(enemy['id']), frame['source_id']
    if get_turn_state(combat, target_id).get('pending_defense_cast'):
        raise HTTPException(409, STALE)
    source = get_turn_state(combat, source_id)
    mark_session_revision_changed(session)
    payment = pay()
    spell_id = str(uuid4())
    frame.update(phase='enemy_shield' if shield else 'enemy_absorb', target_id=target_id, target_is_enemy=True,
        reaction_key=f'reaction:{req.pending_reaction_id}', reaction_payload=reaction_command_payload(req))
    frame['enemy_shield_id' if shield else 'enemy_absorb_id'] = spell_id
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=target_id, pending_spell_id=spell_id, pending_snapshot=jsonable_encoder(hit),
        cast_state=jsonable_encoder({
            'parent_kind': kind, 'parent_id': source_id, 'parent_frame': identity(frame),
            'ai_attack': source.get('ai_attack_continuation'), 'attacker_id': str(attacker.id),
            'actor_name': enemy.get('name', '敌人'), 'request': req.model_dump(), 'payment': payment,
            'slot_remaining': enemy['spell_slots'][payment['slot_used']]}),
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=target_id, side='enemy',
            spell_name='护盾术' if shield else '吸收元素', spell_level=payment['slot_level'])])
    source[FRAME] = frame
    save_turn_state(combat, source_id, source)
    defender = get_turn_state(combat, target_id)
    defender['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, target_id, defender)
    save(session, window)
    await advance(db, session, combat, window)
    return window


async def stage_enemy_absorb(db, session, combat, attacker, frame, req, hit, enemy):
    from services.spell_component_service import session_component_others

    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy, hit['damage_components'], component_others=others)
    if choice is None:
        return None
    window = await _stage_defense(db, session, combat, attacker, frame, req, hit, enemy, kind=KIND,
        pay=lambda: pay_enemy_absorb(session, combat, enemy, choice, component_others=others))
    if window.reactor_id:
        hit.update(damage=None, awaiting_damage=True, enemy_absorption=reaction_weapon_absorb_effect(window))
        return await _prompt(db, session, combat, window)
    settle_reaction_weapon_absorb(db, session, combat, window, _enemy(session, window.caster_id), hit)
    frame['phase'] = 'effects'
    return None


def _shield_effect(window):
    from services.enemy_shield_counterspell_service import _effect

    return {**_effect(window, outcome=window.outcome), 'source': SHIELD_KIND}


def _settle_shield(db, session, combat, window, enemy, roll):
    from services.enemy_shield_counterspell_service import _settle

    effect, narration = _settle(db, session, combat, window, {'attack_roll': roll}, enemy, outcome=window.outcome)
    effect['source'] = SHIELD_KIND
    if effect['cancelled']:
        roll.update(hit=False, is_crit=False, forced_crit=None)
    roll['defender_reaction'] = deepcopy(effect)
    return narration


class CommandedShieldPending(Exception):
    def __init__(self, effect, prompt, target_state, narration):
        super().__init__(narration)
        self.effect, self.prompt, self.target_state = effect, prompt, target_state


async def confirm_commanded_hit(db, session, combat, attacker, frame, req, context, roll):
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
    frame['shield_attack_context'] = jsonable_encoder(context)
    snapshot = {'type': 'reaction', 'reaction_type': req.reaction_type, 'source_id': frame['source_id'],
        'target_id': context['target_id'], 'attack': deepcopy(roll), 'damage': None}
    window = await _stage_defense(db, session, combat, attacker, frame, req, snapshot, enemy, kind=SHIELD_KIND,
        pay=lambda: pay_enemy_shield(session, combat, enemy, choice, component_others=others))
    if window.reactor_id:
        effect = {**snapshot, 'enemy_shield': _shield_effect(window)}
        raise CommandedShieldPending(effect, await _prompt(db, session, combat, window), enemy_target_state(enemy),
            f'{enemy["name"]}施放护盾术，原指挥攻击等待反制。')
    _settle_shield(db, session, combat, window, _enemy(session, window.caster_id), roll)
    frame.pop('shield_attack_context')
    frame['phase'] = 'effects'


async def continue_cast(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from services.combat_commanders_service import (
        finish_commanders_reaction, record_commanded_attack, resolve_commanders_attack, settle_commanded_enemy_hit,
    )
    from services.instant_counterspell_service import matches

    context = window.cast_state
    shield = context['parent_kind'] == SHIELD_KIND
    attacker, enemy, present = await participants(db, session, window)
    closing = context.get('closing_combat') or not session.combat_active
    if not matches(session, combat, window) or closing or attacker is None or str(attacker.session_id) != str(session.id):
        window.outcome = 'cancelled'
        hit = deepcopy(window.pending_snapshot)
        if shield:
            _settle_shield(db, session, combat, window, enemy, hit['attack'])
            hit.update(damage=0, cancelled=True, enemy_shield=hit['attack']['defender_reaction'])
        else:
            settle_reaction_weapon_absorb(db, session, combat, window, enemy, hit)
        result = {'actor_id': context['attacker_id'], 'reaction_effect': hit, 'combat_over': bool(closing),
            'pending_counterspell': False, 'pending_damage': False, 'pending_defense': False,
            'narration': '原指挥攻击已结束，保留已付费用。'}
        return result, CombatUpdate(**result)

    original = ReactionRequest(**context['request'])

    async def resume(_session_id, _req, _db, _user_id):
        frame = deepcopy(_frame(combat, window))
        if window.reactor_id:
            from services.combat_enemy_damage_service import enemy_target_state
            receipt = combat_receipt(session, frame['reaction_key'])
            result = deepcopy(receipt.response)
            result['reaction_prompt'] = await _prompt(db, session, combat, window)
            if shield:
                result['reaction_effect']['enemy_shield'] = _shield_effect(window)
            else:
                result['reaction_effect']['enemy_absorption'] = reaction_weapon_absorb_effect(window)
            result['target_state'] = enemy_target_state(enemy) if enemy is not None else None
            from services.combat_command_service import remember_combat_response
            remember_combat_response(session, key=frame['reaction_key'], combat_id=window.combat_id,
                actor_id=context['attacker_id'], payload=frame['reaction_payload'], response=result)
            return result
        hit = deepcopy(window.pending_snapshot)
        if not present:
            window.outcome = 'cancelled'
        if shield:
            narration = _settle_shield(db, session, combat, window, enemy, hit['attack'])
            if present:
                frame.update(phase='enemy_shield_resolved', shield_attack_roll=hit['attack'])
                receipts = frame.setdefault('receipts', [])
                receipts.extend({'key': f"reaction:{choice['event_id']}", 'actor_id': choice['actor_id'],
                    'payload': choice['payload']} for choice in window.choices)
                return await resolve_commanders_attack(db, session=session, combat=combat, character=attacker,
                    req=original, continuation=frame)
            hit.update(damage=0, cancelled=True, cancellation_reason='participant_absent',
                enemy_shield=hit['attack']['defender_reaction'])
            return record_commanded_attack(db, session, combat, attacker, frame, original, hit, None, None,
                narration, record_log=False)
        settle_reaction_weapon_absorb(db, session, combat, window, enemy, hit)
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
