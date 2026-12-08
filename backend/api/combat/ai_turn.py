"""
api.combat.ai_turn — NPC 自动回合 + 结束战斗

从原 combat.py (单体 5368 行) 按功能域拆出，逻辑未改动。
"""
from fastapi import APIRouter, Body, HTTPException, Depends
from copy import deepcopy
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from database import get_db
from models import Character, CombatState, GameLog, Module
from services.character_control_service import is_ai_controlled
from api.deps import assert_session_access, get_session_or_404, get_user_id

from api.combat._shared import (
    _assert_ai_combat_driver,
    _broadcast_combat,
    _calc_entity_turn_limits,
    _combat_turn_token,
    _get_ts,
    _get_turn_advance_lock,
    _project_combat_event_for_user,
)
from api.combat.ai_turn_utils import advance_ai_turn, resolve_ai_end_of_turn
from api.combat.ai_turn_context import build_ai_turn_context
from api.combat.ai_turn_actions import handle_ai_simple_action
from api.combat.ai_turn_special import handle_ai_special_action
from api.combat.ai_turn_spell import find_resumable_spell_reaction, handle_ai_spell_action
from api.combat.ai_turn_attack import handle_ai_attack_action
from schemas.combat_responses import EndTurnResult
from schemas.ws_events import CombatUpdate
from services.combat_legendary_action_service import refresh_legendary_actions_for_turn_start
from services.combat_recharge_service import refresh_recharge_abilities_at_turn_start
from services.combat_ai_role_decision_service import apply_tactical_role_decision
from services.combat_confusion_service import (
    apply_confusion_turn_start,
    build_confusion_attack_log,
    build_confusion_turn_log,
    resolve_confusion_random_melee_attack,
)
from services.dnd_rules import get_incapacitating_reasons, is_incapacitated
from services.module_content import get_module_content
from services.state_revision_service import commit_revisioned

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


class AITurnRequest(BaseModel):
    expected_turn_token: str | None = None
    combat_id: str | None = None


def _enemy_ready_shield_turn_key(combat_id, token):
    return f'ai-enemy-ready-shield:{combat_id}:{token}'


def _enemy_ready_spell_turn_origin_key(combat_id, token):
    return f'ai-enemy-ready-spell-origin:{combat_id}:{token}'


async def _remember_enemy_ready_spell_turn_origin(db, session, combat, actor_id, token, result):
    from services.combat_command_service import remember_combat_response
    from services.combat_move_continuation_service import ready_enemy_spell_movement_child
    from services.combat_move_route_service import held_ready_spell_trigger, held_ready_weapon_opening
    from services.combat_movement_frame_service import movement_frame
    from services.ready_enemy_spell_shield_counterspell_service import FLAG, bind_movement

    actor_id = str(actor_id)
    prompt = result.get('reaction_prompt') or {}
    shield_wait = bool(prompt.get(FLAG))
    if not result.get('pending_movement'):
        return
    if not any(str(enemy.get('id')) == actor_id for enemy in (session.game_state or {}).get('enemies', [])):
        return
    frame = movement_frame(combat, actor_id, 0) or {}
    spell_child = ready_enemy_spell_movement_child(combat, actor_id, frame, prompt)
    linked_opening = await held_ready_weapon_opening(db, combat, actor_id, frame, prompt)
    if not (shield_wait or spell_child or held_ready_spell_trigger(combat, actor_id, prompt) or linked_opening):
        return
    combat_id = str(combat.id)
    ai_move = ((_get_ts(combat, actor_id).get('ai_attack_continuation') or {}).get('movement') or {})
    move = frame.get('request') or {}
    if (not ai_move.get('request_id') or ai_move.get('completed') or move.get('request_id') != ai_move['request_id']
            or move.get('entity_id') != actor_id or move.get('combat_id') != combat_id
            or move.get('expected_turn_token') != token):
        if shield_wait or spell_child:
            raise HTTPException(409, '准备法术的原AI移动已改变，请刷新。')
        return
    remember_combat_response(session, key=_enemy_ready_spell_turn_origin_key(combat_id, token),
        combat_id=combat_id, actor_id=actor_id, payload={'combat_id': combat_id, 'expected_turn_token': token},
        response=result)
    if shield_wait:
        # The route could bind the move before the enclosing AI command was saved.
        bind_movement(session, combat, prompt)


def _remember_enemy_opportunity_turn_origin(session, combat, actor_id, result):
    from services.combat_command_service import remember_combat_response
    from services.combat_movement_frame_service import movement_frame, save_movement_frame
    from services.combat_opportunity_trigger_service import (
        AI_ORIGIN, ordinary_enemy_opportunity_offer, require_opportunity_move_receipt,
    )
    from services.ready_enemy_weapon_shield_service import FLAG, bind_movement
    from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin

    actor_id = str(actor_id)
    prompt = result.get('reaction_prompt') or {}
    frame = movement_frame(combat, actor_id, 0) or {}
    if not result.get('pending_movement') or frame.get('phase') != 'opportunity' or frame.get('kind') is not None:
        return
    paid = bool(prompt.get(FLAG))
    if not (paid or ordinary_enemy_opportunity_offer(session, combat, actor_id, prompt)):
        return
    require_opportunity_move_receipt(session, combat, actor_id, frame, prompt)
    origin = opportunity_ai_origin(combat, actor_id)
    remember_combat_response(session, combat_id=str(combat.id), response=result, **origin)
    frame[AI_ORIGIN] = {'key': origin['key'], 'prompt_id': prompt['pending_reaction_id']}
    save_movement_frame(combat, actor_id, frame)
    if paid:
        bind_movement(session, combat, prompt)


