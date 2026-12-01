"""
api.combat.class_features — combat class feature endpoint.
"""
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Character, CombatState, GameLog
from api.deps import (
    assert_can_act,
    assert_session_access,
    entity_snapshot,
    get_user_id,
    get_session_or_404,
)
from api.combat._shared import _broadcast_combat, _get_ts, svc, _project_ai_control_prompts_for_user
from api.combat.schemas import ClassFeatureRequest
from services.combat_class_feature_service import (
    CombatClassFeatureError,
    resolve_combat_class_feature,
)
from services.combat_narrator import narrate_action
from services.arcane_charge_service import resolve_arcane_charge
from api.combat._shared import _assert_expected_turn_token
from services.combat_command_service import replay_for_current_operator, remember_combat_response, assert_no_pending_attack, assert_no_pending_spell, assert_no_pending_smite
from services.combat_reaction_command_service import assert_no_pending_reaction
from services.combat_boss_command_service import assert_no_pending_boss_window
from services.dnd_rules import roll_dice
from services.state_revision_service import commit_revisioned
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/class-feature", response_model=CombatActionResult)
async def use_class_feature(
    session_id: str,
    req: ClassFeatureRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    使用职业战斗特性：
    - second_wind:  Fighter 1+, 恢复 1d10+level HP, 附赠行动, 每短休1次
    - action_surge: Fighter 2+, 本回合获得额外行动, 每短休1次
    - rage:         Barbarian 1+, 进入/退出狂暴, 附赠行动
    - cunning_action_dash: Rogue 2+, 附赠行动冲刺
    - cunning_action_disengage: Rogue 2+, 附赠行动脱离
    - cunning_action_hide: Rogue 2+, 附赠行动隐匿
    """
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    receipt_key = f'feature:{req.request_id}' if req.request_id else None
    if receipt_key:
        replay = await replay_for_current_operator(db,session,user_id,receipt_key,req.model_dump())
        if replay is not None:
            return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
    if not session.combat_active:
        raise HTTPException(400, "当前不在战斗中")

    combat_result = await db.execute(select(CombatState).where(CombatState.session_id == session_id))
    combat = combat_result.scalars().first()
    if not combat:
        raise HTTPException(404, "战斗状态不存在")

    from services.combat_banishment_return_command_service import command_frame, start_return_command, finish_return_command
    frame = command_frame(combat)
    if frame:
        # Legacy clients without a request ID can still recover their saved
        # command while its consequences wait; no second Rage is executed.
        if not receipt_key and frame['kind'] == 'class_feature' and frame['payload'] == req.model_dump():
            replay = await replay_for_current_operator(db, session, user_id, frame['key'], frame['payload'])
            return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
        raise HTTPException(409, '请先完成上一次返场结算。')

    player_id = session.player_character_id
    if combat.turn_order:
        try:
            current = combat.turn_order[combat.current_turn_index or 0]
            current_id = current.get("character_id") if isinstance(current, dict) else None
            if current_id:
                player_id = current_id
        except (IndexError, AttributeError):
            pass
    if req.entity_id and str(req.entity_id) != str(player_id):
        raise HTTPException(409, '当前行动者已改变，请刷新战斗状态。')
    if req.combat_id and str(req.combat_id) != str(combat.id):
        raise HTTPException(409, '战斗已改变，请刷新后重试。')
    _assert_expected_turn_token(combat,req.expected_turn_token,detail_prefix='Class feature')
    await assert_can_act(session, user_id, player_id, db)
    if req.feature_name == 'arcane_charge' and not receipt_key:
        saved = _get_ts(combat, player_id).get('_arcane_charge_fall') or {}
        if saved.get('feature_request') == req.model_dump():
            replay = await replay_for_current_operator(db, session, user_id, saved['feature_key'], saved['feature_request'])
            if replay is not None:
                return replay
    assert_no_pending_boss_window(session)
    assert_no_pending_attack(combat)
    assert_no_pending_spell(combat)
    assert_no_pending_smite(combat)
    await assert_no_pending_reaction(db,combat)
    player = await db.get(Character, player_id)
    if not player:
        raise HTTPException(404, "Player character not found")

    target = None
    if req.target_id:
        target = await db.get(Character, req.target_id)
        if not target:
            raise HTTPException(404, "Target character not found")
        if str(target.session_id) != str(session_id):
            raise HTTPException(400, "Target character is not in this session.")
        _assert_class_feature_target_in_combat(req.target_id, combat)

    turn_state = _get_ts(combat, player_id)
    try:
        if req.feature_name == 'arcane_charge':
            receipt_key = receipt_key or f'feature:auto:{uuid4()}'
            result = await resolve_arcane_charge(db, session=session, player=player, combat=combat,
                turn_state=turn_state, destination=req.destination, command=req.model_dump(), receipt_key=receipt_key)
        elif req.feature_name == 'weapon_recall':
            from services.weapon_bond_service import resolve_combat_weapon_recall
            result = await resolve_combat_weapon_recall(db, session=session, character=player, combat=combat,
                turn_state=turn_state, weapon_id=req.weapon_id)
        else:
            result = resolve_combat_class_feature(
                feature=req.feature_name,
                player=player,
                player_id=player_id,
                combat=combat,
                turn_state=turn_state,
                combat_service=svc,
                roll_dice_fn=roll_dice,
                target=target,
                target_id=req.target_id,
                form_name=req.form_name,
            )
    except CombatClassFeatureError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    ready_results = []
    if req.feature_name == 'ki_patient_defense':
        from services.combat_dodge_ready_service import after_dodge

        # The feature resolver has paid ki and the bonus action. Resolve any
        # resulting Ready choices before the enclosing feature receipt commits.
        ready_results = await after_dodge(db, session, combat, player, svc)

    concentration_exit = None
    if req.feature_name == 'rage' and (player.class_resources or {}).get('raging'):
        from services.combat_concentration_end_service import end_concentration_for_character
        concentration_exit = await end_concentration_for_character(db, session, player, reason='raging')
        from services.mending_casting_state_service import interrupt_raging_long_casts
        # Also close any orphaned legacy casting record, without restoring it.
        interrupt_raging_long_casts(session, player)
        from services.concentration_identity_service import public_class_resources
        result.class_resources = public_class_resources(player)
        result.turn_state = _get_ts(combat, player_id)
        if concentration_exit.ended:
            result.narration += ' 狂暴使原专注结束。'
            result.effects = {**(result.effects or {}),
                'concentration_ended': True, 'concentration_spell_name': concentration_exit.spell_name,
                'concentration_effect_updates': concentration_exit.concentration_effect_updates,
                'ready_action_failed': concentration_exit.ready_action_failed}

    narration = result.narration
    vivid = None if req.feature_name in {'wild_shape','wild_shape_end','arcane_charge','weapon_recall'} else await narrate_action(
        actor_name=player.name,
        actor_class=result.character_class,
        target_name="",
        action_type="class_feature",
        extra_details=narration,
    )
    if vivid:
        narration = vivid

    target_character = result.target or player
    actor_state = _class_feature_entity_state(player)
    if result.effects and req.feature_name in {'arcane_charge', 'weapon_recall'}:
        actor_state['position'] = (combat.entity_positions or {}).get(str(player_id))
    if target_character.id == player.id:
        target_state = actor_state
    else:
        target_state = _class_feature_entity_state(target_character)
    class_feature_payload = {
        "type": "class_feature",
        "feature": req.feature_name,
        "narration": narration,
        "actor_id": str(player_id),
        "actor_name": player.name,
        "target_id": str(target_character.id),
        "target_name": target_character.name,
        "target_state": target_state,
        "actor_state": actor_state,
        "turn_state": {key: value for key, value in result.turn_state.items() if key != 'pending_indomitable'},
        "class_resources": result.class_resources,
    }
    if result.dice_roll is not None:
        class_feature_payload["dice_roll"] = result.dice_roll
    if result.effects:
        class_feature_payload.update(result.effects)

    waiting_for_damage = (result.reaction_prompt or {}).get('trigger') in {'hazard_absorb', 'fall_damage'}
    response = {
        "action": "class_feature",
        "actor_id": str(player_id),
        "pending_save": bool(result.reaction_prompt) and not waiting_for_damage,
        **({"pending_damage": True, "pending_defense": True} if waiting_for_damage else {}),
        "reaction_prompt": result.reaction_prompt,
        "feature": req.feature_name,
        "narration": narration,
        "turn_state": result.turn_state,
        "class_resources": result.class_resources,
        "hp_current": player.hp_current,
        "temporary_hp": result.temporary_hp,
        "hp_max": result.hp_max,
        "dice_roll": result.dice_roll,
        "target_id": str(target_character.id),
        "target_name": target_character.name,
        "target_state": target_state,
        "actor_state": actor_state,
        "dice_result": class_feature_payload,
        "special_action": class_feature_payload,
        **({"ready_action_results": ready_results} if ready_results else {}),
    }
    hazard = (result.effects or {}).get('hazard_result') or {}
    if req.feature_name == 'arcane_charge' and hazard.get('trigger') == 'fall_damage' and not result.reaction_prompt:
        from services.combat_outcome_service import check_and_cleanup_combat_outcome
        over, outcome = await check_and_cleanup_combat_outcome(db, session=session, session_id=session.id,
            enemies=list((session.game_state or {}).get('enemies') or []), check_combat_over=svc.check_combat_over)
        if over:
            response.update(combat_over=True, outcome=outcome)
    if concentration_exit and concentration_exit.ended:
        response.update(result.effects)
        receipt_key = receipt_key or f'feature:auto:{uuid4()}'
        start_return_command(combat, kind='class_feature', actor_id=player_id,
            key=receipt_key, payload=req.model_dump(), response=response)
        response = await finish_return_command(db, session=session, combat=combat)
    elif receipt_key:
        remember_combat_response(session,key=receipt_key,combat_id=str(combat.id),actor_id=str(player_id),payload=req.model_dump(),response=response)

    db.add(GameLog(
        session_id=session_id,
        role="player",
        content=narration,
        log_type="combat",
        dice_result=class_feature_payload,
    ))
    # Recall moves inventory; Rage ends campaign concentration and long casting.
    # Invalidate sheet commands prepared before either change as well as combat.
    over = bool(response.get('combat_over'))
    await commit_revisioned(db, session,
        session_changed=over or req.feature_name in {'weapon_recall', 'rage'}, combat_changed=True)
    if over:
        from api.combat._shared import _release_turn_advance_lock
        _release_turn_advance_lock(str(session.id))
    await _broadcast_combat(
        session,
        None if over else combat,
        CombatUpdate(
            action="class_feature",
            reaction_prompt=response.get('reaction_prompt'),
            pending_save=response.get('pending_save', False),
            **{key: response[key] for key in ('pending_damage', 'pending_defense') if key in response},
            actor_id=str(player_id),
            actor_name=player.name,
            narration=narration,
            feature=req.feature_name,
            target_id=str(target_character.id),
            target_name=target_character.name,
            target_state=response['target_state'],
            actor_state=response['actor_state'],
            dice_result=response['dice_result'],
            special_action=response['special_action'],
            concentration_ended=response.get('concentration_ended', False),
            concentration_spell_name=response.get('concentration_spell_name'),
            concentration_effect_updates=response.get('concentration_effect_updates', []),
            ready_action_failed=response.get('ready_action_failed'),
            banishment_return=response.get('banishment_return'),
            ready_action_results=ready_results,
            combat_over=response.get('combat_over'),
            outcome=response.get('outcome'),
        ),
        db=db,
    )

    return await _project_ai_control_prompts_for_user(db, session, user_id, response)


def _assert_class_feature_target_in_combat(target_id: str, combat: CombatState) -> None:
    combat_ids = set()
    for entry in combat.turn_order or []:
        if isinstance(entry, dict) and entry.get("character_id"):
            combat_ids.add(str(entry["character_id"]))
    combat_ids.update(str(entity_id) for entity_id in (combat.entity_positions or {}).keys())
    if combat_ids and str(target_id) not in combat_ids:
        raise HTTPException(400, "Target character is not in this combat.")


def _class_feature_entity_state(character: Character) -> dict:
    state = entity_snapshot(character)
    state["target_id"] = str(character.id)
    return state
