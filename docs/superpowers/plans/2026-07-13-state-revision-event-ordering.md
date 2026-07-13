# State Revision and WebSocket Event Ordering Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add durable session/combat revisions and client-side ordering recovery so duplicate, delayed, missing, and out-of-order multiplayer WebSocket events cannot regress visible state.

**Architecture:** Store `session_revision` and `combat_revision` on `Session`, advance selected domains atomically inside the owning business transaction, and stamp state-bearing HTTP/WS snapshots after commit. Keep `useWebSocket` transport-only; a pure frontend revision engine plus a React coordinator rejects stale data, deduplicates event IDs, single-flights gap refreshes, and blocks unsafe multiplayer mutations while recovery is unresolved.

**Tech Stack:** Python 3, FastAPI, SQLAlchemy 2 async sessions, Alembic, Pydantic v2, SQLite/PostgreSQL, React 19, Vitest, Axios, Zustand.

## Global Constraints

- Preserve Batch 2's invariant that business state, `/game/action` idempotency completion, and selected revision increments commit atomically.
- Broadcast only after the owning database commit succeeds.
- Use database-side `revision = revision + 1` with `RETURNING`; do not use Python read-modify-write arithmetic.
- Keep both counters on `Session`; do not add a combat epoch or reset `combat_revision` between encounters.
- Heartbeat-only timestamp updates, typing, ping/pong, read endpoints, prediction endpoints, shop operations, and standalone character editing do not advance revisions in this batch.
- Keep new API/event fields additive and rollout-compatible.
- Preserve explicit copy/reassign/`flag_modified` handling for JSON columns.
- Add no new runtime dependency.
- Do not introduce Redis, durable event replay, offline writes, or Batch 4 JSON conflict helpers.
- Do not commit or push unless the user explicitly authorizes it. Commit commands below are named checkpoints; skip the command while authorization is absent.

---

## File Structure Map

### New files

- `backend/alembic/versions/20260713_0005_state_revisions.py` — production schema migration.
- `backend/services/state_revision_service.py` — atomic revision advancement and revisioned commit boundary.
- `backend/tests/unit/test_state_revision_service.py` — model/service transaction tests.
- `frontend/src/utils/revisionOrdering.js` — framework-free ordering, dedupe, buffering, and request-token engine.
- `frontend/src/utils/__tests__/revisionOrdering.test.js` — deterministic ordering engine tests.
- `frontend/src/hooks/useRevisionedSync.js` — React coordinator for refresh, status, and event dispatch.
- `frontend/src/hooks/__tests__/useRevisionedSync.test.js` — single-flight recovery and status tests.

### Core modified files

- `backend/models/session.py`, `backend/database.py` — revision columns and local compatibility schema.
- `backend/schemas/ws_events.py`, `backend/schemas/game_responses.py`, `backend/schemas/room_schemas.py` — event/snapshot contracts.
- `backend/api/deps.py`, `backend/api/game_routes/sessions.py`, `backend/api/combat/info.py`, `backend/services/room_info_service.py` — authoritative snapshot serialization.
- `backend/services/room_*_service.py`, `backend/api/rooms.py`, `backend/api/ws.py`, `backend/services/ws_cleanup_service.py` — session-domain transaction ownership and event stamping.
- `backend/services/dm_thinking_service.py`, `backend/services/game_*_service.py`, `backend/api/game_routes/action_*.py`, `backend/api/game_routes/actions.py`, `backend/services/smoke_scenario_seed.py` — action-domain revision integration.
- `backend/api/combat/_shared.py` and state-bearing commit points in `backend/api/combat/` — combat-domain revision integration.
- `frontend/src/hooks/useAdventureSession.js`, `frontend/src/hooks/useRoomRealtime.js`, `frontend/src/hooks/useCombatLoader.js` — guarded HTTP snapshots.
- `frontend/src/pages/Room.jsx`, `frontend/src/pages/Adventure.jsx`, `frontend/src/hooks/useCombatRuntime.js` — revision-aware WS dispatch and mutation blocking.
- `frontend/src/types/ws.d.ts`, `backend/openapi.json`, `frontend/src/types/api.d.ts` — generated/public contracts.
- `docs/state-reliability-roadmap.md`, `README.md`, `AGENTS.md`, `doc/Technical_Architecture.md` — implemented behavior and evidence.

---

### Task 1: Add Persistent Revision Columns and Migration

**Files:**
- Create: `backend/alembic/versions/20260713_0005_state_revisions.py`
- Modify: `backend/models/session.py:10-45`
- Modify: `backend/database.py:36-72`
- Modify: `backend/tests/unit/test_migration_readiness.py`

**Interfaces:**
- Produces: `Session.session_revision: int` and `Session.combat_revision: int`, each non-null and defaulting to `0`.
- Produces: an Alembic head whose `down_revision` is `20260512_0004_game_log_table_decision`.

- [ ] **Step 1: Write failing schema and migration-readiness tests**

Add assertions to `backend/tests/unit/test_migration_readiness.py`:

```python
def test_session_model_exposes_state_revision_columns():
    columns = Base.metadata.tables["sessions"].c

    assert columns.session_revision.nullable is False
    assert columns.combat_revision.nullable is False
    assert columns.session_revision.default.arg == 0
    assert columns.combat_revision.default.arg == 0


def test_state_revision_migration_is_the_single_alembic_head(tmp_path):
    versions = BACKEND_DIR / "alembic" / "versions"
    sqlite_path = tmp_path / "revision-ready.db"
    _create_model_sqlite(sqlite_path)
    report = check_sqlite_to_postgres_readiness(
        sqlite_path=sqlite_path,
        target_database_url=POSTGRES_URL,
        metadata=Base.metadata,
        alembic_versions_dir=versions,
    )
    head_issues = [issue for issue in report.issues if issue.code == "alembic_head_count"]
    assert head_issues == []
```

- [ ] **Step 2: Run the focused test and confirm the red state**

Run from `backend`:

```powershell
python -m pytest tests/unit/test_migration_readiness.py -q
```

Expected: failure because `sessions.session_revision`, `sessions.combat_revision`, and the new migration do not exist.

- [ ] **Step 3: Add model columns and the Alembic migration**

Add to `Session` in `backend/models/session.py`:

```python
session_revision = Column(Integer, nullable=False, default=0, server_default="0")
combat_revision = Column(Integer, nullable=False, default=0, server_default="0")
```

Create `backend/alembic/versions/20260713_0005_state_revisions.py`:

```python
"""add durable session and combat revisions

Revision ID: 20260713_0005_state_revisions
Revises: 20260512_0004_game_log_table_decision
Create Date: 2026-07-13
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260713_0005_state_revisions"
down_revision: Union[str, None] = "20260512_0004_game_log_table_decision"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("sessions") as batch:
        batch.add_column(sa.Column("session_revision", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("combat_revision", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("sessions") as batch:
        batch.drop_column("combat_revision")
        batch.drop_column("session_revision")
```

- [ ] **Step 4: Extend the local compatibility schema**

In `_ensure_compat_schema` in `backend/database.py`, inspect `sessions` and add missing counters idempotently:

```python
session_columns = await conn.run_sync(_table_columns, "sessions")
missing_session_columns = {
    "session_revision": "INTEGER NOT NULL DEFAULT 0",
    "combat_revision": "INTEGER NOT NULL DEFAULT 0",
}
for column_name, column_type in missing_session_columns.items():
    if column_name not in session_columns:
        await _add_column_if_missing(conn, "sessions", column_name, column_type)
```

- [ ] **Step 5: Run migration/model tests**

```powershell
python -m pytest tests/unit/test_migration_readiness.py -q
python -m py_compile models/session.py database.py alembic/versions/20260713_0005_state_revisions.py
```

Expected: all migration-readiness tests pass and compilation exits `0`.

- [ ] **Step 6: Checkpoint the schema work**

When commit authorization exists:

```powershell
git add backend/models/session.py backend/database.py backend/alembic/versions/20260713_0005_state_revisions.py backend/tests/unit/test_migration_readiness.py
git commit -m "feat: add persistent state revisions"
```

---

### Task 2: Implement the Atomic Revision Transaction Boundary

**Files:**
- Create: `backend/services/state_revision_service.py`
- Create: `backend/tests/unit/test_state_revision_service.py`

**Interfaces:**
- Consumes: `Session.session_revision` and `Session.combat_revision` from Task 1.
- Produces: `RevisionStamp(session_revision: int, combat_revision: int)`.
- Produces: `current_revision_stamp(session) -> RevisionStamp`.
- Produces: `advance_revisions(db, session, *, session_changed: bool, combat_changed: bool) -> RevisionStamp`.
- Produces: `commit_revisioned(db, session, *, session_changed: bool, combat_changed: bool) -> RevisionStamp`.

- [ ] **Step 1: Write failing service tests**

Create `backend/tests/unit/test_state_revision_service.py` with tests covering session-only, dual-domain, coalescing, and rollback:

```python
import pytest

from models import Session
from services.state_revision_service import advance_revisions, commit_revisioned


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
async def test_advance_revisions_coalesces_same_domain_in_one_transaction(db_session):
    session = Session(id="revision-coalesce", module_id="module", game_state={})
    db_session.add(session)
    await db_session.commit()

    first = await advance_revisions(
        db_session, session, session_changed=True, combat_changed=False,
    )
    second = await advance_revisions(
        db_session, session, session_changed=True, combat_changed=True,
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
        db_session, session, session_changed=True, combat_changed=True,
    )
    await db_session.rollback()
    await db_session.refresh(session)

    assert session.current_scene is None
    assert session.session_revision == 0
    assert session.combat_revision == 0
```

- [ ] **Step 2: Run the new tests and confirm import failure**

```powershell
python -m pytest tests/unit/test_state_revision_service.py -q
```

Expected: collection fails because `services.state_revision_service` does not exist.

- [ ] **Step 3: Implement the revision service**

Use an immutable dataclass, a transaction-local marker in `db.sync_session.info` with a per-session bucket, SQLAlchemy `update(...).returning(...)`, and `set_committed_value`:

```python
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
        for domain, selected in (("session", session_changed), ("combat", combat_changed))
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
```

- [ ] **Step 4: Add new-transaction and real-concurrency cases**

Add a test that calls `commit_revisioned` twice in separate transactions and asserts revisions `1` then `2`. Also add a file-backed SQLite test so concurrent sessions use separate connections rather than the suite's shared in-memory connection:

```python
import asyncio

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base


@pytest.mark.asyncio
async def test_concurrent_transactions_receive_distinct_revisions(tmp_path):
    database_path = tmp_path / "revision-concurrency.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with SessionFactory() as seed_db:
            seed_db.add(Session(id="revision-concurrent", module_id="module", game_state={}))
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
```

Add one multi-session coalescing test in a single transaction (`A`, `B`, then `A` again) and assert session A advances once. Then run:

```powershell
python -m pytest tests/unit/test_state_revision_service.py -q
```

Expected: all service tests pass.

- [ ] **Step 5: Checkpoint the service**

When commit authorization exists:

```powershell
git add backend/services/state_revision_service.py backend/tests/unit/test_state_revision_service.py
git commit -m "feat: add atomic revision commits"
```

---

### Task 3: Add Snapshot and Event Revision Contracts

**Files:**
- Modify: `backend/schemas/ws_events.py:20-285`
- Modify: `backend/schemas/game_responses.py:71-110,215-230`
- Modify: `backend/schemas/room_schemas.py:79-105`
- Modify: `backend/api/deps.py:225-235`
- Modify: `backend/api/game_routes/sessions.py:160-180`
- Modify: `backend/services/room_info_service.py:24-55`
- Modify: `backend/api/combat/_shared.py:140-200`
- Modify: `backend/tests/unit/test_ws_events.py`
- Modify: `backend/tests/integration/test_state_restoration.py`

**Interfaces:**
- Produces: typed events with `event_id`, optional `session_revision`, optional `combat_revision`, and `with_revisions(...)`.
- Produces: `RoomInfo.session_revision`, `CombatStateResponse.combat_revision`, and both counters on `SessionDetail`.

- [ ] **Step 1: Write failing event and snapshot contract tests**

Add to `backend/tests/unit/test_ws_events.py`:

```python
def test_state_events_get_unique_ids_and_can_be_stamped():
    first = RoomStateUpdated(room={"session_id": "s", "session_revision": 4})
    second = RoomStateUpdated(room={"session_id": "s", "session_revision": 4})

    assert first.event_id
    assert second.event_id
    assert first.event_id != second.event_id
    assert first.session_revision == 4


def test_combat_event_stamp_preserves_event_id():
    event = CombatUpdate(action="attack")
    stamped = event.with_revisions(combat_revision=9)

    assert stamped.event_id == event.event_id
    assert stamped.combat_revision == 9
```

Extend an existing restoration/API test to assert:

```python
assert session_payload["session_revision"] == 0
assert session_payload["combat_revision"] == 0
assert room_payload["session_revision"] == 0
assert combat_payload["combat_revision"] == 0
```

- [ ] **Step 2: Run focused tests and confirm missing fields**

```powershell
python -m pytest tests/unit/test_ws_events.py tests/integration/test_state_restoration.py -q
```

Expected: failures for missing event IDs and revision response fields.

- [ ] **Step 3: Add the typed WS envelope**

In `backend/schemas/ws_events.py`, import `model_validator` from Pydantic and extend `_BaseEvent`:

```python
from uuid import uuid4
from typing import Self


class _BaseEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    event_id: str = Field(default_factory=lambda: str(uuid4()))
    session_revision: Optional[int] = None
    combat_revision: Optional[int] = None

    def with_revisions(
        self,
        *,
        session_revision: Optional[int] = None,
        combat_revision: Optional[int] = None,
    ) -> Self:
        updates = {}
        if session_revision is not None:
            updates["session_revision"] = int(session_revision)
        if combat_revision is not None:
            updates["combat_revision"] = int(combat_revision)
        return self.model_copy(update=updates)
```