async def _replay_enemy_ready_shield_turn(db, session, combat, req, user_id):
    """Recover the exact paid Ready window before the normal turn guards run."""
    from services.combat_ai_move_continuation_service import paused_ai_move
    from services.combat_command_service import combat_receipt, replay_combat_response
    from services.combat_death_save_service import turn_token
    from services.combat_move_continuation_service import (
        movement_waiting_prompt, ready_enemy_spell_movement_child, require_ready_spell_move_receipts,
    )
    from services.combat_move_route_service import held_ready_spell_trigger
    from services.combat_movement_frame_service import movement_frame
    from services.combat_opportunity_trigger_service import (
        AI_ORIGIN, ordinary_enemy_opportunity_offer, require_opportunity_opening_receipts,
    )
    from services.combat_reaction_command_service import project_pending_reactions
    from services.instant_counterspell_service import project, windows
    from services.ready_enemy_weapon_shield_service import (
        FLAG, WEAPON_DEFENSE_KINDS, pending_weapon_defense_damage, require_origin_receipt,
    )
    from services.ready_enemy_spell_shield_counterspell_service import (
        FLAG as SPELL_FLAG, KIND as SPELL_KIND, require_origin_receipt as require_spell_origin,
    )
    from services.ready_weapon_shield_counterspell_service import opportunity_ai_origin

    combat_id = req.combat_id or (str(combat.id) if combat else None)
    token = req.expected_turn_token
    if not combat_id or not token:
        return None
    record = combat_receipt(session, _enemy_ready_shield_turn_key(combat_id, token))
    if record is not None:
        if record.combat_id != combat_id:
            raise HTTPException(409, '原AI回合战斗已改变，请刷新。')
        if actor := await db.get(Character, record.actor_character_id):
            from api.deps import assert_can_act
            await assert_can_act(session, user_id, actor.id, db,
                require_current_turn=False, allow_incapacitated=True)
        return replay_combat_response(record, {'combat_id': combat_id, 'expected_turn_token': token})
    if not (session.combat_active and combat and str(combat.id) == combat_id and combat.turn_order
            and 0 <= (combat.current_turn_index or 0) < len(combat.turn_order) and turn_token(combat) == token):
        return None
    actor_id = str(combat.turn_order[combat.current_turn_index or 0]['character_id'])
    saved_ai = _get_ts(combat, actor_id).get('ai_attack_continuation') or {}
    move = saved_ai.get('movement') or {}
    request_id = move.get('request_id')
    if not request_id or move.get('completed'):
        return None
    enemy = next((actor for actor in (session.game_state or {}).get('enemies', [])
        if str(actor.get('id')) == actor_id), None)
    if enemy is None:
        return None
    spell_origin = combat_receipt(session, _enemy_ready_spell_turn_origin_key(combat_id, token))
    spell_origin_response = (spell_origin.response or {}) if spell_origin else {}
    original_prompt = spell_origin_response.get('reaction_prompt') or {}
    frame = movement_frame(combat, actor_id, 0) or {}
    opportunity_marker = frame.get(AI_ORIGIN) or {}
    parent_request = frame.get('request') or {}
    same_move = (parent_request.get('request_id') == request_id and parent_request.get('entity_id') == actor_id
        and parent_request.get('combat_id') == combat_id and parent_request.get('expected_turn_token') == token)

    def paused_movement(prompt, *, counterspell):
        receipt = combat_receipt(session, f'move:{request_id}')
        if receipt is None or receipt.response is None:
            raise HTTPException(409, '原AI移动回执已改变，请刷新。')
        movement = deepcopy(receipt.response)
        result = paused_ai_move(combat, enemy, {**movement, 'reaction_prompt': prompt,
            'pending_movement': True, 'pending_counterspell': counterspell, 'pending_save': True})
        if post_attack := saved_ai.get('post_attack'):
            result.update({key: deepcopy(post_attack[key]) for key in (
                'damage', 'target_id', 'target_state', 'target_new_hp', 'attack_result') if key in post_attack})
        return result

    if spell_origin and held_ready_spell_trigger(combat, actor_id, original_prompt):
        if (not same_move or frame.get('phase') != 'ready'
                or frame.get('origin') != (combat.entity_positions or {}).get(actor_id)
                or spell_origin.combat_id != combat_id or spell_origin.actor_character_id != actor_id):
            raise HTTPException(409, '准备法术的原AI回合已改变，请刷新。')
        return replay_combat_response(spell_origin, {'combat_id': combat_id, 'expected_turn_token': token})
    for window in windows(session).values():
        cast = window.cast_state
        parent_kind = cast.get('parent_kind')
        if (window.combat_id != combat_id or window.turn_token != token
                or not window.reactor_id or not window.reaction_id or window.outcome):
            continue
        if parent_kind == 'enemy_hazard_absorb':
            continuation = cast.get('continuation') or {}
            linked_push = (continuation.get('source') == 'pushing'
                and continuation.get('movement_owner_id') == actor_id)
            ready_push = False
            if continuation.get('source') == 'area_push' and continuation.get('family') == 'area_ready':
                child = movement_frame(combat, continuation['movement_owner_id'], continuation['movement_depth']) or {}
                ready = ((child.get('cast_state') or {}).get('origin') or {}).get('ready_action') or {}
                ready_push = (child.get('kind') == 'area_push'
                    and str(ready.get('_movement_owner_id') or ready.get('target_id')) == actor_id)
            if not (linked_push or ready_push):
                continue
            if not same_move:
                raise HTTPException(409, '原AI移动已改变，请刷新。')
            from services.enemy_hazard_absorb_service import counter_prompt, require_origin_receipt as require_hazard
            await require_hazard(db, session, combat, window)
            prompt = await counter_prompt(db, session, combat, window)
            return {**paused_movement(prompt, counterspell=True), 'pending_save': False,
                'pending_defense': True, 'pending_damage': True}
        if parent_kind not in WEAPON_DEFENSE_KINDS and parent_kind != SPELL_KIND:
            continue
        if parent_kind == SPELL_KIND:
            parent_owner = cast.get('movement_owner_id')
        else:
            parents = (cast.get('movement_parent') or {}).get('frames') or []
            parent_owner = parents[-1].get('owner_id') if parents else None
        if parent_owner != actor_id:
            continue
        if not same_move:
            raise HTTPException(409, '原AI移动已改变，请刷新。')
        pending = _get_ts(combat, window.reactor_id).get('pending_spell_reaction') or {}
        if (not pending.get(SPELL_FLAG if parent_kind == SPELL_KIND else FLAG)
                or pending.get('instant_spell_id') != window.pending_spell_id
                or pending.get('pending_reaction_id') != window.reaction_id):
            raise HTTPException(409, '准备攻击的原护盾术窗口已改变，请刷新。')
        require_origin = require_spell_origin if parent_kind == SPELL_KIND else require_origin_receipt
        await require_origin(db, session, combat, window)
        reactor = await db.get(Character, window.reactor_id)
        if reactor is None or str(reactor.session_id) != str(session.id):
            raise HTTPException(409, '准备攻击的原反制者已改变，请刷新。')
        prompt = await project(db, session, combat, reactor, pending)
        if (parent_kind == SPELL_KIND and original_prompt.get(SPELL_FLAG)
                and original_prompt.get('pending_reaction_id') == window.reaction_id):
            result = replay_combat_response(spell_origin, {'combat_id': combat_id, 'expected_turn_token': token})
            return {**result, 'reaction_prompt': prompt}
        if (parent_kind in WEAPON_DEFENSE_KINDS and (cast.get('parent_frame') or {}).get('source') == 'opportunity'
                and opportunity_marker.get('prompt_id') == window.reaction_id):
            origin = opportunity_ai_origin(combat, actor_id)
            ai_record = combat_receipt(session, origin['key'])
            result = replay_combat_response(ai_record, origin['payload'])
            return {**result, 'reaction_prompt': prompt, **({'pending_damage': True} if pending_weapon_defense_damage(prompt) else {})}
        result = paused_movement(prompt, counterspell=True)
        if pending_weapon_defense_damage(prompt):
            result['pending_damage'] = True
        return result
    if opportunity_marker and frame.get('phase') == 'opportunity':
        prompt = movement_waiting_prompt(await project_pending_reactions(db, combat), actor_id, combat=combat)
        if prompt and ordinary_enemy_opportunity_offer(session, combat, actor_id, prompt):
            ai_record, _ = require_opportunity_opening_receipts(session, combat, actor_id, frame, prompt)
            if opportunity_marker['prompt_id'] == prompt['pending_reaction_id']:
                return replay_combat_response(ai_record, {'combat_id': combat_id, 'expected_turn_token': token})
            return paused_movement(prompt, counterspell=False)
    if spell_origin and original_prompt.get('trigger') == 'readied_attack':
        prompt = movement_waiting_prompt(await project_pending_reactions(db, combat), actor_id, combat=combat)
        if prompt:
            from api.combat.schemas import MoveRequest
            from services.combat_evasive_service import move_command_payload
            from services.combat_linked_pushing_ready_service import linked_pushing_ready_origins
            from services.ready_weapon_shield_counterspell_service import _require_movement_receipts

            if (not same_move or frame.get('phase') != 'ready'
                    or frame.get('origin') != (combat.entity_positions or {}).get(actor_id)
                    or spell_origin.combat_id != combat_id or spell_origin.actor_character_id != actor_id):
                raise HTTPException(409, '准备攻击的原AI回合已改变，请刷新。')
            original = replay_combat_response(spell_origin, {'combat_id': combat_id, 'expected_turn_token': token})
            request = MoveRequest.model_validate(parent_request)
            _require_movement_receipts(session, combat_id, [{'key': f'move:{request_id}', 'actor_id': actor_id,
                'payload': move_command_payload(request)}])
            if original_prompt.get('pending_reaction_id') == prompt.get('pending_reaction_id'):
                return {**original, 'reaction_prompt': prompt}
            linked = movement_frame(combat, actor_id, 1) or {}
            if ((linked.get('pending') or {}).get('attack_origin') or {}).get('pushing_choice_origin'):
                linked_pushing_ready_origins(session, combat, linked)
            return paused_movement(prompt, counterspell=False)
    entries = frame.get('ready_actions') or []
    saved_prompt = (entries[-1].get('reaction_prompt') or {}) if entries else {}
    spell_child = ready_enemy_spell_movement_child(combat, actor_id, frame, saved_prompt)
    if spell_origin and spell_child:
        if not same_move or frame.get('origin') != (combat.entity_positions or {}).get(actor_id):
            raise HTTPException(409, '原AI移动已改变，请刷新。')
        require_ready_spell_move_receipts(session, combat, actor_id, frame, spell_child)
        prompt = movement_waiting_prompt(await project_pending_reactions(db, combat), actor_id, combat=combat)
        if not prompt or prompt.get('pending_reaction_id') != saved_prompt['pending_reaction_id']:
            raise HTTPException(409, '准备法术的原后续选择已改变，请刷新。')
        if original_prompt.get('pending_reaction_id') == prompt['pending_reaction_id']:
            result = replay_combat_response(spell_origin, {'combat_id': combat_id, 'expected_turn_token': token})
            return {**result, 'reaction_prompt': prompt}
        return paused_movement(prompt, counterspell=False)
    return None


