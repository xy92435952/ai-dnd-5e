from __future__ import annotations

from dataclasses import dataclass

from services.dnd_rules import get_incapacitating_reasons, normalize_conditions


REACTION_BLOCKING_CONDITIONS = frozenset({
    "confused",
    "slowed",
})


@dataclass
class CombatActionRuleError(Exception):
    detail: str
    status_code: int = 400

    def __str__(self) -> str:
        return self.detail


def incapacitating_reasons(actor: dict | object | None) -> list[str]:
    return get_incapacitating_reasons(actor)


def _actor_conditions(actor: dict | object | None) -> list[str]:
    if not actor:
        return []
    if isinstance(actor, dict):
        return normalize_conditions(actor.get("conditions") or [])
    return normalize_conditions(getattr(actor, "conditions", None) or [])


def is_slowed(actor):
    return 'slowed' in _actor_conditions(actor)


def slow_attack_spent(state):
    from services.combat_turn_state_service import attacks_this_turn
    return bool(state.get('other_attack_made') or attacks_this_turn(state))


def slow_action_error(actor, state, cost, *, makes_attack=False):
    if not is_slowed(actor):
        return None
    if cost == 'action' and state.get('bonus_action_used'):
        return '迟缓限制：本回合已用附赠动作，不能再用动作。'
    if cost == 'bonus' and (state.get('action_used') or state.get('actions_completed') or state.get('attacks_made')):
        return '迟缓限制：本回合已用动作，不能再用附赠动作。'
    if makes_attack and slow_attack_spent(state):
        return '迟缓限制：本回合已经进行过一次攻击。'
    return None


def require_slow_action(actor, state, cost, *, makes_attack=False):
    from fastapi import HTTPException
    if error := slow_action_error(actor, state, cost, makes_attack=makes_attack):
        raise HTTPException(400, error)


def action_blocking_reasons(actor: dict | object | None) -> list[str]:
    reasons = incapacitating_reasons(actor)
    # An extraplanar banished creature is absent, not necessarily incapacitated.
    from services.combat_banishment_service import is_banished
    if is_banished(actor):
        reasons.append('banished')
    return reasons


def reaction_blocking_reasons(actor: dict | object | None) -> list[str]:
    reasons = action_blocking_reasons(actor)
    from services.combat_shocking_grasp_service import reactions_blocked
    if reactions_blocked(actor):
        reasons.append('shocking_grasp')
    for condition in _actor_conditions(actor):
        if condition in REACTION_BLOCKING_CONDITIONS and condition not in reasons:
            reasons.append(condition)
    return reasons


def validate_can_take_action(actor: dict | object | None) -> None:
    reasons = action_blocking_reasons(actor)
    if reasons:
        raise CombatActionRuleError(f"Character cannot act while {', '.join(reasons)}")


def validate_can_take_reaction(actor: dict | object | None) -> None:
    reasons = reaction_blocking_reasons(actor)
    if reasons:
        raise CombatActionRuleError(f"Character cannot react while {', '.join(reasons)}")


def can_take_reaction(actor: dict | object | None) -> bool:
    return not reaction_blocking_reasons(actor)
