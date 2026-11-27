"""Current control is separate from character identity and historical ownership.

Room services stage these changes in their existing transaction. AI operators are
resolved from current presence; a previous owner who left cannot strand the party.
"""
from copy import deepcopy
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from models import Character, CombatState
from schemas.gameplay import CharacterController
from services.combat_ai_control_service import ai_combat_driver_user_id
from services.gameplay_domain import controller_for, read_gameplay_state, write_gameplay_state


async def character_operator(db, session, character) -> str | None:
    # Legacy unclaimed player sheets are not implicit AI companions.
    if (session.is_multiplayer and character.is_player and not character.user_id
            and str(character.id) not in read_gameplay_state(session).controllers):
        return None
    control = controller_for(session, character)
    if control.kind == "human":
        return control.user_id
    return await ai_combat_driver_user_id(db, session)


def is_ai_controlled(session, character) -> bool:
    state = read_gameplay_state(session)
    if str(character.id) not in state.controllers and character.is_player:
        return False
    return controller_for(session, character, state=state).kind == "ai"


def set_character_control(session, character, *, user_id: str | None, policy: str = "assist") -> None:
    """Stage a controller without changing the character's identity or resources."""
    state = read_gameplay_state(session)
    previous = controller_for(session, character, state=state)
    turn = (session.game_state or {}).get("last_turn") or {}
    proposal = turn.get("needs_check") or {}
    if (not state.adjudication.active_check_id and proposal.get("required")
            and turn.get("last_actor_user_id") == previous.user_id and previous.user_id
            and (not proposal.get("character_id") or proposal["character_id"] == str(character.id))):
        from services.adjudication_service import adopt_legacy_check
        adopt_legacy_check(session, user_id=previous.user_id, character_id=str(character.id))
        state = read_gameplay_state(session)
    state.controllers[str(character.id)] = CharacterController(
        kind="human" if user_id else "ai",
        user_id=str(user_id) if user_id else None,
        owner_user_id=previous.owner_user_id or previous.user_id or (str(user_id) if user_id else None),
        policy="manual" if user_id else policy,
    )
    if state.controllers[str(character.id)] != previous:
        state.adjudication.control_epochs[str(character.id)] = uuid4().hex
    write_gameplay_state(session, state)


def _replace_visibility_operator(visibility, previous, current):
    visibility = deepcopy(visibility or {})
    allowed = visibility.get("visible_to_user_ids")
    if allowed and previous in allowed:
        visibility["visible_to_user_ids"] = list(dict.fromkeys(
            current if uid == previous else uid for uid in allowed
        ))
    return visibility


async def pending_control_projection(db, session) -> dict:
    """Move unfinished adjudication to its character's current operator, never reroll.

    Also called before resolution after presence changes. Completed receipts retain
    their historical author; this does not grant access to another character's logs.
    """
    projected = deepcopy(session.game_state or {})
    state = read_gameplay_state(session)
    record = state.adjudication.checks.get(state.adjudication.active_check_id or "")
    if record and record.phase != "completed":
        character = await db.get(Character, record.actor_character_id)
        operator = await character_operator(db, session, character) if character else None
        if operator and record.actor_user_id != operator:
            previous = record.actor_user_id
            record.actor_user_id = operator
            record.visibility = _replace_visibility_operator(record.visibility, previous, operator)
            projected["gameplay"] = state.model_dump(mode="json")
            from services.adjudication_service import check_prompt
            turn = dict(projected.get("last_turn") or {})
            turn.update(last_actor_user_id=operator, needs_check=check_prompt(record))
            if turn.get("visibility"):
                turn["visibility"] = _replace_visibility_operator(turn["visibility"], previous, operator)
            projected["last_turn"] = turn
    pending = projected.get("pending_exploration_reaction")
    if isinstance(pending, dict):
        reactor = await db.get(Character, pending.get("reactor_character_id"))
        operator = await character_operator(db, session, reactor) if reactor else None
        if operator and pending.get("reactor_user_id") != operator:
            projected["pending_exploration_reaction"] = {**pending, "reactor_user_id": operator}
    return projected


async def reconcile_pending_control(db, session) -> None:
    projected = await pending_control_projection(db, session)
    if projected != (session.game_state or {}):
        session.game_state = projected
        flag_modified(session, "game_state")


async def reconcile_control_change(db, session) -> bool:
    """Invalidate old consent and project current control into legacy initiative.

    Return whether combat changed so callers commit both revision counters. This
    function neither commits nor broadcasts and must run under the session lock.
    """
    state = read_gameplay_state(session)
    plan = state.rests.pending
    if plan:
        from services.rest_receipt_service import remember_rest_result
        remember_rest_result(state, plan.id, {
            "rest_type": plan.rest_type, "rest_id": plan.id, "status": "cancelled",
            "characters": [], "interrupted": False,
            "reason": "队伍控制关系已改变，请重新发起休息并确认生命骰选择",
        })
        write_gameplay_state(session, state)
    await reconcile_pending_control(db, session)
    if not session.combat_active:
        from services.exploration_counterspell_service import (
            resume_ai_exploration_counterspells, resume_ai_exploration_instant_counterspells,
        )
        await resume_ai_exploration_instant_counterspells(db, session)
        if not session.combat_active:
            await resume_ai_exploration_counterspells(db, session)
        return bool(session.combat_active)
    rows = await db.execute(select(CombatState).where(CombatState.session_id == session.id)
                            .order_by(CombatState.created_at.desc()))
    combat = rows.scalars().first()
    if not combat:
        return False
    order = deepcopy(combat.turn_order or [])
    for entry in order:
        character = await db.get(Character, entry.get("character_id"))
        if character:
            entry["is_player"] = not is_ai_controlled(session, character)
    order_changed = order != combat.turn_order
    if order_changed:
        combat.turn_order = order
        flag_modified(combat, "turn_order")
    from services.long_casting_counterspell_service import resume_ai_long_counterspells
    reactions_changed = await resume_ai_long_counterspells(db, session, combat)
    from services.instant_counterspell_service import resume_ai
    instant_changed = await resume_ai(db, session, combat)
    return order_changed or reactions_changed or instant_changed
