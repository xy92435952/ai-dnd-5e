"""Evasive Footwork protects one atomic movement, never the following turn.

The die expenditure and movement receipt are durable. The AC window exists
only while this request resolves intervening attacks; it is not a timed buff.
"""
from contextvars import ContextVar
from functools import wraps

from fastapi import HTTPException

_windows = ContextVar('evasive_movement_windows', default=None)


def movement_scope(function):
    @wraps(function)
    async def scoped(*args, **kwargs):
        token = _windows.set(dict(_windows.get() or {}))
        try:
            return await function(*args, **kwargs)
        finally:
            _windows.reset(token)
    return scoped


def evasive_ac_bonus(actor):
    identity = actor.get('id') if isinstance(actor, dict) else getattr(actor, 'id', None)
    return int((_windows.get() or {}).get(str(identity), 0))


def validate_evasive(actor):
    from services.battle_master_service import battle_master_level, known_maneuvers
    from services.combat_action_rules_service import validate_can_take_action, CombatActionRuleError
    if actor is None or battle_master_level(actor) < 3 or 'evasive' not in known_maneuvers(actor):
        raise HTTPException(400, '本角色未学会闪避步法。')
    try:
        validate_can_take_action(actor)
    except CombatActionRuleError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if (actor.class_resources or {}).get('superiority_dice_remaining', 0) <= 0:
        raise HTTPException(400, '没有剩余优势骰。')


def start_evasive(actor):
    from services.combat_attack_maneuver_service import spend_declared_maneuver
    from services.dnd_rules import roll_dice
    validate_evasive(actor)
    maneuver = spend_declared_maneuver(actor, 'evasive')
    die = roll_dice(maneuver['die'])
    _windows.set({**(_windows.get() or {}), str(actor.id): die['total']})
    return {**maneuver, 'faces': int(maneuver['die'].split('d')[1]), 'rolls': die['rolls'],
        'total': die['total'], 'ac_bonus': die['total'], 'expires': 'when_movement_stops'}


def stop_evasive(actor_id):
    remaining = dict(_windows.get() or {})
    remaining.pop(str(actor_id), None)
    _windows.set(remaining)


def restore_evasive(actor_id, paid_die):
    """Resume the same paid movement window without spending or rolling again."""
    if paid_die:
        _windows.set({**(_windows.get() or {}), str(actor_id): int(paid_die['ac_bonus'])})


def move_command_payload(req):
    # Omitted optional options must not change fingerprints of existing receipts.
    return req.model_dump(exclude={key for key in ('evasive_footwork', 'jump_mode') if getattr(req, key, None) is None})
