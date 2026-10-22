"""Read movement actors from the current session without copying monster state."""
from fastapi import HTTPException
from models import Character
from services.character_roster import CharacterRoster


def movement_value(actor, key, default=None):
    return actor.get(key, default) if isinstance(actor, dict) else getattr(actor, key, default)


def movement_actor_state(actor):
    if isinstance(actor, dict):
        from api.combat.legendary_actions import _enemy_target_state
        return _enemy_target_state(actor)
    from services.combat_temporary_hp_service import build_character_target_state
    return build_character_target_state(actor)


def refresh_movement_actor(session, actor):
    """Damage may replace enemies JSON while an interrupted move is resolving."""
    if not isinstance(actor, dict):
        return actor
    return next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == str(actor.get('id'))), {**actor, 'hp_current': 0})


async def load_movement_actor(db, session, entity_id):
    character = await db.get(Character, entity_id)
    if character:
        return character
    return next((enemy for enemy in (session.game_state or {}).get('enemies', [])
        if str(enemy.get('id')) == str(entity_id)), None)


async def movement_occupants(db, session, combat, actor, positions):
    party = await CharacterRoster(db, session).party()
    enemies = (session.game_state or {}).get('enemies') or []
    entities = {str(member.id): member for member in party}
    entities.update({str(enemy.get('id')): enemy for enemy in enemies})
    identity = str(movement_value(actor, 'id'))
    if identity not in entities or identity not in positions or not any(
            str(entry.get('character_id')) == identity for entry in combat.turn_order or []):
        raise HTTPException(409, '移动实体不属于当前战场。')
    friends = {str(enemy.get('id')) for enemy in enemies} if isinstance(actor, dict) else {str(member.id) for member in party}
    return {'entities': entities, 'friends': friends}
