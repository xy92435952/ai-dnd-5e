# Abandoned Room Revision Cleanup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serialize automatic waiting-room dissolution with WebSocket presence transitions, commit it with one durable session revision, synchronize maintained documentation, and push the verified `main` batch.

**Architecture:** Treat initial room-code and cleanup queries as candidate discovery only. Automatic cleanup, HTTP join/rejoin, and the final start-game commit share the per-room presence lock and reload authoritative state after acquiring it; slow opening generation remains outside the lock. Cleanup commits dissolution and `session_revision` atomically, then broadcasts the terminal event and disconnects sockets without allowing delivery failure to roll back persisted state. Unused keyed locks are weakly retained, and `room_dissolved` stays outside frontend gap recovery because the former member snapshot is intentionally no longer readable.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2 async sessions, SQLite/PostgreSQL-compatible Alembic, Pydantic v2 WebSocket events, pytest/pytest-asyncio, React 19, Vitest 4, ESLint 9, Vite 8, Git/GitHub CLI.

## Global Constraints

- Follow red-green-refactor: no production cleanup change before the focused tests fail for the missing lock/revision behavior.
- Hold `ws_manager.presence_lock(session_id)` across final presence revalidation, dissolution commit, terminal broadcast, and socket disconnection.
- Advance `session_revision` exactly once for each successfully dissolved room; never advance `combat_revision`.
- Commit and recover candidates independently so one room failure does not block later rooms.
- A post-commit WebSocket failure must not roll back or remove a successfully dissolved room from the return value.
- Keep `room_dissolved` outside `SESSION_EVENT_TYPES`; terminal clients must navigate immediately rather than refresh a now-forbidden room snapshot.
- Do not add Redis, advisory locks, distributed presence, dependencies, REST schema changes, or unrelated refactors.
- Documentation must bind verification to the production-fix commit, not the later documentation commit.
- Local gates do not imply public Stage 8 release readiness.
- Push only after fresh verification and independent code review report no Critical or Important issue.

---

### Task 1: Add failing abandoned-room reliability regressions

**Files:**
- Modify: `backend/tests/unit/test_ws_cleanup_service.py:69-242`
- Test: `backend/tests/unit/test_ws_cleanup_service.py`

**Interfaces:**
- Consumes: `cleanup_abandoned_waiting_rooms(db, abandoned_after_seconds=120) -> list[str]`, `ws_manager.presence_lock()`, `ws_manager.online_users()`, `commit_revisioned()`.
- Produces: regression coverage for locked final revalidation, one revision increment, stamped terminal events, per-room pre-commit failure isolation, and post-commit delivery failure behavior.

- [ ] **Step 1: Extend the existing dissolution test with lock and revision assertions**

Add `monkeypatch` to `test_cleanup_abandoned_waiting_room_dissolves_stale_empty_lobby`. After the existing setup commit and before invoking cleanup, add this instrumentation:

```python
    await db_session.refresh(session)
    session_id = session.id
    before_revision = session.session_revision
    lock_held = False
    broadcast_events = []
    disconnected_rooms = []
    original_lock = ws_manager.presence_lock(session_id)
    original_online_users = ws_manager.online_users

    class TrackedPresenceLock:
        async def __aenter__(self):
            nonlocal lock_held
            await original_lock.acquire()
            lock_held = True
            return self

        async def __aexit__(self, _exc_type, _exc, _tb):
            nonlocal lock_held
            lock_held = False
            original_lock.release()

    def tracked_presence_lock(candidate_session_id):
        assert candidate_session_id == session_id
        return TrackedPresenceLock()

    async def checked_online_users(candidate_session_id):
        assert lock_held is True
        return await original_online_users(candidate_session_id)

    async def capture_broadcast(candidate_session_id, event, **_kwargs):
        assert lock_held is True
        broadcast_events.append((candidate_session_id, event.model_dump(mode="json")))
        return 0

    async def capture_disconnect(candidate_session_id, **_kwargs):
        assert lock_held is True
        disconnected_rooms.append(candidate_session_id)
        return 0

    monkeypatch.setattr(ws_manager, "presence_lock", tracked_presence_lock)
    monkeypatch.setattr(ws_manager, "online_users", checked_online_users)
    monkeypatch.setattr(ws_manager, "broadcast", capture_broadcast)
    monkeypatch.setattr(ws_manager, "disconnect_room", capture_disconnect)
```

After the existing persisted-state assertions, add:

