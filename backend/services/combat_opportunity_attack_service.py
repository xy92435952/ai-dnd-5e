from services.dnd_rules import get_effective_derived
from typing import Any
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.character_roster import CharacterRoster
from services.combat_action_rules_service import can_take_reaction
from services.combat_concentration_service import do_concentration_check
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_absorb_elements_service import consume_enemy_absorb_rider, eligible_absorb_rider
from services.combat_damage_bonus_service import apply_absorb_elements_damage_rider, apply_sustained_damage_effects
from services.combat_guiding_bolt_service import consume_guiding_bolt_condition
from services.combat_grid_service import chebyshev_distance
from services.combat_ammunition_service import character_melee_reach
from services.combat_service import CombatService
from services.combat_fear_service import fear_in_sight
from services.combat_temporary_hp_service import (
    apply_armor_of_agathys_retaliation_to_enemy,
    get_armor_of_agathys_retaliation_damage,
)
from services.combat_turn_state_service import (
    get_turn_state,
    mobile_blocks_opportunity_from,
    save_turn_state,
)
from services.dnd_rules import apply_character_damage
from services.eldritch_knight_service import record_eldritch_strike
from services.feat_effect_service import get_feat_list_effect_value, has_feat_effect

svc = CombatService()


async def resolve_opportunity_attacks(
    db,
    session,
    combat,
    moving_id: str,
    old_pos: dict[str, Any],
    new_pos: dict[str, Any],
    positions: dict[str, Any],
    excluded_actor_ids: list[Any] | set[Any] | tuple[Any, ...] | None = None,
    moving_turn_state_override: dict[str, Any] | None = None,
    allow_incoming_reactions: bool = False,
    movement_depth: int = 0,
    opportunity_actor_id: str | None = None,
    include_elevation: bool = False,
    offer_opportunity_control_save: bool = False,
) -> list[dict[str, Any]]:
    """
    检查并解析因移动触发的借机攻击（Opportunity Attack，5e PHB p.195）。

    规则：
      - 移动方未脱离接战（disengaged=False）
      - 从威胁者所用近战武器的触及内移出触及（角色触及属性包括长柄武器）
      - 威胁者本轮 reaction 尚未使用
    """
    state = session.game_state or {}
    enemies = list(state.get("enemies", []))
    results = []
    is_enemy_moving = moving_id in {enemy["id"] for enemy in enemies}
    excluded = {str(actor_id) for actor_id in (excluded_actor_ids or [])}

    if not is_enemy_moving:
        moving_char = await db.get(Character, moving_id)
        from services.combat_banishment_service import is_banished
        if not moving_char or is_banished(moving_char):
            return results
        moving_turn_state = dict(moving_turn_state_override) if moving_turn_state_override is not None else get_turn_state(combat, moving_id)
        other_entities = [*enemies, *await CharacterRoster(db, session).party()]

        for enemy in enemies:
            if str(enemy.get("id")) in excluded or opportunity_actor_id not in {None, str(enemy.get("id"))}:
                continue
            if enemy.get("hp_current", 0) <= 0:
                continue
            if not can_take_reaction(enemy):
                continue
            enemy_position = positions.get(str(enemy["id"]))
            if not enemy_position:
                continue
            from services.combat_enemy_weapon_service import initialize_enemy_weapons, persist_enemy_weapons, choose_enemy_action, enemy_action_reach, enemy_action_derived
            if initialize_enemy_weapons(enemy):
                persist_enemy_weapons(session, enemy)
            old_distance = _opportunity_distance(enemy_position, old_pos, include_elevation)
            enemy_action = choose_enemy_action(enemy, distance=old_distance, melee_only=True, others=other_entities)
            from services.combat_enemy_weapon_service import enemy_attack_hands_available, unarmed_action
            if not enemy_attack_hands_available(enemy, enemy_action, others=other_entities):
                enemy_action = unarmed_action(enemy)
            reach_tiles = enemy_action_reach(enemy_action) / 5
            if old_distance <= reach_tiles < _opportunity_distance(enemy_position, new_pos, include_elevation):
                if movement_prevents_opportunity(enemy, moving_char, moving_turn_state):
                    continue
                enemy_turn_state = get_turn_state(combat, enemy["id"])
                if enemy_turn_state.get("reaction_used"):
                    continue
                protection = None
                if allow_incoming_reactions:
                    from services.combat_movement_protection_service import prepare_movement_protection, protection_wait_result
                    prompt, protection = await prepare_movement_protection(db, session, combat, enemy, moving_char, source='opportunity')
                    if prompt:
                        wait = protection_wait_result(enemy, moving_char, prompt, source='opportunity')
                        results.append({'attacker': enemy['name'], 'target': moving_char.name,
                            'result': {key: value for key, value in wait.items() if key != 'reaction_prompt'},
                            'reaction_prompt': prompt})
                        break
                    enemy_turn_state = get_turn_state(combat, enemy['id'])
                moving_conditions = list(moving_char.conditions or [])
                advantage = "guiding_bolt" in moving_conditions
                if advantage:
                    await consume_guiding_bolt_condition(
                        db,
                        target_id=moving_char.id,
                        target_is_enemy=False,
                        enemies=enemies,
                        session=session,
                    )
                    moving_conditions = [
                        condition for condition in moving_conditions
                        if condition != "guiding_bolt"
                    ]
                if enemy_turn_state.get('being_helped'):
                    advantage = True
                    enemy_turn_state['being_helped'] = False
                from services.combat_distracting_service import consume_distracting
                if await consume_distracting(db, session=session, combat=combat, target_id=moving_char.id, attacker_id=enemy["id"], enemies=enemies):
                    advantage = True
                attacker_derived = enemy_action_derived(enemy, enemy_action)
                from services.combat_prop_service import consume_alarm_distraction
                alarm_distraction = consume_alarm_distraction(session, enemy)
                result = svc.resolve_melee_attack(
                    combat=combat,
                    attacker_derived=attacker_derived,
                    attacker_entity=enemy, target_id=moving_id,
                    fear_visible=await fear_in_sight(db, enemy, combat=combat, session=session, positions=positions),
                    target_derived=get_effective_derived(moving_char),
                    advantage=advantage,
                    disadvantage=bool(protection) or alarm_distraction,
                    attacker_conditions=list(enemy.get("conditions", [])),
                    target_conditions=moving_conditions,
                    distance=old_distance,
                )
                from services.combat_movement_protection_service import attach_protection
                attach_protection(result.attack_roll, protection)
                if alarm_distraction:
                    result.attack_roll.setdefault('disadvantage_sources', []).append('alarm bell')
                extra_damage_notes: list[str] = []
                components = ()
                absorb = None
                if result.attack_roll["hit"]:
                    record_eldritch_strike(enemy, combat, moving_id)
                    from services.combat_sustained_source_service import capture_sustained_damage_context_from_target
                    sustained_context = capture_sustained_damage_context_from_target(
                        attacker=enemy, attacker_id=enemy['id'], target=moving_char, target_id=moving_char.id)
                    sustained = apply_sustained_damage_effects(
                        damage=result.damage,
                        extra_damage_notes=extra_damage_notes,
                        attacker_concentration=enemy.get("concentration"),
                        attacker_id=enemy['id'],
                        sustained_context=sustained_context,
                        target_conditions=moving_conditions,
                        target_id=moving_char.id,
                        target_is_enemy=False,
                        enemies=enemies,
                        weapon_damage_type=getattr(result, 'damage_type', None) or enemy_action.get('damage_type', 'bludgeoning'),
                        weapon_magical=attacker_derived['_weapon_profile'].get('magical'),
                        apply_damage_with_resistance=svc.apply_damage_with_resistance,
                    )
                    result.damage = sustained.damage
                    extra_damage_notes = sustained.extra_damage_notes
                    components = sustained.damage_components
                    absorb = eligible_absorb_rider(enemy, combat)
                    if absorb:
                        rider = apply_absorb_elements_damage_rider(attacker=enemy, combat=combat,
                            damage=result.damage, extra_damage_notes=extra_damage_notes, is_ranged=False,
                            target_id=moving_char.id, target_is_enemy=False, enemies=enemies,
                            apply_damage_with_resistance=svc.apply_damage_with_resistance,
                            is_crit=bool(result.attack_roll.get('is_crit')), consume=False)
                        result.damage = rider.damage
                        extra_damage_notes = rider.extra_damage_notes
                        components = (*components, *rider.damage_components)
                enemy_turn_state["reaction_used"] = True
                save_turn_state(combat, enemy["id"], enemy_turn_state)

                if allow_incoming_reactions:
                    from services.combat_move_continuation_service import resolve_movement_hit
                    entry = await resolve_movement_hit(db, session, combat, moving_char,
                        attacker=enemy, result=result, damage_components=components,
                        deferred_hit_effects={'absorb_elements': absorb} if absorb else None,
                        pending_metadata={'opportunity_control_save': True} if offer_opportunity_control_save else None,
                        movement_stop=_sentinel_movement_stop(attacker=enemy, target_name=moving_char.name,
                            old_pos=old_pos, new_pos=new_pos, attack_hit=result.attack_roll['hit']))
                    if absorb:
                        entry['result']['damage_components'] = list(components)
                        entry['log'].dice_result['damage_components'] = list(components)
                    results.append(entry)
                    from services.combat_action_rules_service import incapacitating_reasons
                    from services.combat_control_rules_service import control_allows_movement
                    cannot_move = incapacitating_reasons(moving_char) and not (
                        offer_opportunity_control_save and control_allows_movement(moving_char))
                    if entry.get('reaction_prompt') or entry['result'].get('movement_stop') or cannot_move:
                        break
                    continue

                damage_evidence = {}
                if result.attack_roll["hit"]:
                    armor_retaliation_damage = get_armor_of_agathys_retaliation_damage(moving_char)
                    from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
                    resolution = resolve_typed_damage_resistance(moving_char, components)
                    result.damage = resolution['damage']
                    damage_evidence = unknown_origin_fields(resolution)
                    if absorb:
                        consume_enemy_absorb_rider(session, combat, enemy, absorb)
                        damage_evidence['damage_components'] = list(components)
                    apply_character_damage(
                        moving_char,
                        result.damage,
                        is_critical=result.attack_roll.get("is_crit", False),
                    )
                    concentration_log = await do_concentration_check(
                        moving_char,
                        result.damage,
                        session.id,
                    )
                    if concentration_log:
                        if (concentration_log.dice_result or {}).get('broke'):
                            await clear_concentration_effects_for_caster(
                                db, session, moving_char.id,
                                spell_name=concentration_log.dice_result.get("spell_name"),
                            )
                        db.add(concentration_log)
                    from services.combat_control_damage_save_service import settle_control_damage_save
                    damage_save = await settle_control_damage_save(db, session, moving_char, result.damage,
                        combat=combat, enemies=enemies)
                    if damage_save:
                        damage_evidence['condition_damage_save'] = damage_save
                    retaliation = apply_armor_of_agathys_retaliation_to_enemy(
                        defender=moving_char,
                        attacker_enemy=enemy,
                        enemies=enemies,
                        melee_hit=True,
                        retaliation_damage=armor_retaliation_damage,
                    )
                    from services.combat_enemy_damage_service import finish_enemy_injury_result
                    await finish_enemy_injury_result(db, session, enemies, retaliation)
                    if retaliation:
                        state["enemies"] = enemies
                        session.game_state = {**(session.game_state or state), 'enemies': enemies}
                        flag_modified(session, "game_state")

                narration = svc._build_narration(
                    enemy["name"],
                    moving_char.name,
                    result.attack_roll,
                    result.damage,
                )
                movement_stop = _sentinel_movement_stop(
                    attacker=enemy,
                    target_name=moving_char.name,
                    old_pos=old_pos,
                    new_pos=new_pos,
                    attack_hit=result.attack_roll["hit"],
                )
                result_payload = {**result.to_dict(), **damage_evidence}
                if movement_stop:
                    result_payload["movement_stop"] = movement_stop

                results.append({
                    "attacker": enemy["name"],
                    "target": moving_char.name,
                    "log": GameLog(
                        session_id=session.id,
                        role="system",
                        content=f"⚔️ 借机攻击！{narration}",
                        log_type="combat",
                        dice_result={
                            "attack": result.attack_roll,
                            "damage": result.damage,
                            "opportunity": True,
                            **damage_evidence,
                            "retaliation": retaliation if result.attack_roll["hit"] else None,
                            "movement_stop": movement_stop,
                        },
                    ),
                    "result": result_payload,
                    "extra_damage_notes": extra_damage_notes,
                })

    else:
        moving_enemy = next((enemy for enemy in enemies if enemy["id"] == moving_id), None)
        from services.combat_banishment_service import is_banished
        if not moving_enemy or is_banished(moving_enemy):
            return results
        moving_turn_state = dict(moving_turn_state_override) if moving_turn_state_override is not None else get_turn_state(combat, moving_id)

        # Party identity is independent of control: guests and human-controlled
        # companions can make the same attack as the primary player.
        player = await db.get(Character, session.player_character_id)
        roster = await CharacterRoster(db, session).party()
        actors = list({str(actor.id): actor for actor in ([player] if player else []) + roster}.values())
        from services.combat_movement_precision_service import FRAME
        from services.combat_opportunity_trigger_service import (
            offer_opportunity_trigger, clear_completed_opportunity_triggers, clear_opportunity_trigger,
            FRAME as TRIGGER_FRAME,
        )
        for actor in actors:
            if moving_enemy.get('hp_current', 0) <= 0:
                break
            actor_id = str(actor.id)
            if actor_id in excluded or opportunity_actor_id not in {None, actor_id}:
                continue
            actor_state = get_turn_state(combat, actor_id)
            frame = actor_state.get(FRAME)
            if frame and frame.get('source') != 'opportunity':
                frame = None
            derived = None
            declared_maneuver = None
            opportunity_origin = None
            opportunity_automatic = False
            if not frame:
                derived = await eligible_character_opportunity(db, session, combat, actor, moving_enemy,
                    old_pos, new_pos, positions, moving_turn_state, include_elevation=include_elevation)
                if derived is None:
                    continue
                if allow_incoming_reactions:
                    accepted, waiting = offer_opportunity_trigger(session, combat, actor, moving_enemy, old_pos, new_pos, movement_depth=movement_depth)
                    if waiting:
                        results.append(waiting)
                        break
                    if not accepted:
                        continue
                    launch = get_turn_state(combat, actor_id).get(TRIGGER_FRAME) or {}
                    declared_maneuver = launch.get('attack_maneuver')
                    opportunity_origin = launch.get('reaction_origin')
                    # An accepted trigger without a saved decision is the existing AI auto-accept path.
                    opportunity_automatic = not launch
                    if launch:
                        clear_opportunity_trigger(combat, actor_id)
            entry = await _resolve_character_opportunity(db, session, combat, actor, moving_enemy, enemies,
                old_pos=old_pos, new_pos=new_pos, positions=positions, derived=derived, frame=frame,
                allow_incoming_reactions=allow_incoming_reactions, declared_maneuver=declared_maneuver,
                movement_depth=movement_depth, opportunity_origin=opportunity_origin,
                opportunity_automatic=opportunity_automatic, include_elevation=include_elevation)
            results.append(entry)
            if entry.get('reaction_prompt') or entry['result'].get('movement_stop'):
                break
            if entry['result'].get('reaction_effect'):
                moving_enemy = next((enemy for enemy in enemies if str(enemy['id']) == moving_id), None)
                if moving_enemy is None:
                    break
        if not any(entry.get('reaction_prompt') for entry in results):
            clear_completed_opportunity_triggers(combat, moving_id)

    return results


