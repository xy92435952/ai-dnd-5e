"""Combat Legendary Action endpoints."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from services.armor_proficiency_service import armor_roll_context
from services.character_control_service import character_operator
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from api.combat._shared import (
    _assert_ai_combat_driver,
    _broadcast_combat,
    _build_combat_snapshot,
    _clear_active_ai_control_prompt,
    _project_combat_event_for_user,
)
from api.deps import assert_session_access, entity_snapshot, get_session_or_404, get_user_id
from database import get_db
from models import Character, GameLog
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.combat_condition_immunity_service import is_condition_immune, normalize_condition
from services.combat_concentration_effect_service import clear_concentration_effects_for_caster
from services.combat_concentration_service import break_concentration_if_incapacitated, do_concentration_check
from services.combat_legendary_action_service import spend_legendary_action
from services.combat_command_service import remember_combat_response
from services.combat_boss_command_service import (
    BossWindowRequest, prepare_boss_command, skip_boss_window, boss_command_key, boss_command_payload,
)
from services.combat_incoming_attack_service import capture_incoming_hit, offer_incoming_reaction, settle_incoming_hit
from services.combat_outcome_service import check_and_cleanup_combat_outcome
from services.combat_ready_spell_concentration_service import clear_ready_spell_for_lost_concentration
from services.combat_resistance_service import resolve_typed_damage_resistance, unknown_origin_fields
from services.combat_damage_origin_service import magical_origin, enemy_attack_origin, damage_origin_fields
from services.combat_service import CombatService
from services.combat_temporary_hp_service import build_character_target_state
from services.dnd_rules import (
    apply_character_damage,
    get_life_state,
    roll_attack,
    roll_dice,
    roll_saving_throw,
)
from services.session_access_service import assert_character_in_session
from services.state_revision_service import commit_revisioned, combat_revision_after_commit

svc = CombatService()

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


class LegendaryActionRequest(BossWindowRequest):
    actor_id: str
    action_id: str | None = None
    target_id: str | None = None
    target_ids: list[str] | None = None


@router.post("/combat/{session_id}/legendary-action", response_model=CombatActionResult)
async def use_legendary_action(
    session_id: str,
    req: LegendaryActionRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Resolve a Legendary Action and spend its resource in the same transaction."""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)
    combat, window, replay = await prepare_boss_command(db, session, req, kind="legendary")
    if replay is not None:
        return await _project_combat_event_for_user(db, session, user_id, replay)

    state = dict(session.game_state or {})
    enemies = list(state.get("enemies") or [])
    actor = next((enemy for enemy in enemies if str(enemy.get("id")) == str(req.actor_id)), None)
    if not actor:
        raise HTTPException(404, "Legendary Action actor not found")
    if int(actor.get("hp_current", 0) or 0) <= 0:
        raise HTTPException(400, "Defeated enemies cannot use Legendary Actions")

    spent = spend_legendary_action(actor, window["selected_action_id"])
    if not spent.get("spent"):
        raise HTTPException(400, _legendary_action_error(spent))

    from services.combat_damage_origin_service import capture_enemy_attack_origin
    action = spent["action"]
    if _is_attack_legendary_action(action) and not _is_save_legendary_action(action):
        action = capture_enemy_attack_origin(actor, action)
    spent = {**spent, 'action': action}
    target_ids = window["selected_target_ids"]

    # Publish the spent resource before resolving effects. Concentration cleanup
    # and retaliation may replace game_state; never overwrite that newer state.
    state["enemies"] = enemies
    session.game_state = state
    flag_modified(session, "game_state")
    from services.combat_boss_save_damage_service import begin
    saved_damage = await begin(db, session=session, combat=combat, req=req,
        actor=actor, spent=spent, target_ids=target_ids, kind='legendary', user_id=user_id)
    if saved_damage is not None:
        return saved_damage
    from services.combat_legendary_continuation_service import prepare_legendary_attack, track_legendary_effect
    effect = await prepare_legendary_attack(db, session=session, combat=combat, actor=actor,
        req=req, spent=spent, target_ids=target_ids)
    if effect is None:
        effect = await _resolve_legendary_action_effect(
            db,
            session=session,
            session_id=session_id,
            combat=combat,
            actor=actor,
            enemies=enemies,
            action=action,
            target_id=target_ids[0] if target_ids else None,
            target_ids=target_ids,
            boss_command={'kind': 'legendary', 'request': req.model_dump(), 'spent': spent,
                'source_id': str(actor['id']), 'source': actor},
        )
    await track_legendary_effect(db, combat, str(actor['id']), effect)
    return await _finish_legendary_action(db, session=session, combat=combat, req=req,
        actor=actor, spent=spent, effect=effect, user_id=user_id,
        waiting_for_shield=bool(effect['response'].get('pending_counterspell')))


async def _finish_legendary_action(db, *, session, combat, req, actor, spent, effect, user_id,
        defer_returns=False, waiting_for_shield=False):
    """Publish an already paid action; continuations must never spend it again."""
    session_id = str(session.id)
    action = spent['action']
    actor_id = str(actor['id'])
    actor_name = str(actor.get('name') or 'Enemy')
    uses = int(actor.get('legendary_action_uses', 0) or 0)
    remaining = int(actor.get('legendary_action_uses_remaining', 0) or 0)
    cost = int(spent.get('cost', 1) or 1)
    action_name = str(action.get('name') or 'Legendary Action')
    description = str(action.get('description') or action.get('effect') or '').strip()
    flag_modified(session, "game_state")
    _clear_active_ai_control_prompt(session)
    combat_over, outcome = False, None
    if not waiting_for_shield:
        combat_over, outcome = await check_and_cleanup_combat_outcome(
            db, session=session, session_id=session_id,
            enemies=list((session.game_state or {}).get("enemies", [])),
            check_combat_over=svc.check_combat_over,
        )

    actor_state = {
        "target_id": actor_id,
        "target_name": actor_name,
        "legendary_action_uses": uses,
        "legendary_action_uses_remaining": remaining,
        "legendary_actions": actor.get("legendary_actions") or [],
    }
    target_state = effect.get("target_state") or actor_state
    narration = _build_legendary_action_narration(
        actor_name=actor_name,
        action_name=action_name,
        cost=cost,
        remaining=remaining,
        uses=uses,
        description=description,
        effect=effect,
    )

    dice_result = {
        "type": "legendary_action",
        "actor_id": actor_id,
        "actor_name": actor_name,
        "action_id": action.get("id"),
        "action_name": action_name,
        "cost": cost,
        "remaining": remaining,
        "uses": uses,
        "description": description,
        **effect.get("dice_result", {}),
    }
    if effect.get("target_id"):
        dice_result["target_id"] = effect["target_id"]
        dice_result["target_name"] = effect.get("target_name")
    if not waiting_for_shield:
        db.add(GameLog(
            session_id=session_id,
            role="system",
            content=narration,
            log_type="combat",
            dice_result=dice_result,
        ))
    if effect.get("concentration_log"):
        db.add(effect["concentration_log"])
    for concentration_log in effect.get("concentration_logs") or []:
        if concentration_log and concentration_log is not effect.get("concentration_log"):
            db.add(concentration_log)
    combat_snapshot = await _build_combat_snapshot(db, session, combat, viewer_character_id=set()) if not combat_over else None
    revision = combat_revision_after_commit(db, session)
    if combat_snapshot:
        combat_snapshot["combat_revision"] = revision
    response = {
        "success": True,
        "action": "legendary_action",
        "actor_id": actor_id,
        "actor_name": actor_name,
        "target_id": effect.get("target_id"),
        "target_name": effect.get("target_name"),
        "hp_before": effect.get("hp_before"),
        "target_new_hp": effect.get("target_new_hp"),
        "narration": narration,
        "log_msg": narration,
        "dice_result": dice_result,
        "special_action": dice_result,
        "actor_state": actor_state,
        "target_state": target_state,
        "combat": combat_snapshot,
        "combat_over": combat_over,
        "outcome": outcome,
        "legendary_action": dice_result,
    }
    response.update(effect.get("response", {}))
    response.update(window_id=req.window_id, combat_id=req.combat_id, combat_revision=revision)
    if not (defer_returns or waiting_for_shield):
        from services.combat_banishment_return_boss_service import begin_boss_return
        response = await begin_boss_return(db, session=session, combat=combat, req=req,
            kind='legendary', actor_id=actor_id, response=response)
        combat_over, outcome, combat_snapshot = response['combat_over'], response['outcome'], response['combat']
        dice_result = response['dice_result']
        target_state = response['target_state']
        from services.combat_legendary_turn_boundary_service import (
            finish_legendary_turn_boundary, refresh_legendary_boundary_target,
        )
        start = await finish_legendary_turn_boundary(db, session, combat, req.window_id,
            waiting=bool(response.get('combat_over') or response.get('pending_save')
                or response.get('reaction_prompt') or response.get('pending_return_placement')))
        if start:
            response.update(start)
            await refresh_legendary_boundary_target(db, session, response)
            target_state = response['target_state']
            combat_over, outcome = start['combat_over'], start['outcome']
            combat_snapshot = None if combat_over else await _build_combat_snapshot(db, session, combat, viewer_character_id=set())
            if combat_snapshot:
                combat_snapshot['combat_revision'] = revision
            response['combat'] = combat_snapshot
    remember_combat_response(session, key=boss_command_key(req, "legendary"), combat_id=req.combat_id,
        actor_id=actor_id, payload=boss_command_payload(req, kind="legendary", skip=False), response=response)
    await commit_revisioned(db, session, session_changed=bool(combat_over or waiting_for_shield), combat_changed=True)
    await db.refresh(session)

    response_fields = response
    await _broadcast_combat(
        session,
        None if combat_over else combat,
        CombatUpdate(
            combat=combat_snapshot,
            combat_over=combat_over,
            outcome=outcome,
            actor_id=actor_id,
            actor_name=actor_name,
            narration=narration,
            action="legendary_action",
            legendary_action=dice_result,
            target_id=effect.get("target_id"),
            target_name=effect.get("target_name"),
            target_new_hp=response_fields.get("target_new_hp"),
            target_state=target_state,
            actor_state=actor_state,
            player_targeted=response_fields.get("player_targeted", False),
            player_can_react=response_fields.get("player_can_react", False),
            reaction_prompt=response_fields.get("reaction_prompt"),
            save=response_fields.get("save"),
            damage=response_fields.get("damage"),
            total_damage=response_fields.get("total_damage"),
            damage_roll=response_fields.get("damage_roll"),
            damage_type=response_fields.get("damage_type"),
            target_results=response_fields.get("target_results") or [],
            aoe_results=response_fields.get("aoe_results") or [],
            concentration_check=response_fields.get("concentration_check"),
            concentration_checks=response_fields.get("concentration_checks") or [],
            concentration_effect_updates=response_fields.get("concentration_effect_updates") or [],
            dice_result=dice_result,
            special_action=dice_result,
            **{field: response_fields[field] for field in ('next_turn_index', 'round_number', 'turn_start_hazard',
                'turn_start_recovery', 'turn_start_hazard_log', 'expired_ready_action', 'ready_action_expired_log',
                'confusion_turn', 'pending_damage', 'pending_defense', 'pending_counterspell',
                'reaction_effect') if field in response_fields},
            **({name: response.get(name) for name in ('return_boss', 'banishment_return',
                'pending_save', 'awaiting_attack', 'awaiting_reaction')} if response.get('return_boss') else
                {name: response_fields[name] for name in ('pending_save', 'awaiting_attack') if name in response_fields}),
        ),
        db=db,
    )

    return await _project_combat_event_for_user(db, session, user_id, response)