```python
    assert session.session_revision == before_revision + 1
    assert session.combat_revision == 0
    assert disconnected_rooms == [session.id]
    assert len(broadcast_events) == 1
    event_session_id, event = broadcast_events[0]
    assert event_session_id == session.id
    assert event["type"] == "room_dissolved"
    assert event["by_user_id"] == "system"
    assert event["session_revision"] == session.session_revision
    assert event["combat_revision"] is None
```

- [ ] **Step 2: Add the pre-commit failure-isolation regression**

Add this helper near `FakePresenceMember`:

```python
async def _create_abandoned_room(db, module_id, user_id, name):
    session = await room_service.create_room(
        db,
        user_id=user_id,
        module_id=module_id,
        save_name=name,
        max_players=4,
    )
    member = (await room_service._list_members_raw(db, session.id))[0]
    member.last_seen_at = datetime.utcnow() - timedelta(seconds=300)
    state = dict(session.game_state or {})
    multiplayer = dict(state.get("multiplayer") or {})
    multiplayer["last_offline_at_by_user_id"] = {
        user_id: (datetime.utcnow() - timedelta(seconds=300)).isoformat() + "Z",
    }
    state["multiplayer"] = multiplayer
    session.game_state = state
    flag_modified(session, "game_state")
    await db.commit()
    await db.refresh(session)
    return session
```

Add the test:

```python
@pytest.mark.asyncio
async def test_abandoned_cleanup_commit_failure_isolated_to_one_room(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    first = await _create_abandoned_room(
        db_session, sample_module.id, sample_user.id, "Failed abandoned cleanup"
    )
    second = await _create_abandoned_room(
        db_session, sample_module.id, sample_user.id, "Successful abandoned cleanup"
    )
    first_id = first.id
    second_id = second.id
    before = {
        first_id: first.session_revision,
        second_id: second.session_revision,
    }
    original_commit_revisioned = ws_cleanup_service.commit_revisioned

    async def fail_first_room(db, session, **kwargs):
        if session.id == first_id:
            raise RuntimeError("injected abandoned cleanup commit failure")
        return await original_commit_revisioned(db, session, **kwargs)

    monkeypatch.setattr(
        ws_cleanup_service,
        "commit_revisioned",
        fail_first_room,
    )

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    await db_session.refresh(first)
    await db_session.refresh(second)
    assert dissolved == [second_id]
    assert first.room_code is not None
    assert first.session_revision == before[first_id]
    assert second.room_code is None
    assert second.session_revision == before[second_id] + 1
```

- [ ] **Step 3: Add the post-commit delivery-failure regression**

```python
@pytest.mark.asyncio
async def test_abandoned_cleanup_broadcast_failure_keeps_commit_and_disconnects(
    db_session,
    sample_module,
    sample_user,
    monkeypatch,
):
    session = await _create_abandoned_room(
        db_session, sample_module.id, sample_user.id, "Post-commit abandoned cleanup"
    )
    before_revision = session.session_revision
    disconnects = []

    async def fail_broadcast(*_args, **_kwargs):
        raise RuntimeError("injected abandoned cleanup broadcast failure")

    async def capture_disconnect(session_id, **_kwargs):
        disconnects.append(session_id)
        return 0

    monkeypatch.setattr(ws_manager, "broadcast", fail_broadcast)
    monkeypatch.setattr(ws_manager, "disconnect_room", capture_disconnect)

    dissolved = await cleanup_abandoned_waiting_rooms(
        db_session,
        abandoned_after_seconds=120,
    )

    await db_session.refresh(session)
    assert dissolved == [session.id]
    assert session.room_code is None
    assert session.session_revision == before_revision + 1
    assert disconnects == [session.id]
```

- [ ] **Step 4: Run the three regressions and verify RED**

Run from `backend`:

```powershell
& '..\.codex-test-artifacts\backend-venv\Scripts\python.exe' -m pytest `
  tests/unit/test_ws_cleanup_service.py::test_cleanup_abandoned_waiting_room_dissolves_stale_empty_lobby `
  tests/unit/test_ws_cleanup_service.py::test_abandoned_cleanup_commit_failure_isolated_to_one_room `
  tests/unit/test_ws_cleanup_service.py::test_abandoned_cleanup_broadcast_failure_keeps_commit_and_disconnects `
  -q
```

Expected: all three tests fail for the missing presence-lock/revisioned-commit behavior. The first must fail at `assert lock_held is True`, the second must show the first room was also dissolved, and the third must propagate the injected broadcast exception.

