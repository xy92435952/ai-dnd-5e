from dataclasses import dataclass

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from models import Session


_REVISION_TX_KEY = "state_revision_transaction"


@dataclass(frozen=True)
class RevisionStamp:
    session_revision: int
    combat_revision: int


def current_revision_stamp(session: Session) -> RevisionStamp:
    return RevisionStamp(
        session_revision=int(session.session_revision or 0),
        combat_revision=int(session.combat_revision or 0),
    )


async def advance_revisions(
    db: AsyncSession,
    session: Session,
    *,
    session_changed: bool,
    combat_changed: bool,
) -> RevisionStamp:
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
        await db.commit()
        return stamp
    except BaseException:
        await db.rollback()
        raise