@router.post("/combat/{session_id}/legendary-action/skip", response_model=CombatActionResult)
async def skip_legendary_action(
    session_id: str,
    req: BossWindowRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)
    return await skip_boss_window(db, session, req, kind="legendary", user_id=user_id)


async def _resolve_legendary_action_effect(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    combat,
    actor: dict,
    enemies: list[dict],
    action: dict,
    target_id: str | None,
    target_ids: list[str] | None = None,
    boss_command: dict | None = None,
) -> dict:
    target_ids = _normalize_target_ids(target_ids or ([target_id] if target_id else []))
    if _is_save_legendary_action(action):
        if len(target_ids) > 1:
            return await _resolve_legendary_save_many(
                db,
                session=session,
                session_id=session_id,
                combat=combat,
                actor=actor,
                enemies=enemies,
                action=action,
                target_ids=target_ids,
            )
        if not target_ids:
            raise HTTPException(400, "Legendary Action save requires a target")
        return await _resolve_legendary_save(
            db,
            session=session,
            session_id=session_id,
            combat=combat,
            actor=actor,
            enemies=enemies,
            action=action,
            target_id=target_ids[0],
        )

    if not _is_attack_legendary_action(action):
        return {
            "dice_result": {"resolution": "utility"},
            "response": {"resolution": "utility"},
        }

    if not target_ids:
        raise HTTPException(400, "Legendary Action attack requires a target")

    return await _resolve_legendary_attack(
        db,
        session=session,
        session_id=session_id,
        combat=combat,
        actor=actor,
        enemies=enemies,
        action=action,
        target_id=target_ids[0],
        boss_command=boss_command,
    )


async def _resolve_legendary_attack(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    combat,
    actor: dict,
    enemies: list[dict],
    action: dict,
    target_id: str,
    boss_command: dict | None = None,
) -> dict:
    target_character = await db.get(Character, target_id)
    target_enemy = None
    if target_character:
        await assert_character_in_session(target_character, session, db)
        target_snapshot = entity_snapshot(target_character, is_enemy=False)
        target_name = target_character.name
        hp_before = int(target_character.hp_current or 0)
    else:
        target_enemy = next((enemy for enemy in enemies if str(enemy.get("id")) == str(target_id)), None)
        if not target_enemy:
            raise HTTPException(404, "Legendary Action target not found")
        target_snapshot = _enemy_attack_target_snapshot(target_enemy)
        target_name = str(target_enemy.get("name") or "target")
        hp_before = int(target_enemy.get("hp_current", 0) or 0)

    if hp_before <= 0:
        raise HTTPException(400, "Legendary Action target is already defeated")

    from services.combat_turn_state_service import get_turn_state
    protection = (get_turn_state(combat, actor['id']).get('pending_legendary_resolution') or {}).get('protection') or {}

    attack_bonus = (
        _first_int(action, "attack_bonus", "to_hit", "hit_bonus", "attack_mod")
        if isinstance(action, dict)
        else None
    )
    if attack_bonus is None:
        attack_bonus = (
            _first_int(actor, "attack_bonus", "to_hit", "hit_bonus", "attack_mod")
            or _first_int(actor.get("derived") or {}, "attack_bonus")
            or 3
        )
    attacker = {
        "id": str(actor.get("id") or ""),
        "name": str(actor.get("name") or "Enemy"),
        "conditions": actor.get("conditions") or [],
        "condition_durations": actor.get("condition_durations") or {},
        "derived": {
            **(actor.get("derived") or {}),
            "attack_bonus": attack_bonus,
            "ranged_attack_bonus": attack_bonus,
        },
    }
    from services.combat_condition_service import get_attack_modifier_sources, get_defense_modifier_sources
    from services.combat_fear_service import fear_in_sight
    own_adv, own_dis = get_attack_modifier_sources(
        attacker['conditions'], actor, target_id=target_id,
        fear_visible=await fear_in_sight(db, actor, combat=combat, session=session))
    from services.armor_proficiency_service import ARMOR_ROLL_REASON, armor_roll_disadvantage
    from services.combat_enemy_weapon_service import enemy_weapon_ability
    if armor_roll_disadvantage(actor, enemy_weapon_ability(action)):
        own_dis.append(ARMOR_ROLL_REASON)
    target_adv, target_dis = get_defense_modifier_sources(target_snapshot.get('conditions') or [])
    positions = combat.entity_positions or {}
    source_pos, target_pos = positions.get(str(actor['id'])), positions.get(str(target_id))
    if source_pos and target_pos and max(abs(source_pos['x'] - target_pos['x']), abs(source_pos['y'] - target_pos['y'])) > 1:
        if 'target prone' in target_adv:
            target_adv.remove('target prone')
            target_dis.append('target prone at range')
    advantage_sources, disadvantage_sources = [*own_adv, *target_adv], [*own_dis, *target_dis]
    if protection.get('effect'):
        disadvantage_sources.append('protection fighting style')
    from services.combat_distracting_service import consume_distracting
    if await consume_distracting(db, session=session, combat=combat, target_id=target_id, attacker_id=actor.get('id'), enemies=enemies):
        advantage_sources.append('distracting attack')
    advantage, disadvantage = bool(advantage_sources), bool(disadvantage_sources)
    attack_roll = roll_attack(
        attacker,
        target_snapshot,
        is_ranged=_is_ranged_legendary_action(action),
        advantage=advantage, disadvantage=disadvantage,
    )
    attack_roll.update({
        'advantage': advantage and not disadvantage, 'disadvantage': disadvantage and not advantage,
        'advantage_sources': advantage_sources, 'disadvantage_sources': disadvantage_sources,
        "attacker_id": str(actor.get("id") or ""),
        "attacker_name": str(actor.get("name") or "Enemy"),
        "target_id": target_id,
        "target_name": target_name,
    })
    if protection.get('effect'):
        attack_roll['protection'] = protection['effect']

    damage_dice = _first_text(action, "damage_dice", "damage") or _first_text(actor, "damage_dice") or "1d6"
    damage_type = _first_text(action, "damage_type", "type") or _first_text(actor, "damage_type") or ""
    if target_enemy is not None:
        shield_effect = reaction_prompt = None
        if boss_command is not None and attack_roll.get("hit"):
            from services.combat_enemy_boss_shield_service import offer_enemy_boss_shield

            attack_roll, shield_effect, reaction_prompt = await offer_enemy_boss_shield(
                db, session, combat, boss_command, target_enemy, attack_roll,
                damage_dice=damage_dice, damage_type=damage_type)
        return await settle_legendary_enemy_attack(db, session=session, combat=combat, action=action,
            target=target_enemy, attack_roll=attack_roll, damage_dice=damage_dice, damage_type=damage_type,
            shield_effect=shield_effect, reaction_prompt=reaction_prompt)

    damage_roll = None
    rolled_damage = 0
    applied_damage = 0
    target_state = None
    concentration_check = None
    reaction_prompt = None
    origin_components = []
    if attack_roll.get("hit"):
        damage_roll = _roll_legendary_attack_damage(damage_dice, attack_roll)
        rolled_damage = int(damage_roll.get("total", 0) or 0)
        pending = capture_incoming_hit(target_character,
            attacker_id=str(actor["id"]), attacker_name=attacker["name"],
            attack_roll=attack_roll, damage=rolled_damage, damage_type=damage_type,
            damage_components=[{"damage": rolled_damage, "damage_type": damage_type, "magical": enemy_attack_origin(action)}],
            is_ranged=_is_ranged_legendary_action(action))
        reaction_prompt = await offer_incoming_reaction(db, session, combat, target_character, pending)
        if reaction_prompt:
            target_state = build_character_target_state(target_character)
            target_state["target_name"] = target_name
        else:
            settled = await settle_incoming_hit(db, session, combat, target_character, pending)
            origin_components = settled.get('damage_resolution_components') or []
            applied_damage = settled["damage"]
            target_state = settled["target_state"]
            concentration_check = settled["concentration_check"]
            reaction_prompt = settled["reaction_prompt"]

    if not attack_roll.get('hit'):
        from services.combat_riposte_service import offer_riposte
        reaction_prompt = await offer_riposte(db, session, combat, target_character,
            attacker_id=str(actor['id']), attacker_name=attacker['name'], attack=attack_roll,
            is_ranged=_is_ranged_legendary_action(action))
    return _legendary_attack_effect(action=action, attack_roll=attack_roll, damage_dice=damage_dice,
        damage_type=damage_type, damage_roll=damage_roll, applied_damage=applied_damage, hp_before=hp_before,
        player_targeted=bool(await character_operator(db, session, target_character)),
        reaction_prompt=reaction_prompt, target_state=target_state, concentration_check=concentration_check,
        origin_components=origin_components)