---

### Task 2: Serialize and revision automatic dissolution

**Files:**
- Modify: `backend/services/ws_cleanup_service.py:115-158`
- Test: `backend/tests/unit/test_ws_cleanup_service.py`

**Interfaces:**
- Consumes: `_dissolve_waiting_room()`, `_list_room_members()`, `_all_members_abandoned()`, `commit_revisioned()`, `RoomDissolved.with_revisions()`.
- Produces: `cleanup_abandoned_waiting_rooms()` with per-room final authority and independent commit/delivery handling.

- [ ] **Step 1: Replace `cleanup_abandoned_waiting_rooms()` with the locked per-room flow**

Use this complete function body:

```python
async def cleanup_abandoned_waiting_rooms(
    db: AsyncSession,
    *,
    abandoned_after_seconds: int = 120,
) -> list[str]:
    """Dissolve not-started multiplayer rooms after every member has gone stale."""
    threshold = datetime.utcnow() - timedelta(seconds=abandoned_after_seconds)
    result = await db.execute(
        select(Session.id)
        .where(Session.is_multiplayer.is_(True))
        .where(Session.room_code.is_not(None))
    )
    candidate_session_ids = list(result.scalars().all())
    await db.commit()
    dissolved_session_ids: list[str] = []

    for session_id in candidate_session_ids:
        async with ws_manager.presence_lock(session_id):
            commit_completed = False
            try:
                session = await db.get(Session, session_id, populate_existing=True)
                if (
                    session is None
                    or not session.is_multiplayer
                    or session.room_code is None
                    or is_game_started(session)
                ):
                    await db.commit()
                    continue
                if await ws_manager.online_users(session_id):
                    await db.commit()
                    continue

                members = await _list_room_members(db, session_id)
                if not members or not _all_members_abandoned(session, members, threshold):
                    await db.commit()
                    continue

                await _dissolve_waiting_room(db, session, members)
                stamp = await commit_revisioned(
                    db,
                    session,
                    session_changed=True,
                    combat_changed=False,
                )
                commit_completed = True
                dissolved_session_ids.append(session_id)

                event = RoomDissolved(by_user_id="system").with_revisions(
                    session_revision=stamp.session_revision,
                )
                try:
                    await ws_manager.broadcast(session_id, event)
                finally:
                    await ws_manager.disconnect_room(
                        session_id,
                        code=4002,
                        reason="Room abandoned",
                    )
            except Exception:
                if not commit_completed:
                    await db.rollback()
                logger.exception(
                    "Failed to complete abandoned room cleanup for session=%s",
                    session_id,
                )
                continue

    return dissolved_session_ids
```

- [ ] **Step 2: Run the three RED tests and verify GREEN**

Run the Task 1 command again.

Expected: `3 passed`; no exception escapes and the captured terminal envelope contains the committed session revision.

- [ ] **Step 3: Run the full cleanup and revision unit files**

```powershell
& '..\.codex-test-artifacts\backend-venv\Scripts\python.exe' -m pytest `
  tests/unit/test_ws_cleanup_service.py `
  tests/unit/test_state_revision_service.py `
  -q
```

Expected: `26 passed` (`16` cleanup cases including parameterization plus `10` revision-service cases).

- [ ] **Step 4: Run focused multiplayer WebSocket integration coverage**

```powershell
& '..\.codex-test-artifacts\backend-venv\Scripts\python.exe' -m pytest `
  tests/integration/test_multiplayer_ws_realtime.py `
  tests/integration/test_multiplayer_flow.py `
  -q
```

Expected: all collected tests pass with no failure or unexpected warning.

- [ ] **Step 5: Commit the production fix and tests**

```powershell
git add backend/services/ws_cleanup_service.py backend/tests/unit/test_ws_cleanup_service.py
git diff --cached --check
git commit -m "fix: serialize abandoned room cleanup"
$implementationBaseline = git rev-parse --short HEAD
```

Expected: one code/test commit; `$implementationBaseline` is the exact non-self-referential baseline used by maintained documentation.

---

### Task 3: Establish fresh implementation evidence

**Files:**
- Verify: complete repository at `$implementationBaseline`
- Verify unchanged: `backend/openapi.json`
- Verify unchanged: `frontend/src/types/api.d.ts`

**Interfaces:**
- Consumes: committed Task 2 implementation.
- Produces: exact backend/frontend/lint/build/contract evidence for documentation and push review.