def _opportunity_distance(origin, destination, include_elevation):
    distance = chebyshev_distance(origin, destination)
    if not include_elevation:
        return distance
    from pydantic import ValidationError
    from schemas.physical_damage import TouchPosition

    try:
        start = TouchPosition.model_validate(origin)
        end = TouchPosition.model_validate(destination)
    except ValidationError:
        return float('inf')
    return max(distance, abs(start.z - end.z) / 5)


async def eligible_character_opportunity(db, session, combat, actor, target, old_pos, new_pos, positions, moving_state,
        *, include_elevation=False):
    """Recheck the same actual weapon, reaction and sight before offering or accepting."""
    from services.combat_fear_service import can_see_fear_source
    from services.weapon_bond_service import plane_of
    actor_id = str(actor.id)
    if actor.hp_current <= 0 or target.get('hp_current', 0) <= 0 or not can_take_reaction(actor) or get_turn_state(combat, actor_id).get('reaction_used'):
        return None
    if movement_prevents_opportunity(actor, target, moving_state):
        return None
    origin = positions.get(actor_id)
    reach = character_melee_reach(actor) / 5
    if not origin or not (_opportunity_distance(origin, old_pos, include_elevation) <= reach
            < _opportunity_distance(origin, new_pos, include_elevation)):
        return None
    if (plane_of(actor, session) != plane_of(target, session)
            or not can_see_fear_source(actor, target, origin, old_pos, getattr(combat, 'grid_data', None) or {})):
        return None
    return await _available_character_attack(db, session, combat, actor)


