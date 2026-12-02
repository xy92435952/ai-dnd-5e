"""Counter paid defensive spells while one incoming weapon hit waits.

Movement hits delegate to their saved-parent adapter. Spell-hit, retaliation
and boss commands retain separate continuation and receipt ownership.
"""
from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import Character, GameLog
from schemas.instant_counterspell import InstantCounterWindow
from schemas.long_casting_reaction import LongCounterFrame
from schemas.ws_events import CombatUpdate
from services.combat_command_service import remember_combat_response
from services.combat_death_save_service import turn_token
from services.combat_incoming_attack_service import settle_incoming_hit
from services.combat_move_continuation_service import public_move_state
from services.combat_reaction_service import (
    apply_paid_shield, apply_absorb_elements_state, calculate_shield_prevention,
    require_absorb_elements_damage, pay_shield_spell,
)
from services.combat_reaction_spell_timing_service import record_reaction_spell
from services.combat_temporary_hp_service import build_character_target_state
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.instant_counterspell_service import advance, matches, project, prompt, record_resolution, save


def supports(incoming, combat):
    if (incoming.get('trigger') != 'incoming_attack' or incoming.get('resolution_stage') != 'before_damage'
            or incoming.get('damage_basis') != 'raw_v1' or len(incoming.get('events', [])) != 1):
        return False
    if incoming.get('movement_owner_id'):
        from services.movement_defense_counterspell_service import supports as movement_supports
        return movement_supports(incoming, combat)
    from services.legendary_defense_counterspell_service import supports as legendary_supports
    if legendary_supports(incoming, combat):
        return True
    from services.commanders_defense_counterspell_service import supports as commanders_supports
    if commanders_supports(incoming, combat):
        return True
    from services.riposte_defense_counterspell_service import supports as riposte_supports
    if riposte_supports(incoming, combat):
        return True
    # Ordinary enemy weapon hits can carry the caster's already-rolled rider.
    # settle_incoming_hit owns its consumption after the defensive cast ends.
    deferred = incoming.get('deferred_hit_effects')
    if 'deferred_hit_effects' in incoming and (
            incoming.get('ai_weapon_origin') != {'turn_token': turn_token(combat)}
            or not isinstance(deferred, dict) or deferred.keys() != {'absorb_elements'}):
        return False
    # Fail closed for contextual attacks: their parent owns additional state.
    if any(key.endswith('_owner_id') or key.startswith(('movement_', 'active_', 'ready_'))
            or key in {'damage_source', 'continuation'} for key in incoming):
        return False
    return not any(state.get(key) for state in (combat.turn_states or {}).values()
        for key in ('pending_legendary_resolution', 'pending_riposte_resolution', 'pending_commanders_resolution'))


async def pay_defense_spell(db, session, caster, req, incoming):
    """Pay a validated new defensive cast; its effect waits for Counterspell."""
    kind = req.reaction_type
    if kind == 'shield':
        from services.spell_component_service import session_component_others
        payment = pay_shield_spell(caster, slot_level=req.spell_slot_level,
            shield_source=getattr(req, 'shield_source', None),
            component_others=await session_component_others(db, session),
            metamagic=getattr(req, 'metamagic', None), session=session)
    else:
        absorbed = require_absorb_elements_damage(incoming, caster, req, missing_status=400)
        from services.combat_reaction_component_service import pay_absorb_elements
        from services.spell_component_service import session_component_others
        others = await session_component_others(db, session)
        payment = {**pay_absorb_elements(caster, slot_level=req.spell_slot_level,
            absorb_elements_source=getattr(req, 'absorb_elements_source', None),
            metamagic=getattr(req, 'metamagic', None), session=session,
            component_others=others), 'absorption': absorbed}
    return payment