- [ ] **Step 1: Run the complete backend suite**

From `backend`:

```powershell
& '..\.codex-test-artifacts\backend-venv\Scripts\python.exe' -m pytest
```

Expected after the independent-review follow-up: `1713 passed` with exit code `0`.

- [ ] **Step 2: Run the complete frontend suite**

From `frontend`:

```powershell
npm test -- --reporter=dot
```

Expected: `184 files / 1249 tests passed`. Existing React Testing Library `act(...)` stderr advisories may remain; no failed test is allowed.

- [ ] **Step 3: Run strict lint and production build**

```powershell
npm run lint -- --max-warnings 0
npm run build
```

Expected: lint exits `0` with zero warnings; build transforms `292` modules and exits `0`. The existing `vendor-dice` chunk-size warning is allowed.

- [ ] **Step 4: Regenerate and compare REST contracts**

From the repository root:

```powershell
$repo = git rev-parse --show-toplevel
$python = Join-Path $repo '.codex-test-artifacts\backend-venv\Scripts\python.exe'
& $python backend/scripts/export_openapi.py
npm --prefix frontend run types:api
git diff --exit-code -- backend/openapi.json frontend/src/types/api.d.ts
```

Expected: both generators exit `0`; generated contract diff is empty.

- [ ] **Step 5: Run migration and local Stage 8 structure gates**

```powershell
Push-Location backend
& '..\.codex-test-artifacts\backend-venv\Scripts\python.exe' -m alembic heads
Pop-Location
node scripts/stage8_comprehensive_gate.mjs --json
```

Expected: one Alembic head, `20260713_0005_state_revisions`; Stage 8 reports `ok=true`, `matrix_ok=true`, and `deployment_ws_proxy_ok=true`. Evidence fields may remain `null` because this is not the public release gate.

- [ ] **Step 6: Refresh the index stat and confirm the implementation tree is clean**

```powershell
git update-index --refresh
git diff --check
git status --short
```

Expected: no content diff or untracked file. A Windows LF/CRLF advisory from regenerated `api.d.ts` is acceptable only when `git hash-object frontend/src/types/api.d.ts` equals `git rev-parse :frontend/src/types/api.d.ts` and `git status --short` is clean.

---

### Task 4: Synchronize maintained documentation

**Files:**
- Modify: `AGENTS.md`
- Modify: `README.md`
- Modify: `doc/Technical_Architecture.md`
- Modify: `doc/Update_Roadmap.md`
- Modify: `docs/state-reliability-roadmap.md`
- Modify: `docs/superpowers/specs/2026-07-13-state-revision-event-ordering-design.md`
- Modify: `docs/superpowers/plans/2026-07-16-eslint-zero-doc-baseline.md`

**Interfaces:**
- Consumes: `$implementationBaseline` and exact Task 3 evidence.
- Produces: mutually consistent current-state, architecture, roadmap, revision-contract, and portable execution documentation.

- [ ] **Step 1: Update the current verified baseline and cleanup invariant**

Use `$implementationBaseline` from Task 2 in `AGENTS.md`, `README.md`, `doc/Technical_Architecture.md`, and `docs/state-reliability-roadmap.md`. Apply these exact facts:

```text
verified implementation baseline: $implementationBaseline
full backend: 1713 passed
full frontend: 184 files / 1249 tests passed
strict frontend lint: 0 errors / 0 warnings
Vite build: 292 modules transformed
OpenAPI/TypeScript: regenerated with zero diff
Stage 8 local: matrix_ok=true, deployment_ws_proxy_ok=true
```

Add this invariant in the reliability descriptions:

```text
Automatic abandoned waiting-room cleanup performs its final online/member recheck under the per-room presence lock, commits dissolution with one session revision, stamps the terminal event, and isolates failures per room.
HTTP join/rejoin and the final start-game commit share that lock and re-read authoritative state after acquiring it; opening generation remains outside the lock, and unused keyed locks are weakly retained.
```

Keep the existing statement that public Stage 7.5/Stage 8 artifacts, public health/smoke, and PostgreSQL seed/reset are still outstanding.

- [ ] **Step 2: Remove obsolete status claims**

Delete or replace every current-state occurrence of:

```text
321b695
1707 passed
181 files / 1243 tests
287 modules transformed
16 errors / 13 warnings
下一批进入 session/combat revision 与 WS 事件顺序治理
```

In `doc/Update_Roadmap.md`, state that Batch 3 revision ordering and the abandoned-room cleanup follow-up are complete locally, while Batch 4 JSON mutation boundaries remain next.