def movement_prevents_opportunity(attacker, mover, moving_state):
    from services.combat_ai_movement_service import actor_ignores_opportunity_attacks
    if isinstance(mover, dict) and actor_ignores_opportunity_attacks(mover):
        return True
    # 2014 Sage Advice: Sentinel counters Disengage, including a mover
    # that also has Mobile; Mobile without Disengage still avoids the attack.
    if moving_state.get('disengaged') and _has_sentinel(attacker):
        return False
    identity = _actor_field(attacker, 'id')
    return bool(moving_state.get('disengaged') or mobile_blocks_opportunity_from(moving_state, identity))


async def _resolve_character_opportunity(db, session, combat, actor, target, enemies, *,
        old_pos, new_pos, positions, derived, frame, allow_incoming_reactions, declared_maneuver=None,
        movement_depth=0, opportunity_origin=None, opportunity_automatic=False, include_elevation=False):
    from fastapi import HTTPException
    from services.combat_death_save_service import turn_token
    from services.combat_movement_precision_service import FRAME, MovementPrecisionPending, save_precision_offer
    actor_id, target_id = str(actor.id), str(target['id'])
    hit_pending = None
    prompt = None
    paid_enemy_damage = (frame or {}).get('paid_enemy_damage')
    if frame:
        context = deepcopy(frame['context'])
        if (not frame.get('decision') or frame['turn_token'] != turn_token(combat)
                or context['target_id'] != target_id or context['old_pos'] != old_pos or context['new_pos'] != new_pos):
            raise HTTPException(409, '已掷骰的借机攻击与当前移动不一致，请刷新。')
        from services.combat_attack_service import resolve_rolled_attack_damage, AttackResult
        if frame.get('maneuver_stage') in {'hit', 'gwf', 'paid_enemy_damage'}:
            result = AttackResult(**deepcopy(frame['rolled_attack']))
            hit_pending = deepcopy(frame.get('hit_pending'))
        else:
            result = resolve_rolled_attack_damage(context['attack_attacker_derived'], context['attack_target_derived'], frame['attack_roll'])
        state = get_turn_state(combat, actor_id)
        state.pop(FRAME)
        save_turn_state(combat, actor_id, state)
    else:
        precision, paid = None, None
        if declared_maneuver in {'precision', 'lunging'}:
            from services.combat_reaction_attack_maneuver_service import validate_launch_maneuver
            from services.combat_attack_maneuver_service import spend_declared_maneuver
            validate_launch_maneuver(actor, combat, target_id, declared_maneuver)
            paid = spend_declared_maneuver(actor, declared_maneuver)
            precision = paid if declared_maneuver == 'precision' else None
        moving_conditions = list(target.get('conditions', []))
        if get_turn_state(combat, target_id).get('dodging') and 'dodging' not in moving_conditions:
            moving_conditions.append('dodging')
        advantage = 'guiding_bolt' in moving_conditions
        if advantage:
            await consume_guiding_bolt_condition(db, target_id=target_id, target_is_enemy=True,
                enemies=enemies, session=session)
            moving_conditions = [condition for condition in moving_conditions if condition != 'guiding_bolt']
        from services.combat_distracting_service import consume_distracting
        if await consume_distracting(db, session=session, combat=combat, target_id=target_id, attacker_id=actor_id, enemies=enemies):
            advantage = True
        state = get_turn_state(combat, actor_id)
        if state.get('being_helped'):
            advantage = True
            state['being_helped'] = False
        from services.character_control_service import is_ai_controlled
        derived = {**derived, '_manual_gwf': bool(allow_incoming_reactions and not is_ai_controlled(session, actor))}
        result = svc.resolve_melee_attack(combat=combat, attacker_derived=derived, attacker_entity=actor,
            target_id=target_id, fear_visible=await fear_in_sight(db, actor, combat=combat, session=session, positions=positions),
            target_derived=target.get('derived', {}), advantage=advantage,
            attacker_conditions=list(actor.conditions or []), target_conditions=moving_conditions,
            distance=_opportunity_distance(positions[actor_id], old_pos, include_elevation),
            **({'precision_attack': precision} if precision else {}))
        state['reaction_used'] = True
        save_turn_state(combat, actor_id, state)
        from services.combat_sustained_source_service import capture_sustained_damage_context_from_target
        sustained_context = capture_sustained_damage_context_from_target(
            attacker=actor, attacker_id=actor_id, target=target, target_id=target_id)
        context = deepcopy({'target_id': target_id, 'target_name': target['name'], 'target_is_enemy': True,
            '_sustained_damage_context': sustained_context,
            'attack_maneuver': paid, 'movement_depth': movement_depth,
            **({'opportunity_origin': opportunity_origin} if opportunity_origin else {}),
            **({'opportunity_automatic': True} if opportunity_automatic else {}),
            'attack_attacker_derived': derived, 'attack_target_derived': target.get('derived', {}),
            'target_conditions': moving_conditions, 'is_ranged': False,
            'positions': {**positions, target_id: old_pos}, 'old_pos': old_pos, 'new_pos': new_pos,
            'sentinel_stop': _sentinel_movement_stop(attacker=actor, target_name=target['name'],
                old_pos=old_pos, new_pos=new_pos, attack_hit=True)})
        prompt = (save_precision_offer(session, combat, actor, context, result,
            source='opportunity', movement_owner_id=target_id, movement_depth=movement_depth) if allow_incoming_reactions else None)
    if (allow_incoming_reactions and not prompt and result.attack_roll['hit'] and not context.get('hit_confirmed')
            and not (frame or {}).get('maneuver_stage')):
        from services.ready_enemy_weapon_shield_service import stage_opportunity_enemy_shield
        try:
            effect = await stage_opportunity_enemy_shield(db, session, combat, actor, context, result)
        except MovementPrecisionPending as waiting:
            return {'attacker': actor.name, 'target': target['name'], 'reaction_prompt': waiting.result['reaction_prompt'],
                'result': {'actor_id': actor_id, 'target_id': target_id, 'attack_result': deepcopy(result.attack_roll),
                    'damage': 0, 'awaiting_attack': True, 'reaction_used': True, 'pending_counterspell': True,
                    'narration': waiting.result['narration']}}
        if effect:
            context['opportunity_enemy_shield_effect'] = effect
            enemies[:] = (session.game_state or {}).get('enemies', enemies)
            target = next(enemy for enemy in enemies if str(enemy['id']) == target_id)
    if not prompt and not frame and allow_incoming_reactions:
        from services.combat_movement_hit_maneuver_service import save_movement_hit_offer
        prompt = await save_movement_hit_offer(db, session, combat, actor, context, result)
    if prompt:
        return {'attacker': actor.name, 'target': target['name'], 'reaction_prompt': prompt,
            'result': {'actor_id': actor_id, 'target_id': target_id, 'attack_result': deepcopy(result.attack_roll),
                'damage': 0, 'awaiting_attack': True, 'reaction_used': True,
                'narration': f'{actor.name}的借机攻击等待战技选择；目标尚未离开触及范围。'}}
    paid = context.get('attack_maneuver') or {}
    if paid.get('name') == 'lunging' and not (hit_pending or {}).get('maneuver_damage'):
        from services.combat_attack_maneuver_service import roll_attack_maneuver_damage
        hit_pending = {**(hit_pending or {}), 'maneuver': paid, 'is_crit': bool(result.attack_roll.get('is_crit'))}
        if result.attack_roll['hit']:
            hit_pending['maneuver_damage'] = roll_attack_maneuver_damage(hit_pending)
    if allow_incoming_reactions and not paid_enemy_damage:
        from services.combat_weapon_dice_choice_service import offer_movement_choice
        prompt = offer_movement_choice(session, combat, actor, context, result, hit_pending=hit_pending)
        if prompt:
            return {'attacker': actor.name, 'target': target['name'], 'reaction_prompt': prompt,
                'result': {'actor_id': actor_id, 'target_id': target_id, 'damage': 0, 'awaiting_attack': True,
                    'reaction_used': True, 'narration': f'{actor.name}的借机攻击等待巨武器逐骰选择。'}}
    extra_damage_notes = []
    maneuver_effect = None
    damage_evidence = {}
    absorb_effect = (frame or {}).get('enemy_absorb_effect')
    target_state = None
    if result.attack_roll['hit']:
        if paid_enemy_damage:
            components = paid_enemy_damage['components']
            extra_damage_notes = paid_enemy_damage['extra_damage_notes']
        else:
            if hit_pending and hit_pending.get('maneuver_damage'):
                dice = hit_pending['maneuver_damage']
                result.damage += dice['total']
                extra_damage_notes.append(f"{dice['label']}+{dice['total']}")
            await _add_sneak_attack(db, session, combat, actor, target, enemies, context['positions'], result, extra_damage_notes)
            record_eldritch_strike(actor, combat, target_id)
            sustained = apply_sustained_damage_effects(damage=result.damage, extra_damage_notes=extra_damage_notes,
                attacker_id=actor_id, sustained_context=context.get('_sustained_damage_context'),
                attacker_concentration=getattr(actor, 'concentration', None), target_conditions=context['target_conditions'],
                target_id=target_id, target_is_enemy=True, enemies=enemies,
                weapon_damage_type=getattr(result, 'damage_type', None) or context['attack_attacker_derived'].get('damage_type', 'piercing'),
                weapon_magical=(context['attack_attacker_derived'].get('_weapon_profile') or {}).get('magical'),
                apply_damage_with_resistance=lambda amount, *_args: amount, is_crit=bool(result.attack_roll.get('is_crit')))
            rider = apply_absorb_elements_damage_rider(attacker=actor, combat=combat, damage=sustained.damage,
                extra_damage_notes=sustained.extra_damage_notes, is_ranged=False,
                target_id=target_id, target_is_enemy=True, enemies=enemies,
                apply_damage_with_resistance=lambda amount, *_args: amount, is_crit=bool(result.attack_roll.get('is_crit')))
            components = (*sustained.damage_components, *rider.damage_components)
            extra_damage_notes = rider.extra_damage_notes
            from services.combat_reaction_service import ABSORB_ELEMENTS_DAMAGE_TYPES
            if allow_incoming_reactions and any(part['damage_type'] in ABSORB_ELEMENTS_DAMAGE_TYPES
                    and part['damage'] > 0 for part in components):
                from services.combat_movement_hit_maneuver_service import capture_opportunity_enemy_hit
                from services.ready_enemy_weapon_shield_service import stage_enemy_weapon_absorb

                paid_frame = capture_opportunity_enemy_hit(combat, actor, context, result)
                if hit_pending:
                    paid_frame['hit_pending'] = deepcopy(hit_pending)
                paid_frame['paid_enemy_damage'] = {'extra_damage_notes': deepcopy(extra_damage_notes)}
                waiting, absorb_effect = await stage_enemy_weapon_absorb(db, session, combat, actor,
                    frame=paid_frame, damage_components=components)
                if waiting:
                    raw_damage = sum(part['damage'] for part in components)
                    return {'attacker': actor.name, 'target': target['name'], 'reaction_prompt': waiting,
                        'result': {'actor_id': actor_id, 'target_id': target_id, 'attack_result': deepcopy(result.attack_roll),
                            'damage': 0, 'raw_damage': raw_damage, 'damage_roll': deepcopy(result.damage_roll),
                            'awaiting_attack': True, 'pending_damage': True, 'pending_counterspell': True,
                            'reaction_used': True,
                            'narration': f'{target["name"]}施放吸收元素，原借机攻击等待反制。'}}
                if absorb_effect:
                    enemies[:] = (session.game_state or {}).get('enemies', enemies)
                    target = next(enemy for enemy in enemies if str(enemy['id']) == target_id)
        from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
        resolution = resolve_typed_damage_resistance(target, components)
        result.damage = resolution['damage']
        damage_evidence = {**unknown_origin_fields(resolution), 'raw_damage': resolution['raw_damage'],
            'damage_components': list(components), 'damage_resolution_components': resolution['components']}
        from services.combat_enemy_damage_service import apply_enemy_injury
        injury = await apply_enemy_injury(db, session=session, enemy=target,
            enemies=enemies, damage=result.damage, combat=combat)
        target_state = injury['target_state']
        if hit_pending and hit_pending.get('maneuver'):
            from services.combat_maneuver_save_service import apply_maneuver_condition
            maneuver_effect = await apply_maneuver_condition(db, session=session, combat=combat,
                pending=hit_pending, enemies=enemies, target_state=None)
        session.game_state = {**(session.game_state or {}), 'enemies': enemies}
        flag_modified(session, 'game_state')
    narration = svc._build_narration(actor.name, target['name'], result.attack_roll, result.damage)
    precision = result.attack_roll.get('precision_attack')
    if precision:
        narration += f" 精准攻击：{precision['original_total']}＋{precision['roll']}＝{result.attack_roll['attack_total']}。"
    if maneuver_effect:
        narration += f" {maneuver_effect['narration']}"
    movement_stop = context['sentinel_stop'] if result.attack_roll['hit'] else None
    if not movement_stop and maneuver_effect and maneuver_effect.get('condition') == 'prone':
        from services.dnd_rules import normalize_conditions
        if 'prone' not in normalize_conditions(context['target_conditions']):
            # Stop before another reactor is offered an attack for a cancelled step.
            movement_stop = {'reason': 'prone', 'to': dict(old_pos)}
    from services.combat_movement_sweeping_service import start_movement_sweep
    sweeping, sweeping_prompt = await start_movement_sweep(db, session=session, combat=combat, actor=actor,
        pending=hit_pending)
    from services.combat_movement_pushing_service import start_movement_push
    pushing, pushing_prompt = await start_movement_push(db, session=session, combat=combat, actor=actor,
        pending=hit_pending, enemies=enemies)
    if pushing:
        maneuver_effect = pushing
        narration += f" {pushing['narration']}"
        if pushing.get('distance_ft'):
            movement_stop = {'reason': 'displaced', 'to': deepcopy(combat.entity_positions[target_id])}
    from services.combat_movement_maneuvering_service import start_movement_maneuvering
    maneuvering_prompt = await start_movement_maneuvering(db, session=session, combat=combat, actor=actor, pending=hit_pending)
    result_payload = {**result.to_dict(), **damage_evidence,
        'actor_id': actor_id, 'target_id': target_id, 'narration': narration}
    if target_state:
        result_payload['target_state'] = target_state
    if sweeping:
        result_payload['sweeping_attack'] = sweeping
    if hit_pending and hit_pending.get('maneuver'):
        result_payload.update(maneuver=deepcopy(hit_pending['maneuver']), maneuver_effect=maneuver_effect,
            maneuver_damage=deepcopy(hit_pending.get('maneuver_damage')))
    if movement_stop:
        result_payload['movement_stop'] = movement_stop
    defense_effect = absorb_effect or context.get('opportunity_enemy_shield_effect')
    if defense_effect:
        result_payload['reaction_effect'] = deepcopy(defense_effect)
    return {'attacker': actor.name, 'target': target['name'], 'result': result_payload,
        'reaction_prompt': maneuvering_prompt or pushing_prompt or sweeping_prompt,
        'extra_damage_notes': extra_damage_notes,
        'log': GameLog(session_id=session.id, role='player' if actor_id == str(session.player_character_id) else f'companion_{actor.name}',
            content=f'⚔️ 借机攻击！{narration}', log_type='combat', dice_result={'attack': result.attack_roll,
                'damage': result.damage, 'opportunity': True, 'movement_stop': movement_stop,
                **damage_evidence,
                **({'reaction_effect': deepcopy(defense_effect)} if defense_effect else {}),
                'maneuver': deepcopy((hit_pending or {}).get('maneuver')), 'maneuver_effect': maneuver_effect,
                'maneuver_damage': deepcopy((hit_pending or {}).get('maneuver_damage'))})}


