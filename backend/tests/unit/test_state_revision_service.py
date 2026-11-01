import asyncio
from dataclasses import FrozenInstanceError

import pytest
from types import SimpleNamespace
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base
from models import Session
from services.state_revision_service import (
    advance_revisions,
    commit_revisioned,
    current_revision_stamp,
    mark_session_revision_changed,
)


@pytest.mark.parametrize('entity', [None, {}, SimpleNamespace(game_state={})])
def test_world_change_marker_accepts_non_persistent_rule_contexts(entity):
    mark_session_revision_changed(entity)


@pytest.mark.asyncio
@pytest.mark.parametrize('rollback', [False, True])
async def test_nested_world_changes_advance_once_and_do_not_leak_transactions(db_session, rollback):
    session = Session(id='world-revision', module_id='module', game_state={})
    other = Session(id='other-world-revision', module_id='module', game_state={})
    db_session.add_all([session, other])
    await db_session.commit()
    session.current_scene = 'Changed by a combat effect'
    mark_session_revision_changed(session)
    # Autoflush and multiple nested advances must retain one campaign stamp.
    await db_session.flush()
    for _ in range(2):
        stamp = await advance_revisions(db_session, session, session_changed=False, combat_changed=True)
        assert (stamp.session_revision, stamp.combat_revision) == (1, 1)
    other_stamp = await advance_revisions(db_session, other, session_changed=False, combat_changed=True)
    assert (other_stamp.session_revision, other_stamp.combat_revision) == (0, 1)
    if rollback:
        await db_session.rollback()
    else:
        await db_session.commit()
    await db_session.refresh(session)
    before = session.session_revision
    stamp = await commit_revisioned(db_session, session, session_changed=False, combat_changed=True)
    assert stamp.session_revision == before == (0 if rollback else 1)


def test_current_revision_stamp_is_an_immutable_snapshot():
    session = Session(
        id="revision-current",
        module_id="module",
        game_state={},
        session_revision=3,
        combat_revision=5,
    )

    stamp = current_revision_stamp(session)

    assert stamp.session_revision == 3
    assert stamp.combat_revision == 5
    with pytest.raises(FrozenInstanceError):
        stamp.session_revision = 4