def _remember_enemy_ready_shield_turn(session, combat, actor_id, token, result, saved_ai):
    """Keep only the terminal turn response beside the original movement receipt."""
    from services.combat_command_service import remember_combat_response
    from services.combat_death_save_service import turn_token
    from services.enemy_movement_sweep_absorb_service import paid_movement_sweep

    if (result.get('reaction_prompt') or result.get('pending_movement')
            or (session.combat_active and turn_token(combat) == token)):
        return
    moved = ((saved_ai.get('movement') or {}).get('result') or {})
    for move in (result, moved):
        actions = [*(move.get('ready_action_results') or []), *(move.get('opportunity_attacks') or [])]
        linked = [child for action in actions for child in
            ((action.get('maneuver_effect') or {}).get('ready_action_results') or [])]
        for action in (*actions, *linked):
            effect = action.get('reaction_effect') or {}
            source = effect.get('source')
            kind = effect.get('type')
            absorbed_hazard = any(hazard.get('absorb_elements')
                for hazard in (action.get('maneuver_effect') or {}).get('hazards', []))
            absorbed_area_hazard = action.get('action_type') == 'spell' and any(
                (hazard.get('absorb_elements') or {}).get('caster_id') == target.get('target_id')
                and bool(target.get('target_id')) for target in action.get('target_results') or []
                for hazard in (target.get('forced_movement') or {}).get('hazards', []))
            absorbed_hazard = absorbed_hazard or absorbed_area_hazard
            sweep_defense = paid_movement_sweep(action.get('sweeping_attack') or {})
            if (absorbed_hazard or sweep_defense or (kind == 'shield' and source in {'enemy_ready_weapon', 'enemy_ready_spell', 'enemy_opportunity'})
                    or (kind == 'absorb_elements' and source in {'enemy_opportunity', 'enemy_ready_weapon', 'enemy_ready_spell'})):
                if result.get('combat_over') and not (absorbed_hazard or sweep_defense or source == 'enemy_opportunity'):
                    continue
                if absorbed_hazard or sweep_defense or source in {'enemy_ready_spell', 'enemy_opportunity'}:
                    for flag in ('pending_movement', 'pending_counterspell', 'pending_defense', 'pending_damage',
                            'pending_concentration', 'pending_after_damage'):
                        result.setdefault(flag, False)
                combat_id = str(combat.id)
                remember_combat_response(session, key=_enemy_ready_shield_turn_key(combat_id, token),
                    combat_id=combat_id, actor_id=actor_id,
                    payload={'combat_id': combat_id, 'expected_turn_token': token}, response=result)
                return


async def _broadcast_ai_turn_result(session, combat, db, result: dict | None, user_id: str | None = None, *, decision=None) -> dict | None:
    if result is None:
        return result
    from services.combat_ai_bonus_maneuver_service import add_bonus_result
    result = await add_bonus_result(db, result, decision)
    from services.combat_ai_commanders_service import attach_command_result
    result = await attach_command_result(db, session, result, decision)
    from services.state_revision_service import COMBAT_BATCH_KEY
    if db.sync_session.info.get(COMBAT_BATCH_KEY):
        # Keep every reactor's prompt until the outer transaction broadcasts to
        # each viewer. Projecting for the AI driver here would discard guest prompts.
        return result
    from services.ready_enemy_spell_shield_counterspell_service import FLAG as SPELL_FLAG
    from services.ready_enemy_weapon_shield_service import FLAG as WEAPON_FLAG
    from services.ai_spell_enemy_shield_service import FLAGS as AI_SHIELD_FLAGS
    from services.ai_counterspell_service import is_ai_area_fall_prompt
    from services.enemy_allied_ai_weapon_absorb_service import PROMPT_FLAGS as ALLIED_WEAPON_FLAGS
    prompt = result.get('reaction_prompt') or {}
    opportunity_shield = any((attack.get('reaction_effect') or {}).get('source') == 'enemy_opportunity'
        for attack in result.get('opportunity_attacks') or [])
    spell_flags = ({field: result[field] for field in ('pending_movement', 'pending_counterspell',
        'pending_defense', 'pending_damage', 'pending_save', 'pending_concentration', 'pending_after_damage',
        'pending_pushing') if field in result}
        if any(prompt.get(flag) for flag in AI_SHIELD_FLAGS | {
            SPELL_FLAG, WEAPON_FLAG, 'enemy_hazard_absorb_counterspell', 'enemy_agathys_absorb_counterspell',
            *ALLIED_WEAPON_FLAGS.values()})
        or ((result.get('pending_movement') or result.get('turn_start_hazard')) and (prompt.get('trigger') == 'fall_damage'
            or prompt.get('move_feather_fall_counterspell')
            or prompt.get('reaction_move_feather_fall_counterspell')
            or prompt.get('pushing_feather_fall_counterspell'))) or is_ai_area_fall_prompt(prompt)
        or opportunity_shield or result.get('pending_concentration')
        or result.get('pending_after_damage') or result.get('action') == 'ready_action' else {})
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            combat_over=result.get("combat_over", False),
            outcome=result.get("outcome"),
            banishment_return=result.get('banishment_return'),
            ai_turn_resumable=result.get('ai_turn_resumable'),
            actor_id=result.get("actor_id"),
            actor_name=result.get("actor_name"),
            log_id=result.get("log_id"),
            log_role=result.get("log_role"),
            caster_state=result.get("caster_state"),
            narration=result.get("narration"),
            next_turn_index=result.get("next_turn_index"),
            round_number=result.get("round_number"),
            target_id=result.get("target_id"),
            target_new_hp=result.get("target_new_hp"),
            target_state=result.get("target_state"),
            entity_positions=result.get("entity_positions"),
            player_targeted=result.get("player_targeted", False),
            attack_result=result.get("attack_result"),
            war_magic_attack=result.get("war_magic_attack"),
            damage=result.get("damage"),
            damage_roll=result.get("damage_roll"),
            weapon_resource=result.get("weapon_resource"),
            weapon_resources=result.get("weapon_resources") or [],
            enemy_action=result.get("enemy_action"),
            enemy_actions=result.get("enemy_actions") or [],
            tactical_decision=result.get("tactical_decision"),
            dice_result=result.get("dice_result"),
            **({key: result[key] for key in ('enemy_weapon_absorptions', 'reaction_effect') if key in result}
                if result.get('enemy_weapon_absorptions') or result.get('enemy_weapon_shields')
                or any(prompt.get(flag) for flag in ALLIED_WEAPON_FLAGS.values()) else {}),
            spell_result=result.get("spell_result"),
            special_action=result.get("special_action"),
            **({key: result.get(key) for key in ('action', 'ready_action', 'concentration_started',
                'concentration_ended', 'concentration_spell_name', 'concentration_effect_updates')}
                if result.get('action') == 'ready_action' else
                {'action': 'dodge'} if result.get('action') == 'dodge' else {}),
            save=result.get("save"),
            target_results=result.get("target_results") or [],
            aoe_results=result.get("aoe_results") or [],
            dc_source=result.get("dc_source"),
            wild_magic_surge=result.get('wild_magic_surge'),
            wild_magic_check=result.get('wild_magic_check'),
            concentration_check=result.get("concentration_check"),
            concentration_checks=result.get("concentration_checks") or [],
            skirmisher_reposition=result.get("skirmisher_reposition"),
            confusion_turn=result.get("confusion_turn"),
            player_can_react=result.get("player_can_react", False),
            reaction_prompt=result.get("reaction_prompt"),
            lair_action_prompt=result.get("lair_action_prompt"),
            legendary_action_prompt=result.get("legendary_action_prompt"),
            ready_action_results=result.get("ready_action_results") or [],
            opportunity_attacks=result.get("opportunity_attacks") or [],
            expired_ready_action=result.get("expired_ready_action"),
            ready_action_expired_log=result.get("ready_action_expired_log"),
            confusion_end_save=result.get("confusion_end_save"),
            condition_end_saves=result.get("condition_end_saves") or [],
            turn_start_hazard=result.get("turn_start_hazard"),
            turn_start_recovery=result.get("turn_start_recovery"),
            turn_start_hazard_log=result.get("turn_start_hazard_log"),
            **spell_flags,
        ),
        db=db,
    )
    return await _project_combat_event_for_user(db, session, user_id, result)


