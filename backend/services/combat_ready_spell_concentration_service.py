from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from models import Character, CombatState, GameLog
from services.artificer_initiate_service import READY_PAYMENT
from services.combat_concentration_effect_service import set_concentration_with_cleanup
from services.combat_core_spell_service import field
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.concentration_identity_service import INSTANCE_KEY, end_concentration_identity


READY_SPELL_CONCENTRATION_PREFIX = "准备法术: "
READY_CONTROL_CAST = 'ready_enemy_control_cast'


@dataclass
class ReadySpellConcentrationClearResult:
    ready_action_failed: dict[str, Any]
    actor_state: dict[str, Any]


def build_ready_spell_concentration_name(spell_name: str) -> str:
    return f"{READY_SPELL_CONCENTRATION_PREFIX}{str(spell_name or '').strip()}"


def is_ready_spell_concentration(value: str | None) -> bool:
    return str(value or "").startswith(READY_SPELL_CONCENTRATION_PREFIX)


def ready_spell_name_from_concentration(value: str | None) -> str:
    raw = str(value or "")
    if not raw.startswith(READY_SPELL_CONCENTRATION_PREFIX):
        return raw
    return raw[len(READY_SPELL_CONCENTRATION_PREFIX):].strip()


def ready_spell_concentration_matches(ready_action: dict[str, Any], concentration: str | None) -> bool:
    marker = ready_action.get("concentration_spell_name")
    if not marker:
        spell_name = ready_action.get("spell_name")
        marker = build_ready_spell_concentration_name(spell_name) if spell_name else ""
    return bool(marker and str(concentration or "") == str(marker))


def matches_ready_control_hold(caster, ready):
    if READY_CONTROL_CAST not in ready:
        return True
    cast = ready[READY_CONTROL_CAST]
    identity = cast.get('hold_id') if isinstance(cast, dict) else None
    return bool(identity and identity == (field(caster, 'class_resources') or {}).get(INSTANCE_KEY, {}).get('id'))


def build_ready_spell_actor_state(
    actor: Character | dict,
    *,
    concentration: str | None | object = Ellipsis,
) -> dict[str, Any]:
    actor_id = str(field(actor, 'id'))
    resolved_concentration = field(actor, 'concentration') if concentration is Ellipsis else concentration
    return {
        "target_id": actor_id,
        "entity_id": actor_id,
        "target_name": field(actor, 'name') or actor_id,
        "concentration": resolved_concentration,
    }


async def set_ready_spell_concentration_hold(
    db,
    session,
    caster: Character | dict,
    *,
    spell_name: str,
    caster_id: str,
    enemies=None,
) -> tuple[str, list[dict[str, Any]]]:
    marker = build_ready_spell_concentration_name(spell_name)
    updates = await set_concentration_with_cleanup(
        db,
        session,
        caster,
        marker,
        caster_id=caster_id,
        enemies=enemies,
    )
    return marker, updates


def clear_ready_spell_concentration_hold(actor: Character, ready_action: dict[str, Any]) -> dict[str, Any] | None:
    if not ready_spell_concentration_matches(ready_action, actor.concentration):
        return None
    payment = ready_action.get(READY_PAYMENT)
    if payment:
        hold = (actor.class_resources or {}).get(INSTANCE_KEY) or {}
        if payment.get('hold_id') != hold.get('id'):
            return None
    end_concentration_identity(actor)
    return build_ready_spell_actor_state(actor, concentration=None)


async def clear_expired_ready_spell_concentration_hold(
    db,
    actor_id: str,
    expiry: dict[str, Any] | None,
    *, session=None,
) -> dict[str, Any] | None:
    if not expiry or expiry.get("action_type") != "spell":
        return None
    actor = await db.get(Character, actor_id)
    if not actor:
        from copy import deepcopy
        from sqlalchemy.orm.attributes import flag_modified
        state = deepcopy(session.game_state or {}) if session is not None else {}
        enemy = next((row for row in state.get('enemies', []) if str(row.get('id')) == actor_id), None)
        if (enemy is None or not ready_spell_concentration_matches(expiry, enemy.get('concentration'))
                or not matches_ready_control_hold(enemy, expiry)):
            return None
        end_concentration_identity(enemy)
        session.game_state = state
        flag_modified(session, 'game_state')
        actor_state = {'target_id': actor_id, 'entity_id': actor_id,
            'target_name': enemy.get('name', actor_id), 'concentration': None}
    else:
        actor_state = clear_ready_spell_concentration_hold(actor, expiry)
    if actor_state:
        expiry["actor_state"] = actor_state
        expiry["concentration_ended"] = True
        expiry["concentration_spell_name"] = (
            expiry.get("concentration_spell_name")
            or build_ready_spell_concentration_name(str(expiry.get("spell_name") or ""))
        )
    return actor_state


