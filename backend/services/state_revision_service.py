from dataclasses import dataclass
from contextlib import contextmanager

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.orm import object_session

from models import Session


_REVISION_TX_KEY = "state_revision_transaction"
_WORLD_CHANGE_TX_KEY = "world_change_transaction"
COMBAT_BATCH_KEY = "atomic_combat_command_batch"


def mark_session_revision_changed(session):
    """World effects inside a combat command also invalidate campaign snapshots.

    Bind the marker to the current transaction so rollback, commit and a reused
    ORM session cannot carry the invalidation into an unrelated command.
    """
    db = object_session(session) if hasattr(session, '_sa_instance_state') else None
    _mark_session_id_changed(db, getattr(session, 'id', None))


def mark_character_session_revision_changed(character):
    """Synchronous character rules can invalidate their campaign in this transaction."""
    db = object_session(character) if hasattr(character, '_sa_instance_state') else None
    _mark_session_id_changed(db, getattr(character, 'session_id', None))


def _mark_session_id_changed(db, session_id):
    if db is None or not session_id:
        return
    transaction = db.get_transaction()
    marker = db.info.get(_WORLD_CHANGE_TX_KEY)
    if marker is None or marker['transaction'] is not transaction:
        marker = {'transaction': transaction, 'sessions': set()}
        db.info[_WORLD_CHANGE_TX_KEY] = marker
    marker['sessions'].add(session_id)


@contextmanager
def atomic_combat_batch(db):
    """Internal composition only: the caller commits effects and its outer receipt.

    Individual commands still flush revisions and receipts, but must not commit
    or broadcast intermediate state. An exception is rolled back by the caller.
    """
    if db.sync_session.info.get(COMBAT_BATCH_KEY):
        raise RuntimeError("Nested combat batches are not supported")
    db.sync_session.info[COMBAT_BATCH_KEY] = True
    try:
        yield
    finally:
        db.sync_session.info.pop(COMBAT_BATCH_KEY, None)


@dataclass(frozen=True)
class RevisionStamp:
    session_revision: int
    combat_revision: int


def current_revision_stamp(session: Session) -> RevisionStamp:
    return RevisionStamp(
        session_revision=int(session.session_revision or 0),
        combat_revision=int(session.combat_revision or 0),
    )


def combat_revision_after_commit(db: AsyncSession, session: Session) -> int:
    """Predict the single increment for this transaction, including a batch."""
    marker = db.sync_session.info.get(_REVISION_TX_KEY)
    already_advanced = bool(
        marker and marker["transaction"] is db.sync_session.get_transaction()
        and "combat" in marker["sessions"].get(session.id, {}).get("domains", set())
    )
    return int(session.combat_revision or 0) + (0 if already_advanced else 1)


async def advance_revisions(
    db: AsyncSession,
    session: Session,
    *,
    session_changed: bool,
    combat_changed: bool,
) -> RevisionStamp:
    from services.mending_contact_service import sync_contacts
    if await sync_contacts(db, session):
        session_changed = True
    from services.pact_tome_lifecycle_service import sync_dead_tomes
    if await sync_dead_tomes(db, session):
        session_changed = True
    world_change = db.sync_session.info.get(_WORLD_CHANGE_TX_KEY)
    if (world_change and world_change['transaction'] is db.sync_session.get_transaction()
            and session.id in world_change['sessions']):
        session_changed = True
    await db.flush()
    if not db.in_transaction():
        await db.begin()
    transaction = db.sync_session.get_transaction()
    marker = db.sync_session.info.get(_REVISION_TX_KEY)
    if marker is None or marker["transaction"] is not transaction:
        marker = {
            "transaction": transaction,
            "sessions": {},
        }
        db.sync_session.info[_REVISION_TX_KEY] = marker

    session_marker = marker["sessions"].setdefault(
        session.id,
        {
            "domains": set(),
            "stamp": current_revision_stamp(session),
        },
    )

    requested = {
        domain
        for domain, selected in (
            ("session", session_changed),
            ("combat", combat_changed),
        )
        if selected
    }
    missing = requested - session_marker["domains"]
    if not missing:
        return session_marker["stamp"]

    values = {}
    if "session" in missing:
        values["session_revision"] = Session.session_revision + 1
    if "combat" in missing:
        values["combat_revision"] = Session.combat_revision + 1

    result = await db.execute(
        update(Session)
        .where(Session.id == session.id)
        .values(**values)
        .returning(Session.session_revision, Session.combat_revision)
        .execution_options(synchronize_session=False)
    )
    session_revision, combat_revision = result.one()
    set_committed_value(session, "session_revision", session_revision)
    set_committed_value(session, "combat_revision", combat_revision)
    session_marker["domains"].update(missing)
    session_marker["stamp"] = RevisionStamp(session_revision, combat_revision)
    return session_marker["stamp"]


async def commit_revisioned(
    db: AsyncSession,
    session: Session,
    *,
    session_changed: bool,
    combat_changed: bool,
) -> RevisionStamp:
    try:
        stamp = await advance_revisions(
            db,
            session,
            session_changed=session_changed,
            combat_changed=combat_changed,
        )
        if not db.sync_session.info.get(COMBAT_BATCH_KEY):
            await db.commit()
        return stamp
    except BaseException:
        await db.rollback()
        raise