Give `RoomStateUpdated` an `after` validator that inherits `room.session_revision` when the envelope is unstamped:

```python
@model_validator(mode="after")
def inherit_room_revision(self):
    if self.session_revision is None and isinstance(self.room, dict):
        value = self.room.get("session_revision")
        if isinstance(value, int):
            self.session_revision = value
    return self
```

- [ ] **Step 4: Add revisions to authoritative snapshots**

Add defaults to Pydantic response models:

```python
class SessionDetail(BaseModel):
    session_revision: int = 0
    combat_revision: int = 0


class CombatStateResponse(BaseModel):
    combat_revision: int = 0


class RoomInfo(BaseModel):
    session_revision: int = 0
```

Serialize values from `Session`:

```python
# room_info_service.get_room_info
"session_revision": int(session.session_revision or 0),

# game_routes.sessions.get_session
"session_revision": int(session.session_revision or 0),
"combat_revision": int(session.combat_revision or 0),

# combat snapshot response after loading session
snapshot["combat_revision"] = int(session.combat_revision or 0)
```

Do not put a revision on `serialize_combat(combat)` because it lacks the owning `Session`; inject it where both objects are available.

- [ ] **Step 5: Run contract tests**

```powershell
python -m pytest tests/unit/test_ws_events.py tests/integration/test_state_restoration.py -q
```

Expected: all focused contract tests pass.

- [ ] **Step 6: Checkpoint the contracts**

When commit authorization exists:

```powershell
git add backend/schemas/ws_events.py backend/schemas/game_responses.py backend/schemas/room_schemas.py backend/api/deps.py backend/api/game_routes/sessions.py backend/services/room_info_service.py backend/api/combat/_shared.py backend/tests/unit/test_ws_events.py backend/tests/integration/test_state_restoration.py
git commit -m "feat: expose state revisions in snapshots"
```

---

### Task 4: Revision Session-Domain Room Transactions

**Files:**
- Modify: `backend/services/room_group_service.py`
- Modify: `backend/services/room_member_service.py`
- Modify: `backend/services/room_lifecycle_service.py`
- Modify: `backend/services/room_start_service.py`
- Modify: `backend/services/room_vote_service.py`
- Modify: `backend/services/room_ai_companion_service.py`
- Modify: `backend/services/room_info_service.py`
- Modify: `backend/api/rooms.py`
- Modify: `backend/tests/integration/test_multiplayer_flow.py`
- Modify: `backend/tests/unit/test_room_multiplayer_state.py`

**Interfaces:**
- Consumes: `commit_revisioned(..., session_changed=True, combat_changed=False)`.
- Produces: every persisted room transition increments once; all events from that transaction share the resulting `session_revision`.

- [ ] **Step 1: Write failing room revision tests**

Add integration tests that create a room, join a guest, change group readiness, and inspect both response and captured events:

```python
assert initial_room["session_revision"] == 0

join_revision = joined_room["session_revision"]
assert join_revision == 1

readiness_response = await host_client.post(
    f"/rooms/{session_id}/groups/readiness",
    json={"group_id": "main", "status": "ready"},
)
assert readiness_response.json()["session_revision"] == join_revision + 1

room_events = [event for event in broadcasts if event["type"] == "room_state_updated"]
assert room_events[-1]["session_revision"] == readiness_response.json()["session_revision"]
```

Add a normalization regression test asserting `get_room_info` does not commit or increment merely because it is read twice.

- [ ] **Step 2: Run room tests and confirm revisions remain zero**

```powershell
python -m pytest tests/integration/test_multiplayer_flow.py tests/unit/test_room_multiplayer_state.py -q
```

Expected: new revision assertions fail.

- [ ] **Step 3: Remove nested normalization commits**

In `room_group_service`, make state-changing callers use:

```python
await ensure_multiplayer_state(db, session_id, commit=False)
```

Change `ensure_multiplayer_state` to compare normalized multiplayer state with the original before assigning. Only assign/flag when changed. `get_room_info` calls it with `commit=False`, so a GET never owns a commit.

Apply the same read-only rule to vote normalization used by `room_info_service`; the mutation endpoint owns the final commit.

- [ ] **Step 4: Replace room transition commits**

At each final room mutation boundary, load/retain the owning `Session` and replace:

```python
await db.commit()
```

with:

```python
await commit_revisioned(
    db,
    session,
    session_changed=True,
    combat_changed=False,
)
```

Apply this to join/leave, claim, kick/vote, transfer, group mutation, start readiness, start game, and AI companion fill. Leave room creation at revision zero because it establishes the initial baseline rather than transitioning an observed stream.

- [ ] **Step 5: Stamp all post-commit room events**

Use the committed room snapshot for `RoomStateUpdated`. For companion member lifecycle events, stamp with the same snapshot revision:

```python
revision = room["session_revision"]
await ws_manager.broadcast(
    session_id,
    MemberJoined(user_id=user_id, members=room["members"]).with_revisions(
        session_revision=revision,
    ),
)
await ws_manager.broadcast(session_id, RoomStateUpdated(room=room))
```

Do the same for `MemberLeft`, `MemberKicked`, `HostTransferred`, `CharacterClaimed`, `GameStarted`, and `AiCompanionsFilled`. Separate events from one transaction get separate `event_id` values but the same revision.

- [ ] **Step 6: Run room regression**

```powershell
python -m pytest tests/integration/test_multiplayer_flow.py tests/unit/test_room_multiplayer_state.py tests/unit/test_ws_events.py -q
```

Expected: room revisions increase exactly once and existing room tests pass.

- [ ] **Step 7: Checkpoint room revisioning**

When commit authorization exists:

```powershell
git add backend/services/room_group_service.py backend/services/room_member_service.py backend/services/room_lifecycle_service.py backend/services/room_start_service.py backend/services/room_vote_service.py backend/services/room_ai_companion_service.py backend/services/room_info_service.py backend/api/rooms.py backend/tests/integration/test_multiplayer_flow.py backend/tests/unit/test_room_multiplayer_state.py
git commit -m "feat: revision multiplayer room transitions"
```

---

### Task 5: Revision Presence, Speaking, and Cleanup Events

**Files:**
- Modify: `backend/services/room_member_service.py:300-380`
- Modify: `backend/api/ws.py:60-190`
- Modify: `backend/services/ws_cleanup_service.py`
- Modify: `backend/tests/integration/test_multiplayer_ws_realtime.py`
- Modify: `backend/tests/unit/test_ws_cleanup_service.py`

**Interfaces:**
- Consumes: session-domain revision commits and typed event stamping.
- Produces: online/offline/speaking transitions with committed `session_revision`; heartbeat-only writes remain unversioned.

- [ ] **Step 1: Write failing presence and speaking tests**

Extend WS integration coverage:

```python
online = await _wait_for_event(host_ws, "member_online")
room_update = await _wait_for_event(host_ws, "room_state_updated")
assert online["session_revision"] == room_update["session_revision"]

before = room_update["session_revision"]
await guest_ws.send_json({"type": "speak_done"})
turn = await _wait_for_event(host_ws, "dm_speak_turn")
room_update = await _wait_for_event(host_ws, "room_state_updated")
assert turn["session_revision"] == room_update["session_revision"] == before + 1
```