@router.post("/combat/{session_id}/ai-turn", response_model=EndTurnResult)
async def ai_combat_turn(
    session_id: str,
    req: AITurnRequest = Body(default_factory=AITurnRequest),
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """处理当前 AI 实体的回合（队友或敌人）"""
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    await _assert_ai_combat_driver(db, session, user_id)

    async with _get_turn_advance_lock(session_id):
        from services.combat_ai_exit_receipt_service import replay_ai_exit, remember_ai_exit
        from services.encounter_objectives import automatic_objective
        from services.state_revision_service import atomic_combat_batch
        from services.combat_outcome_service import check_and_cleanup_combat_outcome
        from services.combat_service import CombatService
        from services.combat_ai_move_continuation_service import (
            finish_ai_move_fall_turn, replay_ai_move_fall_turn, waiting_ai_move_fall,
        )
        combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id))
        from services.combat_ai_maneuver_turn_service import remember_maneuver_turn, replay_maneuver_turn

        replay = await replay_maneuver_turn(db, session, combat, req)
        if replay is not None:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        replay = await replay_ai_move_fall_turn(db, session, combat, req, user_id)
        if replay is not None:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        replay = await replay_ai_exit(db, session, req, user_id)
        if replay is not None:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        replay = await _replay_enemy_ready_shield_turn(db, session, combat, req, user_id)
        if replay is not None:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        from services.combat_banishment_return_ai_service import replay_ai_return, update_ai_return_receipt, begin_ai_return
        from services.combat_death_save_service import turn_token
        replay = await replay_ai_return(db, session, combat, req)
        if replay:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        from services.combat_ai_long_casting_service import MARKER, replay_ai_long_casting, remember_ai_long_casting
        from services.combat_dodge_ready_service import (
            ai_dodge_event, remember_ai_dodge, replay_ai_dodge, save_ai_dodge_prefix,
        )
        replay = await replay_ai_dodge(db, session, combat, req, user_id)
        if replay is not None:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        from services.ai_counterspell_service import (
            current_ai_area_fall_prompt, replay_turn, remember_result, require_ai_area_fall_wait,
        )
        from services.ai_spell_enemy_shield_service import FLAGS as AI_SHIELD_FLAGS, KINDS as AI_SHIELDS, bind_ai_shield
        from services.enemy_allied_ai_weapon_absorb_service import PROMPT_FLAGS as ALLIED_WEAPON_FLAGS
        replay = await replay_turn(db, session, combat, req, user_id)
        if replay is not None:
            from services.reaction_move_feather_fall_counterspell_service import require_confusion_fall_replay

            await require_confusion_fall_replay(db, session, req.combat_id or (str(combat.id) if combat else None), replay)
            prompt = replay.get('reaction_prompt') or {}
            if prompt.get('enemy_hazard_absorb_counterspell'):
                from services.instant_counterspell_service import windows
                from services.enemy_hazard_absorb_service import require_origin_receipt
                window = windows(session).get(prompt.get('instant_spell_id'))
                if combat is None or window is None:
                    raise HTTPException(409, '原AI环境危险的敌方防御等待已改变，请刷新。')
                await require_origin_receipt(db, session, combat, window)
            if prompt.get('enemy_agathys_absorb_counterspell'):
                from services.ai_agathys_absorb_parent_service import require_origin_receipt
                from services.instant_counterspell_service import windows

                window = windows(session).get(prompt.get('instant_spell_id'))
                if combat is None or window is None:
                    raise HTTPException(409, '原艾嘉西斯之铠的敌方反制等待已改变，请刷新。')
                require_origin_receipt(session, combat, window)
            return await _project_combat_event_for_user(db, session, user_id, replay)
        replay = await replay_ai_long_casting(db, session, combat, req, user_id)
        if replay:
            return await _project_combat_event_for_user(db, session, user_id, replay)
        from services.combat_boss_command_service import assert_no_pending_boss_window
        from services.combat_command_service import assert_no_pending_attack, assert_no_pending_smite, assert_no_pending_spell
        from services.combat_reaction_command_service import assert_no_pending_reaction
        assert_no_pending_boss_window(session)
        if combat:
            assert_no_pending_attack(combat)
            assert_no_pending_smite(combat)
            assert_no_pending_spell(combat)
            await assert_no_pending_reaction(db, combat)
            if not combat.turn_order:
                raise HTTPException(400, '先攻顺序为空')
            if not 0 <= (combat.current_turn_index or 0) < len(combat.turn_order):
                raise HTTPException(409, 'AI回合位置已改变，请刷新。')
        original_token = turn_token(combat) if combat else None
        original_actor = (combat.turn_order[combat.current_turn_index or 0]['character_id'] if combat else None)
        weapon_reaction = bool(combat and _get_ts(combat, original_actor).get('_ai_weapon_reaction_turn') == original_token)
        resumed_dodge = ai_dodge_event(combat, original_actor, original_token) if combat else None
        # Movement, its saved decision and the action commit together, including
        # ordinary encounters. Intermediate legs must never publish partial turns.
        try:
            with atomic_combat_batch(db):
                from services.combat_ai_budget_service import merge_action_results
                saved_ai = (_get_ts(combat, original_actor).get('ai_attack_continuation') or {}) if combat else {}
                action_results = deepcopy(saved_ai.get('return_prefix') or [])
                if combat:
                    current_ai = _get_ts(combat, original_actor)
                    spell_prefix = current_ai.pop('ai_spell_return_prefix', None) or {}
                    if spell_prefix.get('turn_token') == original_token:
                        action_results = deepcopy(spell_prefix['results'])
                        from services.combat_turn_state_service import save_turn_state
                        save_turn_state(combat, original_actor, current_ai)
                    if resumed_dodge:
                        action_results = deepcopy(resumed_dodge.get('prefix', []))
                while True:
                    step = await _ai_combat_turn_locked(session_id, req, db, session, user_id)
                    action_results.append(step)
                    if step.get('combat_over') or not step.get('ai_turn_continues'):
                        break
                    # A normal action, its paid Surge and an optional bonus spell.
                    # Invalid legacy budgets roll back rather than loop indefinitely.
                    if len(action_results) >= 4:
                        raise HTTPException(409, "AI action budget did not settle; refresh combat state")
                    await db.flush()
                result = merge_action_results(action_results)
                casting_id = result.pop(MARKER, None)
                over, outcome = bool((result or {}).get('combat_over')), (result or {}).get('outcome')
                prompt = result.get('reaction_prompt') or {}
                move_fall_wait = waiting_ai_move_fall(combat, original_actor, result) if combat else None
                area_fall_wait = bool(current_ai_area_fall_prompt(combat, original_actor, original_token))
                if area_fall_wait:
                    await require_ai_area_fall_wait(db, session, combat, original_actor, original_token, prompt)
                defense_wait = not AI_SHIELD_FLAGS.isdisjoint(prompt)
                from services.combat_turn_start_effect_service import waiting_confusion_hit

                from services.combat_confusion_contact_service import waiting_confusion_contact
                from services.combat_hazard_control_save_service import (
                    ground_turn_save_precedes_control_check, is_hazard_control_prompt,
                )

                legacy_contact = result.pop('_legacy_confusion_contact', False)
                hazard_wait = bool(legacy_contact or is_hazard_control_prompt(prompt)
                    or await ground_turn_save_precedes_control_check(db, combat, prompt)
                    or prompt.get('enemy_hazard_absorb_counterspell')
                    or (combat and (waiting_confusion_hit(combat, prompt) or waiting_confusion_contact(combat, prompt))))
                return_fall_wait = bool(prompt.get('return_feather_fall_counterspell') and prompt.get('hazard_target_id'))
                from services.combat_ai_weapon_control_save_service import is_weapon_control_prompt
                weapon_save_wait = is_weapon_control_prompt(prompt)
                agathys_wait = bool(prompt.get('enemy_agathys_absorb_counterspell'))
                weapon_defense_wait = any(prompt.get(flag) for flag in ALLIED_WEAPON_FLAGS.values())
                from services.enemy_riposte_weapon_absorb_service import MISS
                riposte_miss = (_get_ts(combat, original_actor).get('ai_attack_continuation') or {}).get(MISS)
                riposte_wait = bool(riposte_miss and prompt.get('pending_reaction_id') == riposte_miss)
                weapon_defense_effect = bool(result.get('enemy_weapon_absorptions') or result.get('enemy_weapon_shields'))
                retaliation = (result.get('target_state') or {}).get('retaliation') or {}
                agathys_effect = bool(retaliation.get('enemy_absorption') or result.get('paid_armor_retaliation'))
                turn_hazard = result.get('turn_start_hazard') or {}
                return_hazards = turn_hazard.get('return_hazards', [])
                return_fall = any(hazard.get('trigger') == 'fall_damage' for hazard in return_hazards)
                hazards = [result.get('hazard_result') or {}, turn_hazard, *return_hazards]
                hazard_effect = any((hazard.get('absorb_elements') or {}).get('caster_id') for hazard in hazards)
                dice = (result.get('dice_result') or {}).get('dice') or {}
                defense_effect = isinstance(dice, dict) and any(effect.get('source') in AI_SHIELDS
                    for key in ('enemy_shields', 'enemy_absorptions') for effect in dice.get(key, []))
                from services.combat_turn_start_hazard_service import has_feather_expiration
                expiry = has_feather_expiration(result)
                expiry_wait = expiry and bool(result.get('reaction_prompt'))
                dodge_wait = ai_dodge_event(combat, original_actor, original_token) if combat else None
                dodge_applied = any(step.get('action') == 'dodge' and step.get('ready_action_results') for step in action_results)
                if not (over or expiry_wait or defense_wait or hazard_wait or agathys_wait or area_fall_wait
                        or move_fall_wait or return_fall_wait or weapon_defense_wait or riposte_wait or dodge_wait
                        or weapon_save_wait) and automatic_objective(combat):
                    over, outcome = await check_and_cleanup_combat_outcome(
                        db, session=session, session_id=session_id,
                        enemies=list((session.game_state or {}).get('enemies', [])),
                        check_combat_over=CombatService().check_combat_over,
                    )
                result = {**(result or {}), 'combat_over': over, 'outcome': outcome}
                if over:
                    result.update(combat=None, lair_action_prompt=None, legendary_action_prompt=None)
                finalize_returns = result.pop('ai_return_finalize', False)
                if combat and (automatic_objective(combat) or finalize_returns) and not over and not result.get('reaction_prompt'):
                    returning = await begin_ai_return(db, session=session, combat=combat,
                        actor_id=original_actor, token=original_token, response=result, completed_turn=True)
                    if returning:
                        result = returning
                        over = bool(result.get('combat_over'))
                if combat:
                    from services.combat_banishment_return_ai_spell_service import save_spell_prefix
                    save_spell_prefix(combat, original_actor, action_results[:-1])
                    from services.combat_turn_state_service import save_turn_state
                    current_ai = _get_ts(combat, original_actor)
                    parent_ai = current_ai.get('ai_attack_continuation') or {}
                    if weapon_save_wait or any(parent_ai.get(key) for key in ('return_summary', 'ai_aftermath_id')) or (parent_ai
                            and result.get('pending_movement') and len(action_results) > 1):
                        parent_ai['return_prefix'] = deepcopy(action_results[:-1])
                        save_turn_state(combat, original_actor, current_ai)
                    result = await update_ai_return_receipt(db, session=session, combat=combat,
                        actor_id=original_actor, token=original_token, result=result)
                    remember_ai_long_casting(session, combat, original_actor, original_token, result, casting_id=casting_id)
                    from services.combat_recharge_sequence_service import get_recharge_frame
                    special = result.get('special_action') or {}
                    recharge_displacement = isinstance(special, dict) and any(
                        special.get(field) for field in ('push_distance_ft', 'pull_distance_ft'))
                    woke_sleeper = any(step.get('action') == 'wake' for step in action_results)
                    from services.spell_effect_identity_service import effect_spell_name
                    tracked_control_cast = any(effect_spell_name((step.get('spell_result') or {}).get('spell') or {})
                        in {'Color Spray', 'Hideous Laughter'} for step in action_results)
                    dodge_boundary = bool((resumed_dodge or dodge_applied) and result.get('legendary_action_prompt'))
                    if (defense_wait or defense_effect or hazard_wait or hazard_effect or agathys_wait or agathys_effect
                            or weapon_defense_wait or weapon_defense_effect or woke_sleeper or tracked_control_cast or dodge_boundary):
                        result['ai_counter_complete'] = not session.combat_active or turn_token(combat) != original_token
                    if agathys_wait or weapon_defense_wait:
                        result['ai_turn_continues'] = False
                    weapon_reaction_finished = weapon_reaction and (over or turn_token(combat) != original_token)
                    if weapon_reaction_finished:
                        current_ai = _get_ts(combat, original_actor)
                        current_ai.pop('_ai_weapon_reaction_turn', None)
                        if turn_token(combat) != original_token:
                            save_turn_state(combat, original_actor, current_ai)
                    remember_result(session, combat, original_actor, original_token, result,
                        allow_new_defense=bool(get_recharge_frame(combat) or recharge_displacement or expiry or area_fall_wait
                            or defense_wait or defense_effect or hazard_wait or hazard_effect or agathys_wait or agathys_effect
                            or return_fall_wait or return_fall or weapon_reaction_finished or weapon_defense_wait
                            or weapon_defense_effect or riposte_wait or woke_sleeper or tracked_control_cast or dodge_boundary
                            or weapon_save_wait))
                    if agathys_wait:
                        from services.ai_agathys_absorb_parent_service import bind_paid_agathys_parent

                        bind_paid_agathys_parent(session, combat, prompt)
                    elif agathys_effect and prompt:
                        from services.ai_agathys_absorb_parent_service import bind_automatic_agathys_tail

                        bind_automatic_agathys_tail(combat, original_actor)
                    if defense_wait:
                        bind_ai_shield(session, combat, result['reaction_prompt'])
                    await _remember_enemy_ready_spell_turn_origin(db, session, combat, original_actor, original_token, result)
                    _remember_enemy_opportunity_turn_origin(session, combat, original_actor, result)
                    _remember_enemy_ready_shield_turn(session, combat, original_actor, original_token, result, saved_ai)
                    result = finish_ai_move_fall_turn(session, combat, original_actor, original_token, result,
                        waiting_move=move_fall_wait)
                    remember_ai_exit(session, combat, original_actor, original_token, result)
                    remember_maneuver_turn(session, combat, original_actor, original_token, result)
                    if dodge_wait:
                        save_ai_dodge_prefix(combat, original_actor, dodge_wait, action_results[:-1])
                    if dodge_wait or resumed_dodge or dodge_applied:
                        remember_ai_dodge(session, combat, original_actor, original_token, result, waiting=bool(dodge_wait))
            await commit_revisioned(db, session, session_changed=over, combat_changed=True)
        except BaseException:
            await db.rollback()
            raise
        return await _broadcast_ai_turn_result(session, None if over else combat, db, result, user_id)


