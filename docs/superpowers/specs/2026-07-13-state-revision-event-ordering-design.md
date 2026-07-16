# State Revision and WebSocket Event Ordering Design

> Date: 2026-07-13
> Status: approved design, implementation plan ready
> Roadmap scope: State Reliability Batch 3

## 1. Objective

Make multiplayer room, exploration, and combat clients resilient to duplicate,
delayed, missing, and out-of-order WebSocket events.

The implementation must preserve these invariants:

1. Revision numbers are committed atomically with the state transition they
   describe.
2. WebSocket delivery happens only after the owning transaction commits.
3. Older events and older HTTP responses cannot overwrite newer client state.
4. A detected revision gap causes an authoritative HTTP refresh.
5. A failed WebSocket delivery does not change the result of a successful HTTP
   action.
6. A new combat does not reuse revision numbers from an earlier combat in the
   same session.

This batch adds ordering and recovery. It does not attempt to solve concurrent
JSON mutation conflicts, durable event replay, or multi-worker fan-out.

## 2. Chosen Architecture

Persist two independent monotonic counters on `Session`:

- `session_revision`: room, membership, speaking, exploration, and narrative
  collaboration transitions.
- `combat_revision`: combat initialization, actions, movement, reactions,
  turn changes, and combat completion.

Both counters live on `Session`, rather than putting `combat_revision` on
`CombatState`, because `CombatState` is created and deleted across encounters.
Keeping both counters on the session gives the whole game one stable revision
namespace per domain and prevents delayed events from an earlier encounter from
being accepted as current after a new encounter starts.

The columns are non-null integers with model and server defaults of zero. They
increase for real-time collaboration state transitions that can produce
state-bearing WebSocket events. They are event-stream revisions, not content
hashes and not replacements for database row versions.

Transitions that affect both domains, notably combat start and combat end,
advance both counters in the same transaction. A natural-language combat action
that produces both narrative/session state and combat state also advances both.

## 3. Alternatives Considered

### 3.1 Session revision plus `CombatState.revision`

This has intuitive model ownership, but each new `CombatState` would reset its
counter. Correctness would then require a `(combat_id, revision)` epoch pair in
every HTTP response, event, tracker, and test. That complexity is unnecessary
for the current session-centric architecture.

### 3.2 Process-local WebSocket sequence numbers

This is easy to add but cannot survive a process restart, cannot be rebuilt from
HTTP, and cannot work across future workers. It does not meet the reliability
invariants.

### 3.3 One global session counter

This is simpler, but high-frequency combat transitions would create irrelevant
room-stream gaps and force unnecessary room refreshes. Separate domains keep
recovery targeted while still allowing cross-domain transitions to advance both.

## 4. Backend Components

### 4.1 Revision model and migration

Add an Alembic revision after the current head that:

- adds `sessions.session_revision` as a non-null integer with default zero;
- adds `sessions.combat_revision` as a non-null integer with default zero;
- backfills existing rows to zero;
- keeps server defaults for future inserts; and
- removes both columns on downgrade.

Update the local compatibility schema path in `backend/database.py` so an older
SQLite development database can still start through the documented local
workflow. Alembic remains the production schema source of truth.

### 4.2 Explicit revision transaction boundary

Add `backend/services/state_revision_service.py` with a small public interface:

- `RevisionStamp`: immutable values for both current counters.
- `advance_revisions(db, session, *, session_changed, combat_changed)`: flushes
  pending business mutations, atomically executes database-side `revision + 1`
  updates with `RETURNING`, and synchronizes returned values into the ORM
  identity map without creating a second write.
- `commit_revisioned(...)`: calls `advance_revisions`, commits once, and returns
  the committed stamp.

The atomic update must not use read-modify-write Python arithmetic. Two
concurrent transactions must receive different increasing values.

The transaction owner selects the affected domains explicitly. Hidden
SQLAlchemy flush or commit listeners are out of scope because they make it hard
to explain why a revision changed and can advance a counter during unrelated
database work.

Each domain advances at most once per database transaction, even when the
transaction produces several event types. Existing `/game/action` completion
records, business state, and revision counters remain part of the same final
commit introduced in Batch 2. A second request to advance the same domain in one
transaction is coalesced through transaction-local state keyed by session and
returns the current coalesced stamp; it never executes another increment for
that session/domain pair. The marker supports more than one session in the same
database transaction without losing the earlier session's coalescing state.

### 4.3 Integration boundaries

Use the explicit revision boundary in the transaction owners for:

- state-changing room operations after creation;
- member join, leave, kick, claim, host transfer, online, and offline changes;
- speaking-turn and multiplayer group/readiness/focus changes;
- persisted DM-thinking start and cleanup;
- `/game/action`, exploration reaction, and multiplayer table transitions;
- combat creation and deletion;
- all combat commands that currently commit before broadcasting, including
  attacks, rolls, spells, movement, reactions, conditions, AI turns, and turn
  advancement.