Add a unit test proving a second heartbeat for an already-online member does not increase `session_revision`.

- [ ] **Step 2: Run focused WS tests and confirm missing stamps**

```powershell
python -m pytest tests/integration/test_multiplayer_ws_realtime.py tests/unit/test_ws_cleanup_service.py -q
```

Expected: the new presence/speaking revision assertions fail.

- [ ] **Step 3: Separate online transitions from heartbeat maintenance**

Make `update_heartbeat` detect whether the member was offline before the timestamp update. If presence changes, clear persisted offline state and use `commit_revisioned`; otherwise retain an ordinary timestamp commit. Return `current_revision_stamp(session)` in both cases so the caller can stamp a same-revision replacement-connection event.

Make `mark_offline` use `commit_revisioned` whenever it actually changes presence. A no-op returns the current stamp without an increment.

- [ ] **Step 4: Revision speaking and cleanup commits**

In `_advance_speaker`, replace the final commit with:

```python
if commit:
    await commit_revisioned(
        db, session, session_changed=True, combat_changed=False,
    )
```

Stamp `DMSpeakTurn` from the fresh room snapshot. In stale-member cleanup, commit all presence removals for one room before constructing/stamping its `MemberOffline` and `RoomStateUpdated` events.

- [ ] **Step 5: Run presence/cleanup regression**

```powershell
python -m pytest tests/integration/test_multiplayer_ws_realtime.py tests/unit/test_ws_cleanup_service.py tests/unit/test_ws_manager.py -q
```

Expected: focused tests pass; slow/dead socket handling from Batch 1 remains green.

- [ ] **Step 6: Checkpoint presence revisioning**

When commit authorization exists:

```powershell
git add backend/services/room_member_service.py backend/api/ws.py backend/services/ws_cleanup_service.py backend/tests/integration/test_multiplayer_ws_realtime.py backend/tests/unit/test_ws_cleanup_service.py
git commit -m "feat: revision websocket presence transitions"
```

---

### Task 6: Revision `/game/action` Atomic Completion

**Files:**
- Modify: `backend/services/dm_thinking_service.py`
- Modify: `backend/services/game_multiplayer_service.py`
- Modify: `backend/services/game_exploration_service.py`
- Modify: `backend/services/game_combat_action_service.py`
- Modify: `backend/api/game_routes/action_runtime.py`
- Modify: `backend/api/game_routes/action_multiplayer.py`
- Modify: `backend/api/game_routes/actions.py`
- Modify: `backend/services/smoke_scenario_seed.py:640-830`
- Modify: `backend/tests/integration/test_multiplayer_flow.py`
- Modify: `backend/tests/integration/test_state_restoration.py`
- Modify: `backend/tests/unit/test_game_action_idempotency_service.py`

**Interfaces:**
- Consumes: Task 2 revision commit boundary.
- Produces: exploration actions advance session; natural-language combat advances both; combat start/end advances both; idempotent replay advances neither.

- [ ] **Step 1: Write failing action atomicity tests**

Add tests asserting:

```python
before = session.session_revision
response = await client.post("/game/action", json=payload, headers=headers)
assert response.status_code == 200
await db_session.refresh(session)
assert session.session_revision == before + 1

events = [event for event in broadcasts if event["type"] in {"dm_responded", "room_state_updated"}]
assert {event["session_revision"] for event in events} == {session.session_revision}
assert len({event["event_id"] for event in events}) == len(events)
```

Extend the final-commit fault injection test to assert both counters remain unchanged. Extend same-key replay coverage to assert the cached replay does not advance either counter.

- [ ] **Step 2: Run focused action tests and confirm revision failures**

```powershell
python -m pytest tests/integration/test_multiplayer_flow.py tests/integration/test_state_restoration.py tests/unit/test_game_action_idempotency_service.py -q
```

Expected: new revision assertions fail while existing Batch 2 atomicity tests remain green.

- [ ] **Step 3: Revision DM-thinking transitions**

Replace the commit in `persist_dm_thinking` and changed cleanup commits with `commit_revisioned(...session_changed=True...)`. Stamp `DMThinkingStart` and cleanup `RoomStateUpdated` from the committed session revision.

- [ ] **Step 4: Revision every final action branch**

After the existing `before_commit(response)` callback and before any broadcast, replace the owning commit:

```python
await commit_revisioned(
    db,
    session,
    session_changed=True,
    combat_changed=combat_state_changed,
)
```

Use these explicit domain selections:

- input-guard refusal and table-only result: session only;
- exploration action without combat transition: session only;
- exploration action that starts/ends combat: both;
- natural-language combat action: both;
- Stage 7.5/Stage 8 deterministic exploration branch: session only;
- Stage 7.5/Stage 8 deterministic combat transition/action: both.

Do not revision the idempotency reservation/metadata-only commits in `game_action_idempotency_service.py`.

- [ ] **Step 5: Stamp action broadcasts centrally**

In `send_dm_responded_with_visibility`, stamp the constructed `DMResponded` once before broadcast or per-user projection:

```python
event = DMResponded(...).with_revisions(
    session_revision=session.session_revision,
)
```

Stamp `DMSpeakTurn`, `RoomStateUpdated`, deterministic `CombatUpdate`, and private `ExplorationReactionPrompt` from the committed session object. Preserve one event ID through per-viewer projection.

- [ ] **Step 6: Run action reliability regression**

```powershell
python -m pytest tests/unit/test_game_action_idempotency_service.py tests/integration/test_multiplayer_flow.py tests/integration/test_state_restoration.py tests/integration/test_stage7_5_smoke_seed.py -q
```

Expected: action, failure-injection, idempotency, and deterministic smoke tests pass.

- [ ] **Step 7: Checkpoint action revisioning**

When commit authorization exists:

```powershell
git add backend/services/dm_thinking_service.py backend/services/game_multiplayer_service.py backend/services/game_exploration_service.py backend/services/game_combat_action_service.py backend/api/game_routes/action_runtime.py backend/api/game_routes/action_multiplayer.py backend/api/game_routes/actions.py backend/services/smoke_scenario_seed.py backend/tests/integration/test_multiplayer_flow.py backend/tests/integration/test_state_restoration.py backend/tests/unit/test_game_action_idempotency_service.py
git commit -m "feat: revision atomic player actions"
```

---

### Task 7: Revision Combat Transactions and Broadcasts

