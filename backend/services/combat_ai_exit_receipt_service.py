"""Recover a completed AI turn even after its CombatState has been removed.

The route checks current session access and AI-driver authority before calling
this helper. Character actors additionally retain their current control check.
Only terminal encounter results belong here; reaction continuations keep their
existing owners. Save together with damage, world handoff and combat deletion.
"""
from models import Character
from services.combat_command_service import (
    combat_receipt, remember_combat_response, replay_combat_response,
)


def identity(combat_id, token):
    return f'ai-exit:{combat_id}:{token}'


def remember_ai_exit(session, combat, actor_id, token, result):
    if not combat or not actor_id or not token or not result.get('combat_over'):
        return
    payload = {'combat_id': str(combat.id), 'expected_turn_token': token}
    remember_combat_response(session, key=identity(str(combat.id), token),
        combat_id=str(combat.id), actor_id=str(actor_id), payload=payload, response=result)


async def replay_ai_exit(db, session, req, user_id):
    # Never infer an old turn from a new battlefield or the latest receipt.
    if not req.combat_id or not req.expected_turn_token:
        return None
    record = combat_receipt(session, identity(req.combat_id, req.expected_turn_token))
    if record is None:
        return None
    actor = await db.get(Character, record.actor_character_id)
    if actor:
        from api.deps import assert_can_act
        await assert_can_act(session, user_id, actor.id, db,
            require_current_turn=False, allow_incapacitated=True)
    return replay_combat_response(record, {
        'combat_id': req.combat_id, 'expected_turn_token': req.expected_turn_token})