async def finish_ai_confusion_turn(db, session, combat, actor, confusion_turn):
    """Complete the current AI turn after its compulsory action has settled."""
    turn_order = combat.turn_order or []
    index = combat.current_turn_index or 0
    current = turn_order[index]
    actor_id, actor_name = current['character_id'], current.get('name', '未知')
    enemies = list((session.game_state or {}).get('enemies', []))
    is_enemy = isinstance(actor, dict)
    tick_logs = await resolve_ai_end_of_turn(db, session_id=session.id, session=session, combat=combat,
        actor_name=actor_name, is_enemy=is_enemy, enemy=actor if is_enemy else None,
        character=None if is_enemy else actor, enemies=enemies)
    dice_results = [log.dice_result for log in tick_logs if isinstance(log.dice_result, dict)]
    for log in tick_logs:
        db.add(log)
    advance_result = await advance_ai_turn(combat, session, db, turn_order, (index + 1) % len(turn_order))
    return {
        'actor_id': actor_id, 'actor_name': actor_name,
        'narration': build_confusion_turn_log(actor_name, confusion_turn),
        'attack_result': {}, 'damage': 0, 'target_id': None, 'target_new_hp': None,
        'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
        'combat_over': False, 'outcome': None, 'entity_positions': dict(combat.entity_positions or {}),
        'confusion_end_save': next((result for result in dice_results if result.get('type') == 'confusion_end_save'), None),
        'condition_end_saves': [result for result in dice_results if result.get('type') == 'condition_end_save'],
        **advance_result, 'confusion_turn': advance_result.get('confusion_turn') or confusion_turn,
    }


