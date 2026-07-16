# Abandoned Room Revision Cleanup Design

> Date: 2026-07-16
> Scope: abandoned waiting-room cleanup, conflicting HTTP lifecycle transitions, terminal room revision consistency, lock lifetime, and maintained documentation synchronization.

## Goal

Make automatic waiting-room dissolution obey the same presence serialization and
session-revision transaction boundary as interactive room lifecycle operations,
without expanding the project to multi-worker WebSocket coordination. Synchronize
maintained documentation with the new verified implementation commit captured after
the cleanup fix and its independent review follow-up.

## Current Problem

`cleanup_abandoned_waiting_rooms()` selects candidate sessions, checks in-memory
socket presence, mutates room/member state, batches a raw commit, and broadcasts an
unstamped `RoomDissolved` event. The candidate check and mutation do not hold the
per-room `presence_lock` used by WebSocket connect, heartbeat, disconnect, and stale
presence cleanup.

This creates two inconsistencies:

1. A reconnect can cross the online-user check while automatic cleanup is deleting
   the same membership and clearing the room.
2. Automatic dissolution changes persisted room/member state without advancing
   `session_revision`, even though interactive leave/kick dissolution already does.

The full test suites pass because existing cleanup tests cover a socket that is
already online, not the missing lock/transaction contract.

## Chosen Design

### Candidate scan and final decision

The initial database query remains an unlocked candidate scan. It is only an
optimization and never authorizes deletion by itself. Before changing a candidate,
the cleanup service acquires `ws_manager.presence_lock(session_id)` and performs a
fresh final decision inside that lock:

1. Reload the session.
2. Reject missing, started, or already-dissolved rooms.
3. Recheck `ws_manager.online_users(session_id)`.
4. Reload current members.
5. Re-evaluate the abandonment threshold from current member timestamps and stored
   offline markers.

The connect/heartbeat and disconnect paths use the same lock. HTTP join/rejoin also
ends its candidate lookup transaction, then acquires the lock and reloads the room
before changing membership. Start-game performs its potentially slow opening
generation outside the lock, then acquires the lock, reloads all start authority,
and commits. Therefore neither an online transition nor a successful start can be
inserted between the final cleanup check and dissolution commit. The lock is
process-local, matching the current process-local WebSocket manager; cross-worker
locking remains outside this change. Locks with no holder or waiter are released
from the registry through weak references instead of accumulating for process life.

### Transaction and revision boundary

Each qualifying room is dissolved and committed independently while its presence
lock is held. `_dissolve_waiting_room()` continues to stage character release,
room-field cleanup, multiplayer JSON cleanup, member deletion, and the audit row.
The caller replaces the shared raw commit with:

```python
stamp = await commit_revisioned(
    db,
    session,
    session_changed=True,
    combat_changed=False,
)
```

This makes the persisted dissolution and one `session_revision` increment atomic.
A failure before commit rolls back only that room and does not prevent later
candidates from being processed.

### Event and socket ordering

After a successful commit, the service broadcasts:

```python
RoomDissolved(by_user_id="system").with_revisions(
    session_revision=stamp.session_revision,
)
```

It then force-disconnects any remaining room sockets before releasing the presence
lock. Broadcast failure cannot roll back the committed dissolution; socket cleanup
is still attempted.

`room_dissolved` remains a terminal event outside the frontend revision-ordering
domains. Room clients continue to navigate immediately to the lobby instead of
attempting a snapshot refresh that can no longer be authorized after member
deletion. The revision in its envelope records the committed transition and matches
the existing interactive dissolution events.

## Error Handling

- Candidate-scan failures propagate to the caller because no room has been changed.
- A pre-commit failure for one candidate rolls back that transaction, logs the room
  identifier, and continues with later candidates.
- Once `commit_revisioned()` succeeds, the room remains counted as dissolved even
  if event delivery fails.
- `disconnect_room()` is attempted after every successful dissolution so a failed
  broadcast does not leave stale sockets registered.
- Skipped candidates end their read transaction before the next room is processed,
  preventing one stale ORM snapshot from becoming the authority for later work.

## Test Strategy

Add focused tests to `backend/tests/unit/test_ws_cleanup_service.py` before changing
production code:

1. Automatic dissolution advances `session_revision` exactly once and emits a
   `room_dissolved` envelope with the committed revision.
2. Cleanup enters the same per-room presence lock used by reconnect paths and
   rechecks current socket presence before mutation.
3. A commit failure rolls back one candidate and allows a later candidate to
   dissolve.
4. A post-commit broadcast failure does not undo dissolution and still attempts
   room disconnection.
5. A two-session controlled interleaving proves HTTP join waits after cleanup's
   final member reload and revalidates the dissolved room after obtaining the lock.
6. Start-game waits for the same lock without holding it during opening generation,
   and unused keyed locks are garbage-collected once no holder or waiter remains.

Run the focused cleanup/revision tests first, then the complete backend suite. Since
the code change has no REST schema or frontend runtime change, OpenAPI and generated
TypeScript must remain unchanged. The existing full frontend, strict lint, and Vite
build gates are rerun before push because documentation and the complete 35-commit
batch are being promoted together.

## Documentation Synchronization

Commit the tested production fix before documentation so its short hash can become
the non-self-referential verified implementation baseline. Then update maintained
current-state documentation:

- `AGENTS.md`: advance the verified implementation baseline and record the abandoned
  room cleanup follow-up without changing the public-release evidence boundary.
- `README.md`: replace the stale `321b695` snapshot with the new verified
  implementation commit, record strict lint success, and retain the public-release
  evidence boundary.
- `doc/Technical_Architecture.md`: refresh the verified implementation commit,
  full-suite totals, transformed module count, lint status, and cleanup invariant.
- `doc/Update_Roadmap.md`: describe State Reliability Batch 3 as completed locally
  instead of future work.
- `docs/state-reliability-roadmap.md`: attach the cleanup follow-up and fresh local
  gate evidence to the new verified implementation commit.
- `docs/superpowers/specs/2026-07-13-state-revision-event-ordering-design.md`:
  clarify that persisted terminal dissolution carries the committed session
  revision while remaining outside frontend gap recovery.
- `docs/superpowers/plans/2026-07-16-eslint-zero-doc-baseline.md`: replace the two
  developer-specific Python paths with repository-relative discovery.

Public Stage 7.5/Stage 8 artifacts, public health/smoke, and PostgreSQL seed/reset
remain release requirements. They are not prerequisites for pushing corrected
source and documentation to `origin/main`.

## Non-Goals

- Multi-process or distributed WebSocket presence locking.
- Redis/advisory-lock infrastructure.
- Changing the terminal navigation behavior of `room_dissolved`.
- Reworking unrelated room lifecycle or cleanup services.
- Claiming public deployment or release readiness from local gates.