@pytest.mark.asyncio
async def test_commit_revisioned_advances_selected_domain(db_session):
    session = Session(id="revision-session", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    session.current_scene = "Committed scene"
    stamp = await commit_revisioned(
        db_session,
        session,
        session_changed=True,
        combat_changed=False,
    )

    assert stamp.session_revision == 1
    assert stamp.combat_revision == 0
    await db_session.refresh(session)
    assert session.current_scene == "Committed scene"
    assert session.session_revision == 1


@pytest.mark.asyncio
async def test_commit_revisioned_advances_both_domains(db_session):
    session = Session(id="revision-dual", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    stamp = await commit_revisioned(
        db_session,
        session,
        session_changed=True,
        combat_changed=True,
    )

    assert stamp.session_revision == 1
    assert stamp.combat_revision == 1


@pytest.mark.asyncio
async def test_advance_revisions_synchronizes_orm_without_compensating_flush(
    db_session,
    engine,
):
    session = Session(id="revision-orm-sync", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()
    statements = []

    def capture_statement(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture_statement)
    try:
        stamp = await advance_revisions(
            db_session,
            session,
            session_changed=True,
            combat_changed=False,
        )

        assert stamp.session_revision == 1
        assert stamp.combat_revision == 0
        assert session.session_revision == 1
        assert session.combat_revision == 0
        assert session not in db_session.dirty
        assert len(
            [
                statement
                for statement in statements
                if statement.lstrip().upper().startswith("UPDATE SESSIONS")
            ]
        ) == 1

        statements.clear()
        await db_session.flush()

        assert not any(
            statement.lstrip().upper().startswith("UPDATE SESSIONS")
            for statement in statements
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture_statement)
        await db_session.rollback()


@pytest.mark.asyncio
async def test_advance_revisions_coalesces_same_domain_in_one_transaction(db_session):
    session = Session(id="revision-coalesce", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    first = await advance_revisions(
        db_session,
        session,
        session_changed=True,
        combat_changed=False,
    )
    second = await advance_revisions(
        db_session,
        session,
        session_changed=True,
        combat_changed=True,
    )

    assert first.session_revision == 1
    assert second.session_revision == 1
    assert second.combat_revision == 1
    await db_session.commit()


@pytest.mark.asyncio
async def test_revision_rollback_matches_business_rollback(db_session):
    session = Session(id="revision-rollback", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    session.current_scene = "Must roll back"
    await advance_revisions(
        db_session,
        session,
        session_changed=True,
        combat_changed=True,
    )
    await db_session.rollback()
    await db_session.refresh(session)

    assert session.current_scene is None
    assert session.session_revision == 0
    assert session.combat_revision == 0


@pytest.mark.asyncio
async def test_commit_revisioned_rolls_back_baseexception_and_reuses_session(
    db_session,
    engine,
    monkeypatch,
):
    class CommitBoundaryAbort(BaseException):
        pass

    session = Session(id="revision-commit-abort", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    async def fail_commit():
        raise CommitBoundaryAbort("commit boundary aborted")

    session.current_scene = "Must roll back at commit"
    with monkeypatch.context() as commit_patch:
        commit_patch.setattr(db_session, "commit", fail_commit)
        with pytest.raises(CommitBoundaryAbort, match="commit boundary aborted"):
            await commit_revisioned(
                db_session,
                session,
                session_changed=True,
                combat_changed=True,
            )

    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    async with SessionFactory() as verify_db:
        persisted = await verify_db.get(Session, "revision-commit-abort")
        assert persisted.current_scene is None
        assert persisted.session_revision == 0
        assert persisted.combat_revision == 0

    recovered = await db_session.get(
        Session,
        "revision-commit-abort",
        populate_existing=True,
    )
    assert recovered is session
    recovered.current_scene = "Committed after rollback"
    stamp = await commit_revisioned(
        db_session,
        recovered,
        session_changed=True,
        combat_changed=False,
    )

    assert stamp.session_revision == 1
    assert stamp.combat_revision == 0
    async with SessionFactory() as verify_db:
        persisted = await verify_db.get(Session, "revision-commit-abort")
        assert persisted.current_scene == "Committed after rollback"
        assert persisted.session_revision == 1
        assert persisted.combat_revision == 0


@pytest.mark.asyncio
async def test_commit_revisioned_advances_again_in_a_new_transaction(db_session):
    session = Session(id="revision-next-transaction", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    first = await commit_revisioned(
        db_session,
        session,
        session_changed=True,
        combat_changed=False,
    )
    second = await commit_revisioned(
        db_session,
        session,
        session_changed=True,
        combat_changed=False,
    )

    assert first.session_revision == 1
    assert second.session_revision == 2
    assert second.combat_revision == 0


@pytest.mark.asyncio
async def test_revision_coalescing_is_independent_per_session(db_session):
    session_a = Session(id="revision-bucket-a", module_id="module", game_state={})
    session_b = Session(id="revision-bucket-b", module_id="module", game_state={})
    db_session.add_all([session_a, session_b])
    await db_session.commit()

    first_a = await advance_revisions(
        db_session,
        session_a,
        session_changed=True,
        combat_changed=False,
    )
    first_b = await advance_revisions(
        db_session,
        session_b,
        session_changed=True,
        combat_changed=False,
    )
    second_a = await advance_revisions(
        db_session,
        session_a,
        session_changed=True,
        combat_changed=True,
    )

    assert first_a.session_revision == 1
    assert first_b.session_revision == 1
    assert second_a.session_revision == 1
    assert second_a.combat_revision == 1
    assert session_b.combat_revision == 0
    await db_session.commit()


@pytest.mark.asyncio
async def test_concurrent_transactions_receive_distinct_revisions(tmp_path):
    database_path = tmp_path / "revision-concurrency.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{database_path}",
        connect_args={"timeout": 30},
    )
    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    workers_loaded = asyncio.Barrier(2)
    connection_ids = {}
    loaded_revisions = {}
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with SessionFactory() as seed_db:
            seed_db.add(
                Session(id="revision-concurrent", module_id="module", game_state={})
            )
            await seed_db.commit()

        async def advance_once(worker_name):
            async with SessionFactory() as worker_db:
                connection = await worker_db.connection()
                connection_ids[worker_name] = id(
                    connection.sync_connection.connection.dbapi_connection
                )
                target = await worker_db.get(Session, "revision-concurrent")
                loaded_revisions[worker_name] = (
                    target.session_revision,
                    target.combat_revision,
                )
                await workers_loaded.wait()
                return await commit_revisioned(
                    worker_db,
                    target,
                    session_changed=True,
                    combat_changed=False,
                )

        stamps = await asyncio.gather(advance_once("a"), advance_once("b"))

        assert len(set(connection_ids.values())) == 2
        assert loaded_revisions == {"a": (0, 0), "b": (0, 0)}
        assert sorted(stamp.session_revision for stamp in stamps) == [1, 2]
        async with SessionFactory() as verify_db:
            persisted = await verify_db.get(Session, "revision-concurrent")
            assert persisted.session_revision == 2
            assert persisted.combat_revision == 0
    finally:
        await engine.dispose()
