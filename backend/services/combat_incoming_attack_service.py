"""Persist one incoming hit and resolve its consequences after the reaction decision."""
from copy import deepcopy
from types import SimpleNamespace

from sqlalchemy.orm.attributes import flag_modified
from models import Character

from services.character_control_service import character_operator
from services.combat_ai_aftermath_service import settled_weapon_reaction
from services.combat_concentration_service import do_concentration_check
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
from services.combat_reaction_prompt_service import build_reaction_prompt
from services.combat_reaction_service import (
    ABSORB_ELEMENTS_DAMAGE_TYPES, absorb_elements_damage_choices, build_pending_attack_reaction,
    resolve_counterspell_eligibility,
)
from services.combat_temporary_hp_service import (
    apply_armor_of_agathys_retaliation_to_enemy, build_character_target_state,
    get_armor_of_agathys_retaliation_damage,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.combat_resistance_service import resolve_incoming_damage_details
from services.dnd_rules import apply_character_damage, get_temporary_hp, get_wild_shape_hp


def capture_incoming_hit(character, *, attacker_id, attacker_name, attack_roll, damage,
                         damage_type, is_ranged, damage_components=None, deferred_hit_effects=None):
    pending = build_pending_attack_reaction(attacker_id=attacker_id, attacker_name=attacker_name,
        target_id=character.id, allow_zero_damage=True, attack_events=[{
            **attack_roll, "damage": damage, "damage_type": damage_type,
            "hp_before": character.hp_current, "hp_after": character.hp_current,
            "temporary_hp_before": get_temporary_hp(character),
            "wild_shape_hp_before": get_wild_shape_hp(character),
            "class_resources_before": deepcopy(character.class_resources or {}),
            "conditions_before": list(character.conditions or []),
            "condition_durations_before": dict(character.condition_durations or {}),
        }])
    if pending:
        if deferred_hit_effects:
            pending['deferred_hit_effects'] = deepcopy(deferred_hit_effects)
        pending.update({"resolution_stage": "before_damage", "is_ranged": bool(is_ranged),
                        "damage_basis": "raw_v1"})
        components = deepcopy(list(damage_components or [{"damage": damage, "damage_type": damage_type}]))
        pending["events"][0]["damage_components"] = components
        if len(components) > 1:
            from services.combat_damage_service import normalize_damage_type

            elemental_types = {normalize_damage_type(part.get('damage_type') or damage_type) for part in components}
            if len(elemental_types & ABSORB_ELEMENTS_DAMAGE_TYPES) > 1:
                pending['_absorb_elements_damage_types'] = [choice['damage_type']
                    for choice in absorb_elements_damage_choices(pending, character)]
    return pending


async def offer_incoming_reaction(db, session, combat, character, pending):
    if not pending or not await character_operator(db, session, character):
        return None
    if await incoming_attack_absent(db, session, character, pending):
        return None
    if pending.get("resolution_stage") == "after_damage":
        attacker = await incoming_damage_source(db, session, pending['attacker_id'])
        if not attacker or not resolve_counterspell_eligibility(reactor=character,
                caster_id=pending["attacker_id"], combat=combat,
                caster_conditions=(attacker.get('conditions', []) if isinstance(attacker, dict) else attacker.conditions or []))["can_counterspell"]:
            return None
    state = get_turn_state(combat, character.id)
    state["pending_attack_reaction"] = pending
    from services.spell_component_service import session_component_others
    component_others = await session_component_others(db, session)
    _, available, prompt = build_reaction_prompt(character, state, character.id,
        pending["attacker_name"], pending["attacker_id"], pending["incoming_damage"],
        SimpleNamespace(attack_roll=pending["events"][0]), combat=combat, session=session, component_others=component_others)
    if prompt and any(option.get('type') == 'parry' for option in prompt.get('options', [])):
        from services.character_control_service import is_ai_controlled
        if is_ai_controlled(session, character):
            from services.combat_parry_service import automatic_parry_option
            if automatic_parry_option(session, combat, character, pending):
                return None  # The shared unapplied-hit settlement pays once.
            prompt['options'] = [option for option in prompt['options'] if option.get('type') != 'parry']
            available = bool(prompt['options'])
    if not available:
        return None
    save_turn_state(combat, character.id, state)
    return {**prompt, "combat_id": str(combat.id)}


async def settle_incoming_hit(db, session, combat, character, pending, *,
                              damage_prevented=0, hit_blocked=False, reaction_type=None, continuation_origin=None):
    """The caller removes the old trigger and commits this together with its receipt.

    New triggers retain raw typed damage until the reaction is chosen. Old saves
    without damage_basis already applied defenses and retain their original basis.
    """
    if await incoming_attack_absent(db, session, character, pending):
        if pending.get('damage_source') == 'hellish_rebuke':
            from services.combat_rebuke_absence_service import require_rebuke_damage_binding
            require_rebuke_damage_binding(session, combat, character, pending)
        # Only cancel before HP: paid Rebuke retains its original cast and dice.
        # Already-triggered armor retaliation and ongoing damage are unaffected.
        cancelled = {'damage': 0, 'damage_before_reaction': int(pending['events'][0]['damage']),
            **{key: pending[key] for key in ('movement_sweep_id', 'movement_sweep_actor_id',
                'active_sweep_id', 'active_sweep_retaliation') if key in pending},
            'damage_basis': pending.get('damage_basis', 'defended_legacy'),
            'hit_blocked': True, 'cancelled': True, 'cancellation_reason': 'participant_absent',
            'target_state': {**build_character_target_state(character), 'target_name': character.name},
            'reaction_prompt': None, 'concentration_check': None}
        if continuation_origin:
            settled_weapon_reaction(combat, character, pending, cancelled)
        return cancelled
    automatic = None
    if reaction_type is None and not damage_prevented and not hit_blocked:
        from services.combat_parry_service import automatic_parry
        automatic = automatic_parry(session, combat, character, pending)
        if automatic:
            from models import GameLog
            damage_prevented, reaction_type = automatic['damage_prevented'], 'parry'
            db.add(GameLog(session_id=session.id, role='system',
                content=f"{character.name}自动招架，消耗反应和1枚优势骰，减免{automatic['actual_damage_prevented']}点伤害。",
                dice_result={'type': 'reaction', 'reaction_type': 'parry', 'character_id': character.id,
                    'attacker_id': pending['attacker_id'], **automatic}))
    event = pending["events"][0]
    damage_details = resolve_incoming_damage_details(character, pending, damage_prevented=damage_prevented,
        reaction_type=reaction_type, hit_blocked=hit_blocked)
    damage = damage_details['damage']
    enemies = list((session.game_state or {}).get("enemies", []))
    attacker = next((enemy for enemy in enemies if str(enemy.get("id")) == str(pending["attacker_id"])), None)
    retaliation_amount = (get_armor_of_agathys_retaliation_damage(character)
                          if not hit_blocked and pending.get('is_attack', True) and not pending.get("is_ranged") else 0)
    source_character = None if attacker else await db.get(Character, pending['attacker_id'])
    effects = pending.get('deferred_hit_effects') or {}
    if source_character and not hit_blocked:
        if effects.get('sneak_attack'):
            from services.combat_sneak_attack_service import record_sneak_attack
            record_sneak_attack(source_character, effects['sneak_attack'])
        if effects.get('eldritch_strike'):
            from services.eldritch_knight_service import record_eldritch_strike
            record_eldritch_strike(source_character, combat, character.id)
        if effects.get('absorb_elements'):
            from services.combat_absorb_elements_service import consume_absorb_rider
            consume_absorb_rider(source_character, effects['absorb_elements'])
    elif attacker and not hit_blocked and effects.get('absorb_elements'):
        from services.combat_absorb_elements_service import consume_enemy_absorb_rider
        consume_enemy_absorb_rider(session, combat, attacker, effects['absorb_elements'])
    damage_result = apply_character_damage(character, damage, is_critical=bool(event.get("is_crit")))
    from services.combat_control_damage_save_service import settle_control_damage_save
    checkpoint = {} if pending.get('ai_weapon_origin') or pending.get('opportunity_control_save') else None
    damage_save = await settle_control_damage_save(db, session, character, damage, combat=combat, enemies=enemies,
        choice_checkpoint=checkpoint)
    if checkpoint and checkpoint.get('control_save_pending'):
        if pending.get('opportunity_control_save'):
            from services.combat_opportunity_control_save_service import capture_opportunity_save
            capture_opportunity_save(combat, character, pending, checkpoint)
        else:
            from services.combat_ai_weapon_control_save_service import capture_paid_weapon_save
            capture_paid_weapon_save(combat, character, pending, checkpoint)
    maneuver_effect = None
    maneuver = (pending.get('deferred_hit_effects') or {}).get('movement_hit_maneuver')
    if maneuver and not hit_blocked:
        from services.combat_maneuver_save_service import apply_maneuver_condition
        maneuver_effect = await apply_maneuver_condition(db, session=session, combat=combat,
            pending=maneuver, enemies=enemies, target_state=None)
    settled = {"damage": damage, "damage_before_reaction": int(event["damage"]),
        **({'damage_resolution_components': damage_details['components']}
            if any(part.get('unverified_origin_damage') for part in damage_details['components']) else {}),
        **({'automatic_reaction': {'reaction_type': 'parry', **automatic}} if automatic else {}),
        **{key: pending[key] for key in ('movement_sweep_id', 'movement_sweep_actor_id',
            'active_sweep_id', 'active_sweep_retaliation') if key in pending},
        **({'maneuver_effect': maneuver_effect} if maneuver_effect else {}),
        **({'condition_damage_save': damage_save} if damage_save else {}),
        "damage_basis": pending.get("damage_basis", "defended_legacy"),
        "hit_blocked": bool(hit_blocked), "damage_application": damage_result}

    if (reaction_type == 'shield' and isinstance(event.get('target_ac'), int)
            and (pending.get('ai_weapon_origin') or pending.get('movement_owner_id'))
            and 'shield_spell' in (character.conditions or [])):
        previous_shield = 'shield_spell' in (pending.get('target_conditions_before_damage') or [])
        settled['attack_result'] = {'target_ac': event['target_ac'] + (0 if previous_shield else 5)}
        if hit_blocked:
            settled['attack_result'].update(hit=False, is_crit=False, forced_crit=None)

    retaliation = None
    retaliation_prompt = None
    if retaliation_amount and attacker:
        from services.incoming_agathys_absorb_service import begin_absorption, supports

        if supports(combat, pending):
            absorption = await begin_absorption(db, session, combat, character, attacker,
                pending=pending, settled=settled, amount=retaliation_amount, origin=continuation_origin)
            if absorption is not None:
                retaliation, retaliation_prompt = absorption
                if retaliation_prompt:
                    target = build_character_target_state(character)
                    target.update(target_name=character.name, retaliation=retaliation)
                    return {**settled, 'target_state': target, 'reaction_prompt': retaliation_prompt,
                        'concentration_check': None}
        if retaliation is None:
            retaliation = apply_armor_of_agathys_retaliation_to_enemy(defender=character,
                attacker_enemy=attacker, enemies=enemies, melee_hit=True,
                retaliation_damage=retaliation_amount)
            from services.combat_enemy_damage_service import finish_enemy_injury_result
            await finish_enemy_injury_result(db, session, enemies, retaliation)
            if retaliation:
                session.game_state = {**(session.game_state or {}), "enemies": enemies}
                flag_modified(session, "game_state")
    elif retaliation_amount and source_character:
        # The readied attacker already spent its reaction. This fixed cold
        # damage is not an attack and cannot recursively trigger another armor.
        returned = capture_incoming_hit(source_character, attacker_id=character.id,
            attacker_name=character.name, attack_roll={'hit': True}, damage=retaliation_amount,
            damage_type='cold', is_ranged=False)
        returned.update(is_attack=False, damage_source='armor_of_agathys')
        if pending.get('movement_owner_id'):
            returned['movement_owner_id'] = pending['movement_owner_id']
        if pending.get('riposte_origin'):
            returned['riposte_origin'] = deepcopy(pending['riposte_origin'])
        if pending.get('active_sweep_id'):
            returned.update(active_after_damage_owner_id=pending['active_after_damage_owner_id'],
                pending_attack_id=pending['pending_attack_id'], active_sweep_retaliation=pending['active_sweep_id'])
            retaliation_prompt = await offer_incoming_reaction(db, session, combat, source_character, returned)
        if retaliation_prompt:
            reflected = {'damage': None, 'target_state': build_character_target_state(source_character),
                'concentration_check': None, 'reaction_prompt': retaliation_prompt}
        else:
            reflected = await settle_incoming_hit(db, session, combat, source_character, returned)
        retaliation_prompt = reflected.pop('reaction_prompt')
        retaliation = {'source': 'armor_of_agathys', 'defender_id': character.id,
            'defender_name': character.name, 'target_id': source_character.id,
            'target_name': source_character.name, 'damage_type': 'cold', 'damage': reflected['damage'],
            'base_damage': retaliation_amount, 'target_new_hp': source_character.hp_current,
            **({'pending_damage': reflected['damage'] is None} if pending.get('active_sweep_id') else {}),
            'target_state': reflected['target_state'], 'concentration_check': reflected['concentration_check']}

    return await finish_incoming_hit(db, session, combat, character, pending, settled,
        retaliation=retaliation, retaliation_prompt=retaliation_prompt, continuation_origin=continuation_origin)


async def finish_incoming_hit(db, session, combat, character, pending, settled, *, retaliation=None,
                              retaliation_prompt=None, continuation_origin=None):
    """Finish the already-paid hit after any fixed retaliation has resolved."""
    damage = settled['damage']
    if pending.get('opportunity_control_save') or pending.get('ai_weapon_origin'):
        if pending.get('opportunity_control_save'):
            from services.combat_opportunity_control_save_service import advance_opportunity_save
            advance_save = advance_opportunity_save
        else:
            from services.combat_ai_weapon_control_save_service import advance_paid_weapon_save
            advance_save = advance_paid_weapon_save
        prompt = await advance_save(db, session, combat, character, pending, settled,
            retaliation=retaliation, continuation_origin=continuation_origin)
        if prompt:
            target = {**build_character_target_state(character), 'target_name': character.name}
            if retaliation:
                target['retaliation'] = retaliation
            return {**settled, 'target_state': target, 'reaction_prompt': prompt, 'concentration_check': None}
    concentration_log = await do_concentration_check(character, damage, session.id, session=session,
        combat=combat, continuation={'source': 'incoming_hit', 'pending_hit': deepcopy(pending),
            'damage': damage, 'receipt': deepcopy(continuation_origin)})
    updates = []
    ready_clear = None
    if concentration_log:
        db.add(concentration_log)
        if concentration_log.dice_result.get("broke"):
            spell = concentration_log.dice_result.get("spell_name")
            updates = await clear_concentration_effects_for_caster(db, session, character.id, spell_name=spell)
            ready_clear = await clear_ready_spell_for_lost_concentration(db, session, character,
                concentration_spell_name=spell, reason="concentration_lost", triggered_by=pending["attacker_id"])
    target = build_character_target_state(character)
    target["target_name"] = character.name
    if settled.get('condition_damage_save'):
        target['condition_damage_save'] = settled['condition_damage_save']
    if retaliation:
        target["retaliation"] = retaliation
    if updates:
        target["concentration_effect_updates"] = updates
    if ready_clear and ready_clear.ready_action_failed:
        target["ready_action_failed"] = ready_clear.ready_action_failed

    check = concentration_log.dice_result if concentration_log else None
    if continuation_origin:
        attack = settled_weapon_reaction(combat, character, pending,
            {**settled, 'target_state': target, 'concentration_check': check})
        if attack is not None:
            settled['attack_result'] = attack

    # Hellish Rebuke is a distinct, post-damage trigger. A prevented hit, zero
    # damage, an unconscious reactor or a dead attacker cannot trigger it.
    prompt = get_turn_state(combat, character.id).get('pending_indomitable')
    if not prompt:
        from services.combat_banishment_return_ai_service import defer_ai_incoming_returns
        deferred = await defer_ai_incoming_returns(db, session, combat, character, pending, damage,
            check=check, receipts=[continuation_origin])
        if not deferred:
            from services.combat_banishment_return_move_service import defer_moving_hit_return
            deferred = await defer_moving_hit_return(db, session, combat, character, pending, damage, receipts=[continuation_origin])
        if not deferred:
            from services.combat_banishment_return_reaction_move_service import defer_reaction_move_return
            deferred = await defer_reaction_move_return(db, session, combat, character, pending, damage, receipts=[continuation_origin])
        if not deferred:
            from services.combat_banishment_return_push_damage_service import defer_pushing_hit_return
            deferred = await defer_pushing_hit_return(db, session, combat, character, pending, damage, receipts=[continuation_origin])
        if not deferred:
            prompt = await offer_after_incoming_damage(db, session, combat, character, pending, damage)
    prompt = prompt or retaliation_prompt
    return {**settled, "target_state": target, "reaction_prompt": prompt, "concentration_check": check}


async def incoming_damage_source(db, session, actor_id):
    """Resolve only a participant of this session, never a foreign character."""
    attacker = next((enemy for enemy in (session.game_state or {}).get('enemies', [])
                     if str(enemy.get('id')) == str(actor_id)), None)
    if attacker is not None:
        return attacker
    character = await db.get(Character, actor_id)
    return character if character and str(character.session_id) == str(session.id) else None


async def incoming_attack_absent(db, session, character, pending, *, combat=None):
    """Presence invalidates attacks and paid Rebuke before their HP checkpoint."""
    from services.combat_banishment_service import is_banished
    from services.combat_spell_hit_absence_service import saved_spell_defense_kind
    saved_spell = saved_spell_defense_kind(pending, combat)
    before_hit = pending.get('resolution_stage') == 'before_hit_confirmation' and (
        pending.get('movement_hit_confirmation') or saved_spell)
    if (pending.get('resolution_stage') != 'before_damage' and not before_hit) or (
            not pending.get('is_attack', True) and pending.get('damage_source') != 'hellish_rebuke' and not saved_spell):
        return False
    source = await incoming_damage_source(db, session, pending.get('attacker_id'))
    return is_banished(character) or is_banished(source)


async def offer_after_incoming_damage(db, session, combat, character, pending, damage):
    attacker = await incoming_damage_source(db, session, pending['attacker_id'])
    from services.combat_banishment_service import is_banished
    if is_banished(character) or is_banished(attacker):
        return None
    hp = attacker.get('hp_current', 0) if isinstance(attacker, dict) else getattr(attacker, 'hp_current', 0)
    if damage <= 0 or not attacker or int(hp or 0) <= 0 or str(pending['attacker_id']) == str(character.id):
        return None
    after = build_pending_attack_reaction(attacker_id=pending['attacker_id'],
        attacker_name=pending['attacker_name'], target_id=character.id,
        attack_events=[{**pending['events'][0], 'damage': damage, 'hp_after': character.hp_current}])
    after.update(resolution_stage='after_damage', is_ranged=pending.get('is_ranged', False))
    for key in ('active_after_damage_owner_id', 'pending_attack_id', 'is_attack', 'damage_source',
            'ray_after_origin', 'spell_name', 'ray_progress', 'ai_return_key',
            'active_miss_owner_id', 'riposte_origin', 'commanders_origin'):
        if key in pending:
            after[key] = deepcopy(pending[key])
    if pending.get('movement_owner_id'):
        after['movement_owner_id'] = pending['movement_owner_id']
    if pending.get('deferred_lair_action'):
        after['deferred_lair_action'] = deepcopy(pending['deferred_lair_action'])
    return await offer_incoming_reaction(db, session, combat, character, after)