def _sentinel_movement_stop(
    *,
    attacker: Any,
    target_name: str,
    old_pos: dict[str, Any],
    new_pos: dict[str, Any],
    attack_hit: bool,
) -> dict[str, Any] | None:
    if not attack_hit or not _has_sentinel(attacker):
        return None
    attacker_name = _actor_name(attacker)
    return {
        "type": "sentinel",
        "applied": True,
        "attacker": attacker_name,
        "target": target_name,
        "from": dict(old_pos),
        "attempted_to": dict(new_pos),
        "to": dict(old_pos),
        "movement_used_to_max": True,
    }


def _has_sentinel(actor: Any) -> bool:
    derived = _actor_field(actor, "derived") or {}
    if has_feat_effect(derived, "Sentinel", "sentinel"):
        return True
    if bool(get_feat_list_effect_value(_actor_field(actor, "feats"), "Sentinel", "sentinel", False)):
        return True
    return any(_is_sentinel_entry(entry) for entry in _actor_entries(actor, ("traits", "features")))


def _is_sentinel_entry(entry: Any) -> bool:
    if isinstance(entry, str):
        return entry.strip().lower() == "sentinel"
    if not isinstance(entry, dict):
        return False
    if str(entry.get("name") or "").strip().lower() != "sentinel":
        return False
    effects = entry.get("effects")
    if isinstance(effects, dict):
        return bool(effects.get("sentinel"))
    return True