**Files:**
- Modify: `backend/api/combat/_shared.py:209-285`
- Modify state-bearing commit points in:
  - `backend/api/combat/attack_actions.py`
  - `backend/api/combat/attacks.py`
  - `backend/api/combat/attack_rolls.py`
  - `backend/api/combat/grapples.py`
  - `backend/api/combat/maneuvers.py`
  - `backend/api/combat/smites.py`
  - `backend/api/combat/movement.py`
  - `backend/api/combat/turns.py`
  - `backend/api/combat/reactions.py`
  - `backend/api/combat/ready_actions.py`
  - `backend/api/combat/spellcasting.py`
  - `backend/api/combat/spell_rolls.py`
  - `backend/api/combat/concentration.py`
  - `backend/api/combat/conditions.py`
  - `backend/api/combat/deathsaves.py`
  - `backend/api/combat/class_features.py`
  - `backend/api/combat/inspect.py`
  - `backend/api/combat/lair_actions.py`
  - `backend/api/combat/legendary_actions.py`
  - `backend/api/combat/ai_turn.py`
  - `backend/api/combat/ai_turn_actions.py`
  - `backend/api/combat/ai_turn_attack.py`
  - `backend/api/combat/ai_turn_spell.py`
  - `backend/api/combat/ai_turn_special.py`
  - `backend/api/combat/ai_end.py`
- Modify: `backend/tests/integration/test_combat_endpoints.py`
- Modify: `backend/tests/integration/test_multiplayer_ws_realtime.py`

**Interfaces:**
- Consumes: `commit_revisioned` and `Session.combat_revision`.
- Produces: every state-bearing combat event carries the revision committed with its action; combat completion advances both domains.

- [ ] **Step 1: Write failing representative combat revision tests**

Cover ordinary attack/move/end-turn and combat end:

```python
before = (await client.get(f"/game/combat/{session_id}", headers=headers)).json()["combat_revision"]
response = await client.post(move_url, json=move_payload, headers=headers)
assert response.status_code == 200
snapshot = (await client.get(f"/game/combat/{session_id}", headers=headers)).json()
assert snapshot["combat_revision"] == before + 1

event = next(event for event in broadcasts if event["type"] == "entity_moved")
assert event["combat_revision"] == snapshot["combat_revision"]
```

For end combat, assert `session_revision` and `combat_revision` both advance. Seed a second encounter in the same session and assert the combat counter continues rather than resetting.

- [ ] **Step 2: Run focused combat tests and confirm missing increments**

```powershell
python -m pytest tests/integration/test_combat_endpoints.py tests/integration/test_multiplayer_ws_realtime.py -q
```

Expected: new combat revision assertions fail.

- [ ] **Step 3: Inject committed combat revision centrally**

In `_broadcast_combat`, after `event.model_dump(mode="json")`:

```python
payload["combat_revision"] = int(session.combat_revision or 0)
```

Ensure per-viewer snapshots also contain the same `combat_revision`. Preserve `event_id` while adding viewer-specific `combat` and prompt projections.

- [ ] **Step 4: Replace state-bearing combat commits**

For ordinary actions that continue combat:

```python
await commit_revisioned(
    db,
    session,
    session_changed=False,
    combat_changed=True,
)
```

For branches where `combat_over` is true or the endpoint deletes `CombatState`:

```python
await commit_revisioned(
    db,
    session,
    session_changed=True,
    combat_changed=True,
)
```

Apply the replacement only to commits whose successful result is represented by `CombatUpdate`, `TurnChanged`, or `EntityMoved`. Keep HTTP-only thrown-weapon recovery outside the real-time revision stream.

- [ ] **Step 5: Remove unstamped combat broadcast escapes**

Route `ai_end.py` through `_broadcast_combat` when a combat object remains, or stamp its terminal `CombatUpdate` explicitly before `broadcast_to_session`:

```python
event = CombatUpdate(combat=None, combat_over=True, outcome="ended").with_revisions(
    combat_revision=session.combat_revision,
    session_revision=session.session_revision,
)
await broadcast_to_session(session, event)
```

Search the combat package for raw state-bearing commits and combat broadcasts:

```powershell
rg -n "await db\.commit\(\)|CombatUpdate\(|TurnChanged\(|EntityMoved\(" backend/api/combat
```

Review every match against the explicit HTTP-only exclusion above.

- [ ] **Step 6: Run combat and WS regression**

```powershell
python -m pytest tests/integration/test_combat_endpoints.py tests/integration/test_multiplayer_ws_realtime.py -q
```

Expected: combat revisions, visibility projection, turn ownership, deterministic sync, and existing combat rules all pass.

- [ ] **Step 7: Checkpoint combat revisioning**

When commit authorization exists:

```powershell
git add backend/api/combat backend/tests/integration/test_combat_endpoints.py backend/tests/integration/test_multiplayer_ws_realtime.py
git commit -m "feat: revision realtime combat transitions"
```

---

### Task 8: Build the Pure Frontend Revision Ordering Engine

**Files:**
- Create: `frontend/src/utils/revisionOrdering.js`
- Create: `frontend/src/utils/__tests__/revisionOrdering.test.js`
- Modify: `frontend/src/types/ws.d.ts`

**Interfaces:**
- Produces: `eventRevisionDomain(event) -> 'session' | 'combat' | null`.
- Produces: `createRevisionOrdering({seenLimit = 256, bufferLimit = 32})` with `reset`, `beginRequest`, `acceptSnapshot`, `classifyEvent`, `reconcileBuffered`, `currentRevision`, and `hasBufferedAhead`.

- [ ] **Step 1: Write the complete failing ordering matrix**

Create Vitest cases for:

```javascript
it('drops stale and duplicate events but accepts distinct events at one revision', () => {
  const ordering = createRevisionOrdering()
  ordering.acceptSnapshot({ domain: 'session', revision: 4, resource: 'room', requestToken: 1 })

  expect(ordering.classifyEvent({ type: 'room_state_updated', event_id: 'old', session_revision: 3 }).kind).toBe('drop')
  expect(ordering.classifyEvent({ type: 'dm_responded', event_id: 'a', session_revision: 4 }).kind).toBe('apply')
  expect(ordering.classifyEvent({ type: 'dm_responded', event_id: 'a', session_revision: 4 }).kind).toBe('drop')
  expect(ordering.classifyEvent({ type: 'room_state_updated', event_id: 'b', session_revision: 4 }).kind).toBe('apply')
})

it('buffers a gap and reconciles only events at the fetched revision', () => {
  const ordering = createRevisionOrdering()
  ordering.acceptSnapshot({ domain: 'combat', revision: 2, resource: 'combat', requestToken: 1 })

  expect(ordering.classifyEvent({ type: 'combat_update', event_id: 'c5', combat_revision: 5 }).kind).toBe('refresh')
  ordering.acceptSnapshot({ domain: 'combat', revision: 5, resource: 'combat', requestToken: 2 })
  expect(ordering.reconcileBuffered('combat').apply.map(event => event.event_id)).toEqual(['c5'])
})

it('rejects an older equal-revision request token', () => {
  const ordering = createRevisionOrdering()
  const first = ordering.beginRequest('room')
  const second = ordering.beginRequest('room')

  expect(ordering.acceptSnapshot({ domain: 'session', revision: 3, resource: 'room', requestToken: second }).accepted).toBe(true)
  expect(ordering.acceptSnapshot({ domain: 'session', revision: 3, resource: 'room', requestToken: first }).accepted).toBe(false)
})
```

Also cover next revision, initial versioned event without a baseline, unversioned compatibility, unversioned rejection after a baseline, buffer/seen capacity, and ahead-of-snapshot retention.

- [ ] **Step 2: Run the focused Vitest file and confirm import failure**

