"""Persist a rolled active attack before a defender reduces its damage."""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import asdict, replace
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_attack_damage_service import AttackDamageResolution
from services.combat_death_save_service import turn_token
from services.combat_command_service import (
    combat_command_fingerprint, combat_receipt, remember_combat_response,
)
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_reaction_command_service import require_reaction_trigger, reaction_command_payload
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_resistance_service import resolve_incoming_damage_details
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_temporary_hp_service import build_character_target_state
from services.state_revision_service import (
    COMBAT_BATCH_KEY, atomic_combat_batch, commit_revisioned, combat_revision_after_commit,
)

FRAME = 'pending_active_damage'
ABSORB_PARENT = 'active_damage_absorb'


async def stage_active_damage(db, *, session, combat, character, pending, resolution, origin):
    if resolution.target_is_enemy:
        from services.enemy_active_weapon_absorb_service import stage_active_weapon_absorb

        return await stage_active_weapon_absorb(db, session=session, combat=combat, attacker=character,
            pending=pending, resolution=resolution, origin=origin)
    target = await db.get(Character, resolution.target_id)
    if not target or str(target.session_id) != str(session.id):
        raise HTTPException(409, '原伤害目标已经变化，请刷新。')
    incoming = capture_incoming_hit(target, attacker_id=character.id, attacker_name=character.name,
        attack_roll=resolution.attack_roll_result, damage=resolution.raw_damage,
        damage_type=resolution.damage_type, damage_components=resolution.damage_components,
        is_ranged=bool(pending.get('is_ranged')))
    incoming.update(active_damage_owner_id=str(character.id), pending_attack_id=pending['pending_attack_id'],
        hit_confirmed=True)
    from services.combat_parry_service import automatic_parry
    automatic = automatic_parry(session, combat, target, incoming)
    if automatic:
        # This two-step attack owns HP settlement, so apply the shared AI
        # defense before continuing the saved roll, within the same transaction.
        settled = resolve_incoming_damage_details(target, incoming,
            damage_prevented=automatic['damage_prevented'], reaction_type='parry')
        note = f"{target.name}招架减免{automatic['damage_prevented']}点原始伤害"
        resolution = replace(resolution, total_damage=settled['damage'],
            damage_before_resistance=settled['raw_damage'], damage_after_resistance=settled['damage'],
            resistance_applied=settled['resistance_applied'], resistance_sources=tuple(settled['resistance_sources']),
            damage_resolution_components=tuple(settled['components']),
            extra_damage_notes=[*resolution.extra_damage_notes, note])
        db.add(GameLog(session_id=session.id, role='system', log_type='combat', content=note,
            dice_result={'type': 'reaction', 'reaction_type': 'parry', 'actor_id': str(target.id),
                'pending_attack_id': pending['pending_attack_id'], **automatic}))
        from api.combat.attack_rolls import finish_attack_damage
        return await finish_attack_damage(db, session=session, combat=combat, player=character,
            pending=pending, damage_resolution=resolution)
    prompt = await offer_incoming_reaction(db, session, combat, target, incoming)
    if not prompt:
        return None
    frame = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'pending_attack_id': pending['pending_attack_id'], 'target_id': str(target.id),
        'pending_reaction_id': incoming['pending_reaction_id'], 'pending': deepcopy(pending),
        'resolution': asdict(resolution), 'origin': deepcopy(origin)}
    state = get_turn_state(combat, character.id)
    state[FRAME] = frame
    state['pending_attack'] = {**deepcopy(pending), 'pending_save': True, 'pending_damage': True}
    save_turn_state(combat, character.id, state)
    narration = f'{character.name}已掷出本次攻击的伤害，等待{target.name}选择伤害减免；尚未扣除HP。'
    response = {'action': 'attack', 'actor_id': str(character.id), 'attacker_name': character.name,
        'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
        'pending_attack_id': pending['pending_attack_id'], 'pending_damage': True, 'pending_save': True,
        'reaction_prompt': prompt, 'narration': narration, 'raw_damage': resolution.raw_damage,
        'damage_components': list(resolution.damage_components), 'damage_dice': resolution.damage_dice_expr,
        'damage_rolls': resolution.damage_rolls, 'damage_roll': resolution.damage_roll_result,
        'critical_damage_rolls': resolution.damage_roll_result.get('critical_rolls', []),
        'target_id': str(target.id), 'target_name': target.name, 'is_crit': resolution.is_crit,
        'turn_state': {key: value for key, value in state.items() if key != FRAME},
        'class_resources': dict(character.class_resources or {}),
        'dice_result': {'type': 'attack_damage_pending', 'damage_rolled': True,
            'raw_damage': resolution.raw_damage, 'damage': resolution.damage_roll_result}}
    remember_combat_response(session, key=origin['key'], combat_id=str(combat.id), actor_id=str(character.id),
        payload=origin['payload'], response=response)
    db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration,
        dice_result=response['dice_result']))
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    await _broadcast_combat(session, combat, CombatUpdate(action='attack_damage_pending', actor_id=str(character.id),
        actor_name=character.name, target_id=str(target.id), target_name=target.name, narration=narration,
        reaction_prompt=prompt, dice_result=response['dice_result'], raw_damage=resolution.raw_damage), db=db)
    return response


