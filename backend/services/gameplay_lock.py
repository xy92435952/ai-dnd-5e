"""Shared mutation lock for the current single-worker game deployment.

This is not a substitute for a distributed transaction/lease when deploying more
than one worker. Weak references reclaim unused sessions without dropping waiters.
"""
import asyncio
from functools import wraps
from inspect import signature
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

_locks = WeakValueDictionary()


@asynccontextmanager
async def gameplay_session_lock(session_id: str):
    lock = _locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[session_id] = lock
    async with lock:
        yield


def serialized_gameplay_mutation(function):
    """Serialize room mutations with actions, checks, rests and control changes."""
    parameters = signature(function)

    @wraps(function)
    async def locked(*args, **kwargs):
        bound = parameters.bind(*args, **kwargs).arguments
        session_id, db = bound["session_id"], bound["db"]
        async with gameplay_session_lock(session_id):
            # The caller may have read the room before waiting for the lock.
            from models import Session
            session = await db.get(Session, session_id)
            if session:
                await db.refresh(session)
            return await function(*args, **kwargs)

    return locked
