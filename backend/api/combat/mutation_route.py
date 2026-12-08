"""Keep combat mutations in the same session queue as control and exploration.

Acquire before dependencies load ORM state. Wrapping the HTTP boundary also avoids
re-entering the non-reentrant lock when a game action calls combat services internally.
Existing turn-specific locks are always acquired inside this shared session lock.
"""
from fastapi.routing import APIRoute
from services.combat_reaction_command_service import assert_no_pending_reaction
from fastapi import Depends
from starlette.requests import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models import CombatState
from api.deps import assert_session_access, get_session_or_404, get_user_id
from services.combat_command_service import assert_no_pending_smite, assert_no_pending_attack, assert_no_pending_spell
from services.gameplay_lock import gameplay_session_lock
from services.combat_boss_command_service import assert_no_pending_boss_window


async def require_completed_attack(session_id: str, request: Request, db: AsyncSession = Depends(get_db), user_id: str = Depends(get_user_id)):
    session = await get_session_or_404(session_id, db)
    await assert_session_access(session, user_id, db)
    assert_no_pending_boss_window(session)
    combat = await db.scalar(select(CombatState).where(CombatState.session_id == session_id).order_by(CombatState.created_at.desc()))
    if combat:
        assert_no_pending_attack(combat)
        assert_no_pending_smite(combat)
        if not request.url.path.endswith("/reaction"):
            assert_no_pending_spell(combat)
            await assert_no_pending_reaction(db, combat)


class CombatMutationRoute(APIRoute):
    def __init__(self, path, *args, **kwargs):
        # Willingness is an out-of-turn choice and may revoke a pending spell.
        guarded = (not path.endswith('/spell-consent') and
                   set(kwargs.get("methods") or ()).intersection({"POST", "PUT", "PATCH", "DELETE"}))
        if guarded and not path.endswith(("/ready-action", "/ai-turn", "/condition/add", "/condition/remove")) and not path.endswith(("/concentration/end", "/end", "/action", "/move", "/class-feature", "/predict", "/reaction-move-preview", "/attack-roll", "/damage-roll", "/spell-roll", "/spell-confirm", "/spell", "/death-save", "/smite", "/reaction", "/maneuver", "/legendary-action", "/legendary-action/skip", "/lair-action", "/lair-action/skip", "/end-turn", "/delay-turn", "/grapple-shove", "/grapple-escape", "/inspect", "/prop-interact", "/parley")):
            dependencies = list(kwargs.get("dependencies") or [])
            if not any(item.dependency is require_completed_attack for item in dependencies):
                dependencies.insert(0, Depends(require_completed_attack))
            kwargs["dependencies"] = dependencies
        super().__init__(path, *args, **kwargs)

    def get_route_handler(self):
        handler = super().get_route_handler()
        if not (self.methods or set()).intersection({"POST", "PUT", "PATCH", "DELETE"}) or self.path.endswith("/predict"):
            return handler

        async def serialized(request: Request):
            async with gameplay_session_lock(request.path_params["session_id"]):
                return await handler(request)

        return serialized