def _paid_marker(window):
    return {'counterspell_id': window.pending_spell_id,
        'fingerprint': combat_command_fingerprint({
            'parent': window.pending_snapshot, 'origin': window.cast_state['origin'],
            'payment': window.cast_state['payment'], 'identity': window.pending_spell_id})}


def active_absorb_parent_matches(combat, window):
    saved = window.pending_snapshot
    incoming, frame = saved['incoming'], saved['frame']
    source = get_turn_state(combat, incoming['active_damage_owner_id'])
    defender = get_turn_state(combat, window.caster_id)
    return (source.get(FRAME) == frame
        and (source.get('pending_attack') or {}).get('pending_attack_id') == frame['pending_attack_id']
        and not defender.get('pending_attack_reaction')
        and defender.get('pending_defense_cast') == _paid_marker(window))


async def active_absorb_participants_available(db, session, window):
    from services.combat_attack_absence_service import attack_entities_available

    saved = window.pending_snapshot
    source = await db.get(Character, saved['incoming']['active_damage_owner_id'])
    return (source is not None and str(source.session_id) == str(session.id)
        and await attack_entities_available(db, session, source, saved['frame']['pending']))


def _require_damage_receipt(session, combat, source_id, frame):
    origin = frame['origin']
    receipt = combat_receipt(session, origin['key'])
    if (not receipt or receipt.combat_id != str(combat.id)
            or receipt.actor_character_id != source_id
            or receipt.fingerprint != combat_command_fingerprint(origin['payload'])
            or (receipt.response or {}).get('pending_attack_id') != frame['pending_attack_id']
            or not (receipt.response or {}).get('pending_damage')):
        raise HTTPException(409, '原武器伤害回执已变化，请刷新。')
    return receipt


def require_active_absorb_receipts(session, combat, window):
    from services.instant_counterspell_service import matches

    if not matches(session, combat, window):
        raise HTTPException(409, '原吸收元素与武器伤害状态已变化，请刷新。')
    saved = window.pending_snapshot
    _require_damage_receipt(session, combat, saved['incoming']['active_damage_owner_id'], saved['frame'])
    origin = window.cast_state['origin']
    receipt = combat_receipt(session, origin['receipt_key'])
    if (not receipt or receipt.combat_id != window.combat_id
            or receipt.actor_character_id != window.caster_id
            or receipt.fingerprint != combat_command_fingerprint(origin['payload'])
            or not (receipt.response or {}).get('pending_counterspell')):
        raise HTTPException(409, '原吸收元素的已付回执已变化，请刷新。')


async def _stage_active_absorb(db, session, combat, character, req, incoming, frame):
    from api.combat._shared import _broadcast_combat
    from schemas.instant_counterspell import InstantCounterWindow
    from schemas.long_casting_reaction import LongCounterFrame
    from services.combat_reaction_spell_timing_service import record_reaction_spell
    from services.defense_counterspell_service import pay_defense_spell
    from services.instant_counterspell_service import advance, save

    _require_damage_receipt(session, combat, incoming['active_damage_owner_id'], frame)
    with atomic_combat_batch(db):
        payment = await pay_defense_spell(db, session, character, req, incoming)
        origin = {'receipt_key': f'reaction:{req.pending_reaction_id}',
            'payload': reaction_command_payload(req)}
        window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
            caster_id=str(character.id), pending_spell_id=str(uuid4()),
            pending_snapshot={'incoming': deepcopy(incoming), 'frame': deepcopy(frame)},
            cast_state={'parent_kind': ABSORB_PARENT, 'actor_name': character.name,
                'payment': payment, 'origin': origin},
            stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(character.id), side='party',
                spell_name='吸收元素', spell_level=payment['slot_level'], metamagic=payment.get('metamagic'))])
        state = get_turn_state(combat, character.id)
        record_reaction_spell(combat, character.id, state)
        state.pop('pending_attack_reaction', None)
        state['pending_defense_cast'] = _paid_marker(window)
        save_turn_state(combat, character.id, state)
        save(session, window)
        await advance(db, session, combat, window)
        response, event = await continue_active_absorb(db, session, combat, window)
    await commit_revisioned(db, session, session_changed=True, combat_changed=True)
    await _broadcast_combat(session, None if response.get('combat_over') else combat, event, db=db)
    return response


