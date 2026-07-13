import asyncio
from dataclasses import FrozenInstanceError

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base
from models import Session
from services.state_revision_service import (
    advance_revisions,
    commit_revisioned,
    current_revision_stamp,
)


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
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with SessionFactory() as seed_db:
            seed_db.add(
                Session(id="revision-concurrent", module_id="module", game_state={})
            )
            await seed_db.commit()

        async def advance_once():
            async with SessionFactory() as worker_db:
                target = await worker_db.get(Session, "revision-concurrent")
                return await commit_revisioned(
                    worker_db,
                    target,
                    session_changed=True,
                    combat_changed=False,
                )

        stamps = await asyncio.gather(advance_once(), advance_once())
        assert sorted(stamp.session_revision for stamp in stamps) == [1, 2]
    finally:
        await engine.dispose()