Run from `frontend`:

```powershell
npx vitest run --configLoader native --pool threads src/utils/__tests__/revisionOrdering.test.js
```

Expected: failure because `revisionOrdering.js` does not exist.

- [ ] **Step 3: Implement event-domain mapping and bounded state**

Define explicit sets so unversioned rollout events still have a known domain:

```javascript
const SESSION_EVENT_TYPES = new Set([
  'member_joined', 'member_left', 'member_kicked', 'member_online', 'member_offline',
  'host_transferred', 'character_claimed', 'game_started', 'ai_companions_filled',
  'dm_thinking_start', 'dm_responded', 'dm_speak_turn', 'room_state_updated',
  'exploration_reaction_prompt',
])
const COMBAT_EVENT_TYPES = new Set(['combat_update', 'turn_changed', 'entity_moved'])
```

Implement the API named above with `Map` insertion order for the 256-entry seen-ID cap and an array sliced to the newest 32 buffered events. `classifyEvent` returns one of:

```javascript
{ kind: 'apply', domain, revision }
{ kind: 'drop', domain, reason }
{ kind: 'refresh', domain, reason }
```

- [ ] **Step 4: Add the WS TypeScript envelope**

`frontend/src/types/ws.d.ts` currently declares every event independently. Add a reusable envelope and make each event interface extend it:

```typescript
export interface WSEventEnvelope {
  event_id?: string
  session_revision?: number
  combat_revision?: number
}

export interface MemberJoined extends WSEventEnvelope {
  type: 'member_joined'
  user_id: string
  members: Member[]
}
```

Apply `extends WSEventEnvelope` to every typed event interface, including transport events; transport events simply omit both revision values at runtime.

- [ ] **Step 5: Run ordering tests and syntax checks**

```powershell
npx vitest run --configLoader native --pool threads src/utils/__tests__/revisionOrdering.test.js
node --check src/utils/revisionOrdering.js
```

Expected: ordering matrix passes and syntax check exits `0`.

- [ ] **Step 6: Checkpoint the ordering engine**

When commit authorization exists:

```powershell
git add frontend/src/utils/revisionOrdering.js frontend/src/utils/__tests__/revisionOrdering.test.js frontend/src/types/ws.d.ts
git commit -m "feat: add websocket revision ordering engine"
```

---

### Task 9: Add the React Revision Coordinator and Guard HTTP Loaders

**Files:**
- Create: `frontend/src/hooks/useRevisionedSync.js`
- Create: `frontend/src/hooks/__tests__/useRevisionedSync.test.js`
- Modify: `frontend/src/hooks/useAdventureSession.js`
- Modify: `frontend/src/hooks/useRoomRealtime.js`
- Modify: `frontend/src/hooks/useCombatLoader.js`
- Modify: `frontend/src/hooks/__tests__/useAdventureSession.test.js`
- Modify: `frontend/src/hooks/__tests__/useRoomRealtime.test.js`
- Modify: `frontend/src/hooks/__tests__/useCombatLoader.test.js`

**Interfaces:**
- Consumes: `createRevisionOrdering` from Task 8.
- Produces: `useRevisionedSync(sessionId)` returning `beginSnapshot`, `acceptSnapshot`, `acceptSnapshotBatch`, `dispatchEvent`, `syncStatus`, and `isDomainBlocked`.
- Produces: loaders that return accepted snapshot data or `null`, and accept `{ throwOnError?: boolean }` for recovery calls.

- [ ] **Step 1: Write failing coordinator tests**

Use `renderHook` to prove one refresh per gap, exact-revision replay, one retry for a still-ahead buffer, and error blocking:

```javascript
it('single-flights a combat gap and replays the matching event once', async () => {
  const applied = []
  const refresh = vi.fn(async () => ({ combat_revision: 4 }))
  const { result } = renderHook(() => useRevisionedSync('session-1'))

  act(() => result.current.acceptSnapshot({
    domain: 'combat', resource: 'combat', revision: 1, requestToken: 1,
  }))
  act(() => {
    result.current.dispatchEvent(
      { type: 'combat_update', event_id: 'gap-4', combat_revision: 4 },
      { apply: event => applied.push(event.event_id), refresh },
    )
  })

  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1))
  await waitFor(() => expect(applied).toEqual(['gap-4']))
  expect(result.current.isDomainBlocked('combat')).toBe(false)
})
```

Add a failed-refresh test that expects `syncStatus.combat.state === 'error'` and `isDomainBlocked('combat') === true`.

- [ ] **Step 2: Run coordinator tests and confirm import failure**

```powershell
npx vitest run --configLoader native --pool threads src/hooks/__tests__/useRevisionedSync.test.js
```

Expected: failure because the hook does not exist.

- [ ] **Step 3: Implement the coordinator**

Use a ref for the pure engine, refs for in-flight domain promises, and React state only for user-visible status:

```javascript
const READY = { state: 'ready', message: '' }

export function useRevisionedSync(sessionId) {
  const orderingRef = useRef(createRevisionOrdering())
  const inflightRef = useRef({ session: null, combat: null })
  const [syncStatus, setSyncStatus] = useState({ session: READY, combat: READY })

  useEffect(() => {
    orderingRef.current.reset()
    inflightRef.current = { session: null, combat: null }
    setSyncStatus({ session: READY, combat: READY })
  }, [sessionId])

  // expose begin/accept/batch/dispatch through useCallback, and memoize the
  // returned API so page effects do not reconnect or refresh on every render
}
```

`dispatchEvent` applies normal events synchronously. On `refresh`, it sets `syncing`, reuses the in-flight promise, awaits the supplied refresh callback, reconciles buffered events, retries once if the buffer remains ahead, and sets `error` on failure. It never resets a baseline downward.

- [ ] **Step 4: Guard Adventure and room loaders**

Change `useAdventureSession` and `useRoomRealtime` to obtain request tokens before Axios calls:

```javascript
const requestToken = revisionSync?.beginSnapshot('session')
const data = await gameApi.getSession(sessionId)
const accepted = revisionSync?.acceptSnapshot({
  domain: 'session',
  resource: 'session',
  revision: data.session_revision,
  requestToken,
}) ?? { accepted: true }
if (!accepted.accepted) return null
```

Only accepted snapshots call setters, navigation, and `onLoaded`. Return accepted data. If `throwOnError` is true, rethrow after the existing error callback so the coordinator can enter error state.

- [ ] **Step 5: Guard combat/session snapshot pairs atomically**

In `useCombatLoader`, begin separate `combat` and `session` resource tokens before requests. Use `acceptSnapshotBatch` so either both snapshots apply or neither does:

```javascript
const accepted = revisionSync?.acceptSnapshotBatch([
  { domain: 'combat', resource: 'combat', revision: data.combat_revision, requestToken: combatToken },
  { domain: 'session', resource: 'session', revision: sessionData.session_revision, requestToken: sessionToken },
]) ?? { accepted: true }
if (!accepted.accepted) return null
```

Only then call `applyCombatSessionSnapshot`. Return `{ combat: data, session: sessionData }` for recovery inspection.