async def continue_active_absorb(db, session, combat, window):
    from api.combat.schemas import ReactionRequest
    from schemas.ws_events import CombatUpdate
    from services.instant_counterspell_service import matches, project, prompt, record_resolution, save

    context = window.cast_state
    incoming, frame = (window.pending_snapshot[key] for key in ('incoming', 'frame'))
    receipt = _require_damage_receipt(session, combat, incoming['active_damage_owner_id'], frame)
    character = await db.get(Character, window.caster_id)
    if character is None or not matches(session, combat, window):
        raise HTTPException(409, '原吸收元素与武器伤害状态已变化，请刷新。')
    if window.reactor_id:
        reactor = await db.get(Character, window.reactor_id)
        if reactor is None:
            raise HTTPException(409, '原反制角色已不存在，请刷新。')
        current = await project(db, session, combat, reactor, prompt(window, reactor))
        waiting = {**receipt.response, 'pending_save': True, 'pending_damage': True,
            'pending_counterspell': True, 'reaction_prompt': current,
            'narration': f'{character.name}已施放吸收元素，等待反制，原武器伤害尚未扣除。',
            'combat_revision': combat_revision_after_commit(db, session)}
        origin = frame['origin']
        remember_combat_response(session, key=origin['key'], combat_id=window.combat_id,
            actor_id=incoming['active_damage_owner_id'], payload=origin['payload'], response=waiting)
        origin = context['origin']
        response = {**waiting, 'action': 'reaction', 'actor_id': window.caster_id,
            'reaction_type': 'absorb_elements', 'reaction_resolved': False,
            'pending_reaction_id': incoming['pending_reaction_id'], 'turn_state': None,
            'class_resources': None, 'remaining_slots': dict(character.spell_slots or {})}
        remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
            actor_id=window.caster_id, payload=origin['payload'], response=response)
        return response, CombatUpdate(**response)
    save(session, window, remove=True)
    record_resolution(db, session, window)
    state = get_turn_state(combat, character.id)
    state.pop('pending_defense_cast', None)
    save_turn_state(combat, character.id, state)
    return await resolve_active_damage(db, session=session, combat=combat, character=character,
        req=ReactionRequest(**context['origin']['payload']), paid_window=window)