def _roll_legendary_attack_damage(damage_dice, attack_roll):
    damage_roll = roll_dice(damage_dice)
    crit_expr = _critical_damage_dice(damage_dice) if attack_roll.get("is_crit") else None
    if not crit_expr:
        return damage_roll
    extra = roll_dice(crit_expr)
    return {**damage_roll, "total": int(damage_roll.get("total", 0) or 0) + int(extra.get("total", 0) or 0),
        "crit_extra": int(extra.get("total", 0) or 0), "crit_extra_roll": extra}


async def settle_legendary_enemy_attack(db, *, session, combat, action, target, attack_roll,
        damage_dice, damage_type, shield_effect=None, reaction_prompt=None):
    # The active Counterspell window leaves the original damage unrolled.
    from services.combat_enemy_damage_service import apply_enemy_injury

    hp_before = int(target.get("hp_current", 0) or 0)
    damage_roll = concentration_check = None
    applied_damage = 0
    origin_components = []
    cancelled = bool((shield_effect or {}).get('cancelled'))
    target_state = _enemy_target_state(target) if shield_effect or reaction_prompt else None
    if attack_roll.get("hit") and not (reaction_prompt or cancelled):
        damage_roll = _roll_legendary_attack_damage(damage_dice, attack_roll)
        rolled_damage = int(damage_roll.get("total", 0) or 0)
        resolution = resolve_typed_damage_resistance(target, [{"damage": rolled_damage,
            "damage_type": damage_type, "magical": enemy_attack_origin(action)}])
        applied_damage = resolution['damage']
        origin_components = unknown_origin_fields(resolution).get('damage_resolution_components', [])
        injury = await apply_enemy_injury(db, session=session, enemy=target, damage=applied_damage, combat=combat)
        target_state = injury['target_state']
        concentration_check = injury['concentration_check']
    result = _legendary_attack_effect(action=action, attack_roll=attack_roll, damage_dice=damage_dice,
        damage_type=damage_type, damage_roll=damage_roll, applied_damage=applied_damage, hp_before=hp_before,
        player_targeted=False, reaction_prompt=reaction_prompt, target_state=target_state,
        concentration_check=concentration_check, origin_components=origin_components)
    if shield_effect is not None:
        result['response']['reaction_effect'] = shield_effect
        result['dice_result']['reaction_effect'] = shield_effect
    if cancelled:
        result['response'].update(resolution='interrupted', hit=None, is_crit=None)
        result['dice_result'].update(resolution='interrupted', cancelled=True)
    if reaction_prompt:
        result['response'].update(pending_save=True, pending_defense=True, pending_damage=True, pending_counterspell=True)
    return result


def _legendary_attack_effect(*, action, attack_roll, damage_dice, damage_type, damage_roll, applied_damage,
        hp_before, player_targeted, reaction_prompt, target_state, concentration_check, origin_components):
    target_id, target_name = attack_roll['target_id'], attack_roll['target_name']
    awaiting_reaction = bool(reaction_prompt)
    rolled_damage = int((damage_roll or {}).get('total', 0) or 0)
    dice_result = {
        **({'damage_resolution_components': origin_components} if origin_components else {}),
        "resolution": "attack",
        "awaiting_reaction": awaiting_reaction,
        "target_id": target_id,
        "target_name": target_name,
        "attack": attack_roll,
        "damage": rolled_damage if attack_roll.get("hit") else 0,
        "total_damage": applied_damage if attack_roll.get("hit") else 0,
        "damage_roll": damage_roll,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(action),
    }
    response = {
        "resolution": "attack",
        **({'damage_resolution_components': origin_components} if origin_components else {}),
        "awaiting_reaction": awaiting_reaction,
        "hit": bool(attack_roll.get("hit")),
        "is_crit": bool(attack_roll.get("is_crit")),
        "damage": applied_damage if attack_roll.get("hit") else 0,
        "total_damage": applied_damage if attack_roll.get("hit") else 0,
        "damage_roll": damage_roll,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(action),
        "attack": attack_roll,
        "player_targeted": player_targeted,
        "player_can_react": awaiting_reaction,
        "reaction_prompt": reaction_prompt,
    }
    if target_state:
        response["target_state"] = target_state
    if concentration_check:
        response["concentration_check"] = concentration_check
    if target_state and target_state.get("concentration_effect_updates"):
        response["concentration_effect_updates"] = target_state["concentration_effect_updates"]
    return {
        "target_id": target_id,
        "target_name": target_name,
        "hp_before": hp_before,
        "target_new_hp": target_state.get("hp_current") if target_state else None,
        "target_state": target_state,
        "dice_result": dice_result,
        "response": response,
    }


