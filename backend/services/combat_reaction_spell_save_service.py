"""A character's saved Hellish Rebuke defense, including player-owned save choices."""
from copy import deepcopy
from uuid import uuid4

from services.combat_reaction_spell_timing_service import record_reaction_spell
from fastapi import HTTPException

from models import Character, GameLog
from services.bardic_inspiration_service import (
    get_bardic_inspiration_die, spend_bardic_inspiration, apply_bardic_inspiration_to_saving_throw,
)
from services.character_control_service import is_ai_controlled
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_evasion_service import resolve_save_damage
from services.combat_incoming_attack_service import capture_incoming_hit, settle_incoming_hit
from services.combat_reaction_command_service import reaction_command_payload
from services.combat_spell_effect_service import roll_spell_save
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.dnd_rules import get_effective_derived, roll_dice
from services.indomitable_service import build_indomitable_prompt, can_reroll_save
from services.state_revision_service import commit_revisioned

PENDING_REACTION_SAVE = 'pending_reaction_save'


def _store(combat, character, key, prompt):
    state = get_turn_state(combat, character.id)
    state[key] = prompt
    save_turn_state(combat, character.id, state)


async def start_character_rebuke(db, *, session, combat, caster, target, req, pending, command_payload):
    """Caller has validated the original trigger, visibility and spell resources."""
    from services.movement_rebuke_counterspell_service import supports as supports_movement
    from services.ray_rebuke_counterspell_service import supports as supports_ray
    from services.rebuke_counterspell_service import supports_incoming
    from services.maneuver_rebuke_counterspell_service import supports as supports_maneuver
    if (pending.get('active_after_damage_owner_id') or supports_movement(pending, combat)
            or supports_ray(pending, combat) or supports_incoming(pending, combat) or supports_maneuver(pending, combat)):
        from services.rebuke_counterspell_service import stage
        return await stage(db, session, combat, caster, target, req, pending, command_payload)
    from services.hellish_rebuke_service import pay_rebuke, rebuke_save_dc
    payment = pay_rebuke(caster, req.spell_slot_level, source=req.rebuke_source,
        metamagic=getattr(req, 'metamagic', None), session=session)
    state = get_turn_state(combat, caster.id)
    record_reaction_spell(combat, caster.id, state)
    state.pop('pending_attack_reaction', None)
    save_turn_state(combat, caster.id, state)
    return await resolve_paid_character_rebuke(db, session=session, combat=combat, caster=caster,
        target=target, req=req, pending=pending, command_payload=command_payload, payment=payment,
        spell_save_dc=rebuke_save_dc(caster, payment))


async def resolve_paid_character_rebuke(db, *, session, combat, caster, target, req, pending, command_payload,
        spell_save_dc=None, payment=None):
    """Resolve an already-paid cast after its interruption window has closed."""
    payment = payment or {'slot_used': '1st', 'slot_level': 1}
    event = {'kind': 'reaction_spell_save', 'turn_token': turn_token(combat), 'payment': deepcopy(payment),
        'caster_id': str(caster.id), 'target_id': str(target.id),
        'key': f'reaction:{req.pending_reaction_id}', 'payload': deepcopy(command_payload),
        'pending_reaction_id': req.pending_reaction_id, 'damage_roll': roll_dice(f"{payment['slot_level'] + 1}d10"),
        'dc': int(spell_save_dc if spell_save_dc is not None else get_effective_derived(caster).get('spell_save_dc') or 13),
        'movement_owner_id': pending.get('movement_owner_id')}
    for key in ('active_after_damage_owner_id', 'pending_attack_id', 'ray_after_origin',
            'active_miss_owner_id', 'riposte_origin', 'commanders_origin'):
        if key in pending:
            event[key] = pending[key]
    save = await roll_spell_save(db, [], target.id, save_ability='dex', spell_save_dc=event['dc'],
        caster_id=caster.id, combat=combat, session=session)
    event['save'] = save
    if not is_ai_controlled(session, target) and not save.get('auto_fail') and get_bardic_inspiration_die(target):
        prompt = {'pending_reaction_id': f'reaction_save_{uuid4().hex}', 'combat_id': str(combat.id),
            'trigger': 'reaction_saving_throw', 'can_react': True, 'resolution_stage': 'before_save_result',
            'reactor_character_id': str(target.id), 'reactor_name': target.name, 'target_id': str(target.id),
            'context': f'地狱斥责敏捷豁免：d20={save["d20"]}，当前总值{save["total"]}。公布成败前可使用吟游激励，不消耗反应。',
            'options': [{'type': 'bardic_reaction_save', 'label': '使用吟游激励', 'character_id': str(target.id),
                'cost': f'消耗已有的1枚{get_bardic_inspiration_die(target)}激励骰；不消耗动作或反应'}],
            'continuation': deepcopy(event)}
        _store(combat, target, PENDING_REACTION_SAVE, prompt)
        response = await _caster_response(db, session, combat, event, prompt=prompt)
    else:
        response = await _after_save(db, session, combat, target, event)
    return await _commit_response(db, session, combat, caster, response)