async def resolve_active_damage(db, *, session, combat, character, req, paid_window=None):
    from api.combat.attack_rolls import finish_attack_damage
    from api.deps import assert_character_in_session
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_parry_service import resolve_parry
    from services.combat_reaction_service import (
        apply_absorb_elements_state,
        calculate_uncanny_dodge_prevention, spend_cutting_words_resource, calculate_cutting_words_damage_prevention,
    )
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    state = get_turn_state(combat, character.id)
    if paid_window is None:
        incoming, source_id = require_reaction_trigger(combat, character.id, req, state)
    else:
        incoming = paid_window.pending_snapshot['incoming']
        source_id = incoming['active_damage_owner_id']
    source_state = get_turn_state(combat, source_id)
    frame = deepcopy(source_state.get(FRAME) or {})
    if (frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('target_id') != str(character.id) or req.pending_spell_id
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or frame.get('pending_attack_id') != (source_state.get('pending_attack') or {}).get('pending_attack_id')):
        raise HTTPException(409, '原攻击的伤害选择已变化，请刷新。')
    source = await db.get(Character, source_id)
    if not source:
        raise HTTPException(409, '原攻击者已不存在，请刷新。')
    await assert_character_in_session(source, session, db)
    from services.combat_attack_absence_service import attack_entities_available
    paid_effect = None
    if paid_window is not None:
        payment = paid_window.cast_state['payment']
        paid_effect = {key: value for key, value in payment.items() if key != 'absorption'}
        paid_effect.update(counterspelled=paid_window.outcome == 'countered',
            cancelled=paid_window.outcome == 'cancelled', counterspell_events=deepcopy(paid_window.events))
    if (paid_window is not None and paid_window.cast_state.get('closing_combat')
            or not await attack_entities_available(db, session, source, frame['pending'])):
        from services.combat_active_damage_absence_service import cancel_active_damage
        return await cancel_active_damage(db, session=session, combat=combat, source=source,
            target=character, req=req, frame=frame, paid_effect=paid_effect)
    if paid_window is None:
        _, _, prompt = build_reaction_prompt(character, state, character.id,
            incoming['attacker_name'], source_id, incoming['incoming_damage'],
            SimpleNamespace(attack_roll=incoming['events'][0]), combat=combat, session=session)
        if req.reaction_type != 'decline' and (not can_take_reaction(character) or not prompt or not any(
                option['type'] == req.reaction_type and option.get('metamagic') == getattr(req, 'metamagic', None)
                and option.get('absorb_elements_source') == getattr(req, 'absorb_elements_source', None)
                for option in prompt['options'])):
            raise HTTPException(409, '当前不能使用所选伤害减免，可放弃本次选择。')
        if req.reaction_type not in {'decline', 'parry', 'uncanny_dodge', 'absorb_elements', 'cutting_words_damage'}:
            raise HTTPException(409, '本次命中已确认，只能选择伤害减免。')
        if req.reaction_type == 'absorb_elements':
            return await _stage_active_absorb(db, session, combat, character, req, incoming, frame)
    effect = {}
    dice = None
    batch = nullcontext() if db.sync_session.info.get(COMBAT_BATCH_KEY) else atomic_combat_batch(db)
    with batch:
        if req.reaction_type == 'parry':
            effect = resolve_parry(character, incoming)
            roll = effect['parry']
            dice = {'faces': roll['faces'], 'result': roll['total'], 'rolls': roll['rolls'],
                'count': 1, 'label': '招架优势骰'}
        elif req.reaction_type == 'uncanny_dodge':
            effect = {'damage_halved': True, **calculate_uncanny_dodge_prevention(incoming)}
        elif req.reaction_type == 'absorb_elements':
            effect = paid_effect
            if paid_window.outcome == 'resolved':
                absorbed = payment['absorption']
                effect.update(absorbed, **apply_absorb_elements_state(character,
                    absorbed['damage_type'], payment['slot_level'], combat=combat))
        elif req.reaction_type == 'cutting_words_damage':
            words = spend_cutting_words_resource(character, cutting_words_roll=None)
            effect = {'cutting_words': words,
                **calculate_cutting_words_damage_prevention(incoming, cutting_words_roll=words['roll'])}
            dice = {'faces': int(words['die'].lstrip('d')), 'result': words['roll'], 'rolls': [words['roll']],
                'count': 1, 'label': '切割之语'}
        if req.reaction_type not in {'decline', 'absorb_elements'}:
            state['reaction_used'] = True
        state.pop('pending_attack_reaction', None)
        save_turn_state(combat, character.id, state)
        settled = resolve_incoming_damage_details(character, incoming,
            damage_prevented=effect.get('damage_prevented', 0), reaction_type=req.reaction_type)
        resolution = replace(AttackDamageResolution(**frame['resolution']), total_damage=settled['damage'],
            damage_before_resistance=settled['raw_damage'], damage_after_resistance=settled['damage'],
            resistance_applied=settled['resistance_applied'], resistance_sources=tuple(settled['resistance_sources']),
            damage_resolution_components=tuple(settled['components']))
        source_state = get_turn_state(combat, source_id)
        source_state.pop(FRAME, None)
        source_state['pending_attack'] = frame['pending']
        save_turn_state(combat, source_id, source_state)
        root = await finish_attack_damage(db, session=session, combat=combat, player=source,
            pending=frame['pending'], damage_resolution=resolution)
        from services.combat_active_aftermath_service import track_active_defense, public_state
        track_active_defense(combat, source_id, req)
        label = {'parry': '招架', 'uncanny_dodge': '灵巧闪避', 'absorb_elements': '吸收元素',
            'cutting_words_damage': '切割之语', 'decline': '放弃伤害减免'}[req.reaction_type]
        narration = f'{character.name}选择{label}，本次攻击最终造成{resolution.total_damage}点伤害。'
        effect['incoming_attack'] = {'damage': resolution.total_damage, 'raw_damage': resolution.raw_damage,
            'damage_resolution_components': list(resolution.damage_resolution_components),
            'target_state': deepcopy(root['target_state'])}
        response = {'action': 'reaction', 'actor_id': str(character.id), 'actor_name': character.name,
            'reaction_type': req.reaction_type, 'pending_reaction_id': req.pending_reaction_id,
            'reaction_resolved': True, 'attack_roll_resumed': True, 'pending_save': bool(root.get('pending_save')),
            'pending_concentration': bool(root.get('pending_concentration')),
            'pending_retaliation': bool(root.get('pending_retaliation')),
            'pending_after_damage': bool(root.get('pending_after_damage')),
            'pending_pushing': bool(root.get('pending_pushing')), 'pending_movement': bool(root.get('pending_movement')),
            'maneuver_effect': deepcopy(root.get('maneuver_effect')), 'target_results': deepcopy(root.get('target_results', [])),
            'combat_id': str(combat.id), 'combat_revision': combat_revision_after_commit(db, session),
            'reaction_prompt': root.get('reaction_prompt'), 'reaction_effect': effect, 'dice_roll': dice, 'narration': narration,
            'actor_state': build_character_target_state(character), 'target_state': root['target_state'],
            'class_resources': dict(character.class_resources or {}), 'remaining_slots': dict(character.spell_slots or {}),
            'turn_state': public_state(combat, character.id),
            'combat_over': root['combat_over'], 'outcome': root.get('outcome'),
            'dice_result': {'type': 'reaction', 'reaction_type': req.reaction_type, **effect}}
        from services.combat_banishment_return_attack_service import return_attack_fields
        response.update(return_attack_fields(root))
        remember_combat_response(session, key=f'reaction:{req.pending_reaction_id}', combat_id=str(combat.id),
            actor_id=str(character.id), payload=reaction_command_payload(req), response=response)
        db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration,
            dice_result=response['dice_result']))
    event = CombatUpdate(action='attack', actor_id=str(source.id), actor_name=source.name,
            reaction_type=req.reaction_type, narration=f'{narration} {root["narration"]}', reaction_effect=effect,
            target_id=str(character.id), target_name=character.name, target_state=root['target_state'],
            actor_state=build_character_target_state(source), total_damage=root['total_damage'],
            target_new_hp=root['target_new_hp'],
            attack_result={**resolution.attack_roll_result,
                'target_conditions': list(frame['pending'].get('target_conditions') or [])},
            damage=root['damage_total'], damage_type=root['damage_type'],
            damage_before_resistance=root['damage_before_resistance'],
            damage_after_resistance=root['damage_after_resistance'],
            resistance_applied=root['resistance_applied'], resistance_sources=root['resistance_sources'],
            crit_extra=root['crit_extra'], sneak_attack=root['sneak_attack'],
            sneak_attack_damage=root['sneak_attack_damage'], extra_damage_notes=root['extra_damage_notes'],
            maneuver_damage=root['maneuver_damage'], defender_interception=root['defender_interception'],
            weapon_resource=frame['pending'].get('weapon_resource'),
            concentration_check=root['concentration_check'],
            reaction_prompt=root.get('reaction_prompt'), pending_save=bool(root.get('pending_save')),
            pending_concentration=bool(root.get('pending_concentration')), pending_retaliation=bool(root.get('pending_retaliation')),
            pending_after_damage=bool(root.get('pending_after_damage')),
            pending_pushing=bool(root.get('pending_pushing')), pending_movement=bool(root.get('pending_movement')),
            raw_damage=root['raw_damage'], damage_roll=root['damage_roll'],
            damage_components=root['damage_components'], damage_resolution_components=root['damage_resolution_components'],
            maneuver_effect=root.get('maneuver_effect'), sweeping_attack=root.get('sweeping_attack'),
            target_results=root.get('target_results'),
            dice_result={**response['dice_result'], 'damage_resolution_components': root['damage_resolution_components']},
            combat_over=root['combat_over'], outcome=root.get('outcome'))
    if paid_window is not None:
        response['_turn_state_owner_id'] = str(character.id)
        return response, event
    await commit_revisioned(db, session, session_changed=bool(root['combat_over']), combat_changed=True)
    await _broadcast_combat(session, None if root['combat_over'] else combat, event, db=db)
    return response