- [ ] **Step 3: Clarify terminal revision semantics in the original design**

Replace the terminal-event paragraph in `docs/superpowers/specs/2026-07-13-state-revision-event-ordering-design.md` with:

```markdown
Error/transport signals such as `error`, typing, and ping/pong do not require a
revision. Persisted terminal room dissolution carries its committed
`session_revision` for consistency and auditability, but `room_dissolved` remains
outside frontend gap recovery: the client applies terminal navigation immediately
because its former member snapshot is intentionally no longer readable.
```

- [ ] **Step 4: Replace developer-specific Python paths in the lint plan**

Replace both absolute `$python = 'C:\Users\27161\...'` assignments in `docs/superpowers/plans/2026-07-16-eslint-zero-doc-baseline.md` with:

```powershell
$repo = git rev-parse --show-toplevel
$python = Join-Path $repo '.codex-test-artifacts\backend-venv\Scripts\python.exe'
```

- [ ] **Step 5: Audit maintained documents for stale contradictions**

```powershell
rg -n "321b695|1707|181 files|1243|287 modules|16 errors|13 warnings|下一批进入 session/combat revision" `
  README.md AGENTS.md doc/Technical_Architecture.md doc/Update_Roadmap.md `
  docs/state-reliability-roadmap.md `
  docs/superpowers/specs/2026-07-13-state-revision-event-ordering-design.md
rg -n "C:\\Users\\27161" `
  docs/superpowers/plans/2026-07-16-eslint-zero-doc-baseline.md
git diff --check
```

Expected: no match and no whitespace error.

- [ ] **Step 6: Commit the documentation synchronization**

```powershell
git add AGENTS.md README.md doc/Technical_Architecture.md doc/Update_Roadmap.md `
  docs/state-reliability-roadmap.md `
  docs/superpowers/specs/2026-07-13-state-revision-event-ordering-design.md `
  docs/superpowers/plans/2026-07-16-eslint-zero-doc-baseline.md
git diff --cached --check
git commit -m "docs: refresh abandoned cleanup baseline"
```

Expected: the documentation commit points to the prior production-fix commit and does not claim public release readiness.

---

### Task 5: Review, final verification, and push `main`

**Files:**
- Review: `origin/main..main`
- Verify: entire repository

**Interfaces:**
- Consumes: Task 2 production commit, Task 3 evidence, Task 4 documentation commit.
- Produces: reviewed and pushed `main` with remote HEAD equal to local HEAD.

- [ ] **Step 1: Review the complete local range**

```powershell
git diff --check origin/main..main
git diff --stat origin/main..main
git log --reverse --oneline origin/main..main
git status --short --branch
```

Dispatch the `requesting-code-review` reviewer against `origin/main..main`. Require explicit checks for the abandoned-room lock/transaction path, failure isolation, sensitive/unwanted files, document consistency, and release-boundary wording. Fix every Critical or Important finding before continuing.

- [ ] **Step 2: Run the final focused and static gates after review**

From the repository root:

```powershell
& '.\.codex-test-artifacts\backend-venv\Scripts\python.exe' -m pytest `
  backend/tests/unit/test_ws_cleanup_service.py `
  backend/tests/unit/test_state_revision_service.py `
  -q
npm --prefix frontend run lint -- --max-warnings 0
npm --prefix frontend run build
git diff --check origin/main..main
git status --short --branch
```

Expected: `28 passed`, lint/build exit `0`, only the known `vendor-dice` warning, clean worktree, and local `main` ahead of `origin/main` with no remote-only commit.

- [ ] **Step 3: Reconfirm the live remote head**

```powershell
$remoteHead = gh api repos/xy92435952/ai-dnd-5e/commits/main --jq .sha
$trackedHead = git rev-parse origin/main
if ($remoteHead -ne $trackedHead) { throw "origin/main changed during verification" }
```

Expected: both values equal the pre-existing remote head. If they differ, fetch and re-review the new range instead of pushing.

- [ ] **Step 4: Push and verify**

```powershell
git push origin main
$localHead = git rev-parse HEAD
$publishedHead = gh api repos/xy92435952/ai-dnd-5e/commits/main --jq .sha
if ($localHead -ne $publishedHead) { throw "published main does not match local main" }
git status --short --branch
```

Expected: push succeeds, GitHub `main` equals local `HEAD`, and the branch is no longer ahead. Report separately that public release evidence remains pending.