Heartbeat timestamp refreshes, typing, ping/pong, reads, and prediction endpoints
do not advance either counter. Ordinary HTTP-only features that currently emit
no collaboration state event, such as shop and standalone character editing,
are not retrofitted in this batch. If such a feature later gains a state-bearing
WS event, its transaction must adopt the relevant revision domain first.

### 4.4 Commit and broadcast failure rules

- If business flush or revision advancement fails, roll back the whole
  transaction and emit no resulting state event.
- If commit fails, neither business state nor revision may persist.
- If commit succeeds and broadcasting fails, keep the successful HTTP result.
  The next delivered revision exposes the gap and drives HTTP recovery.
- Never advance a revision after commit merely to label an event.

## 5. HTTP Snapshot Contract

Expose revision values in the authoritative recovery responses:

- `RoomInfo.session_revision`
- `CombatStateResponse.combat_revision`
- `SessionDetail.session_revision`
- `SessionDetail.combat_revision`

Session detail carries both counters because it is the Adventure restoration
snapshot and can cross the exploration/combat boundary. Room and combat
snapshots carry only the domain they restore.

State-changing responses that already return one of those snapshot types inherit
the field automatically. Other action response shapes remain unchanged in this
batch; their pages establish or advance revision state through the authoritative
snapshot loaders and versioned WS events.

All additions are backward-compatible optional fields during rollout in Pydantic
and TypeScript contracts. Once a client observes a versioned snapshot, it no
longer permits an unversioned state event to replace that domain.

## 6. WebSocket Event Contract

Add these rollout-compatible optional common fields to typed WS events. Newly
constructed typed events always receive a non-empty event ID; revision fields
are present whenever the event describes a covered persisted transition:

- `event_id`: UUID generated once when the logical event is constructed and
  preserved across room fan-out and per-viewer projection.
- `session_revision`: revision for session-domain events.
- `combat_revision`: revision for combat-domain events.

The event ID distinguishes a duplicate delivery from multiple legitimate events
produced by one transaction. A single event sent to several viewers retains the
same event ID, including after room/combat visibility projection.

### 6.1 Session-domain events

State-bearing room/member lifecycle events, `dm_thinking_start`, `dm_responded`,
`dm_speak_turn`, `room_state_updated`, and `exploration_reaction_prompt` carry
`session_revision` when they result from persisted state.

Error/transport signals such as `error`, typing, and ping/pong do not require a
revision. Persisted terminal room dissolution carries its committed
`session_revision` for consistency and auditability, but `room_dissolved` remains
outside frontend gap recovery: the client applies terminal navigation immediately
because its former member snapshot is intentionally no longer readable.

### 6.2 Combat-domain events

`combat_update`, `turn_changed`, and `entity_moved` carry
`combat_revision`.

Combat broadcast helpers inject the committed revision centrally. Room snapshot
construction includes the committed session revision, and the room event model
copies it to the event envelope. Callers do not hand-assemble revision fields at
dozens of endpoints.

Several events produced from one transaction share the same revision but receive
different event IDs. For example, `dm_responded` and `room_state_updated` can
both describe one committed session transition.

No process-local ordering queue is introduced. Such a queue cannot guarantee
order across workers or restarts. Durable counters plus HTTP recovery are the
correct semantic boundary.

## 7. Frontend Ordering and Recovery

Keep `useWebSocket` responsible only for transport. Add a reusable pure revision
engine and a thin React dispatcher hook between the raw socket and page event
handlers.

The engine maintains independent session and combat domain state:

- highest accepted revision;
- a bounded set of processed event IDs;
- a bounded gap buffer;
- one in-flight refresh promise; and
- synchronization status.

The processed-ID set is capped at 256 entries per domain. The gap buffer is
capped at 32 events per domain; overflow retains the newest revision-bearing
events because the HTTP snapshot remains authoritative.

### 7.1 Event classification

For the applicable domain:

1. `revision < current`: discard as stale.
2. `revision == current` and `event_id` already processed: discard as duplicate.
3. `revision == current` with a new event ID: apply as another event from the
   same transaction.
4. `revision == current + 1`: advance and apply.
5. `revision > current + 1`: buffer, do not apply immediately, and start a
   single-flight HTTP refresh for that domain.

An unversioned event is accepted only before the domain has observed any
versioned HTTP snapshot or event. After a baseline exists, an unversioned state
event is ignored and schedules recovery rather than overwriting versioned state.

### 7.2 Snapshot classification

Every Room, Adventure, and Combat HTTP loader routes its result through the same
revision engine before changing page/store state:

- a snapshot below the current revision is stale and is ignored;
- an equal snapshot is accepted only when its local request token has not been
  superseded, and a newer snapshot is accepted;