def _actor_entries(actor: Any, keys: tuple[str, ...]) -> list[Any]:
    entries: list[Any] = []
    for key in keys:
        value = _actor_field(actor, key)
        if isinstance(value, dict):
            entries.extend(value.values())
        elif isinstance(value, (list, tuple, set)):
            entries.extend(value)
    return entries


def _actor_field(actor: Any, key: str) -> Any:
    if isinstance(actor, dict):
        return actor.get(key)
    return getattr(actor, key, None)


def _actor_name(actor: Any) -> str:
    return str(_actor_field(actor, "name") or "Sentinel")


async def _available_character_attack(db, session, combat, actor):
    from services.weapon_grip_service import attack_hand_extras
    from services.combat_weapon_profile_service import character_attack_profile
    from services.combat_attack_roll_service import CombatAttackRollError
    derived = {**get_effective_derived(actor), '_attack_extra_hands': await attack_hand_extras(db, session, combat, actor)}
    if derived.get('natural_weapon_damage'):
        return derived
    try:
        return character_attack_profile(actor, derived)
    except CombatAttackRollError:
        return None  # No illegal attack or spent reaction when the second hand is occupied.


async def _add_sneak_attack(db, session, combat, actor, target, enemies, positions, result, notes):
    from services.dnd_rules import _normalize_class
    if _normalize_class(getattr(actor, 'char_class', '')) != 'Rogue':
        return
    from services.combat_sneak_attack_service import capture_sneak_context, roll_sneak_attack
    from services.combat_weapon_profile_service import character_attack_profile
    derived = character_attack_profile(actor, get_effective_derived(actor))
    context = await capture_sneak_context(db, session=session, combat=combat, actor=actor,
        target_id=target['id'], target_is_enemy=True, enemies=enemies, positions=positions,
        profile=derived['_weapon_profile'], attack_roll=result.attack_roll)
    sneak = roll_sneak_attack(actor, context, is_crit=bool(result.attack_roll.get('is_crit')))
    if sneak:
        result.damage += sneak['damage']
        notes.append(sneak['note'])