async def resolve_reaction_save_choice(db, *, session, combat, character, req):
    state = get_turn_state(combat, character.id)
    pending = state.get(PENDING_REACTION_SAVE) or {}
    event = pending.get('continuation') or {}
    if (not pending or pending.get('pending_reaction_id') != req.pending_reaction_id
            or str(combat.id) != req.combat_id or event.get('turn_token') != turn_token(combat)
            or event.get('target_id') != str(character.id)
            or req.reaction_type not in {'bardic_reaction_save', 'decline'}
            or req.pending_spell_id
            or (req.target_id is not None and str(req.target_id) != str(character.id))):
        raise HTTPException(409, '反应法术豁免选择已经改变，请刷新战斗。')
    from services.combat_rebuke_absence_service import cancel_absent_rebuke_save
    cancelled = await cancel_absent_rebuke_save(db, session=session, combat=combat,
        character=character, req=req, pending=pending, key=PENDING_REACTION_SAVE)
    if cancelled is not None:
        return cancelled
    event = deepcopy(event)
    if req.reaction_type == 'bardic_reaction_save':
        die = get_bardic_inspiration_die(character)
        if not die:
            raise HTTPException(409, '吟游激励已不可用，请选择普通豁免。')
        bardic = spend_bardic_inspiration(character, bardic_roll=roll_dice(f'1{die}')['total'], context='spell_save')
        event['save'] = apply_bardic_inspiration_to_saving_throw(event['save'], bardic_inspiration=bardic, dc=event['dc'])
    state.pop(PENDING_REACTION_SAVE)
    save_turn_state(combat, character.id, state)
    response = await _after_save(db, session, combat, character, event)
    return await _finish_choice(db, session, combat, character, req, event, response)


async def resume_reaction_spell_save(db, *, session, combat, character, req, continuation, save):
    if (continuation.get('target_id') != str(character.id) or req.pending_spell_id
            or req.target_id not in {None, str(character.id)}):
        raise HTTPException(409, '反应法术豁免不属于当前角色。')
    event = {**deepcopy(continuation), 'save': deepcopy(save)}
    response = await _apply_damage(db, session, combat, character, event)
    return await _finish_choice(db, session, combat, character, req, event, response)


async def _after_save(db, session, combat, target, event):
    if not is_ai_controlled(session, target) and can_reroll_save(target, event['save']):
        prompt = build_indomitable_prompt(target, combat, event['save'], context='地狱斥责敏捷豁免',
            continuation=deepcopy(event))
        _store(combat, target, 'pending_indomitable', prompt)
        return await _caster_response(db, session, combat, event, prompt=prompt)
    return await _apply_damage(db, session, combat, target, event)


async def _apply_damage(db, session, combat, target, event):
    caster = await db.get(Character, event['caster_id'])
    if caster is None or str(caster.session_id) != str(session.id):
        raise HTTPException(409, '反应法术施法者已不属于当前战役。')
    reduction = resolve_save_damage(event['damage_roll']['total'], save_result=event['save'],
        save_ability='dex', half_on_save=True, target=target)
    hit = capture_incoming_hit(target, attacker_id=caster.id, attacker_name=caster.name,
        attack_roll={'hit': True}, damage=reduction['damage'], damage_type='fire', is_ranged=True)
    hit.update(is_attack=False, damage_source='hellish_rebuke', movement_owner_id=event.get('movement_owner_id'))
    event = {**event, 'save_damage': reduction}
    if event.get('ray_after_origin'):
        from services.combat_incoming_attack_service import offer_incoming_reaction
        hit.update(ray_after_origin=deepcopy(event['ray_after_origin']), damage_rolled=True,
            ray_rebuke_event=deepcopy(event))
        prompt = await offer_incoming_reaction(db, session, combat, target, hit)
        if prompt:
            return await _caster_response(db, session, combat, {**event, 'awaiting_damage': True}, prompt=prompt)
    if event.get('active_after_damage_owner_id'):
        from services.combat_incoming_attack_service import offer_incoming_reaction
        hit.update(active_after_damage_owner_id=event['active_after_damage_owner_id'],
            pending_attack_id=event['pending_attack_id'], damage_rolled=True, active_rebuke_event=deepcopy(event))
        prompt = await offer_incoming_reaction(db, session, combat, target, hit)
        if prompt:
            return await _caster_response(db, session, combat, {**event, 'awaiting_damage': True}, prompt=prompt)
    # A source that already spent its reaction still owns its saving throws.
    settled = await settle_incoming_hit(db, session, combat, target, hit)
    return await finish_rebuke_damage(db, session, combat, target, event, settled)


async def finish_rebuke_damage(db, session, combat, target, event, settled):
    event = {**event, 'awaiting_damage': False,
        'settled': {key: deepcopy(value) for key, value in settled.items() if key != 'reaction_prompt'}}
    if settled.get('cancelled'):
        event['cancelled'] = True
    concentration = get_turn_state(combat, target.id).get('pending_indomitable')
    if concentration and concentration['continuation']['kind'] == 'concentration':
        concentration = deepcopy(concentration)
        concentration['continuation']['pending_hit']['reaction_spell_origin'] = deepcopy(event)
        _store(combat, target, 'pending_indomitable', concentration)
        settled['reaction_prompt'] = concentration
    response = await _caster_response(db, session, combat, event, prompt=settled['reaction_prompt'])
    from services.combat_rebuke_absence_service import refresh_rebuke_save_receipts
    refresh_rebuke_save_receipts(session, combat, target, event, response)
    db.add(GameLog(session_id=session.id, role='player', content=response['narration'], log_type='combat',
        dice_result=response['reaction_effect']))
    return response


