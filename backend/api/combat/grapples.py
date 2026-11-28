"""
api.combat.grapples — Grapple and shove combat endpoint.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import Character, GameLog
from api.deps import (
    assert_can_act,
    get_user_id,
    get_session_or_404,
)
from api.combat._shared import _broadcast_combat, _project_ai_control_prompts_for_user
from api.combat.schemas import GrappleEscapeRequest, GrappleShoveRequest
from schemas.combat_responses import CombatActionResult
from schemas.ws_events import CombatUpdate
from services.armor_proficiency_service import armor_roll_context
from services.combat_action_rules_service import CombatActionRuleError, validate_can_take_reaction
from services.combat_grapple_service import CombatGrappleError, resolve_grapple_shove
from services.combat_reaction_service import (
    CuttingWordsError,
    calculate_cutting_words_ability_check_prevention,
    spend_cutting_words_resource,
)
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import public_class_resources
from services.dnd_rules import get_life_state, roll_skill_check, normalize_condition
from services.combat_grapple_rules_service import grapple_sources, with_grapple_sources
from services.state_revision_service import commit_revisioned
from services.combat_turn_command_service import prepare_turn_command, remember_turn_command

from api.combat.mutation_route import CombatMutationRoute

router = APIRouter(prefix="/game", tags=["combat"], route_class=CombatMutationRoute)


@router.post("/combat/{session_id}/grapple-shove", response_model=CombatActionResult)
async def grapple_shove(
    session_id: str,
    req: GrappleShoveRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """
    Grapple or Shove action. Replaces one attack.
    Grapple: contested Athletics check, success → target grappled (speed=0)
    Shove: contested Athletics check, success → target prone or pushed 5ft
    """
    session = await get_session_or_404(session_id, db)
    combat, replay = await prepare_turn_command(db, session, req, user_id=user_id, kind="grapple_shove")
    if replay is not None:
        from services.shove_feather_fall_counterspell_service import require_waiting_shove_replay

        await require_waiting_shove_replay(db, session, req, replay)
        return await _project_ai_control_prompts_for_user(db, session, user_id, replay)
    actor_id = _current_grapple_actor(session, combat)
    await assert_can_act(session, user_id, actor_id, db)

    try:
        result = await resolve_grapple_shove(
            db,
            session=session,
            combat=combat,
            action_type=req.action_type,
            target_id=req.target_id,
            shove_type=req.shove_type,
            use_cutting_words=bool(req.use_cutting_words),
        )
    except CombatGrappleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    payload = result.payload
    ready_parent = False
    if result.displacement:
        from services.combat_fall_move_service import authored_drop_at
        origin, destination = result.displacement
        if authored_drop_at(combat, destination):
            from services.combat_shove_fall_service import start_shove_fall
            await start_shove_fall(db, session, combat, actor_id=actor_id, req=req,
                result=payload, origin=origin, destination=destination)
        else:
            from services.combat_shove_ready_service import start_shove_ready
            ready_parent = await start_shove_ready(db, session, combat, req, actor_id=actor_id,
                result=payload, origin=origin, destination=destination)

    db.add(GameLog(
        session_id=session_id,
        role="player",
        content=result.narration,
        log_type="combat",
        dice_result=result.log_dice_result,
    ))
    if not ready_parent:
        remember_turn_command(session, req, kind="grapple_shove", actor_id=actor_id, response=payload)
    combat_over = payload["combat_over"]
    await commit_revisioned(db, session, session_changed=bool(combat_over), combat_changed=True)
    continuation_fields = {}
    if ready_parent or payload.get('pending_movement'):
        keys = ('ready_action_results', 'pending_movement', 'pending_counterspell', 'pending_defense',
            'pending_save', 'pending_concentration', 'pending_after_damage', 'pending_damage')
        continuation_fields = {key: payload[key] for key in keys if key in payload}
        continuation_fields['player_can_react'] = bool(payload.get('reaction_prompt'))
    await _broadcast_combat(
        session,
        None if combat_over else combat,
        CombatUpdate(
            actor_id=payload.get("actor_id"),
            actor_name=payload.get("actor_name"),
            narration=result.narration,
            action=req.action_type,
            combat_over=combat_over,
            outcome=payload.get("outcome"),
            target_id=payload.get("target_id"),
            target_name=payload.get("target_name"),
            target_state=payload.get("target_state"),
            condition_result=payload.get("condition_result"),
            dice_result=payload.get("dice_result"),
            special_action=payload.get("special_action"),
            reaction_prompt=payload.get("reaction_prompt"),
            reaction_effect=payload.get("reaction_effect"),
            entity_positions=payload.get("entity_positions"),
            **continuation_fields,
        ),
        db=db,
    )
    return await _project_ai_control_prompts_for_user(db, session, user_id, payload)


@router.post("/combat/{session_id}/grapple-escape", response_model=CombatActionResult)
async def grapple_escape(
    session_id: str,
    req: GrappleEscapeRequest,
    db: AsyncSession = Depends(get_db),
    user_id: str = Depends(get_user_id),
):
    """Escape an active grapple with a contested Athletics/Acrobatics check."""
    session = await get_session_or_404(session_id, db)
    combat, replay = await prepare_turn_command(db, session, req, user_id=user_id, kind="grapple_escape")
    if replay is not None:
        return replay
    actor_id = _current_grapple_actor(session, combat)
    await assert_can_act(session, user_id, actor_id, db)

    actor = await db.get(Character, actor_id)
    if not actor:
        raise HTTPException(404, "Character not found")
    conditions = list(actor.conditions or [])
    if "grappled" not in [normalize_condition(item) for item in conditions]:
        raise HTTPException(400, "Character is not grappled")
    turn_state = get_turn_state(combat, actor_id)
    from services.combat_action_rules_service import require_slow_action
    require_slow_action(actor, turn_state, 'action')
    if turn_state.get("action_used") or turn_state.get("attacks_made", 0):
        raise HTTPException(400, "Escaping a grapple requires an unused action")
    if req.use_cutting_words and turn_state.get("reaction_used"):
        raise HTTPException(400, "Reaction already used this turn.")
    sources = grapple_sources(actor.condition_durations)
    if not sources:
        raise HTTPException(409, "Grapple source is missing from the saved condition")
    source_id = str(req.source_id) if req.source_id else sources[0]
    if source_id not in sources:
        raise HTTPException(409, "Grapple source does not match the saved condition")
    source = await _resolve_escape_source(db, session=session, source_id=source_id)
    skill = _escape_skill(actor, req.skill)
    from services.combat_fear_service import fear_in_sight
    actor_fear_visible = await fear_in_sight(db, actor, combat=combat, session=session)
    source_fear_visible = await fear_in_sight(db, source, combat=combat, session=session)
    actor_roll = roll_skill_check(
        {
            **armor_roll_context(actor),
            "derived": actor.derived or {},
            "proficient_skills": actor.proficient_skills or [],
            "conditions": actor.conditions or [],
            "condition_durations": actor.condition_durations or {},
            "_fear_visible": actor_fear_visible,
        },
        "Acrobatics" if skill == "acrobatics" else "Athletics",
        dc=0,
    )
    source_roll = roll_skill_check(
        {
            **armor_roll_context(source),
            "derived": source.get("derived") or {},
            "proficient_skills": source.get("skills") or [],
            "conditions": source.get("conditions") or [],
            "condition_durations": source.get("condition_durations") or {},
            "_fear_visible": source_fear_visible,
        },
        "Athletics",
        dc=0,
    )
    cutting_words_spend = None
    if req.use_cutting_words:
        try:
            validate_can_take_reaction(actor)
        except CombatActionRuleError as exc:
            raise HTTPException(exc.status_code, exc.detail) from exc
        try:
            cutting_words_spend = spend_cutting_words_resource(
                actor,
            )
        except CuttingWordsError as exc:
            raise HTTPException(400, str(exc)) from exc
    cutting_words_result = None
    if cutting_words_spend:
        cutting_check = calculate_cutting_words_ability_check_prevention(
            source_roll,
            cutting_words_roll=cutting_words_spend["roll"],
        )
        source_roll = dict(source_roll)
        source_roll["total_before_cutting_words"] = cutting_check["check_total_before"]
        source_roll["total"] = cutting_check["check_total_after"]
        source_roll["cutting_words"] = {
            **cutting_words_spend,
            "context": "ability_check",
        }
        cutting_words_result = {
            **cutting_words_spend,
            "context": "ability_check",
            "source_id": source_id,
            "source_name": source.get("name"),
            **cutting_check,
            "class_resources": public_class_resources(actor),
        }
    escaped = actor_roll["total"] > source_roll["total"]
    if escaped:
        remaining = [item for item in sources if item != source_id]
        if not remaining:
            actor.conditions = [condition for condition in conditions if normalize_condition(condition) != "grappled"]
        actor.condition_durations = with_grapple_sources(actor.condition_durations, remaining)

    turn_state = get_turn_state(combat, actor_id)
    if cutting_words_result:
        turn_state["reaction_used"] = True
    turn_state["action_used"] = True
    save_turn_state(combat, actor_id, turn_state)

    target_state = _character_target_state(actor, actor_id)
    condition_result = {
        "condition": "grappled",
        "removed": bool(escaped and len(sources) == 1),
        "applied": False,
        "source_id": source_id,
        "source_name": source.get("name"),
    }
    dice_result = {
        "type": "grapple_escape",
        "success": bool(escaped),
        "skill": skill,
        "actor_roll": actor_roll,
        "source_roll": source_roll,
        "target_id": actor_id,
        "target_name": actor.name,
        "source_id": source_id,
        "source_name": source.get("name"),
        "target_state": target_state,
        "condition_result": condition_result,
    }
    if cutting_words_result:
        dice_result["cutting_words"] = cutting_words_result
    narration = (
        f"{actor.name} escapes {source.get('name')}'s grapple."
        if escaped
        else f"{actor.name} fails to escape the grapple."
    )
    if cutting_words_result:
        narration += (
            f" Cutting Words reduces {source.get('name') or 'the grappler'}'s check from "
            f"{cutting_words_result['check_total_before']} to {cutting_words_result['check_total_after']}."
        )
    payload = {
        "action": "grapple_escape",
        "success": bool(escaped),
        "narration": narration,
        "actor_id": actor_id,
        "actor_name": actor.name,
        "actor_roll": actor_roll,
        "source_roll": source_roll,
        "target_id": actor_id,
        "target_name": actor.name,
        "source_id": source_id,
        "source_name": source.get("name"),
        "target_state": target_state,
        "condition_result": condition_result,
        "dice_result": dice_result,
        "special_action": dice_result,
        "turn_state": turn_state,
        "combat_over": False,
        "outcome": None,
    }
    if cutting_words_result:
        payload["cutting_words"] = cutting_words_result
        payload["class_resources"] = actor.class_resources or {}

    db.add(GameLog(
        session_id=session_id,
        role="player",
        content=narration,
        log_type="combat",
        dice_result=dice_result,
    ))
    remember_turn_command(session, req, kind="grapple_escape", actor_id=actor_id, response=payload)
    await commit_revisioned(db, session, session_changed=False, combat_changed=True)
    await _broadcast_combat(
        session,
        combat,
        CombatUpdate(
            actor_id=actor_id,
            actor_name=actor.name,
            narration=narration,
            action="grapple_escape",
            target_id=actor_id,
            target_name=actor.name,
            source_id=source_id,
            source_name=source.get("name"),
            target_state=target_state,
            condition_result=condition_result,
            dice_result=dice_result,
            special_action=dice_result,
        ),
        db=db,
    )
    return payload


async def _resolve_escape_source(db, *, session, source_id: str | None) -> dict:
    state = session.game_state or {}
    for enemy in state.get("enemies", []) or []:
        if str(enemy.get("id")) == str(source_id):
            return {
                "id": source_id,
                "name": enemy.get("name", "Enemy"),
                **armor_roll_context(enemy),
                "derived": enemy.get("derived") or {},
                "skills": enemy.get("proficient_skills") or [],
                "conditions": enemy.get("conditions") or [],
                "condition_durations": enemy.get("condition_durations") or {},
            }
    if source_id:
        source_char = await db.get(Character, source_id)
        if source_char:
            from services.session_access_service import assert_character_in_session
            await assert_character_in_session(source_char, session, db)
            return {
                "id": source_id,
                "name": source_char.name,
                **armor_roll_context(source_char),
                "derived": source_char.derived or {},
                "skills": source_char.proficient_skills or [],
                "conditions": source_char.conditions or [],
                "condition_durations": source_char.condition_durations or {},
            }
    raise HTTPException(409, "Saved grapple source is no longer available")


def _current_grapple_actor(session, combat) -> str:
    if not session.combat_active or not combat:
        raise HTTPException(409, "Current session is not in combat")
    order = combat.turn_order or []
    index = combat.current_turn_index or 0
    current = order[index] if 0 <= index < len(order) else {}
    actor_id = current.get("character_id")
    if not actor_id:
        raise HTTPException(409, "Current turn actor is missing")
    return str(actor_id)


def _escape_skill(actor: Character, requested: str | None) -> str:
    clean = (requested or "").strip().lower()
    if clean in {"athletics", "acrobatics"}:
        return clean
    derived = actor.derived or {}
    mods = derived.get("ability_modifiers") or {}
    proficiency = derived.get("proficiency_bonus", 2)
    skills = set(actor.proficient_skills or [])
    athletics = mods.get("str", 0) + (proficiency if "Athletics" in skills or "运动" in skills else 0)
    acrobatics = mods.get("dex", 0) + (proficiency if "Acrobatics" in skills or "杂技" in skills else 0)
    return "acrobatics" if acrobatics > athletics else "athletics"


def _character_target_state(actor: Character, actor_id: str) -> dict:
    return {
        "target_id": actor_id,
        "target_name": actor.name,
        "hp_current": actor.hp_current,
        "hp_max": (actor.derived or {}).get("hp_max"),
        "conditions": list(actor.conditions or []),
        "condition_durations": dict(actor.condition_durations or {}),
        "life_state": get_life_state(actor),
        "is_enemy": False,
    }