async def clear_ready_spell_for_lost_concentration(
    db,
    session,
    character: Character,
    *,
    concentration_spell_name: str | None,
    reason: str = "concentration_lost",
    triggered_by: str | None = None,
    add_log: bool = True,
) -> ReadySpellConcentrationClearResult | None:
    if not is_ready_spell_concentration(concentration_spell_name):
        return None

    character_id = str(character.id)
    result = await db.execute(
        select(CombatState)
        .where(CombatState.session_id == str(session.id))
        .order_by(CombatState.created_at.desc())
    )
    combat = result.scalars().first()
    if not combat:
        return None

    turn_state = get_turn_state(combat, character_id)
    ready_action = turn_state.get("ready_action")
    if not isinstance(ready_action, dict) or ready_action.get("action_type") != "spell":
        return None

    ready_marker = (
        ready_action.get("concentration_spell_name")
        or build_ready_spell_concentration_name(str(ready_action.get("spell_name") or ""))
    )
    if str(ready_marker or "") != str(concentration_spell_name or ""):
        return None

    spell_name = ready_action.get("spell_name") or ready_spell_name_from_concentration(concentration_spell_name)
    actor_state = build_ready_spell_actor_state(character, concentration=None)
    from services.combat_disguise_service import subtle_disguise_ready_visibility
    failure = {
        **subtle_disguise_ready_visibility(ready_action, character_id),
        "type": "ready_action_failed",
        "action_type": "spell",
        "reason": reason,
        "actor_id": character_id,
        "actor_name": character.name or character_id,
        "target_id": ready_action.get("target_id"),
        "target_name": ready_action.get("target_name"),
        "spell_name": spell_name,
        "spell_level": ready_action.get("spell_level"),
        "concentration_spell_name": concentration_spell_name,
        "slot_already_consumed": ready_action.get("slot_already_consumed"),
        "slot_key": ready_action.get("slot_key"),
        "slots_remaining": ready_action.get("slots_remaining"),
        "actor_state": actor_state,
    }
    if triggered_by:
        failure["triggered_by"] = triggered_by

    turn_state.pop("ready_action", None)
    # Keep an open choice cancellable so its movement parent can resume. A past
    # ignored trigger no longer needs a private decision once its energy is lost.
    if not turn_state.get('pending_ready_trigger'):
        turn_state.pop('ready_trigger_decision', None)
    turn_state["ready_action_failed"] = failure
    save_turn_state(combat, character_id, turn_state)

    if add_log:
        db.add(build_ready_spell_dissipated_log(str(session.id), failure))

    return ReadySpellConcentrationClearResult(
        ready_action_failed=failure,
        actor_state=actor_state,
    )


def build_ready_spell_dissipated_log(session_id: str, failure: dict[str, Any]) -> GameLog:
    actor_name = failure.get("actor_name") or failure.get("actor_id") or "角色"
    spell_name = failure.get("spell_name") or "法术"
    from services.combat_disguise_service import SUBTLE_READY_OWNER
    narration = (f"{actor_name} 结束了准备。" if failure.get(SUBTLE_READY_OWNER)
        else f"{actor_name} 的准备法术 {spell_name} 因专注中断而消散。")
    return GameLog(
        session_id=session_id,
        role="system",
        content=narration,
        log_type="combat",
        dice_result={
            **failure,
            "type": "ready_action",
            "action_type": "spell",
            "applied": False,
            "reason": failure.get("reason") or "concentration_lost",
            "concentration_lost": True,
            "reaction_used": False,
            "ready_action_failed": failure,
        },
    )
