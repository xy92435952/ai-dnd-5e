"""Lock contact retaliation to the paid Ready hit and its original movement."""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from services.combat_death_save_service import turn_token
from services.combat_turn_state_service import get_turn_state, save_turn_state


async def capture_ready_contact(db, session, caster_id, target_id, spell, attack_roll):
    from services.combat_spell_roll_service import spell_attack_is_ranged
    from services.combat_temporary_hp_service import get_armor_of_agathys_retaliation_damage
    if not (attack_roll or {}).get('hit') or spell_attack_is_ranged(spell) or not target_id:
        return None
    target = await db.get(Character, target_id)
    if target is None or str(target.session_id) != str(session.id):
        return None
    damage = get_armor_of_agathys_retaliation_damage(target)
    return {'event_id': uuid4().hex, 'caster_id': str(caster_id), 'defender_id': str(target_id),
        'damage': damage, 'started': False} if damage > 0 else None


async def advance_ready_contact(db, session, combat, ready, context):
    from services.combat_temporary_hp_service import (
        apply_armor_of_agathys_retaliation_to_character, apply_armor_of_agathys_retaliation_to_enemy,
        build_character_target_state,
    )
    contact = context.get('contact')
    if not contact:
        return None
    caster_id, defender_id = contact['caster_id'], contact['defender_id']
    origin = {'source': 'ready_spell_contact', 'caster_id': caster_id, 'defender_id': defender_id,
        'event_id': contact['event_id'], 'movement_owner_id': str(ready.get('_movement_owner_id') or defender_id)}
    enemies = list((session.game_state or {}).get('enemies') or [])
    enemy = next((item for item in enemies if str(item.get('id')) == caster_id), None)
    caster = None if enemy is not None else await db.get(Character, caster_id)
    if not contact['started']:
        contact['started'] = True
        defender = await db.get(Character, defender_id)
        reflected = None
        if defender is not None and str(defender.session_id) == str(session.id):
            if enemy is not None:
                from services.combat_enemy_damage_service import finish_enemy_injury_result
                reflected = apply_armor_of_agathys_retaliation_to_enemy(defender=defender,
                    attacker_enemy=enemy, enemies=enemies, retaliation_damage=contact['damage'])
                reflected = await finish_enemy_injury_result(db, session, enemies, reflected, combat=combat)
            elif caster is not None and str(caster.session_id) == str(session.id):
                # Releasing Ready already used this caster's reaction. The
                # concentration choice remains available independently of it.
                reflected = await apply_armor_of_agathys_retaliation_to_character(db, defender=defender,
                    attacker_character_id=caster_id, retaliation_damage=contact['damage'], session=session,
                    combat=combat, concentration_continuation=origin, defer_defense=False)
        contact['result'] = deepcopy(reflected)
        if reflected:
            db.add(GameLog(session_id=str(session.id), role='system', log_type='combat',
                content=f"{reflected['defender_name']}的寒甲对{reflected['target_name']}造成{reflected['damage']}点寒冷反伤。",
                dice_result={'type': 'armor_of_agathys', **deepcopy(reflected)}))
    reflected = contact.get('result')
    if reflected:
        if enemy is not None:
            from services.combat_enemy_damage_service import enemy_target_state
            current = enemy_target_state(enemy)
        elif caster is not None and str(caster.session_id) == str(session.id):
            from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
            current = {**build_character_target_state(caster), 'concentration': caster.concentration,
                'spell_slots': dict(caster.spell_slots or {}), 'temporary_hp': get_temporary_hp(caster),
                'wild_shape_hp': get_wild_shape_hp(caster)}
        else:
            current = {}
        reflected['target_state'] = {**(reflected.get('target_state') or {}), **current}
        reflected['target_new_hp'] = current.get('hp_current', reflected['target_new_hp'])
        result = context['completed_ready_result']
        result['target_state']['retaliation'] = deepcopy(reflected)
        result['dice_detail']['retaliation'] = deepcopy(reflected)
        result['actor_state'] = {**(result.get('actor_state') or {}), **deepcopy(reflected['target_state'])}
        for row in result.get('target_results') or []:
            if row.get('target_id') == defender_id:
                row['retaliation'] = deepcopy(reflected)
    pending = get_turn_state(combat, caster_id).get('pending_indomitable') or {}
    saved = pending.get('continuation') or {}
    if all(saved.get(key) == value for key, value in origin.items()):
        from services.combat_hazard_decision_service import public_hazard_choices
        pending.update(damage_applied=True, applied_damage=reflected['damage'])
        state = get_turn_state(combat, caster_id)
        state['pending_indomitable'] = pending
        save_turn_state(combat, caster_id, state)
        return public_hazard_choices(pending)
    return None


def require_ready_contact(combat, character, req, continuation):
    from services.combat_movement_frame_service import movement_frame
    from services.combat_ready_spell_hit_service import FRAME
    frame = deepcopy(get_turn_state(combat, continuation['caster_id']).get(FRAME) or {})
    context = frame.get('context') or {}
    contact = context.get('contact') or {}
    ready = frame.get('ready_action') or {}
    owner = str(ready.get('_movement_owner_id') or continuation.get('defender_id'))
    parent = movement_frame(combat, owner, ready.get('_movement_depth', 0)) or {}
    entries = parent.get('ready_actions') or []
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or frame.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or frame.get('pending_reaction_id') != req.pending_reaction_id
            or continuation.get('caster_id') != str(character.id) or ready.get('actor_id') != str(character.id)
            or frame.get('target_id') != continuation.get('defender_id')
            or any(contact.get(key) != continuation.get(key) for key in ('event_id', 'caster_id', 'defender_id'))
            or not contact.get('started') or not contact.get('result') or not context.get('completed_ready_result')
            or (contact.get('result') or {}).get('target_id') != str(character.id)
            or continuation.get('movement_owner_id') != owner or parent.get('phase') != 'ready'
            or not entries or entries[-1].get('actor_id') != str(character.id)
            or entries[-1].get('target_id') != continuation.get('defender_id')
            or not entries[-1].get('pending_concentration')):
        raise HTTPException(409, '准备法术反伤后的原专注选择已经改变，请刷新。')
    return frame


async def resume_ready_contact(db, *, session, combat, character, req, continuation, save, user_id):
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ray_concentration_service import finish_ray_concentration
    from services.combat_ready_spell_hit_service import continue_ready_spell_choice
    frame = require_ready_contact(combat, character, req, continuation)
    context = frame['context']
    reflected = context['contact']['result']
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    phase = {'application': {'dice_detail': {}, 'target_state': deepcopy(reflected['target_state']),
        'target_new_hp': character.hp_current}}
    await finish_ray_concentration(db, session, combat, character, phase, log, continuation['defender_id'])
    reflected.update(target_state=phase['application']['target_state'], target_new_hp=character.hp_current,
        concentration_check=deepcopy(log.dice_result))
    return await continue_ready_spell_choice(db, session=session, combat=combat, character=character,
        req=req, effect={'concentration_check': deepcopy(log.dice_result)}, frame=frame,
        context=context, caster_id=continuation['caster_id'])