async def stage(db, session, combat, caster, req, incoming, payload):
    incoming = {**deepcopy(incoming), 'pending_reaction_id': req.pending_reaction_id}
    parent = {}
    if incoming.get('movement_owner_id'):
        from services.movement_defense_counterspell_service import capture_parent
        parent = capture_parent(combat, incoming, payload)
    else:
        from services.legendary_defense_counterspell_service import supports as legendary_supports, capture_parent
        if legendary_supports(incoming, combat):
            parent = capture_parent(combat, incoming, payload)
        else:
            from services.commanders_defense_counterspell_service import supports as commanders_supports, capture_parent
            if commanders_supports(incoming, combat):
                parent = capture_parent(combat, incoming, payload)
            else:
                from services.riposte_defense_counterspell_service import supports as riposte_supports, capture_parent
                if riposte_supports(incoming, combat):
                    parent = capture_parent(combat, incoming, payload)
    kind = req.reaction_type
    if incoming.get('active_aftermath_owner_id'):
        from services.retaliation_defense_counterspell_service import capture_parent
        parent = capture_parent(combat, incoming, payload)
    payment = await pay_defense_spell(db, session, caster, req, incoming)
    identity = str(uuid4())
    window = InstantCounterWindow(engine='defense', combat_id=str(combat.id), turn_token=turn_token(combat),
        caster_id=str(caster.id), pending_spell_id=identity, pending_snapshot=deepcopy(incoming),
        cast_state={'actor_name': caster.name, 'kind': kind, 'payment': payment, **parent,
            'origin': {'receipt_key': f'reaction:{req.pending_reaction_id}', 'payload': deepcopy(payload)}},
        stack=[LongCounterFrame(id=str(uuid4()), caster_id=str(caster.id), side='party',
            spell_name='护盾术' if kind == 'shield' else '吸收元素', spell_level=payment['slot_level'],
            metamagic=payment.get('metamagic'))])
    state = get_turn_state(combat, caster.id)
    record_reaction_spell(combat, caster.id, state)
    state.pop('pending_attack_reaction', None)
    state['pending_defense_cast'] = {'counterspell_id': identity}
    save_turn_state(combat, caster.id, state)
    save(session, window)
    await advance(db, session, combat, window)
    return await continue_cast(db, session, combat, window)