- [ ] **Step 6: Run coordinator and loader tests**

```powershell
npx vitest run --configLoader native --pool threads src/hooks/__tests__/useRevisionedSync.test.js src/hooks/__tests__/useAdventureSession.test.js src/hooks/__tests__/useRoomRealtime.test.js src/hooks/__tests__/useCombatLoader.test.js
```

Expected: single-flight, stale-request, loader, and existing restoration tests pass.

- [ ] **Step 7: Checkpoint coordinator/loaders**

When commit authorization exists:

```powershell
git add frontend/src/hooks/useRevisionedSync.js frontend/src/hooks/__tests__/useRevisionedSync.test.js frontend/src/hooks/useAdventureSession.js frontend/src/hooks/useRoomRealtime.js frontend/src/hooks/useCombatLoader.js frontend/src/hooks/__tests__/useAdventureSession.test.js frontend/src/hooks/__tests__/useRoomRealtime.test.js frontend/src/hooks/__tests__/useCombatLoader.test.js
git commit -m "feat: recover revision gaps through snapshots"
```

---

### Task 10: Integrate Revision Dispatch into Room, Adventure, and Combat

**Files:**
- Modify: `frontend/src/pages/Room.jsx`
- Modify: `frontend/src/pages/Adventure.jsx`
- Modify: `frontend/src/hooks/useDialogueWsSync.js`
- Modify: `frontend/src/hooks/useAdventureMultiplayer.js`
- Modify: `frontend/src/hooks/useCombatRuntime.js`
- Modify: `frontend/src/hooks/useCombatFlowHandlers.js`
- Modify: `frontend/src/hooks/useCombatLoader.js`
- Modify: `frontend/src/hooks/useCombatPageActions.js`
- Modify: `frontend/src/pages/__tests__/Room.smoke.test.jsx`
- Modify: `frontend/src/pages/__tests__/Adventure.smoke.test.jsx`
- Modify: `frontend/src/pages/__tests__/Combat.smoke.test.jsx`
- Modify: `frontend/src/hooks/__tests__/useDialogueWsSync.test.js`
- Modify: `frontend/src/hooks/__tests__/useCombatPageActions.test.js`

**Interfaces:**
- Consumes: Task 9 coordinator.
- Produces: raw WS events pass through revision dispatch before existing business handlers; session/combat sync errors feed existing mutation guards and status UI.

- [ ] **Step 1: Write failing page-level ordering tests**

Add tests that inject:

- the same `dm_responded` twice with one `event_id` and assert theatre opens once;
- a stale `room_state_updated` after a newer room snapshot and assert room state does not regress;
- the same `combat_update` twice and assert one local combat log entry;
- a combat revision gap whose refresh rejects and assert combat actions are disabled with a synchronization message.

Example event sequence:

```javascript
wsEvents.current?.({
  type: 'combat_update', event_id: 'combat-8', combat_revision: 8,
  action: 'attack', narration: 'One committed attack', combat: revisionEightCombat,
})
wsEvents.current?.({
  type: 'combat_update', event_id: 'combat-8', combat_revision: 8,
  action: 'attack', narration: 'One committed attack', combat: revisionEightCombat,
})
expect(screen.getAllByText('One committed attack')).toHaveLength(1)
```

- [ ] **Step 2: Run page/hook tests and confirm duplicate behavior**

```powershell
npx vitest run --configLoader native --pool threads src/pages/__tests__/Room.smoke.test.jsx src/pages/__tests__/Adventure.smoke.test.jsx src/pages/__tests__/Combat.smoke.test.jsx src/hooks/__tests__/useDialogueWsSync.test.js src/hooks/__tests__/useCombatPageActions.test.js
```

Expected: new ordering assertions fail against direct raw event handlers.

- [ ] **Step 3: Wire Room through the coordinator**

Create `revisionSync = useRevisionedSync(sessionId)` before the room refresh callback. Guard refresh with the `room` resource token, wrap the existing `onEvent`:

```javascript
const onRevisionedEvent = useCallback((event) => {
  revisionSync.dispatchEvent(event, {
    apply: onEvent,
    refresh: () => refresh({ throwOnError: true }),
  })
}, [onEvent, refresh, revisionSync])
```

Pass `onRevisionedEvent` to `useWebSocket`. Set `roomSyncBlocked` when disconnected or `revisionSync.isDomainBlocked('session')`; select the reason from syncing/error status.

- [ ] **Step 4: Wire Adventure through the coordinator**

Create the coordinator before `useAdventureSession`, pass it into session/room loaders, and wrap `useDialogueWsSync`'s business handler. For session gaps refresh both Adventure and Room snapshots with `Promise.all`; call each loader with `throwOnError: true`.

Fold `revisionSync.isDomainBlocked('session')` into `multiplayerSyncBlocked`. Pass the synthesized status through the existing multiplayer status component. Existing reconnect refreshes remain, but their HTTP results go through the coordinator.

- [ ] **Step 5: Wire Combat through the coordinator**

Create the coordinator in `useCombatRuntime`, pass it through `useCombatFlowHandlers` to `useCombatLoader`, and wrap `useCombatPageActions`'s handler:

```javascript
const onRevisionedEvent = useCallback((event) => {
  const domain = eventRevisionDomain(event)
  revisionSync.dispatchEvent(event, {
    apply: onWsEvent,
    refresh: () => domain === 'combat'
      ? flow.loadCombat({ throwOnError: true })
      : refreshRoom({ preserveOnError: true, throwOnError: true }),
  })
}, [flow, onWsEvent, refreshRoom, revisionSync])
```

Block combat actions if disconnected or either required combat/session domain is synchronizing/error. Keep combat-domain errors as the primary displayed reason.

- [ ] **Step 6: Run page, hook, and reconnect regression**

```powershell
npx vitest run --configLoader native --pool threads src/pages/__tests__/Room.smoke.test.jsx src/pages/__tests__/Adventure.smoke.test.jsx src/pages/__tests__/Combat.smoke.test.jsx src/hooks/__tests__/useDialogueWsSync.test.js src/hooks/__tests__/useCombatPageActions.test.js src/hooks/__tests__/useCombatReconnectRefresh.test.js src/hooks/__tests__/useAdventureMultiplayer.test.js
```

Expected: duplicate/stale/gap tests and existing page behavior pass.

- [ ] **Step 7: Checkpoint page integration**

When commit authorization exists:

```powershell
git add frontend/src/pages/Room.jsx frontend/src/pages/Adventure.jsx frontend/src/hooks/useDialogueWsSync.js frontend/src/hooks/useAdventureMultiplayer.js frontend/src/hooks/useCombatRuntime.js frontend/src/hooks/useCombatFlowHandlers.js frontend/src/hooks/useCombatLoader.js frontend/src/hooks/useCombatPageActions.js frontend/src/pages/__tests__/Room.smoke.test.jsx frontend/src/pages/__tests__/Adventure.smoke.test.jsx frontend/src/pages/__tests__/Combat.smoke.test.jsx frontend/src/hooks/__tests__/useDialogueWsSync.test.js frontend/src/hooks/__tests__/useCombatPageActions.test.js
git commit -m "feat: enforce realtime revision ordering"
```

