"""Persist a rolled active attack before a defender reduces its damage."""
from copy import deepcopy
from dataclasses import asdict, replace
from types import SimpleNamespace

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_attack_damage_service import AttackDamageResolution
from services.combat_death_save_service import turn_token
from services.combat_command_service import remember_combat_response
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction
from services.combat_reaction_command_service import require_reaction_trigger, reaction_command_payload
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_resistance_service import resolve_incoming_damage_details
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_temporary_hp_service import build_character_target_state
from services.state_revision_service import atomic_combat_batch, commit_revisioned, combat_revision_after_commit

FRAME = 'pending_active_damage'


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


async def resolve_active_damage(db, *, session, combat, character, req):
    from api.combat.attack_rolls import finish_attack_damage
    from api.deps import assert_character_in_session
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_parry_service import resolve_parry
    from services.combat_reaction_service import (
        apply_absorb_elements_state, calculate_absorb_elements_prevention,
        calculate_uncanny_dodge_prevention, spend_cutting_words_resource, calculate_cutting_words_damage_prevention,
    )
    from api.combat._shared import _broadcast_combat
    from schemas.ws_events import CombatUpdate
    state = get_turn_state(combat, character.id)
    incoming, source_id = require_reaction_trigger(combat, character.id, req, state)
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
    if not await attack_entities_available(db, session, source, frame['pending']):
        from services.combat_active_damage_absence_service import cancel_active_damage
        return await cancel_active_damage(db, session=session, combat=combat, source=source,
            target=character, req=req, frame=frame)
    _, _, prompt = build_reaction_prompt(character, state, character.id,
        incoming['attacker_name'], source_id, incoming['incoming_damage'], SimpleNamespace(attack_roll=incoming['events'][0]),
        combat=combat, session=session)
    if req.reaction_type != 'decline' and (not can_take_reaction(character) or not prompt or not any(
            option['type'] == req.reaction_type and option.get('metamagic') == getattr(req, 'metamagic', None)
            and option.get('absorb_elements_source') == getattr(req, 'absorb_elements_source', None)
            for option in prompt['options'])):
        raise HTTPException(409, '当前不能使用所选伤害减免，可放弃本次选择。')
    if req.reaction_type not in {'decline', 'parry', 'uncanny_dodge', 'absorb_elements', 'cutting_words_damage'}:
        raise HTTPException(409, '本次命中已确认，只能选择伤害减免。')
    effect = {}
    dice = None
    with atomic_combat_batch(db):
        if req.reaction_type == 'parry':
            effect = resolve_parry(character, incoming)
            roll = effect['parry']
            dice = {'faces': roll['faces'], 'result': roll['total'], 'rolls': roll['rolls'],
                'count': 1, 'label': '招架优势骰'}
        elif req.reaction_type == 'uncanny_dodge':
            effect = {'damage_halved': True, **calculate_uncanny_dodge_prevention(incoming)}
        elif req.reaction_type == 'absorb_elements':
            from services.combat_reaction_component_service import pay_absorb_elements
            from services.spell_component_service import session_component_others
            absorbed = calculate_absorb_elements_prevention(incoming, character)
            payment = pay_absorb_elements(character, slot_level=req.spell_slot_level,
                absorb_elements_source=getattr(req, 'absorb_elements_source', None),
                metamagic=getattr(req, 'metamagic', None), session=session,
                component_others=await session_component_others(db, session))
            effect = {**absorbed, **payment, **apply_absorb_elements_state(character,
                absorbed['damage_type'], payment['slot_level'], combat=combat)}
        elif req.reaction_type == 'cutting_words_damage':
            words = spend_cutting_words_resource(character, cutting_words_roll=None)
            effect = {'cutting_words': words,
                **calculate_cutting_words_damage_prevention(incoming, cutting_words_roll=words['roll'])}
            dice = {'faces': int(words['die'].lstrip('d')), 'result': words['roll'], 'rolls': [words['roll']],
                'count': 1, 'label': '切割之语'}
        if req.reaction_type == 'absorb_elements':
            from services.combat_reaction_spell_timing_service import record_reaction_spell
            record_reaction_spell(combat, character.id, state)
        elif req.reaction_type != 'decline':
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
    await commit_revisioned(db, session, session_changed=bool(root['combat_over']), combat_changed=True)
    await _broadcast_combat(session, None if root['combat_over'] else combat,
        CombatUpdate(action='attack', actor_id=str(source.id), actor_name=source.name,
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
            combat_over=root['combat_over'], outcome=root.get('outcome')), db=db)
    return response