async def continue_cast(db, session, combat, window):
    from services.combat_active_damage_service import ABSORB_PARENT, continue_active_absorb
    if window.cast_state.get('parent_kind') == ABSORB_PARENT:
        return await continue_active_absorb(db, session, combat, window)
    from services.enemy_allied_ai_weapon_absorb_service import KINDS as ALLIED_WEAPON_DEFENSES
    if window.cast_state.get('parent_kind') in ALLIED_WEAPON_DEFENSES:
        from services.enemy_allied_ai_weapon_absorb_service import continue_cast as continue_allied_weapon_defense
        return await continue_allied_weapon_defense(db, session, combat, window)
    if window.cast_state.get('parent_kind') in {'enemy_active_sweep_absorb', 'enemy_active_sweep_shield'}:
        from services.enemy_active_sweep_absorb_service import continue_cast as continue_sweep_defense
        return await continue_sweep_defense(db, session, combat, window)
    from services.enemy_riposte_weapon_absorb_service import KINDS as RIPOSTE_WEAPON_DEFENSES
    if window.cast_state.get('parent_kind') in RIPOSTE_WEAPON_DEFENSES:
        from services.enemy_riposte_weapon_absorb_service import continue_cast as continue_riposte_defense
        return await continue_riposte_defense(db, session, combat, window)
    from services.enemy_commanders_weapon_absorb_service import KINDS as COMMANDERS_WEAPON_DEFENSES
    if window.cast_state.get('parent_kind') in COMMANDERS_WEAPON_DEFENSES:
        from services.enemy_commanders_weapon_absorb_service import continue_cast as continue_commanded_defense
        return await continue_commanded_defense(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'enemy_active_weapon_absorb':
        from services.enemy_active_weapon_absorb_service import continue_cast as continue_weapon_absorb
        return await continue_weapon_absorb(db, session, combat, window)
    from services.enemy_shield_counterspell_service import KIND as ENEMY_SHIELD, continue_cast as continue_enemy
    if window.cast_state.get('parent_kind') == ENEMY_SHIELD:
        return await continue_enemy(db, session, combat, window)
    from services.enemy_spell_shield_counterspell_service import ENEMY_SPELL_DEFENSE_KINDS, continue_cast as continue_enemy_spell_defense
    if window.cast_state.get('parent_kind') in ENEMY_SPELL_DEFENSE_KINDS:
        return await continue_enemy_spell_defense(db, session, combat, window)
    from services.ready_enemy_weapon_shield_service import WEAPON_DEFENSE_KINDS, continue_cast as continue_ready_enemy
    if window.cast_state.get('parent_kind') in WEAPON_DEFENSE_KINDS:
        return await continue_ready_enemy(db, session, combat, window)
    from services.ready_enemy_spell_shield_counterspell_service import KIND as READY_SPELL_SHIELD, continue_cast as continue_ready_spell
    if window.cast_state.get('parent_kind') == READY_SPELL_SHIELD:
        return await continue_ready_spell(db, session, combat, window)
    from services.ai_spell_enemy_shield_service import KINDS as AI_SHIELDS, continue_cast as continue_ai_shield
    if window.cast_state.get('parent_kind') in AI_SHIELDS:
        return await continue_ai_shield(db, session, combat, window)
    from services.combat_recharge_absorb_service import SAVED_ABSORB_KINDS, continue_cast as continue_saved_absorb
    if window.cast_state.get('parent_kind') in SAVED_ABSORB_KINDS:
        return await continue_saved_absorb(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'incoming_rebuke_absorb':
        from services.incoming_rebuke_absorb_service import resume_cast as continue_rebuke_absorb
        return await continue_rebuke_absorb(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'hazard_absorb':
        from services.hazard_absorb_counterspell_service import continue_cast as continue_hazard
        return await continue_hazard(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'enemy_hazard_absorb':
        from services.enemy_hazard_absorb_service import continue_cast as continue_enemy_hazard
        return await continue_enemy_hazard(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'incoming_agathys_absorb':
        from services.incoming_agathys_absorb_service import continue_cast as continue_agathys
        return await continue_agathys(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'enemy_boss_weapon_shield':
        from services.combat_enemy_boss_shield_service import continue_cast as continue_boss_shield
        return await continue_boss_shield(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'boss_feather_fall':
        from services.combat_boss_feather_fall_counterspell_service import continue_cast as continue_boss_fall
        return await continue_boss_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'recharge_feather_fall':
        from services.combat_recharge_feather_fall_counterspell_service import continue_cast as continue_recharge_fall
        return await continue_recharge_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'arcane_charge_feather_fall':
        from services.arcane_charge_feather_fall_counterspell_service import continue_cast as continue_charge_fall
        return await continue_charge_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'return_feather_fall':
        from services.combat_banishment_return_fall_reaction_service import continue_cast as continue_return_fall
        return await continue_return_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'move_feather_fall':
        from services.move_feather_fall_counterspell_service import continue_cast as continue_fall
        return await continue_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'pushing_feather_fall':
        from services.pushing_feather_fall_counterspell_service import continue_cast as continue_push_fall
        return await continue_push_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'linked_pushing_feather_fall':
        from services.linked_pushing_feather_fall_counterspell_service import continue_cast as continue_linked_fall
        return await continue_linked_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'area_push_feather_fall':
        from services.area_push_feather_fall_counterspell_service import continue_cast as continue_area_fall
        return await continue_area_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'reaction_move_feather_fall':
        from services.reaction_move_feather_fall_counterspell_service import continue_cast as continue_reaction_fall
        return await continue_reaction_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'shove_feather_fall':
        from services.shove_feather_fall_counterspell_service import continue_cast as continue_shove_fall
        return await continue_shove_fall(db, session, combat, window)
    if window.cast_state.get('parent_kind') in {'active_rebuke', 'incoming_rebuke', 'movement_rebuke', 'ray_rebuke', 'legendary_rebuke', 'riposte_rebuke', 'commanders_rebuke', 'ai_return_rebuke'}:
        from services.rebuke_counterspell_service import continue_cast as continue_rebuke
        return await continue_rebuke(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'active_retaliation':
        from services.retaliation_defense_counterspell_service import continue_cast as continue_retaliation
        return await continue_retaliation(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'riposte_hit':
        from services.riposte_defense_counterspell_service import continue_cast as continue_riposte
        return await continue_riposte(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'commanders_hit':
        from services.commanders_defense_counterspell_service import continue_cast as continue_commanders
        return await continue_commanders(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'legendary_hit':
        from services.legendary_defense_counterspell_service import continue_cast as continue_legendary
        return await continue_legendary(db, session, combat, window)
    if window.cast_state.get('parent_kind') == 'movement_hit':
        from services.movement_defense_counterspell_service import continue_cast as continue_movement
        return await continue_movement(db, session, combat, window)
    return await resolve_cast(db, session, combat, window)


async def resolve_cast(db, session, combat, window):
    caster = await db.get(Character, window.caster_id)
    owned = caster is not None and str(caster.session_id) == str(session.id)
    same_root = (get_turn_state(combat, window.caster_id).get('pending_defense_cast') or {}).get('counterspell_id') == window.pending_spell_id
    valid = owned and matches(session, combat, window) and not window.cast_state.get('closing_combat')
    waiting = bool(window.reactor_id)
    incoming, context = window.pending_snapshot, window.cast_state
    origin, kind, payment = context['origin'], context['kind'], context['payment']
    if kind == 'absorb_elements':
        from services.hazard_absorb_counterspell_service import absorb_elements_payment_matches
        valid = valid and absorb_elements_payment_matches(window)
    effect = {key: value for key, value in payment.items() if key != 'absorption'}
    reaction, settled, lair, outcome = None, None, None, None
    if waiting:
        actor = await db.get(Character, window.reactor_id)
        reaction = await project(db, session, combat, actor, prompt(window, actor))
        narration = f"{context['actor_name']}已施放{'护盾术' if kind == 'shield' else '吸收元素'}，等待反制；原攻击尚未结算。"
    else:
        save(session, window, remove=True)
        if not valid:
            window.outcome = 'cancelled'
        record_resolution(db, session, window)
        if same_root:
            state = get_turn_state(combat, window.caster_id)
            state.pop('pending_defense_cast', None)
            save_turn_state(combat, window.caster_id, state)
        effect.update(counterspelled=window.outcome == 'countered', cancelled=window.outcome == 'cancelled',
            counterspell_events=deepcopy(window.events))
        if valid and window.outcome == 'resolved':
            if kind == 'shield':
                apply_paid_shield(caster, combat, payment['slot_level'])
                effect.update(calculate_shield_prevention(incoming), ac_bonus=5,
                    new_ac=incoming['events'][0]['target_ac'] + (0 if 'shield_spell' in incoming.get('target_conditions_before_damage', []) else 5))
            else:
                effect.update(payment['absorption'], **apply_absorb_elements_state(caster,
                    payment['absorption']['damage_type'], payment['slot_level'], combat=combat))
        if valid:
            settled = await settle_incoming_hit(db, session, combat, caster, incoming,
                damage_prevented=effect.get('damage_prevented', 0),
                hit_blocked=bool(effect.get('blocked_attacks')), reaction_type=kind,
                continuation_origin={'key': origin['receipt_key'], 'payload': origin['payload']})
            reaction = settled.pop('reaction_prompt', None)
            effect['incoming_attack'] = settled
            if not reaction:
                from services.combat_outcome_service import check_and_cleanup_combat_outcome
                from api.combat._shared import svc
                over, outcome = await check_and_cleanup_combat_outcome(db, session=session,
                    session_id=session.id, enemies=list((session.game_state or {}).get('enemies', [])),
                    check_combat_over=svc.check_combat_over)
                if not over:
                    from api.combat.ai_turn_utils import build_deferred_lair_action_prompt
                    lair = await build_deferred_lair_action_prompt(combat, session, db,
                        combat.turn_order or [], incoming.get('deferred_lair_action'))
        from services.artificer_initiate_service import SOURCE_ID
        from services.magic_initiate_spell_service import MAGIC_INITIATE_RESOURCE_SOURCE
        cost = {SOURCE_ID: '奇械师入门次数', MAGIC_INITIATE_RESOURCE_SOURCE: '魔法学徒次数'}.get(
            payment.get('resource_source'), '法术位')
        narration = ('防御法术生效。' if window.outcome == 'resolved' else
            f'防御法术被反制，已付反应与{cost}保留。' if window.outcome == 'countered' else
            f'防御施法已失效，已付反应与{cost}保留。')
        if settled:
            narration += f"原攻击{'取消' if settled.get('cancelled') else '结算'}，造成 {settled['damage']} 点伤害。"
    state = public_move_state(get_turn_state(combat, window.caster_id))
    actor_state = build_character_target_state(caster) if owned else None
    if settled:
        actor_state = settled['target_state']
    dice = {'type': 'reaction', 'reaction_type': kind, **deepcopy(effect)}
    if not waiting:
        db.add(GameLog(session_id=session.id, role='player', log_type='combat', content=narration, dice_result=dice))
    response = {'action': 'reaction', 'actor_id': window.caster_id, 'actor_name': context['actor_name'],
        'reaction_type': kind, 'pending_reaction_id': incoming['pending_reaction_id'],
        'reaction_resolved': not waiting, 'pending_save': bool(waiting or state.get('pending_indomitable')),
        'pending_counterspell': waiting, 'reaction_prompt': reaction, 'narration': narration,
        'reaction_effect': effect, 'turn_state': state, 'actor_state': actor_state, 'target_state': actor_state,
        'remaining_slots': dict(caster.spell_slots or {}) if owned else {},
        'combat_id': str(combat.id), 'combat_over': bool(not session.combat_active or context.get('closing_combat')), 'outcome': outcome,
        'lair_action_prompt': lair, 'legendary_action_prompt': None, 'dice_result': dice, 'special_action': dice}
    from services.combat_ai_weapon_control_save_service import bind_weapon_save_wait
    bind_weapon_save_wait(session, combat, settled, reaction, response)
    agathys_wait = bool((reaction or {}).get('enemy_agathys_absorb_counterspell'))
    if agathys_wait:
        from services.ai_agathys_absorb_parent_service import agathys_wait_fields
        response.update(pending_save=True, **agathys_wait_fields(reaction))
    remember_combat_response(session, key=origin['receipt_key'], combat_id=window.combat_id,
        actor_id=window.caster_id, payload=origin['payload'], response=response)
    if settled and (agathys_wait or (settled['target_state'].get('retaliation') or {}).get('enemy_absorption')):
        from services.ai_agathys_absorb_parent_service import bind_paid_agathys_parent
        bind_paid_agathys_parent(session, combat, reaction, settled=settled,
            continuation_origin={'key': origin['receipt_key'], 'payload': origin['payload']})
    return response, CombatUpdate(**response)