async def refresh_rebuke_after_concentration(db, session, combat, event, check, prompt):
    event = deepcopy(event)
    event['settled']['concentration_check'] = deepcopy(check)
    response = await _caster_response(db, session, combat, event, prompt=prompt)
    from services.combat_rebuke_absence_service import refresh_rebuke_save_receipts
    target = await db.get(Character, event['target_id'])
    refresh_rebuke_save_receipts(session, combat, target, event, response)
    return response


async def _caster_response(db, session, combat, event, *, prompt=None):
    caster, target = await db.get(Character, event['caster_id']), await db.get(Character, event['target_id'])
    if any(actor is None or str(actor.session_id) != str(session.id) for actor in (caster, target)):
        raise HTTPException(409, '反应法术参与角色已不属于当前战役。')
    settled = event.get('settled')
    payment = event.get('payment') or {'slot_used': '1st', 'slot_level': 1}
    count = payment['slot_level'] + 1
    effect = {'type': 'reaction', 'reaction_type': 'hellish_rebuke',
        **payment,
        'damage_roll': event['damage_roll'], 'rolled_damage': event['damage_roll']['total'],
        'damage_dealt': settled['damage'] if settled else 0, 'damage_type': 'fire',
        'awaiting_save': settled is None and not event.get('awaiting_damage'),
        'awaiting_damage': bool(event.get('awaiting_damage')), 'save': event['save'], 'target': target.name,
        'target_id': str(target.id), 'save_success': event['save']['success']}
    if settled and not event.get('cancelled'):
        effect.update(concentration_check=settled.get('concentration_check'),
            damage_before_resistance=event['save_damage']['damage'], **event['save_damage'])
    narration = (f'{caster.name} 使用地狱斥责，等待 {target.name} 选择伤害减免。' if event.get('awaiting_damage') else
        f'{caster.name} 使用地狱斥责，等待 {target.name} 完成豁免选择。' if not settled else
        f'{caster.name} 使用地狱斥责，对 {target.name} 造成 {settled["damage"]} 点火焰伤害。')
    if event.get('cancelled'):
        effect.update(cancelled=True, cancellation_reason='participant_absent')
        narration = '地狱斥责的参与者已离场，结束未结算的伤害。保留原骰点和已付反应、法术位，不消耗吟游激励或不屈。'
    response = {'action': 'reaction', 'actor_id': str(caster.id), 'combat_id': str(combat.id),
        'reaction_type': 'hellish_rebuke', 'pending_reaction_id': event['pending_reaction_id'],
        'reaction_resolved': True, 'pending_save': bool(prompt), 'reaction_prompt': prompt,
        'turn_state': get_turn_state(combat, caster.id), 'actor_state': build_character_target_state(caster),
        'target_state': build_character_target_state(target), 'remaining_slots': dict(caster.spell_slots or {}),
        'reaction_effect': effect, 'dice_result': effect, 'narration': narration, 'combat_over': False,
        'dice_roll': {'faces': 10, 'result': event['damage_roll']['total'], 'rolls': event['damage_roll']['rolls'],
            'count': count, 'label': f'地狱斥责 {count}d10'}}
    if event.get('cancelled'):
        response['dice_roll'] = None
    remember_combat_response(session, key=event['key'], combat_id=str(combat.id), actor_id=str(caster.id),
        payload=event['payload'], response=response)
    return response


async def _finish_choice(db, session, combat, character, req, event, response):
    response = {**response, 'actor_id': str(character.id), 'reaction_type': req.reaction_type,
        'pending_reaction_id': req.pending_reaction_id, 'actor_state': build_character_target_state(character),
        'turn_state': get_turn_state(combat, character.id), 'remaining_slots': dict(character.spell_slots or {}),
        'class_resources': dict(character.class_resources or {})}
    response['dice_roll'] = None
    if req.reaction_type == 'indomitable' and not event.get('cancelled'):
        reroll = event['save']['indomitable']
        response['dice_roll'] = {'faces': 20, 'result': reroll.get('rolled_result', event['save']['d20']),
            'rolls': reroll['rolls'], 'count': len(reroll['rolls']), 'label': '不屈：地狱斥责豁免'}
    remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
        actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
    return await _commit_response(db, session, combat, character, response)


async def _commit_response(db, session, combat, character, response):
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(session, combat, CombatUpdate(action='reaction', actor_id=str(character.id),
        actor_name=character.name, reaction_type=response['reaction_type'], narration=response['narration'],
        reaction_prompt=response.get('reaction_prompt'), reaction_effect=response['reaction_effect'],
        target_state=response['target_state']), db=db)
    return response