async def _ai_combat_turn_locked(
    session_id: str,
    req: AITurnRequest,
    db: AsyncSession,
    session,
    user_id: str,
):
    await db.refresh(session)
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")

    combat_result = await db.execute(
        select(CombatState)
        .where(CombatState.session_id == session_id)
        .order_by(CombatState.created_at.desc())
    )
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")
    if req.combat_id and req.combat_id != str(combat.id):
        raise HTTPException(409, '原AI回合所属战斗已改变，请刷新。')

    turn_order = combat.turn_order or []
    if not turn_order:
        raise HTTPException(400, "先攻顺序为空")

    turn_index = combat.current_turn_index or 0
    current    = turn_order[turn_index]
    expected_token = req.expected_turn_token
    current_token = _combat_turn_token(combat, current)
    if expected_token and expected_token != current_token:
        raise HTTPException(409, "AI turn token is stale; refresh combat state")
    current_character = await db.get(Character, current.get("character_id"))
    if (current_character and not is_ai_controlled(session, current_character)) or (not current_character and current.get("is_player")):
        raise HTTPException(400, "当前是玩家回合，请使用 /action 接口")

    actor_id   = current.get("character_id", "")
    actor_name = current.get("name", "未知")
    state      = session.game_state or {}
    enemies    = list(state.get("enemies", []))
    positions  = dict(combat.entity_positions or {})
    is_enemy   = actor_id in [e["id"] for e in enemies]
    from services.combat_dodge_ready_service import ai_dodge_event
    if event := ai_dodge_event(combat, actor_id, current_token):
        enemy = next((row for row in enemies if str(row.get('id')) == actor_id), None)
        return await handle_ai_simple_action(combat, session, db, turn_order, (turn_index + 1) % len(turn_order),
            actor_id, actor_name, 'dodge', None, event['ai']['reason'], positions, is_enemy,
            enemy=enemy, character=current_character, enemies=enemies, session_id=session_id, resume_dodge=event)

    from services.combat_ai_budget_service import initialize_ai_budget, begin_ai_action, decision_allowed
    ai_atk_max, ai_move_max = await _calc_entity_turn_limits(db, session, actor_id)
    current_turn_state = _get_ts(combat, actor_id)
    resume_attack = current_turn_state.get("ai_attack_continuation")
    paid_attack_complete = bool(current_turn_state.get('_ai_weapon_reaction_turn') == current_token or (resume_attack or {}).get('post_attack')
        or current_turn_state.get('_ai_incoming_return')
        or (resume_attack or {}).get('ai_aftermath_id') or (resume_attack or {}).get('return_summary')
        or ((resume_attack or {}).get('decision') or {}).get('_commanders_origin'))
    first_ai_entry = initialize_ai_budget(combat, actor_id,
        attacks_max=ai_atk_max, movement_max=ai_move_max, token=current_token)
    if is_enemy and first_ai_entry and not resume_attack:
        enemy = next((x for x in enemies if str(x.get("id")) == str(actor_id)), None)
        recharge_result = refresh_recharge_abilities_at_turn_start(enemy)
        legendary_action_result = refresh_legendary_actions_for_turn_start(enemy)
        if recharge_result["changed"] or legendary_action_result["changed"]:
            state["enemies"] = enemies
            session.game_state = dict(state)
            flag_modified(session, "game_state")

    from services.combat_death_save_service import record_turn_start, death_save_due, resolve_turn_death_save
    record_turn_start(combat, current_character, db=db, session_id=session.id)
    if death_save_due(session, combat, current_character):
        resolve_turn_death_save(db, session, combat, current_character, auto_use_indomitable=True)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)

    # ── 获取施动者数据 ─────────────────────────────────────
    ai_ctx = await build_ai_turn_context(db, session, combat, actor_id, actor_name, enemies)
    actor_derived = ai_ctx["actor_derived"]
    actor_hp = ai_ctx["actor_hp"]
    e = ai_ctx["enemy_ref"]  # 敌人实体引用（供回合结束条件tick使用）
    achar = ai_ctx["ally_ref"]  # 队友实体引用（供回合结束条件tick使用）
    player = ai_ctx["player"]
    companions_alive = ai_ctx["companions_alive"]
    enemies_alive = ai_ctx["enemies_alive"]
    all_characters = ai_ctx["all_characters"]
    actor_full = ai_ctx["actor_full"]

    # A completed or surrendered enemy does not take another turn.
    from services.world_entity_reconciliation import enemy_life_state
    surrendered = bool(is_enemy and e and enemy_life_state(e) == 'surrendered')
    if (actor_hp <= 0 or surrendered) and not paid_attack_complete:
        if resume_attack:
            from services.combat_turn_state_service import save_turn_state
            state = _get_ts(combat, actor_id)
            state.pop('ai_attack_continuation', None)
            save_turn_state(combat, actor_id, state)
        next_index = (combat.current_turn_index + 1) % max(len(turn_order), 1)
        advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return await _broadcast_ai_turn_result(session, combat, db, {
            "actor_name": actor_name, "narration": f"{actor_name} 已{'投降' if surrendered else '倒下'}，跳过回合。",
            "actor_id": actor_id,
            "attack_result": {}, "damage": 0, "target_id": None, "target_new_hp": None,
            "next_turn_index": next_index, "round_number": combat.round_number,
            "combat_over": False, "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
            **advance_result,
        }, user_id)

    # ── 计算下一回合索引（多处提前返回需要使用）────────────
    next_index = (combat.current_turn_index + 1) % max(len(turn_order), 1)

    # ── AI 决策：选择目标和行动 ─────────────────────────────
    actor_rule_state = (
        {
            "hp_current": e.get("hp_current", actor_hp),
            "death_saves": e.get("death_saves"),
            "class_resources": e.get("class_resources") or {},
            "conditions": e.get("conditions", []),
        }
        if is_enemy and e
        else {
            "hp_current": getattr(achar, "hp_current", actor_hp),
            "death_saves": getattr(achar, "death_saves", None),
            "class_resources": getattr(achar, "class_resources", None) or {},
            "conditions": getattr(achar, "conditions", None) or [],
        }
    )
    from services.combat_action_rules_service import action_blocking_reasons
    if action_blocking_reasons(actor_rule_state) and not paid_attack_complete:
        if resume_attack:
            from services.combat_turn_state_service import save_turn_state
            state = _get_ts(combat, actor_id)
            state.pop('ai_attack_continuation', None)
            save_turn_state(combat, actor_id, state)
        skipped_reasons = action_blocking_reasons(actor_rule_state)
        actor = e if is_enemy else achar
        from services.combat_control_rules_service import active_control_effects
        from services.combat_core_spell_service import field
        controlled = any(active_control_effects(field(actor, 'conditions'), field(actor, 'condition_durations')))
        saves = []
        if controlled:
            logs = await resolve_ai_end_of_turn(db, session_id=session.id, session=session, combat=combat,
                actor_name=actor_name, is_enemy=is_enemy, enemy=e, character=achar, enemies=enemies)
            db.add_all(logs)
            saves = [log.dice_result for log in logs
                if isinstance(log.dice_result, dict) and log.dice_result.get('type') == 'condition_end_save']
        original_token = req.expected_turn_token
        advance_result = await advance_ai_turn(combat, session, db, turn_order, next_index)
        response = {
            "actor_name": actor_name,
            "narration": f"{actor_name} cannot act ({', '.join(skipped_reasons)}), skipping turn.",
            **({'condition_end_saves': saves} if controlled else {}),
            "actor_id": actor_id,
            "attack_result": {},
            "damage": 0,
            "target_id": None,
            "target_new_hp": None,
            "next_turn_index": next_index,
            "round_number": combat.round_number,
            "combat_over": False,
            "outcome": None,
            "entity_positions": dict(combat.entity_positions or {}),
            **advance_result,
        }
        if controlled and original_token:
            from services.ai_counterspell_service import remember_result as remember_end_save_result
            response = remember_end_save_result(session, combat, actor_id, original_token, response,
                allow_new_defense=True, complete=True)
        await commit_revisioned(db, session, session_changed=False, combat_changed=True)
        return await _broadcast_ai_turn_result(session, combat, db, response, user_id)

    if resume_attack:
        begin_ai_action(combat, actor_id, kind=(resume_attack.get('decision') or {}).get('action_type'))
        if resume_attack.get('action_type') in {'dash', 'disengage'}:
            response = await handle_ai_simple_action(combat, session, db, turn_order, next_index,
                actor_id, actor_name, resume_attack['action_type'], resume_attack.get('target_id'),
                resume_attack.get('reason', ''), positions, is_enemy, enemy=e, character=achar,
                enemies=enemies, session_id=session_id, decision=resume_attack.get('decision') or {},
                user_id=user_id, resume_action=resume_attack)
            return await _broadcast_ai_turn_result(session, combat, db, response, user_id, decision=resume_attack.get('decision'))
        response = await handle_ai_attack_action(session_id, db, session, combat,
            turn_order, next_index, actor_id, actor_name, is_enemy, e, achar,
            actor_derived, player, companions_alive, enemies, enemies_alive,
            all_characters, positions, resume_attack.get("target_id"),
            resume_attack.get("reason", ""), resume_attack.get("decision") or {},
            resume_attack=resume_attack, user_id=user_id)
        return await _broadcast_ai_turn_result(session, combat, db, response, user_id, decision=resume_attack.get('decision'))

    confused_actor = e if is_enemy else achar
    confusion_turn = apply_confusion_turn_start(combat, actor_id, confused_actor, session=session, defer_movement=True)
    if confusion_turn and confusion_turn.get("outcome") != "act_normally":
        from services.ai_counterspell_service import identity
        from services.combat_banishment_return_hazard_service import return_hazard_results
        from services.combat_turn_start_hazard_service import _ordinary_wait, turn_start_wait_fields

        combat_id = str(combat.id)
        after = {'ai_confusion_fallback': True, 'origin': {'key': identity(combat_id, current_token),
            'actor_id': str(actor_id), 'payload': {'combat_id': combat_id, 'expected_turn_token': current_token}}}
        if confusion_turn['outcome'] == 'random_move' and 'steps' not in confusion_turn['movement']:
            from services.combat_turn_start_hazard_service import begin_turn_start_hazard, finish_hazard_boundary

            contact_after = {'finish_confusion_ai': True, 'origin': after['origin']}
            hazard, prompt = await begin_turn_start_hazard(db, session=session, combat=combat,
                entity_id=actor_id, after=contact_after)
            confusion_turn = _get_ts(combat, actor_id)['confusion_turn']
            moved = confusion_turn['movement']
            if hazard or prompt or moved.get('opportunity_attacks') or moved.get('ready_action_results'):
                boundary = await finish_hazard_boundary(db, session, combat, contact_after, hazard, prompt)
                return {'_legacy_confusion_contact': True, 'actor_id': actor_id, 'actor_name': actor_name,
                    'narration': build_confusion_turn_log(actor_name, confusion_turn), 'attack_result': {},
                    'damage': 0, 'target_id': None, 'target_new_hp': None,
                    'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
                    'entity_positions': dict(combat.entity_positions or {}), 'confusion_turn': confusion_turn, **boundary}
            return await finish_ai_confusion_turn(db, session, combat, confused_actor, confusion_turn)
        had_confusion_attack = bool(confusion_turn.get("attack"))
        confusion_attack = await resolve_confusion_random_melee_attack(
            db, session=session, combat=combat, entity_id=actor_id, actor=confused_actor,
            enemies=enemies, confusion_turn=confusion_turn, shield_parent=after,
        )
        if confusion_attack and (prompt := confusion_attack.get('reaction_prompt')):
            hazard, _ = _ordinary_wait(combat, actor_id, prompt, return_hazard_results(combat))
            return {**turn_start_wait_fields(prompt), 'turn_start_hazard': hazard,
                'actor_id': actor_id, 'actor_name': actor_name,
                'narration': build_confusion_turn_log(actor_name, confusion_turn),
                'next_turn_index': combat.current_turn_index, 'round_number': combat.round_number,
                'combat_over': False, 'outcome': None,
                'entity_positions': dict(combat.entity_positions or {}), 'confusion_turn': confusion_turn}
        if confusion_attack and not had_confusion_attack:
            db.add(GameLog(
                session_id=session_id, role="system", log_type="combat",
                content=build_confusion_attack_log(actor_name, confusion_attack),
                dice_result={"confusion_attack": confusion_attack},
            ))
        return await finish_ai_confusion_turn(db, session, combat, confused_actor, confusion_turn)

    from services.combat_slow_ai_target_service import choose_ai_delayed_aim, choose_player_cast_aim_for_ai
    from services.combat_slow_spell_delay_service import AI_PLAYER_COMPLETION, ready_delayed_spell, take_ready_ai_spell
    player_completion = _get_ts(combat, actor_id).get(AI_PLAYER_COMPLETION) or {}
    active_completion = player_completion.get('turn_token') == current_token
    delayed = ready_delayed_spell(combat, e if is_enemy else achar, actor_id)
    if active_completion or delayed:
        cast = {} if active_completion else delayed['cast']
        if 'ai_context' in cast:
            aimed = await choose_ai_delayed_aim(db, session, combat, e if is_enemy else achar,
                cast, enemies, all_characters if is_enemy else enemies_alive, enemies if is_enemy else all_characters)
            if aimed is not None:
                saved_cast = take_ready_ai_spell(combat, actor_id, delayed, context=aimed)
                response = await handle_ai_spell_action(session_id, db, session, combat, turn_order, next_index,
                    actor_id, actor_name, is_enemy, achar, actor_derived, None, '', {},
                    state, enemies, enemies_alive, all_characters, enemy=e, resume_cast=saved_cast)
                return await _broadcast_ai_turn_result(session, combat, db, response, user_id)
        else:
            from api.combat.ai_turn_spell import finish_player_slow_spell_as_ai
            aim = (player_completion.get('aim', {}) if active_completion else
                await choose_player_cast_aim_for_ai(db, session, combat, achar, delayed, enemies, enemies_alive, all_characters))
            if aim is not None:
                response = await finish_player_slow_spell_as_ai(db, session, combat, achar, actor_name, user_id,
                    player_completion['pending_spell_id'] if active_completion else delayed['completion_id'], aim)
                return await _broadcast_ai_turn_result(session, combat, db, response, user_id)

    from services.combat_ai_long_casting_service import continue_ai_long_casting
    casting_response = await continue_ai_long_casting(db, session, combat, achar, user_id)
    if casting_response is not None:
        return await _broadcast_ai_turn_result(session, combat, db, casting_response, user_id)

    _resume_reactor_id, _resume_ts, resume_spell = find_resumable_spell_reaction(combat, actor_id)
    if resume_spell:
        def calc_difficulty(_parsed):
            return "normal"

        async def get_ai_decision(**_kwargs):
            return resume_spell.get("decision") or {}
    else:
        from services.ai_combat_agent import get_ai_decision, calc_difficulty

    # 获取模组难度
    _module = await db.get(Module, session.module_id) if session.module_id else None
    _parsed = get_module_content(_module)
    _difficulty = calc_difficulty(_parsed)

    # 获取战术/性格
    _tactics = actor_full.get("tactics", "") if is_enemy else ""
    _personality = ""
    if not is_enemy and achar:
        _personality = f"{achar.personality or ''} 战斗偏好: {actor_derived.get('combat_preference', '平衡')}"

    # 调用 AI 决策
    from services.combat_battlefield_brief import battlefield_brief, objective_aware_enemy_decision
    decision = await get_ai_decision(
        actor=actor_full,
        actor_is_enemy=is_enemy,
        all_characters=all_characters,
        all_enemies=enemies_alive,
        positions=dict(combat.entity_positions or {}),
        module_difficulty=_difficulty,
        module_tactics=_tactics,
        actor_personality=_personality,
        battlefield=battlefield_brief(combat, all_characters),
        grid_data=dict(combat.grid_data or {}),
    )
    if is_enemy and not decision.get('_planned'):
        decision = objective_aware_enemy_decision(combat=combat, actor=actor_full, decision=decision,
            characters=all_characters, positions=dict(combat.entity_positions or {}))
        decision = apply_tactical_role_decision(
            actor=actor_full,
            decision=decision,
            all_characters=all_characters,
            all_enemies=enemies_alive,
            positions=dict(combat.entity_positions or {}),
            grid_data=dict(combat.grid_data or {}),
        )

    # Revalidate the action budget even if a legacy/model adapter returns a free-form intent.
    if not decision_allowed(_get_ts(combat, actor_id), decision, actor=achar or e):
        from services.combat_ai_options import build_decision_options, select_decision
        legal = build_decision_options(actor=actor_full, actor_is_enemy=is_enemy,
            all_characters=all_characters, all_enemies=enemies_alive,
            positions=dict(combat.entity_positions or {}), grid_data=dict(combat.grid_data or {}))
        from services.combat_action_rules_service import is_slowed
        if is_slowed(achar or e):
            state = _get_ts(combat, actor_id)
            legal = [candidate for candidate in legal if decision_allowed(state, candidate, actor=achar or e)]
        decision = (select_decision(legal, fallback=True) if legal else
            {'action_type': 'end_turn', '_planned': True, 'reason': '没有可继续使用的动作。'})
    begin_ai_action(combat, actor_id, kind=decision.get('action_type'))

    from services.combat_ai_bonus_maneuver_service import apply_ai_bonus_plan
    decision = await apply_ai_bonus_plan(db, session=session, combat=combat, actor=achar, decision=decision)

    # 从决策中获取目标
    decided_target_id = decision.get("target_id")
    decided_action = decision.get("action_type", "attack")
    decided_reason = decision.get("reason", "")
    if decided_action == 'ready_spell':
        from services.combat_ai_ready_illusion_service import declare_ai_ready_illusion
        from services.combat_ai_ready_cure_wounds_service import declare_ai_ready_twinned
        from services.metamagic_service import TWINNED_CURE_WOUNDS

        declare = declare_ai_ready_twinned if decision.get(TWINNED_CURE_WOUNDS) else declare_ai_ready_illusion
        prepared = None
        if is_enemy:
            from services.combat_ai_ready_control_service import declare_enemy_control_ready
            prepared = await declare_enemy_control_ready(db, session=session, combat=combat,
                caster=e, enemies=enemies, decision=decision)
        if prepared is None:
            prepared = await declare(db, session=session, combat=combat,
                caster=e if is_enemy else achar, enemies=enemies, decision=decision)
        if prepared is not None:
            await commit_revisioned(db, session, session_changed=True, combat_changed=True)
            return await _broadcast_ai_turn_result(session, combat, db, prepared, user_id)
        decided_action, decided_target_id = 'dodge', None
        decided_reason = '原准备条件已不可用，保持防御。'
        decision = {'action_type': 'dodge', '_planned': True}
    simple_response = await handle_ai_simple_action(
        combat,
        session,
        db,
        turn_order,
        next_index,
        actor_id,
        actor_name,
        decided_action,
        decided_target_id,
        decided_reason,
        positions,
        is_enemy,
        enemy=e,
        character=achar,
        enemies=enemies,
        session_id=session_id,
        decision=decision,
        user_id=user_id,
        receipt_token=req.expected_turn_token,
    )
    if simple_response is not None:
        return await _broadcast_ai_turn_result(session, combat, db, simple_response, user_id, decision=decision)

    special_response = await handle_ai_special_action(
        session_id,
        db,
        session,
        combat,
        turn_order,
        next_index,
        actor_id,
        actor_name,
        is_enemy,
        e,
        enemies,
        all_characters,
        positions,
        decided_target_id,
        decided_reason,
        decision,
    )
    if special_response is not None:
        return await _broadcast_ai_turn_result(session, combat, db, special_response, user_id)

    spell_response = await handle_ai_spell_action(
        session_id,
        db,
        session,
        combat,
        turn_order,
        next_index,
        actor_id,
        actor_name,
        is_enemy,
        achar,
        actor_derived,
        decided_target_id,
        decided_reason,
        decision,
        state,
        enemies,
        enemies_alive,
        all_characters,
        enemy=e,
    )
    if spell_response is not None:
        return await _broadcast_ai_turn_result(session, combat, db, spell_response, user_id)

    if decided_action == 'spell' and (achar or decision.get('_monster_spell_grant_id')):
        from services.combat_ai_role_decision_service import _resolve_spell_name
        from services.combat_ai_ready_control_service import SPELL as LAUGHTER
        from services.combat_disguise_service import is_disguise_self
        from services.combat_minor_illusion_service import is_minor_illusion
        resolved = _resolve_spell_name(decision.get('action_name') or '', achar or e)
        if resolved and ((achar and (is_minor_illusion(resolved[1]) or is_disguise_self(resolved[1])))
                or (is_enemy and resolved[1].get('name_en') == LAUGHTER)):
            fallback_reason = '原幻象选择已不可用，保持防御。' if achar else '原怪物施法选择已不可用，保持防御。'
            response = await handle_ai_simple_action(combat, session, db, turn_order, next_index,
                actor_id, actor_name, 'dodge', None, fallback_reason, positions, is_enemy,
                enemy=e, character=achar, enemies=enemies, session_id=session_id, user_id=user_id)
            return await _broadcast_ai_turn_result(session, combat, db, response, user_id)

    # A declined/unavailable bonus spell must not fall through to a free Attack action.
    if not decision_allowed(_get_ts(combat, actor_id),
            {'action_type': 'war_magic' if decided_action == 'war_magic' else 'attack'}, actor=achar or e):
        response = await handle_ai_simple_action(combat, session, db, turn_order, next_index,
            actor_id, actor_name, 'end_turn', None, '本回合动作已用尽', positions, is_enemy,
            enemy=e, character=achar, enemies=enemies, session_id=session_id, user_id=user_id)
        return await _broadcast_ai_turn_result(session, combat, db, response, user_id, decision=decision)

    attack_response = await handle_ai_attack_action(
        session_id,
        db,
        session,
        combat,
        turn_order,
        next_index,
        actor_id,
        actor_name,
        is_enemy,
        e,
        achar,
        actor_derived,
        player,
        companions_alive,
        enemies,
        enemies_alive,
        all_characters,
        positions,
        decided_target_id,
        decided_reason,
        decision,
        user_id=user_id,
    )
    if attack_response is not None:
        return await _broadcast_ai_turn_result(session, combat, db, attack_response, user_id, decision=decision)


# ── 移动 ─────────────────────────────────────────────────