- an accepted newer snapshot advances the domain baseline.

Each snapshot resource also uses a monotonically increasing local request token.
At equal revision, a response from an older request token cannot replace a
response from a newer request. This covers HTTP-only metadata changes that do
not advance the real-time event revision and closes the normal Axios response
race independently of server revision semantics.

This rule prevents a slow earlier Axios request from overwriting state delivered
by a later WS event or HTTP response.

### 7.3 Gap recovery

When a gap is detected:

1. Mark the domain as synchronizing and temporarily block multiplayer mutations
   that depend on it.
2. Fetch the corresponding authoritative HTTP snapshot.
3. Apply it only through snapshot classification.
4. Discard buffered events below the fetched revision.
5. Apply once any buffered event exactly at the fetched revision so UI-only
   effects, such as a combat log line or DM theatre transition, are retained.
6. If buffered events remain above the fetched revision, retry the HTTP refresh
   once.
7. If refresh fails or remains behind, expose a synchronization error and keep
   relevant mutations blocked until a later event, reconnect refresh, or manual
   retry succeeds.

Reconnect refreshes also pass through snapshot classification and never reset the
known revision downward.

The existing Room, Adventure, and Combat connection guards incorporate the new
domain synchronization status. The UI presents a concise syncing/error state
rather than allowing an action against known-stale state.

## 8. Testing Strategy

Implementation follows test-driven development.

### 8.1 Backend unit tests

- schema defaults and serialization for event ID and revision fields;
- one-domain and two-domain atomic increments;
- exactly one increment per selected domain per transition;
- business state and revision rollback together on injected commit failure;
- event ID preservation through broadcast projection;
- migration chain and local compatibility schema checks.

### 8.2 Backend integration tests

- room mutation response and event carry the same session revision;
- multiple room events from one commit share revision but have different IDs;
- combat action events advance combat revision monotonically;
- combat start/end advance both domains;
- a second encounter continues the session's combat counter rather than
  resetting it;
- delayed and deliberately reordered event payloads retain their committed
  revisions;
- WS delivery failure leaves committed business state and revision intact;
- final commit failure produces neither revision advancement nor a resulting
  state event;
- Batch 2 idempotent action replay does not advance revisions a second time.

### 8.3 Frontend unit and hook tests

- stale revision ignored;
- same event ID ignored;
- same revision with different event ID applied;
- next revision applied;
- gap starts exactly one HTTP refresh;
- stale HTTP response ignored;
- equal-revision response with an older local request token ignored;
- exact-revision buffered event replayed once after refresh;
- ahead-of-snapshot gap retries once, then enters sync error;
- legacy unversioned compatibility before, but not after, a baseline;
- fixed-capacity event ID and gap buffers;
- Room, Adventure, and Combat mutation guards block during failed recovery;
- duplicate combat events do not duplicate local logs;
- duplicate DM responses do not reopen the same theatre sequence.

### 8.4 Verification gates

After focused tests pass, run:

- the complete backend pytest suite;
- the complete frontend Vitest suite;
- Vite production build;
- OpenAPI generation and TypeScript diff check;
- Alembic/migration readiness checks;
- Stage 8 local matrix and WebSocket proxy/gate checks; and
- `git diff --check` plus relevant syntax compilation checks.

Public deployment evidence remains a separate release gate and is not implied by
local Batch 3 completion.

## 9. Rollout and Compatibility

1. Apply the schema migration before serving code that reads the new columns.
2. Deploy backend event/snapshot fields and frontend compatibility handling in
   the same release.
3. Optional fields allow old cached frontend assets to continue operating during
   a rolling restart.
4. A new frontend accepts unversioned state until it sees a versioned baseline,
   which supports a temporarily old backend worker.
5. After deployment, public deterministic multiplayer combat sync must be rerun
   as part of the existing Stage 8 evidence process.

## 10. Non-goals and Follow-up

This batch does not add:

- Redis Pub/Sub or cross-worker WS fan-out;
- a durable event log or missed-event replay endpoint;
- optimistic conflict resolution for JSON columns;
- offline mutation queues;
- idempotency-table retention changes; or
- unrelated frontend refactoring.

Batch 4 remains responsible for explicit JSON mutation helpers and persistence
boundaries. Batch 5 remains responsible for the broader reconnect and failure
matrix after revision ordering is available.

## 11. Completion Criteria

Batch 3 is complete only when:

1. both counters persist and remain monotonic across all covered transitions;
2. authoritative snapshots and state-bearing WS events expose the expected
   revisions;
3. frontend pages reject stale events and stale HTTP responses;
4. revision gaps trigger bounded HTTP recovery and block unsafe multiplayer
   mutations while unresolved;
5. duplicate/reordered/delayed tests pass;
6. full local verification gates pass; and
7. project documentation reflects the implemented behavior and evidence.
