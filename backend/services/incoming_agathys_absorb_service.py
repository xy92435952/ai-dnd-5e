"""Resolve an enemy's defense against a paid weapon hit's fixed cold retaliation."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from models import Character
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint
from services.combat_death_save_service import turn_token
from services.combat_enemy_damage_service import enemy_target_state, finish_enemy_injury_result
from services.combat_temporary_hp_service import apply_armor_of_agathys_retaliation_to_enemy, build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.enemy_shield_counterspell_service import _clear_defense, _enemy


KIND = 'incoming_agathys_absorb'
FLAG = 'enemy_agathys_absorb_counterspell'
_MISMATCH = '原近战攻击或寒甲反伤的回执已经改变，请刷新。'


def supports(combat, pending):
    original = pending.get('ai_weapon_origin') or {}
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    return bool(original and 0 <= index < len(order) and pending.get('pending_reaction_id')
        and original.get('turn_token') == turn_token(combat)
        and str(order[index].get('character_id')) == str(pending['attacker_id']))


def _marker(window):
    root = window.stack[0]
    return {'counterspell_id': window.pending_spell_id, 'fingerprint': combat_command_fingerprint({
        'combat_id': window.combat_id, 'turn_token': window.turn_token, 'caster_id': window.caster_id,
        'snapshot': window.pending_snapshot, 'payment': window.cast_state['payment'],
        'root': {'id': root.id, 'caster_id': root.caster_id, 'side': root.side,
            'spell_name': root.spell_name, 'spell_level': root.spell_level},
    })}


def parent_matches(combat, window):
    if get_turn_state(combat, window.caster_id).get('pending_defense_cast') != _marker(window):
        return False
    if window.cast_state.get('opening') is True:
        return True
    from services.ai_agathys_absorb_parent_service import parent_matches as match_parent
    return match_parent(combat, window)


def require_origin_receipt(session, combat, window):
    from services.ai_agathys_absorb_parent_service import require_origin_receipt as require_parent
    from services.instant_counterspell_service import matches

    if window.cast_state.get('opening') or not matches(session, combat, window):
        raise HTTPException(409, _MISMATCH)
    require_parent(session, combat, window)


async def begin_absorption(db, session, combat, defender, enemy, *, pending, settled, amount, origin):
    from services.enemy_absorb_elements_service import enemy_absorb_payment_choice, pay_enemy_absorb
    from services.instant_counterspell_service import advance, project, prompt, save
    from services.spell_component_service import session_component_others

    others = await session_component_others(db, session)
    choice = enemy_absorb_payment_choice(session, combat, enemy,
        [{'damage_type': 'cold', 'damage': amount, 'magical': True}], component_others=others)
    if choice is None:
        return None
    caster_id = str(enemy['id'])
    state = get_turn_state(combat, caster_id)
    if state.get('pending_defense_cast'):
        raise HTTPException(409, _MISMATCH)
    payment = pay_enemy_absorb(session, combat, enemy, choice, component_others=others)
    original_defender = {**build_character_target_state(defender), 'target_name': defender.name}
    retaliation = {'source': 'armor_of_agathys', 'defender_id': str(defender.id), 'defender_name': defender.name,
        'target_id': caster_id, 'target_name': enemy.get('name', '敌人'), 'damage_type': 'cold', 'damage': None,
        'base_damage': amount, 'target_new_hp': enemy['hp_current'], 'target_state': enemy_target_state(enemy),
        'pending_damage': True}
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=caster_id, pending_spell_id=str(uuid4()),
        pending_snapshot={'defender_id': str(defender.id), 'attack_id': pending['pending_reaction_id'],
            'pending_hit': deepcopy(pending), 'settled': {**deepcopy(settled), 'target_state': original_defender},
            'retaliation': retaliation, 'continuation_origin': deepcopy(origin),
            'was_positioned': caster_id in (combat.entity_positions or {})},
        cast_state={'parent_kind': KIND, 'opening': True, 'actor_name': retaliation['target_name'], 'payment': payment},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=caster_id, side='enemy',
            spell_name='吸收元素', spell_level=payment['slot_level'])])
    state = get_turn_state(combat, caster_id)
    state['pending_defense_cast'] = _marker(window)
    save_turn_state(combat, caster_id, state)
    save(session, window)
    await advance(db, session, combat, window)
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        projected = await project(db, session, combat, actor, prompt(window, actor))
        window.cast_state.pop('opening')
        save(session, window)
        return deepcopy(retaliation), projected
    return await finish_retaliation(db, session, combat, window), None


async def finish_retaliation(db, session, combat, window):
    from services.enemy_absorb_elements_service import apply_enemy_absorb
    from services.instant_counterspell_service import record_resolution, save

    checkpoint, cast = window.pending_snapshot, window.cast_state
    original = checkpoint['retaliation']
    enemy = _enemy(session, window.caster_id)
    if (cast.get('closing_combat') or enemy is None or enemy['hp_current'] <= 0
            or not present_in_scene(enemy, session)
            or (checkpoint['was_positioned'] and window.caster_id not in (combat.entity_positions or {}))):
        window.outcome = 'cancelled'
    save(session, window, remove=True)
    _clear_defense(combat, window)
    record_resolution(db, session, window)

    payment = cast['payment']
    effect = {**payment, 'type': 'absorb_elements', 'caster_id': window.caster_id, 'reaction_spent': True,
        'counterspelled': window.outcome == 'countered', 'cancelled': window.outcome == 'cancelled',
        'counterspell_events': deepcopy(window.events)}
    if window.outcome == 'resolved':
        effect.update(apply_enemy_absorb(session, combat, enemy, payment))
    if window.outcome == 'cancelled':
        result = {**original, 'damage': 0, 'pending_damage': False, 'cancelled': True,
            'cancellation_reason': 'combat_ended' if cast.get('closing_combat') else 'participant_absent'}
    else:
        enemies = list((session.game_state or {}).get('enemies') or [])
        defender = SimpleNamespace(id=original['defender_id'], name=original['defender_name'])
        result = apply_armor_of_agathys_retaliation_to_enemy(defender=defender,
            attacker_enemy=enemy, enemies=enemies, retaliation_damage=original['base_damage'])
        await finish_enemy_injury_result(db, session, enemies, result, combat=combat)
    return {**result, 'enemy_absorption': effect}


async def continue_cast(db, session, combat, window):
    from services.ai_agathys_absorb_parent_service import resume_paid_after_agathys
    from services.combat_incoming_attack_service import finish_incoming_hit
    from services.instant_counterspell_service import project, prompt

    saved = window.pending_snapshot
    settled = deepcopy(saved['settled'])
    current_prompt = None
    if window.reactor_id:
        actor = await db.get(Character, window.reactor_id)
        current_prompt = await project(db, session, combat, actor, prompt(window, actor))
        retaliation = deepcopy(saved['retaliation'])
        settled.update(reaction_prompt=current_prompt, concentration_check=None)
        settled['target_state']['retaliation'] = retaliation
    else:
        retaliation = await finish_retaliation(db, session, combat, window)
        defender = await db.get(Character, saved['defender_id'])
        if (defender and str(defender.session_id) == str(session.id) and present_in_scene(defender, session)
                and not window.cast_state.get('closing_combat')):
            settled = await finish_incoming_hit(db, session, combat, defender, saved['pending_hit'], settled,
                retaliation=retaliation, continuation_origin=saved['continuation_origin'])
            current_prompt = settled['reaction_prompt']
        else:
            settled.update(reaction_prompt=None, concentration_check=None)
            settled['target_state']['retaliation'] = retaliation
    response = await resume_paid_after_agathys(db, session, combat, window, settled=settled, prompt=current_prompt)
    reaction_effect = {**(response.get('reaction_effect') or {}), 'retaliation': retaliation}
    if 'enemy_absorption' in retaliation:
        reaction_effect['absorb_elements'] = retaliation['enemy_absorption']
    response['reaction_effect'] = reaction_effect
    return response, CombatUpdate(**response)
