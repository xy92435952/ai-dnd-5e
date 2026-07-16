# State Reliability Roadmap

> Started: 2026-07-13
> Scope: persisted game state, request idempotency, transaction boundaries, and WebSocket recovery.

This track starts after the current server smoke and Stage 8 deployment checks.
Its goal is to make every state-changing action safe to retry, safe to refresh,
and explainable after a worker or WebSocket failure.

## Reliability Invariants

1. A duplicate request must not advance story, spend a resource, or apply damage twice.
2. A database commit must happen before clients receive the resulting state event.
3. A slow or dead WebSocket must not block an HTTP action or other room members.
4. A reconnecting client must be able to rebuild current state from HTTP snapshots.
5. Nested SQLAlchemy JSON mutations must be explicitly reassigned and flagged.
6. A worker crash must produce either a replayable result or an explicit unknown-outcome response, never a silent duplicate mutation.

## Batch 1 — Idempotency And Direct WebSocket Safety

Status: implemented locally; full backend/frontend regression passed.

- Added a five-minute lease distinction for persisted `action_idempotency` pending records.
- Fresh duplicate requests still return `409 Action is already in progress`.
- Expired or malformed pending records return an explicit `409 unknown outcome` and are not automatically replayed. This avoids duplicating a mutation when a worker crashed after the business commit but before response caching.
- Replaced the unbounded request-path lock lookup with a reference-counted async context manager. Locks are removed after the owner and all waiters leave.
- Added the configured send timeout to `WSManager.send_to_user`; timed-out direct connections are closed and removed just like failed broadcast connections.
- Removed Node shebangs from `.mjs` modules imported by Vitest. Repository commands already invoke them through `node`, and the change restores Windows Vite 8/Rolldown test compatibility.

Verification on 2026-07-13:

- focused backend reliability suite: `30 passed`
- backend full suite: `1648 passed`
- frontend full suite: `179 files / 1138 tests passed`
- Vite production build: passed
- Stage 8 local matrix and deployment WebSocket proxy checks: passed

## Batch 2 — Atomic Action Completion

Status: implemented locally; related regression passed.

`/game/action` now writes the normalized `PlayerActionResponse` completion record in the same database transaction as the state mutation that produced it. The late `persist_completed_record` path remains only for responses whose pending database work has not already been committed, so it still owns the first and only business commit.

Implemented scope:

- Added a pre-commit completion hook to exploration, natural-language combat, input-guard refusal, multiplayer table-only, Stage 7.5, and Stage 8 deterministic branches.
- Normalized cached responses through `PlayerActionResponse` before persistence, including schema defaults and allowed extension fields.
- Deferred multiplayer group queue clearing and focus changes into the owning action transaction; standalone room APIs retain their default commit behavior.
- Moved DM-thinking cleanup and automatic speaker advancement into the same action transaction. WebSocket room/turn notifications remain post-commit.
- Added fault injection proving a failed final commit rolls back story state, logs, room queues, readiness, speaker advancement, and the completion record.
- Added unified failure cleanup for separately committed multiplayer DM-thinking snapshots, including deterministic final-commit failures and request cancellation.
- Full responses remain capped at 20 per session, but evicted completed keys become lightweight tombstones and unresolved records are never pruned; an old same-key retry returns `409` instead of executing again.
- Kept retryable LLM failures uncached and covered safe retry with the same key.

Verification on 2026-07-13:

- focused atomic-action and review-fix branches: `12 passed`
- related reliability, room, combat, Stage 7.5, and WS regression: `81 passed`
- backend full suite: `1655 passed`
- frontend full suite: `179 files / 1138 tests passed`
- Vite production build: passed (existing large `vendor-dice` chunk warning remains)
- OpenAPI TypeScript generation/diff: passed
- Stage 8 local matrix, deployment WebSocket proxy checks, and focused gate tests: passed (`3 files / 59 tests`)

Deferred design item:

- replace growing in-session tombstones with a dedicated idempotency table, unique `(session_id, user_id, key)` constraint, and explicit retention policy before multi-worker deployment