async def capture_boss_save_damage(db, *, session, combat, actor, enemies, action, target_ids):
    """Capture a new elemental save event; the caller owns payment and its parent."""
    from services.combat_damage_service import normalize_damage_type
    if not _is_save_legendary_action(action):
        return None
    _, movement_steps = _legendary_movement(action)
    dice = _first_text(action, 'damage_dice', 'damage')
    if not movement_steps and not dice:
        dice = _first_text(actor, 'damage_dice')
    damage_type = normalize_damage_type(
        _first_text(action, 'damage_type', 'type') or _first_text(actor, 'damage_type'))
    if not movement_steps and (not dice or damage_type not in {'acid', 'cold', 'fire', 'lightning', 'thunder'}):
        return None
    rule = _legendary_save_rule(action)
    ids = _normalize_target_ids(target_ids)
    if not ids:
        raise HTTPException(400, 'Legendary Action save requires a target')
    targets = []
    for target_id in ids:
        character = await db.get(Character, target_id)
        if character:
            await assert_character_in_session(character, session, db)
            target = character
            snapshot = entity_snapshot(character, is_enemy=False)
            hp = int(character.hp_current or 0)
        else:
            target = next((row for row in enemies if str(row.get('id')) == target_id), None)
            if target is None:
                raise HTTPException(404, 'Legendary Action target not found')
            snapshot = _enemy_attack_target_snapshot(target)
            hp = int(target.get('hp_current', 0) or 0)
        if hp <= 0:
            raise HTTPException(400, 'Legendary Action target is already defeated')
        targets.append((target_id, character is not None, deepcopy(snapshot), target, hp))
    roll = roll_dice(dice) if dice else None
    raw = int(roll.get('total', 0) or 0) if roll else 0
    half = _half_on_save(action)
    events = []
    for target_id, is_character, snapshot, target, hp in targets:
        save = roll_saving_throw({**snapshot, **armor_roll_context(target)},
            rule['save_ability'], rule['save_dc'])
        damage = (raw // 2 if half else 0) if save.get('success') else raw
        events.append({'target_id': target_id, 'target_type': 'character' if is_character else 'enemy',
            'target_snapshot': snapshot, 'hp_before': hp, 'damage_type': damage_type,
            'damage': damage, 'save_result': deepcopy(save), 'defense_resolved': False})
    return {'ability': {**deepcopy(action), 'damage_dice': dice, 'damage_type': damage_type},
        'damage_dice': dice, 'damage_type': damage_type, 'damage_roll': deepcopy(roll),
        'base_damage': raw, 'half_on_save': half, 'targets': events}


def _boss_save_effect(frame, prompt=None):
    rows = deepcopy([event['result'] for event in frame['targets']])
    primary = rows[0]
    failed = sum(not bool(row['save'].get('success')) for row in rows)
    total = sum(row['damage'] for row in rows)
    effects = [effect for row in rows for effect in
        (row, (row.get('forced_movement') or {}).get('fall') or {})]
    checks = [effect['concentration_check'] for effect in effects if effect.get('concentration_check')]
    updates = [update for effect in effects for update in effect.get('concentration_effect_updates') or []]
    fields = {'resolution': 'save', 'save': primary['save'], 'save_success': failed == 0,
        'target_results': rows, 'target_count': len(rows), 'save_failed_count': failed,
        'save_succeeded_count': len(rows) - failed, 'base_damage': frame['base_damage'],
        'damage': total, 'total_damage': total, 'damage_roll': deepcopy(frame['damage_roll']),
        'damage_dice': frame['ability']['damage_dice'], 'damage_type': frame['ability']['damage_type'],
        'half_on_save': _half_on_save(frame['ability']), **damage_origin_fields(frame['ability'])}
    if len(rows) == 1:
        fields.update(damage_after_save=primary['damage_after_save'],
            condition_result=primary.get('condition_result'), forced_movement=primary.get('forced_movement'),
            **unknown_origin_fields(primary))
    response = {**fields, 'aoe_results': rows, 'concentration_checks': checks,
        'concentration_check': checks[0] if checks else None, 'concentration_effect_updates': updates,
        'pending_concentration': bool(prompt), 'pending_save': bool(prompt),
        'awaiting_reaction': bool(prompt), 'reaction_prompt': prompt}
    return {'target_id': primary['target_id'], 'target_name': primary['target_name'],
        'hp_before': primary['hp_before'], 'target_new_hp': primary['target_new_hp'],
        'target_state': primary['target_state'], 'response': response,
        'dice_result': {**fields, 'aoe': rows, 'targets': rows}}


async def _prepare_boss_target_aftermath(db, session, combat, frame):
    from services.combat_boss_save_damage_service import save_boss_frame
    from services.combat_core_spell_service import resolve_target
    from services.combat_enemy_damage_service import apply_enemy_injury
    from services.combat_recharge_sequence_service import advance_recharge_concentration

    event = frame['targets'][frame['target_index']]
    enemies = list((session.game_state or {}).get('enemies') or [])
    target = await resolve_target(db, enemies, event['target_id'])
    if target is None:
        raise HTTPException(409, '原传奇／巢穴伤害受术者缺失，请恢复原存档。')
    if isinstance(target, dict) and not event.get('concentration_done'):
        injury = await apply_enemy_injury(db, session=session, combat=combat, enemy=target,
            enemies=enemies, damage=event['result']['damage'], injury=event['enemy_injury'])
        event['result'].update({**injury['target_state'],
            'target_state': deepcopy(injury['target_state']),
            'concentration_check': deepcopy(injury['concentration_check'])})
        event['concentration_done'] = True
    prompt = await advance_recharge_concentration(db, session, combat, frame, event,
        source='boss_save_damage')
    if prompt or event.get('consequences_done') or event.get('initial_consequences_done'):
        return target, prompt
    result = event['result']
    condition = await _apply_legendary_condition_to_target(db, session=session,
        session_id=str(session.id), target=target, action=frame['ability'], save_detail=event['save_result'])
    if condition:
        log = condition.pop('_concentration_log', None)
        if log:
            db.add(log)
        if condition.get('concentration_check'):
            result.update(concentration_check=deepcopy(condition['concentration_check']),
                concentration_effect_updates=deepcopy(condition.get('concentration_effect_updates') or []))
    result['condition_result'] = condition
    event['initial_consequences_done'] = True
    save_boss_frame(combat, frame)
    return target, None


async def settle_boss_save_damage(db, *, session, combat, frame):
    """Settle the original saves and injuries before continuing each target's displacement."""
    from services.combat_boss_fall_service import advance_boss_displacement, prepare_boss_group_displacement
    from services.combat_boss_save_damage_service import save_boss_frame
    from services.combat_core_spell_service import resolve_target
    from services.combat_enemy_damage_service import apply_enemy_injury
    action = frame['ability']
    if frame['phase'] == 'injuries':
        for event in frame['targets']:
            if event.get('result') is not None:
                continue
            enemies = list((session.game_state or {}).get('enemies') or [])
            target = await resolve_target(db, enemies, event['target_id'])
            if target is None:
                raise HTTPException(409, '原传奇／巢穴伤害受术者缺失，请恢复原存档。')
            resolution = resolve_typed_damage_resistance(target, [{'damage': event['damage'],
                'damage_type': event['damage_type'], 'magical': magical_origin(action)}])
            damage = resolution['damage']
            if isinstance(target, dict):
                injury = await apply_enemy_injury(db, session=session, combat=combat, enemy=target,
                    enemies=enemies, damage=damage, defer_concentration=True)
                event['enemy_injury'] = deepcopy(injury['damage_result'])
                state = injury['target_state']
            else:
                apply_character_damage(target, damage)
                from services.combat_control_damage_save_service import settle_control_damage_save
                damage_save = await settle_control_damage_save(db, session, target, damage, combat=combat, enemies=enemies)
                state = {**build_character_target_state(target), 'target_name': target.name,
                    'is_enemy': False, 'is_player': bool(target.is_player), 'is_companion': not target.is_player}
                if damage_save:
                    state['condition_damage_save'] = damage_save
            save = {**deepcopy(event['save_result']), 'target_id': event['target_id'],
                'target_name': event['target_snapshot'].get('name') or state.get('target_name')}
            state['save'] = save
            event['result'] = {**state, 'target_id': event['target_id'], 'target_name': save['target_name'],
                'hp_before': event['hp_before'], 'target_new_hp': state['hp_current'],
                'target_state': deepcopy(state), 'damage': damage, 'total_damage': damage,
                'base_damage': frame['base_damage'], 'damage_after_save': event['damage'],
                'damage_type': event['damage_type'], 'save': save,
                **damage_origin_fields(action), **unknown_origin_fields(resolution)}
            if event.get('absorb_elements'):
                event['result']['absorb_elements'] = deepcopy(event['absorb_elements'])
            save_boss_frame(combat, frame)
        frame.update(phase='aftermath', target_index=0)
        save_boss_frame(combat, frame)
    if frame['phase'] == 'aftermath':
        direction, steps = _legendary_movement(action)
        while frame['target_index'] < len(frame['targets']):
            prompt = await prepare_boss_group_displacement(db, session, combat, frame,
                direction=direction, steps=steps, prepare_target=_prepare_boss_target_aftermath)
            if prompt:
                return _boss_save_effect(frame, prompt)
            event = frame['targets'][frame['target_index']]
            target, prompt = await _prepare_boss_target_aftermath(db, session, combat, frame)
            if prompt:
                return _boss_save_effect(frame, prompt)
            if not event.get('consequences_done'):
                result = event['result']
                movement, prompt = await advance_boss_displacement(
                    db, session, combat, frame, event, target, direction=direction, steps=steps)
                current = _enemy_target_state(target) if isinstance(target, dict) else build_character_target_state(target)
                state = {**result['target_state'], **current}
                if movement and movement.get('applied'):
                    state['position'] = deepcopy((combat.entity_positions or {}).get(event['target_id']))
                    for key in ('temporary_hp', 'wild_shape_hp', 'condition_durations', 'class_resources'):
                        if key not in current:
                            state.pop(key, None)
                            result.pop(key, None)
                result.update(state, target_state=state, target_new_hp=state['hp_current'], forced_movement=movement)
                if prompt:
                    return _boss_save_effect(frame, prompt)
                event['consequences_done'] = True
            frame['target_index'] += 1
            save_boss_frame(combat, frame)
        frame['phase'] = 'finish'
        save_boss_frame(combat, frame)
    return _boss_save_effect(frame)


async def _resolve_legendary_save(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    combat,
    actor: dict,
    enemies: list[dict],
    action: dict,
    target_id: str,
) -> dict:
    save_rule = _legendary_save_rule(action)
    damage_dice = _first_text(action, "damage_dice", "damage") or _first_text(actor, "damage_dice") or ""
    damage_type = _first_text(action, "damage_type", "type") or _first_text(actor, "damage_type") or ""
    half_on_save = _half_on_save(action)
    damage_roll = roll_dice(damage_dice) if damage_dice else None
    rolled_damage = int(damage_roll.get("total", 0) or 0) if damage_roll else 0

    return await _resolve_legendary_save_target(
        db,
        session=session,
        session_id=session_id,
        combat=combat,
        actor_id=str(actor.get("id") or ""),
        enemies=enemies,
        action=action,
        target_id=target_id,
        save_ability=save_rule["save_ability"],
        save_dc=save_rule["save_dc"],
        damage_dice=damage_dice,
        damage_type=damage_type,
        half_on_save=half_on_save,
        damage_roll=damage_roll,
        rolled_damage=rolled_damage,
    )


async def _resolve_legendary_save_many(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    combat,
    actor: dict,
    enemies: list[dict],
    action: dict,
    target_ids: list[str],
) -> dict:
    target_ids = _normalize_target_ids(target_ids)
    if len(target_ids) < 2:
        return await _resolve_legendary_save(
            db,
            session=session,
            session_id=session_id,
            combat=combat,
            actor=actor,
            enemies=enemies,
            action=action,
            target_id=target_ids[0] if target_ids else "",
        )

    save_rule = _legendary_save_rule(action)
    damage_dice = _first_text(action, "damage_dice", "damage") or _first_text(actor, "damage_dice") or ""
    damage_type = _first_text(action, "damage_type", "type") or _first_text(actor, "damage_type") or ""
    half_on_save = _half_on_save(action)
    damage_roll = roll_dice(damage_dice) if damage_dice else None
    rolled_damage = int(damage_roll.get("total", 0) or 0) if damage_roll else 0

    target_results: list[dict[str, Any]] = []
    concentration_logs = []
    concentration_checks: list[dict[str, Any]] = []
    for item_target_id in target_ids:
        effect = await _resolve_legendary_save_target(
            db,
            session=session,
            session_id=session_id,
            combat=combat,
            actor_id=str(actor.get("id") or ""),
            enemies=enemies,
            action=action,
            target_id=item_target_id,
            save_ability=save_rule["save_ability"],
            save_dc=save_rule["save_dc"],
            damage_dice=damage_dice,
            damage_type=damage_type,
            half_on_save=half_on_save,
            damage_roll=damage_roll,
            rolled_damage=rolled_damage,
        )
        target_results.append(_legendary_target_result(effect))
        if effect.get("concentration_log"):
            concentration_logs.append(effect["concentration_log"])
        check = effect.get("response", {}).get("concentration_check")
        if isinstance(check, dict):
            concentration_checks.append(check)

    if not target_results:
        raise HTTPException(404, "Legendary Action targets not found")

    primary = target_results[0]
    total_damage = sum(int(result.get("total_damage", result.get("damage", 0)) or 0) for result in target_results)
    failed = sum(1 for result in target_results if not (result.get("save") or {}).get("success"))
    saved_count = len(target_results) - failed
    concentration_check = next(
        (check for check in concentration_checks if check.get("broke")),
        concentration_checks[0] if concentration_checks else None,
    )

    dice_result = {
        "resolution": "save",
        "target_id": primary.get("target_id"),
        "target_name": primary.get("target_name"),
        "target_results": target_results,
        "aoe": target_results,
        "targets": target_results,
        "target_count": len(target_results),
        "save_failed_count": failed,
        "save_succeeded_count": saved_count,
        "save_success": failed == 0,
        "base_damage": rolled_damage,
        "damage": total_damage,
        "total_damage": total_damage,
        "damage_roll": damage_roll,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(action),
        "half_on_save": half_on_save,
    }
    response = {
        "resolution": "save",
        "target_results": target_results,
        "aoe_results": target_results,
        "target_count": len(target_results),
        "save_failed_count": failed,
        "save_succeeded_count": saved_count,
        "save_success": failed == 0,
        "base_damage": rolled_damage,
        "damage": total_damage,
        "total_damage": total_damage,
        "damage_roll": damage_roll,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(action),
        "half_on_save": half_on_save,
    }
    if concentration_check:
        response["concentration_check"] = concentration_check
    if concentration_checks:
        response["concentration_checks"] = concentration_checks
    return {
        "target_id": primary.get("target_id"),
        "target_name": primary.get("target_name"),
        "hp_before": primary.get("hp_before"),
        "target_new_hp": primary.get("hp_current"),
        "target_state": primary.get("target_state") or primary,
        "concentration_log": concentration_logs[0] if concentration_logs else None,
        "concentration_logs": concentration_logs,
        "dice_result": dice_result,
        "response": response,
    }


async def _resolve_legendary_save_target(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    combat,
    actor_id: str,
    enemies: list[dict],
    action: dict,
    target_id: str,
    save_ability: str,
    save_dc: int,
    damage_dice: str,
    damage_type: str,
    half_on_save: bool,
    damage_roll: dict | None,
    rolled_damage: int,
) -> dict:
    target_character = await db.get(Character, target_id)
    target_enemy = None
    if target_character:
        await assert_character_in_session(target_character, session, db)
        target_snapshot = entity_snapshot(target_character, is_enemy=False)
        target_name = target_character.name
        hp_before = int(target_character.hp_current or 0)
    else:
        target_enemy = next((enemy for enemy in enemies if str(enemy.get("id")) == str(target_id)), None)
        if not target_enemy:
            raise HTTPException(404, "Legendary Action target not found")
        target_snapshot = _enemy_attack_target_snapshot(target_enemy)
        target_name = str(target_enemy.get("name") or "target")
        hp_before = int(target_enemy.get("hp_current", 0) or 0)

    if hp_before <= 0:
        raise HTTPException(400, "Legendary Action target is already defeated")

    save_detail = roll_saving_throw({**target_snapshot, **armor_roll_context(target_enemy if target_enemy is not None else target_character)}, save_ability, save_dc)
    saved = bool(save_detail.get("success"))
    damage_after_save = rolled_damage // 2 if saved and half_on_save else (0 if saved else rolled_damage)
    applied_damage = 0
    target_state = None
    concentration_log = None
    concentration_effect_updates: list[dict] = []
    condition_result = None
    forced_movement = None

    if damage_after_save > 0:
        if target_character:
            resolution = resolve_typed_damage_resistance(target_character, [{'damage': damage_after_save,
                'damage_type': damage_type, 'magical': magical_origin(action)}])
            applied_damage = resolution['damage']
            apply_character_damage(target_character, applied_damage)
            from services.combat_control_damage_save_service import settle_control_damage_save
            damage_save = await settle_control_damage_save(db, session, target_character, applied_damage,
                combat=combat, enemies=enemies)
            concentration_log = await do_concentration_check(target_character, applied_damage, session_id)
            if concentration_log and concentration_log.dice_result and concentration_log.dice_result.get("broke"):
                concentration_spell_name = concentration_log.dice_result.get("spell_name")
                concentration_effect_updates = await clear_concentration_effects_for_caster(
                    db,
                    session,
                    target_character.id,
                    spell_name=concentration_spell_name,
                )
                ready_spell_clear = await clear_ready_spell_for_lost_concentration(
                    db,
                    session,
                    target_character,
                    concentration_spell_name=concentration_spell_name,
                    triggered_by=actor_id,
                )
            else:
                ready_spell_clear = None
            target_state = build_character_target_state(target_character)
            if damage_save:
                target_state['condition_damage_save'] = damage_save
            target_state["target_name"] = target_name
            target_state["is_enemy"] = False
            target_state["is_player"] = bool(getattr(target_character, "is_player", False))
            target_state["is_companion"] = not bool(getattr(target_character, "is_player", False))
            if concentration_effect_updates:
                target_state["concentration_effect_updates"] = concentration_effect_updates
            if ready_spell_clear:
                target_state["ready_action_failed"] = ready_spell_clear.ready_action_failed
        elif target_enemy:
            resolution = resolve_typed_damage_resistance(target_enemy, [{'damage': damage_after_save,
                'damage_type': damage_type, 'magical': magical_origin(action)}])
            applied_damage = resolution['damage']
            from services.combat_enemy_damage_service import apply_enemy_injury
            injury = await apply_enemy_injury(db, session=session, session_id=session_id,
                enemy=target_enemy, enemies=enemies, damage=applied_damage, combat=combat)
            target_state = injury['target_state']
            concentration_check = injury['concentration_check']
    elif target_character:
        target_state = build_character_target_state(target_character)
        target_state["target_name"] = target_name
        target_state["is_enemy"] = False
        target_state["is_player"] = bool(getattr(target_character, "is_player", False))
        target_state["is_companion"] = not bool(getattr(target_character, "is_player", False))
    elif target_enemy:
        target_state = _enemy_target_state(target_enemy)

    if target_character or target_enemy:
        condition_result = await _apply_legendary_condition_to_target(
            db,
            session=session,
            session_id=session_id,
            target=target_character or target_enemy,
            action=action,
            save_detail=save_detail,
        )
        if condition_result:
            condition_concentration_log = condition_result.pop("_concentration_log", None)
            if condition_concentration_log:
                concentration_log = condition_concentration_log
            if condition_result.get("concentration_effect_updates"):
                concentration_effect_updates = condition_result["concentration_effect_updates"]
            if target_character:
                target_state = build_character_target_state(target_character)
                target_state["target_name"] = target_name
                target_state["is_enemy"] = False
                target_state["is_player"] = bool(getattr(target_character, "is_player", False))
                target_state["is_companion"] = not bool(getattr(target_character, "is_player", False))
                if concentration_effect_updates:
                    target_state["concentration_effect_updates"] = concentration_effect_updates
                if condition_result.get("ready_action_failed"):
                    target_state["ready_action_failed"] = condition_result["ready_action_failed"]
            elif target_enemy:
                target_state = _enemy_target_state(target_enemy)

    forced_movement = _apply_legendary_forced_movement(
        session=session,
        combat=combat,
        actor_id=actor_id,
        target_id=target_id,
        target_name=target_name,
        action=action,
        save_detail=save_detail,
    )

    save_detail = {
        **save_detail,
        "target_id": target_id,
        "target_name": target_name,
    }
    if target_state is not None:
        target_state["save"] = save_detail

    dice_result = {
        "resolution": "save",
        "target_id": target_id,
        **(unknown_origin_fields(resolution) if damage_after_save > 0 else {}),
        "target_name": target_name,
        "save": save_detail,
        "save_success": saved,
        "damage": rolled_damage,
        "damage_after_save": damage_after_save,
        "total_damage": applied_damage,
        "damage_roll": damage_roll,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(action),
        "half_on_save": half_on_save,
    }
    if condition_result:
        dice_result["condition_result"] = condition_result
    if forced_movement:
        dice_result["forced_movement"] = forced_movement
    if target_state:
        dice_result["target_state"] = target_state
    response = {
        "resolution": "save",
        "save": save_detail,
        **(unknown_origin_fields(resolution) if damage_after_save > 0 else {}),
        "save_success": saved,
        "damage": applied_damage,
        "damage_after_save": damage_after_save,
        "total_damage": applied_damage,
        "damage_roll": damage_roll,
        "damage_dice": damage_dice,
        "damage_type": damage_type,
        **damage_origin_fields(action),
        "half_on_save": half_on_save,
    }
    if condition_result:
        response["condition_result"] = condition_result
    if forced_movement:
        response["forced_movement"] = forced_movement
    if target_state:
        response["target_state"] = target_state
    if concentration_log and concentration_log.dice_result:
        response["concentration_check"] = concentration_log.dice_result
    if concentration_effect_updates:
        response["concentration_effect_updates"] = concentration_effect_updates
    return {
        "target_id": target_id,
        "target_name": target_name,
        "hp_before": hp_before,
        "target_new_hp": target_state.get("hp_current") if target_state else None,
        "target_state": target_state,
        "concentration_log": concentration_log,
        "dice_result": dice_result,
        "response": response,
    }


def _legendary_save_rule(action: dict) -> dict[str, Any]:
    save_ability = _first_text(action, "saving_throw", "save", "save_ability", "saving_throw_ability")
    save_dc = _first_int(action, "save_dc", "dc", "saving_throw_dc")
    if not save_ability or save_dc is None:
        raise HTTPException(400, "Legendary Action save requires save ability and DC")
    return {"save_ability": save_ability, "save_dc": save_dc}


async def _apply_legendary_condition_to_target(
    db: AsyncSession,
    *,
    session,
    session_id: str,
    target: dict[str, Any] | Character,
    action: dict[str, Any],
    save_detail: dict[str, Any] | None,
) -> dict[str, Any] | None:
    condition = _legendary_condition(action)
    if not condition:
        return None

    save_succeeded = bool(save_detail and save_detail.get("success"))
    if save_succeeded:
        return {
            "condition": condition,
            "applied": False,
            "immune": False,
            "reason": "save_success",
        }

    if is_condition_immune(target, condition):
        return {
            "condition": condition,
            "applied": False,
            "immune": True,
            "reason": "condition_immunity",
        }

    duration_rounds = _legendary_condition_duration(action)
    if isinstance(target, dict):
        conditions = list(target.get("conditions", []) or [])
        if condition not in conditions:
            conditions.append(condition)
        target["conditions"] = conditions
        if duration_rounds is not None:
            durations = dict(target.get("condition_durations", {}) or {})
            durations[condition] = duration_rounds
            target["condition_durations"] = durations
        return {
            "condition": condition,
            "applied": True,
            "immune": False,
            "duration_rounds": duration_rounds,
        }

    conditions = list(target.conditions or [])
    if condition not in conditions:
        conditions.append(condition)
    target.conditions = conditions
    if duration_rounds is not None:
        durations = dict(target.condition_durations or {})
        durations[condition] = duration_rounds
        target.condition_durations = durations

    concentration_log = break_concentration_if_incapacitated(target, session_id)
    concentration_effect_updates = []
    ready_spell_clear = None
    if concentration_log:
        concentration_spell_name = (concentration_log.dice_result or {}).get("spell_name")
        concentration_effect_updates = await clear_concentration_effects_for_caster(
            db,
            session,
            target.id,
            spell_name=concentration_spell_name,
        )
        ready_spell_clear = await clear_ready_spell_for_lost_concentration(
            db,
            session,
            target,
            concentration_spell_name=concentration_spell_name,
            reason="concentration_lost",
        )

    result = {
        "condition": condition,
        "applied": True,
        "immune": False,
        "duration_rounds": duration_rounds,
        "concentration_broken": bool(concentration_log),
        "concentration_check": concentration_log.dice_result if concentration_log else None,
        "concentration_effect_updates": concentration_effect_updates,
        "_concentration_log": concentration_log,
    }
    if ready_spell_clear and ready_spell_clear.ready_action_failed:
        result["ready_action_failed"] = ready_spell_clear.ready_action_failed
    return result


def _legendary_condition(action: dict[str, Any]) -> str | None:
    conditions = _legendary_conditions(action)
    return conditions[0] if conditions else None


def _legendary_conditions(action: dict[str, Any]) -> list[str]:
    conditions: list[str] = []
    for key in ("condition_on_failed_save", "condition_name", "condition"):
        condition = normalize_condition(action.get(key))
        if condition:
            conditions.append(condition)
    values = action.get("conditions_on_failed_save") or action.get("conditionsOnFailedSave")
    if isinstance(values, list):
        for value in values:
            condition = normalize_condition(value)
            if condition:
                conditions.append(condition)
    return list(dict.fromkeys(conditions))


def _legendary_condition_duration(action: dict[str, Any]) -> int | None:
    for key in (
        "condition_duration_rounds",
        "conditionDurationRounds",
        "duration_rounds",
        "durationRounds",
        "condition_duration",
        "conditionDuration",
    ):
        value = action.get(key)
        if value is None:
            continue
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            continue
    return None


def _legendary_push_tiles(action: dict[str, Any]) -> int:
    return _legendary_movement_tiles(
        action,
        feet_keys=("push_distance_ft", "pushDistanceFt", "push_ft", "pushFeet", "knockback_ft"),
        tile_keys=("push_tiles", "pushTiles"),
        distance_key="push_distance",
    )


def _legendary_pull_tiles(action: dict[str, Any]) -> int:
    return _legendary_movement_tiles(
        action,
        feet_keys=("pull_distance_ft", "pullDistanceFt", "pull_ft", "pullFeet"),
        tile_keys=("pull_tiles", "pullTiles"),
        distance_key="pull_distance",
    )


def _legendary_movement_tiles(
    action: dict[str, Any],
    *,
    feet_keys: tuple[str, ...],
    tile_keys: tuple[str, ...],
    distance_key: str,
) -> int:
    forced = action.get("forced_movement") if isinstance(action.get("forced_movement"), dict) else {}

    for key in feet_keys:
        value = action.get(key, forced.get(key))
        if value is None:
            continue
        try:
            return max(1, int(value) // 5)
        except (TypeError, ValueError):
            continue

    for key in tile_keys:
        value = action.get(key, forced.get(key))
        if value is None:
            continue
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            continue

    value = action.get(distance_key, forced.get(distance_key))
    if value is None:
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(1, number // 5) if number > 4 else max(1, number)


def _legendary_movement(action: dict[str, Any]) -> tuple[str, int]:
    push = _legendary_push_tiles(action)
    return ('push', push) if push > 0 else ('pull', _legendary_pull_tiles(action))


def _apply_legendary_forced_movement(
    *,
    combat,
    session=None,
    actor_id: str,
    target_id: str,
    target_name: str,
    action: dict[str, Any],
    save_detail: dict[str, Any] | None,
) -> dict[str, Any] | None:
    movement_type, movement_tiles = _legendary_movement(action)
    if movement_tiles <= 0:
        return None

    if save_detail and save_detail.get("success"):
        return {
            "type": movement_type,
            "applied": False,
            "reason": "save_success",
            "target_id": str(target_id),
            "target_name": target_name,
            "distance_ft": movement_tiles * 5,
            "steps": 0,
        }

    positions = dict(getattr(combat, "entity_positions", None) or {})
    actor_position = positions.get(str(actor_id))
    target_position = positions.get(str(target_id))
    if not actor_position or not target_position:
        return {
            "type": movement_type,
            "applied": False,
            "reason": "missing_position",
            "target_id": str(target_id),
            "target_name": target_name,
            "distance_ft": movement_tiles * 5,
            "steps": 0,
        }

    if movement_type == "pull":
        dx = int(actor_position.get("x", 0)) - int(target_position.get("x", 0))
        dy = int(actor_position.get("y", 0)) - int(target_position.get("y", 0))
    else:
        dx = int(target_position.get("x", 0)) - int(actor_position.get("x", 0))
        dy = int(target_position.get("y", 0)) - int(actor_position.get("y", 0))
    step_x = _sign(dx)
    step_y = _sign(dy)
    if step_x == 0 and step_y == 0:
        return {
            "type": movement_type,
            "applied": False,
            "reason": "same_position",
            "target_id": str(target_id),
            "target_name": target_name,
            "distance_ft": movement_tiles * 5,
            "steps": 0,
        }

    width, height = _combat_grid_dimensions(combat)
    occupied = {
        (int(position.get("x", -999)), int(position.get("y", -999)))
        for entity_id, position in positions.items()
        if str(entity_id) != str(target_id) and isinstance(position, dict)
    }
    grid_data = getattr(combat, "grid_data", None) or {}

    current = {"x": int(target_position.get("x", 0)), "y": int(target_position.get("y", 0))}
    steps = 0
    blocked_reason = ""
    for _ in range(movement_tiles):
        candidate = {"x": current["x"] + step_x, "y": current["y"] + step_y}
        if not (0 <= candidate["x"] < width and 0 <= candidate["y"] < height):
            blocked_reason = "out_of_bounds"
            break
        if (candidate["x"], candidate["y"]) in occupied:
            blocked_reason = "occupied"
            break
        if _is_forced_movement_blocked(grid_data, candidate):
            blocked_reason = "blocked_terrain"
            break
        current = candidate
        steps += 1

    result = {
        "type": movement_type,
        "applied": steps > 0,
        "target_id": str(target_id),
        "target_name": target_name,
        "distance_ft": steps * 5,
        "requested_distance_ft": movement_tiles * 5,
        "steps": steps,
        "from": {"x": int(target_position.get("x", 0)), "y": int(target_position.get("y", 0))},
        "to": dict(current),
    }
    if blocked_reason:
        result["blocked_reason"] = blocked_reason

    if steps > 0:
        positions[str(target_id)] = dict(current)
        from services.mending_contact_events_service import forget_displaced_contacts
        forget_displaced_contacts(session, combat.entity_positions, positions)
        combat.entity_positions = positions
        flag_modified(combat, "entity_positions")

    return result


def _combat_grid_dimensions(combat) -> tuple[int, int]:
    grid_data = getattr(combat, "grid_data", None) or {}
    try:
        width = int(grid_data.get("width") or 20)
        height = int(grid_data.get("height") or 12)
    except (TypeError, ValueError):
        return 20, 12
    return max(1, width), max(1, height)


def _is_forced_movement_blocked(grid_data: dict[str, Any], position: dict[str, int]) -> bool:
    cell = grid_data.get(f"{position['x']}_{position['y']}")
    if isinstance(cell, str):
        terrain = cell.lower()
    elif isinstance(cell, dict):
        terrain = str(cell.get("terrain") or cell.get("type") or "").lower()
    else:
        terrain = ""
    return terrain in {"wall", "total_cover", "blocked", "impassable"}


def _sign(value: int) -> int:
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0


def _legendary_target_result(effect: dict) -> dict[str, Any]:
    target_state = dict(effect.get("target_state") or {})
    response = effect.get("response") or {}
    result = {
        **target_state,
        "target_id": effect.get("target_id") or target_state.get("target_id"),
        "target_name": effect.get("target_name") or target_state.get("target_name"),
        "hp_before": effect.get("hp_before"),
        "target_new_hp": effect.get("target_new_hp"),
        "damage": response.get("total_damage", response.get("damage", 0)),
        "base_damage": response.get("damage"),
        "damage_after_save": response.get("damage_after_save"),
        "total_damage": response.get("total_damage", response.get("damage", 0)),
        "damage_type": response.get("damage_type"),
        **damage_origin_fields(response),
        **({'damage_resolution_components': response['damage_resolution_components']}
            if response.get('damage_resolution_components') else {}),
        "save": response.get("save") or target_state.get("save"),
        "condition_result": response.get("condition_result"),
        "forced_movement": response.get("forced_movement"),
        "target_state": target_state,
    }
    if response.get("concentration_check"):
        result["concentration_check"] = response["concentration_check"]
    if response.get("concentration_effect_updates"):
        result["concentration_effect_updates"] = response["concentration_effect_updates"]
    return result


def _build_legendary_action_narration(
    *,
    actor_name: str,
    action_name: str,
    cost: int,
    remaining: int,
    uses: int,
    description: str,
    effect: dict,
) -> str:
    base = (
        f"{actor_name} uses Legendary Action: {action_name} "
        f"(cost {cost}, remaining {remaining}/{uses})."
    )
    resolution = effect.get("response", {}).get("resolution")
    if resolution == 'before_attack':
        return f'{base} {actor_name} prepares to attack {effect.get("target_name")}; awaiting Protection before rolling.'
    if resolution == 'interrupted':
        return f'{base} The original attack can no longer proceed; no attack roll was made.'
    if resolution == "save":
        target_results = effect.get("response", {}).get("target_results") or []
        if len(target_results) > 1:
            failed = int(effect.get("response", {}).get("save_failed_count", 0) or 0)
            saved = int(effect.get("response", {}).get("save_succeeded_count", 0) or 0)
            damage = effect.get("response", {}).get("total_damage", 0)
            damage_type = effect.get("response", {}).get("damage_type") or "damage"
            names = _target_summary(target_results)
            conditions = sorted({
                str((result.get("condition_result") or {}).get("condition"))
                for result in target_results
                if (result.get("condition_result") or {}).get("applied")
            })
            condition_text = f" Conditions applied: {', '.join(conditions)}." if conditions else ""
            movements = [
                result.get("forced_movement") or {}
                for result in target_results
                if (result.get("forced_movement") or {}).get("applied")
            ]
            pushes = [movement for movement in movements if movement.get("type") != "pull"]
            pulls = [movement for movement in movements if movement.get("type") == "pull"]
            movement_text = ""
            if pushes:
                movement_text += f" {len(pushes)} target{'s' if len(pushes) != 1 else ''} pushed."
            if pulls:
                movement_text += f" {len(pulls)} target{'s' if len(pulls) != 1 else ''} pulled."
            return (
                f"{base} {len(target_results)} targets affected ({failed} failed, "
                f"{saved} succeeded saves): {names}. Total damage {damage} {damage_type}.{condition_text}{movement_text}"
            )
        save = effect.get("response", {}).get("save") or {}
        target_name = effect.get("target_name") or "target"
        outcome = "succeeds" if save.get("success") else "fails"
        damage = effect.get("response", {}).get("total_damage", 0)
        damage_type = effect.get("response", {}).get("damage_type") or "damage"
        condition_result = effect.get("response", {}).get("condition_result") or {}
        movement_sentence = _legendary_forced_movement_sentence(
            effect.get("response", {}).get("forced_movement"),
            target_name=target_name,
        )
        if condition_result.get("applied"):
            return (
                f"{base} {target_name} {outcome} the {save.get('ability', 'save')} save "
                f"(DC{save.get('dc')}, total {save.get('total')}) and is affected by "
                f"{condition_result.get('condition')}.{movement_sentence}"
            )
        if condition_result.get("immune"):
            return (
                f"{base} {target_name} {outcome} the {save.get('ability', 'save')} save "
                f"(DC{save.get('dc')}, total {save.get('total')}) but is immune to "
                f"{condition_result.get('condition')}.{movement_sentence}"
            )
        if movement_sentence and damage <= 0:
            return (
                f"{base} {target_name} {outcome} the {save.get('ability', 'save')} save "
                f"(DC{save.get('dc')}, total {save.get('total')}).{movement_sentence}"
            )
        return (
            f"{base} {target_name} {outcome} the {save.get('ability', 'save')} save "
            f"(DC{save.get('dc')}, total {save.get('total')}) and takes {damage} {damage_type} damage."
            f"{movement_sentence}"
        )
    if resolution != "attack":
        return f"{base} {description}".strip()

    attack = effect.get("response", {}).get("attack") or {}
    target_name = effect.get("target_name") or "target"
    compare = f"{attack.get('attack_total')} vs AC{attack.get('target_ac')}"
    if effect.get("response", {}).get("awaiting_reaction"):
        result = 'hits' if attack.get('hit') else 'misses'
        return f"{base} {actor_name} {result} {target_name} ({compare}); awaiting the remaining reaction or saving throw."
    if attack.get("hit"):
        damage = effect.get("response", {}).get("total_damage", 0)
        damage_type = effect.get("response", {}).get("damage_type") or "damage"
        crit = " critically" if attack.get("is_crit") else ""
        return f"{base} {actor_name}{crit} hits {target_name} ({compare}) for {damage} {damage_type} damage."
    return f"{base} {actor_name} misses {target_name} ({compare})."


def _legendary_forced_movement_sentence(movement: dict[str, Any] | None, *, target_name: str) -> str:
    if not movement or not isinstance(movement, dict):
        return ""
    if movement.get("applied"):
        verb = "pulled" if movement.get("type") == "pull" else "pushed"
        distance = movement.get("distance_ft") or movement.get("requested_distance_ft")
        distance_text = f" {distance} ft" if distance else ""
        return f" {target_name} is {verb}{distance_text}."
    if movement.get("blocked_reason"):
        return f" {target_name}'s forced movement is blocked."
    return ""


def _enemy_attack_target_snapshot(enemy: dict) -> dict:
    derived = enemy.get("derived") or {}
    hp_max = derived.get("hp_max", enemy.get("hp_max", 10))
    ac = derived.get("ac", enemy.get("ac", 10))
    return {
        "id": str(enemy.get("id") or ""),
        "name": enemy.get("name") or "Enemy",
        "hp_current": enemy.get("hp_current", 0),
        "conditions": enemy.get("conditions") or [],
        "condition_durations": enemy.get("condition_durations") or {},
        "derived": {**derived, "hp_max": hp_max, "ac": ac},
    }


def _enemy_target_state(enemy: dict) -> dict:
    from services.combat_enemy_damage_service import enemy_target_state
    return enemy_target_state(enemy)


def _normalize_target_ids(value: Any) -> list[str]:
    if value is None:
        return []
    values = value if isinstance(value, (list, tuple, set)) else [value]
    seen: set[str] = set()
    target_ids: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        target_ids.append(text)
    return target_ids


def _target_summary(target_results: list[dict[str, Any]]) -> str:
    names = [
        str(result.get("target_name") or result.get("target_id") or "target")
        for result in target_results
    ]
    if len(names) <= 3:
        return ", ".join(names)
    return f"{', '.join(names[:3])}, and {len(names) - 3} more"


def _is_attack_legendary_action(action: dict) -> bool:
    if _is_save_legendary_action(action):
        return False
    action_type = str(action.get("resolution") or action.get("kind") or action.get("type") or "").lower()
    if action_type == "attack":
        return True
    return any(key in action for key in ("attack_bonus", "to_hit", "hit_bonus", "attack_mod"))


def _is_save_legendary_action(action: dict) -> bool:
    action_type = str(action.get("resolution") or action.get("kind") or action.get("type") or "").lower()
    if action_type in {"save", "saving_throw", "saving throw"}:
        return True
    has_save_dc = any(key in action for key in ("save_dc", "dc", "saving_throw_dc"))
    has_save_ability = any(key in action for key in ("saving_throw", "save", "save_ability", "saving_throw_ability"))
    return has_save_dc and has_save_ability


def _half_on_save(action: dict) -> bool:
    if "half_on_save" in action:
        return bool(action.get("half_on_save"))
    text = " ".join(str(action.get(key) or "") for key in ("description", "effect", "name")).lower()
    return "half" in text or "save for half" in text or "successful save" in text


def _is_ranged_legendary_action(action: dict) -> bool:
    text = " ".join(str(action.get(key) or "") for key in ("range", "targeting", "description", "name")).lower()
    return any(token in text for token in ("ranged", "range", "射程", "远程"))


def _critical_damage_dice(damage_dice: str) -> str:
    import re

    text = str(damage_dice or "").strip().lower().replace(" ", "")
    terms = []
    for match in re.finditer(r"([+-]?)(\d*)d(\d+)", text):
        sign = "-" if match.group(1) == "-" else ""
        count = match.group(2) or "1"
        sides = match.group(3)
        terms.append(f"{sign}{count}d{sides}")
    if not terms:
        return ""
    expr = terms[0]
    for term in terms[1:]:
        expr += term if term.startswith("-") else f"+{term}"
    return expr


def _first_text(source: dict, *keys: str) -> str:
    for key in keys:
        value = source.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _first_int(source: dict, *keys: str) -> int | None:
    import re

    for key in keys:
        value = source.get(key)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            return int(value)
        digits = re.findall(r"-?\d+", str(value))
        if digits:
            return int(digits[0])
    return None


def _legendary_action_error(result: dict) -> str:
    reason = result.get("reason")
    if reason == "no_legendary_actions":
        return "This enemy has no Legendary Actions"
    if reason == "unknown_action":
        return "Unknown Legendary Action"
    if reason == "insufficient_uses":
        return "Not enough Legendary Action uses remaining"
    return "Legendary Action could not be used"
