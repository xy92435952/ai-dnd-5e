"""Battlefield absence is independent of HP and incapacitation.

Do not put this guard in generic HP/condition primitives: ongoing effects may
continue away from the board. New board actions and targets validate here.
"""
from fastapi import HTTPException


def require_present(entity, *, status_code=409):
    from services.combat_banishment_service import is_banished
    if is_banished(entity):
        raise HTTPException(status_code, '该生物已被放逐，不在当前战场；不能行动或作为战场目标。')


async def require_entity_ids_present(db, session, enemies, identities):
    from services.combat_core_spell_service import resolve_target
    for identity in dict.fromkeys(str(i) for i in identities if i):
        entity = await resolve_target(db, enemies, identity)
        # Existing callers own missing-target and session-authorization errors.
        if entity is not None and (isinstance(entity, dict) or str(entity.session_id) == str(session.id)):
            require_present(entity)