## Batch 3 — State Revision And Event Ordering

Status: implemented locally; complete local regression passed.

- `Session` owns independent monotonic `session_revision` and `combat_revision` counters. Covered business state and selected revisions advance in the same transaction, and combat revisions continue across encounters.
- Authoritative Room, Adventure session, and Combat HTTP snapshots expose the relevant committed revision.
- State-bearing WebSocket events carry a stable `event_id` plus the relevant committed revision; multi-event transactions share a revision while logical events retain distinct IDs.
- Room, Adventure, and Combat clients reject stale/duplicate events and stale HTTP responses. A revision gap single-flights an authoritative HTTP refresh, replays matching buffered UI effects once, and blocks unsafe multiplayer mutations while recovery is unresolved.
- A post-commit WebSocket delivery failure does not roll back a successful HTTP mutation. The next delivered revision exposes the gap and the client recovers from HTTP.
- Online heartbeats update member presence and its session revision without rewriting the full `Session.game_state` JSON. A deterministic concurrency regression proves a heartbeat holding an old snapshot cannot erase state committed by a concurrent action; a preserved offline timestamp is ignored while `last_seen_at` is fresh and is replaced on the next offline transition.
- Automatic abandoned waiting-room cleanup performs its final online/member recheck under the per-room presence lock, commits dissolution with one session revision, stamps the terminal event, and isolates failures per room.
- HTTP join/rejoin and the final start-game commit share that lock and re-read authoritative state after acquiring it; opening generation remains outside the lock, while unused per-room locks are released through a weak-reference registry.

Verification refreshed on 2026-07-16 at implementation baseline `c8b2c86`. The focused Batch 3 counts remain the scoped ordering/recovery evidence; the full-suite, lint, build, and contract results were rerun on the refreshed baseline:

- focused backend Batch 3 suite: `374 passed`
- focused frontend ordering/page suite: `10 files / 235 tests passed`
- abandoned cleanup/revision unit files: `28 passed`
- multiplayer WebSocket/flow integration files: `119 passed`
- backend full suite: `1713 passed`
- frontend full suite: `184 files / 1249 tests passed`
- strict frontend lint: `npm run lint -- --max-warnings 0` passed with zero errors and zero warnings
- Vite production build: passed, `292 modules transformed`; the existing `vendor-dice` chunk warning remains (`4,337.17 kB` exceeds the `3,000 kB` warning threshold)
- OpenAPI/TypeScript regeneration: synchronized with zero generated diff; the existing snapshot fields remain `CombatStateResponse.combat_revision`, `RoomInfo.session_revision`, and both revisions on `SessionDetail`
- Alembic heads: exactly one head, `20260713_0005_state_revisions`; this is not real-data migration or PostgreSQL seed/reset evidence
- Stage 8 local gate: `ok=true`, `matrix_ok=true`, and `deployment_ws_proxy_ok=true` for all six local suites and all three proxy files
- syntax and whitespace checks: passed

Release boundary: this Stage 8 invocation did not require a Stage 7.5 artifact or load a suite evidence manifest (`stage7_5_evidence_ok` and `suite_evidence_ok` were both `null`). It therefore proves local matrix/proxy integrity only, not public deployment or release eligibility. Release still requires current-commit Stage 7.5/Stage 8 public evidence, public health/smoke, and PostgreSQL seed/reset.

## Batch 4 — JSON State Mutation Boundary

- introduce small mutation helpers for `Session.game_state`, `campaign_state`, and `CombatState.turn_states`
- preserve the explicit copy/reassign/`flag_modified` contract
- migrate high-write services first rather than performing a repository-wide mechanical rewrite
- add persistence-after-refresh tests for each migrated service

## Batch 5 — Reconnect And Failure Matrix

- HTTP commit succeeds while WebSocket delivery fails
- client disconnects during DM thinking and reconnects after completion
- duplicate browser submit and delayed retry
- backend worker restart with fresh and expired pending records
- stale combat turn token after reconnect
- room state and combat state refresh after missed events