---

### Task 11: Verify Broadcast Failure Recovery End-to-End

**Files:**
- Modify: `backend/tests/integration/test_multiplayer_ws_realtime.py`
- Modify: `backend/tests/unit/test_ws_manager.py`
- Modify: `frontend/src/hooks/__tests__/useRevisionedSync.test.js`

**Interfaces:**
- Consumes: committed revisions, post-commit broadcast, and frontend gap recovery.
- Produces: explicit evidence that delivery failure does not roll back HTTP state and a later revision causes recovery.

- [ ] **Step 1: Add backend delivery-failure integration coverage**

Patch one broadcast/send to fail after a revisioned room or combat commit, then assert:

```python
assert action_response.status_code == 200
await db_session.refresh(session)
assert session.combat_revision == before_revision + 1
enemy = next(item for item in session.game_state["enemies"] if item["id"] == enemy_id)
assert enemy["hp_current"] == expected_hp_after_action
```

Perform a second action with successful delivery and assert its event revision skips the missed value from the client's perspective.

- [ ] **Step 2: Add frontend missed-event recovery coverage**

Seed the coordinator at revision `3`, create `const appliedEvents = []`, dispatch revision `5` with an apply callback that pushes its event ID, make refresh return revision `5`, and assert:

```javascript
expect(refresh).toHaveBeenCalledTimes(1)
expect(appliedEvents).toEqual(['combat-5'])
expect(result.current.syncStatus.combat.state).toBe('ready')
expect(result.current.isDomainBlocked('combat')).toBe(false)
```

- [ ] **Step 3: Run failure-matrix tests**

```powershell
python -m pytest tests/unit/test_ws_manager.py tests/integration/test_multiplayer_ws_realtime.py -q
```

```powershell
npx vitest run --configLoader native --pool threads src/hooks/__tests__/useRevisionedSync.test.js
```

Expected: HTTP commit survives delivery failure and frontend gap recovery returns to ready.

- [ ] **Step 4: Checkpoint the failure matrix**

When commit authorization exists:

```powershell
git add backend/tests/unit/test_ws_manager.py backend/tests/integration/test_multiplayer_ws_realtime.py frontend/src/hooks/__tests__/useRevisionedSync.test.js
git commit -m "test: cover websocket revision recovery"
```

---

### Task 12: Regenerate Contracts, Update Documentation, and Run Full Gates

**Files:**
- Modify: `backend/openapi.json`
- Modify: `frontend/src/types/api.d.ts`
- Modify: `docs/state-reliability-roadmap.md`
- Modify: `README.md`
- Modify: `AGENTS.md`
- Modify: `doc/Technical_Architecture.md`

**Interfaces:**
- Produces: synchronized OpenAPI/TypeScript contracts and evidence-backed Batch 3 documentation.

- [ ] **Step 1: Run all focused backend tests together**

From the repository root:

```powershell
python -m pytest backend/tests/unit/test_state_revision_service.py backend/tests/unit/test_ws_events.py backend/tests/unit/test_migration_readiness.py backend/tests/unit/test_ws_manager.py backend/tests/unit/test_ws_cleanup_service.py backend/tests/unit/test_game_action_idempotency_service.py backend/tests/integration/test_state_restoration.py backend/tests/integration/test_multiplayer_flow.py backend/tests/integration/test_multiplayer_ws_realtime.py backend/tests/integration/test_combat_endpoints.py backend/tests/integration/test_stage7_5_smoke_seed.py -q
```

Expected: all selected backend tests pass with no xfails introduced for Batch 3.

- [ ] **Step 2: Run all focused frontend tests together**

From `frontend`:

```powershell
npx vitest run --configLoader native --pool threads src/utils/__tests__/revisionOrdering.test.js src/hooks/__tests__/useRevisionedSync.test.js src/hooks/__tests__/useAdventureSession.test.js src/hooks/__tests__/useRoomRealtime.test.js src/hooks/__tests__/useCombatLoader.test.js src/hooks/__tests__/useDialogueWsSync.test.js src/hooks/__tests__/useCombatPageActions.test.js src/pages/__tests__/Room.smoke.test.jsx src/pages/__tests__/Adventure.smoke.test.jsx src/pages/__tests__/Combat.smoke.test.jsx
```

Expected: all selected frontend tests pass.

- [ ] **Step 3: Regenerate OpenAPI and TypeScript types**

```powershell
python backend/scripts/export_openapi.py
Set-Location frontend
npm run types:api
Set-Location ..
git diff -- backend/openapi.json frontend/src/types/api.d.ts
```

Expected: generated changes contain only the new revision/event contract additions plus deterministic formatting changes.

- [ ] **Step 4: Update project documentation with actual evidence**

Mark Batch 3 implemented in `docs/state-reliability-roadmap.md` only after the full gates below pass. Record exact pass counts, build result, migration check, Stage 8 result, and the existing vendor chunk warning if it remains. Update README/AGENTS architecture summaries and `doc/Technical_Architecture.md` with:

```text
Session owns monotonic session_revision and combat_revision counters.
State-bearing WS events carry event_id plus the relevant committed revision.
Clients reject stale events/responses and recover revision gaps through HTTP snapshots.
```

- [ ] **Step 5: Run complete backend and frontend suites**

```powershell
python -m pytest backend/tests -q
Set-Location frontend
npm test
npm run build
Set-Location ..
```

Expected: complete pytest and Vitest suites pass; Vite build succeeds.

- [ ] **Step 6: Run migration, Stage 8, syntax, and diff gates**

```powershell
python backend/check_migration_readiness.py --target-url postgresql+asyncpg://user:password@localhost/ai_dnd
node scripts/stage8_comprehensive_gate.mjs --json
python -m py_compile backend/models/session.py backend/database.py backend/services/state_revision_service.py backend/schemas/ws_events.py
node --check frontend/src/utils/revisionOrdering.js
node --check frontend/src/hooks/useRevisionedSync.js
git diff --check
```

Expected: migration readiness reports ready for a valid current SQLite database, Stage 8 local matrix reports success, syntax checks exit `0`, and `git diff --check` reports no whitespace errors. If the readiness command needs the repository's configured SQLite path, pass it explicitly with `--sqlite-path` rather than changing application configuration.

- [ ] **Step 7: Inspect the final working tree and document exclusions**

```powershell
git status --short
git diff --stat
rg -n "await db\.commit\(\)" backend/api/combat backend/services/room_*_service.py backend/services/game_*_service.py
```

Expected: remaining raw commits are either HTTP-only/metadata commits named in Global Constraints or are corrected before completion. Do not claim Batch 3 complete while an unexplained state-bearing commit remains.

- [ ] **Step 8: Final checkpoint**

When commit authorization exists:

```powershell
git add backend/openapi.json frontend/src/types/api.d.ts docs/state-reliability-roadmap.md README.md AGENTS.md doc/Technical_Architecture.md
git commit -m "docs: record state revision reliability"
```

Do not push or create a PR unless the user separately requests publication.
