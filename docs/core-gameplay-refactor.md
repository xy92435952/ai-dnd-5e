# Core gameplay refactor — local implementation and acceptance

Target: one D&D 5e 2014 game core for solo, mixed human/AI parties, and multiplayer.
Keep the current stack, combat rules, sessions, revision protocol, and UI components.
Baseline: 563c1a7 plus the October 8 local P1 fixes, preserved outside the repository in
`work/core-refactor-baseline.zip`. Do not overwrite those earlier changes.

## Work sequence and acceptance

1. **Rules and domain boundaries**: versioned rules profile, explicit supported house rules,
   world clock/facts, character controller model, compatibility for existing saves.
2. **Authoritative adjudication**: persisted check identity and lifecycle, server dice,
   ownership, repeat-safe resolution, server-authored continuation, restore and multiplayer
   turn behavior. No dependent effects before resolution. Keep existing combat/reaction
   mechanics and connect their state to action blocking rather than duplicating them.
3. **World and resources**: time advancement, legal rests with per-character Hit Dice,
   event consequences, world-object updates and relevant campaign facts; milestone-based
   progression authorization. Shared time decisions must respect multiplayer membership.
4. **Controllers and player flows**: common human/AI controller contract and explicit
   authorized takeover; frontend action/check/rest/rules interfaces and reliable recovery.
5. **Playable acceptance**: a small structured adventure with social/stealth/combat routes;
   deterministic solo and mixed/multiplayer integration, targeted backend/frontend tests,
   lint/build and OpenAPI consistency, then appropriate broader regression checks.
6. **Frontend game-design assessment (user follow-up, 2026-10-08)**: after the core
   refactor and playable acceptance, evaluate actual solo and multiplayer play for
   situation awareness, meaningful choices, readable consequences, pacing, onboarding,
   tactical information and party coordination. Deliver evidence-based findings,
   prioritized improvements and key interface sketches under `outputs/`. This is an
   assessment deliverable; implementing every proposed redesign is not implied.

Each batch must record its changes, checks, unresolved limitations, and next work here.
Do not equate helper availability or mocked-model tests with verified live gameplay.
No microservices, full event sourcing, technology-stack replacement, or automatic rewrite
of old module contents is required. Unknown save/rules versions must fail explicitly.

## Status

- Goal started 2026-10-08; bounded implementation and local acceptance completed on 2026-10-09. Historical batch notes retain their then-pending status; the final acceptance section supersedes them.
- Final reports: workspace `outputs/core-refactor-report.html` and `outputs/frontend-game-design-report.html`, with verification JSON/archive and screenshot evidence. Local acceptance does not certify public release or full 2014 rule coverage.
- Existing P1 changes are uncommitted and preserved in the baseline archive (also
  includes this initial plan). No commit or push has been made.

### Batch 1 — domain foundation (2026-10-08)

Implemented:
- `schemas/gameplay.py` and `services/gameplay_domain.py`: versioned 2014 rules,
  opt-in ability-check critical-outcome house rule, world clock/entities/facts with
  visibility, human/AI controller contract. Unknown rules/schema versions fail explicitly.
- New solo saves and multiplayer rooms persist the same profile; room start records
  controllers. Legacy reads project defaults without rewriting old saves. DM snapshots
  include the profile, world state, and character controller.
- Public state projection strips DM-only facts and other characters' private facts.
- Pending checks cannot commit any state/campaign effects (including new unknown effect
  fields); the StateApplicator enforces the boundary as well as the graph validator.
- Campaign context favors recent decisions and relevant NPCs, includes promises, facts,
  next steps, concluded quest consequences and false-valued flags. Prompt defaults now
  follow 2014 natural 1/20 ability-check behavior.
- OpenAPI and generated frontend API types updated.

Validation:
- Targeted unit set: 54 passed (`work/core-refactor-foundation-tests.log`).
- Foundation + existing game/multiplayer integration: 68 passed, 1 initially failed
  because the new test used `/rooms/create` instead of `/game/rooms/create`; corrected
  test passed on its targeted rerun. Total covered passing cases: 69.
- Existing integration actions use deterministic model stubs; no live gameplay claim.

Still incomplete (next batches):
- The skill-check endpoint STILL trusts submitted dice/DC and has no authoritative
  check lifecycle. The critical-outcome helper is integrated there, but this does not
  fix that endpoint's trust boundary.
- World data models exist; time advancement, event execution, legal rest/Hit Dice
  choices, milestone progression and structured module import are not implemented yet.
- Controllers are persisted/projected but existing authorization/takeover logic has
  not yet been migrated. No controller-transfer interface or consent flow exists.
- Frontend rules/settings, server dice display, continuation/recovery and final broad
  regression/acceptance adventure remain pending.

### Batch 2 — authoritative exploration checks (2026-10-08)

Implemented and verified:
- Persisted pending/resolved/completed check records with actor ownership, server-issued
  IDs, server RNG, replay-safe resource spending, and server-authored continuation.
  Legacy checks can migrate only from an existing saved DM proposal. Submitted dice,
  mismatched DC/skill, forged system continuations and conflicting actions fail closed.
- Stored dialogue choices declare checks through `/action`; multiplayer keeps the
  speaker until the result is narrated. Failed model calls preserve the committed roll.
- Frontend displays the server result, resumes resolved checks, keeps pending state on
  network failure, and honors ordinary 2014 natural 1/20 outcomes. Skill aliases now
  preserve proficiency; previews support 0/100 percent and explicit critical house rules.
- Internal adjudication and action-idempotency caches are excluded from public state;
  private check results are not exposed to other players by logs or session reloads.
- Same-session action/check writes share a process-local lock. This is a single-worker
  boundary, not a distributed concurrency guarantee.

Validation:
- Backend check/game/full-flow/multiplayer/happy-path/idempotency/visibility set: 139
  passed (`work/core-checks-regression.log`). Earlier direct new-check suite: 12 passed.
- Frontend check hook/choices/dice/preview/adventure set: 50 passed
  (`work/core-checks-frontend-final.log`); rules-profile prop wiring is now explicit.
- Older tests now declare a saved check and control server RNG rather than submit dice.

Still incomplete:
- Combat dice, offline AI takeover checks, and other mutation endpoints still need to
  share the authoritative flow and controller contract. Do not claim full-core trust.
- Time/rest/world effects/milestones, UI for those flows, profile selection, final broad
  regression and acceptance adventure remain in later batches. API types need refresh.

### Batch 3 — world time and rest agreement (2026-10-08, still in progress)

Implemented:
- Shared monotonic minute clock; `StateApplicator` validates `world_changes` and
  `time_cost_minutes` before writing effects. Facts retain action provenance and the
  completion minute. Pending check declarations cannot apply these effects.
- New modules may supply an explicit `gameplay_world` (typed entities, facts, timeline
  events); old prose modules continue with defaults. Solo creation and room start import
  the same data. Future event schedules/effects never appear in public state.
- World events fire once as time passes; an explicitly authored rest-disrupting event
  stops the clock at its occurrence, persists its facts and grants no rest benefits.
- Rest requests share the action/check lock. Combat, checks and reactions prevent rest.
  Long rests take 480 minutes, require positive starting HP per beneficiary, and enforce
  the 1440-minute interval. Short rests take 60 minutes and consume only selected Hit Dice.
  Healing can be zero with a negative CON modifier; full/dead characters do not spend dice.
- Multiplayer requires agreement from every party controller. Each selects only their
  own character's dice; pending agreement blocks new actions and is cancellable. Rest
  IDs return cached outcomes on retry. Shared time/benefits commit together with revisions.
- Frontend rest choices, pending-party banner, retry IDs and `gameplay_updated` WS
  invalidation are wired. Existing long/short-rest class resource routines are reused.

Validation:
- Initial world/rest/check/foundation suite: 27 passed (`work/core-world-rests.log`).
- Rest/full-flow/happy-path/WS/StateApplicator regression: 98 passed; one WS event list
  assertion exposed an omitted test registration. Registered the new event and reran the
  full WS/domain/world-rest subset: 53 passed (`work/core-world-rests-final.log`).
- Frontend rest/actions/WS/revision/adventure subset: 95 passed; after adding explicit
  controller-owned dice UI coverage, rest/adventure/dialogue/check-preview/actions: 53
  passed (`work/core-rest-frontend-final.log`). These counts overlap; do not sum them.
- ESLint and production build passed. Existing large dice-bundle warning remains.
  OpenAPI export and generated frontend types refreshed.
- Official 2014 rest reference: https://www.dndbeyond.com/sources/dnd/basic-rules-2014/adventuring#Resting

Next required work (goal remains active):
1. Finish rest semantics: allow deciding to spend another Hit Die after seeing a roll
   without charging another hour or resetting class resources; expire timed conditions
   against elapsed time rather than blanket-clearing poison/stun/etc. Long-rest food/water,
   sleep and explicit interruptions need a coherent modeled boundary. Current legacy
   resource/condition restoration must not be presented as full 2014 compliance yet.
2. Milestone/earned progression authorization (current level-up endpoint is still free).
   Preserve creation/editor workflows explicitly rather than silently enabling in-game XP.
3. Controller integration across room claim/leave/rejoin, solo AI companions, mixed parties,
   character writes and offline takeover. A persisted controller can currently go stale;
   takeover checks/reactions are not yet fully integrated with authoritative resolution.
4. Combat client dice/trusted action pipeline and other mutation races remain unconverted.
   Pending-rest guards must cover takeover/alternate mutation paths too. Current lock is
   process-local and only actions, exploration checks and rests acquire it.
5. Explicit profile UI, structured acceptance module and deterministic solo/mixed/multi
   recovery scenarios; then full regression, live/UI checks and final report under outputs/.
   No live LLM calls, no commit/push/deployment in these refactor batches.

### Batch 4 — sequential Hit Dice and earned progression (2026-10-08)

Implemented:
- A completed short rest opens a persisted Hit Dice window. A controller can spend one
  die, see the result, then decide on another. Retry IDs prevent double spending. This
  consumes no extra time and does not repeat class-resource restoration. New actions,
  advancing time, combat initialization, new rest proposals and level-up close the window.
  Frontend reopens the rest panel and displays only controllable characters' die buttons.
- `character_rest_service` centralizes Hit Dice healing and elapsed condition time.
  Existing condition duration values are rounds (model comment and combat duration
  service agree); elapsed minutes reduce them by ten rounds each. No duration means the
  condition persists. Long rest no longer blanket-removes poison/charm/stun/etc.
- Persistent rest conditions model rest permission, sleeping, food and water. No sleep
  prevents long-rest benefits; reducing exhaustion requires food AND water. World events
  that remove the required rest conditions interrupt the rest. Defaults assume these
  ordinary provisions are available; inventory-level ration consumption is not modeled.
  Long-rest concentration ends through the existing cross-character cleanup service.
- Authored `gameplay_milestones` have typed fact/entity-state/quest-status/world-flag
  conditions and target levels. Committed action/rest outcomes evaluate them once for
  the whole roster. Pending checks cannot earn their proposed rewards. Future criteria
  and cached level-up responses are excluded from public snapshots.
- Bound-character level-up requires an earned cap, current-level precondition and retry
  ID, shares the session lock, rejects combat/pending resolutions, and commits advancement
  with its cached result/revision/log. Added Hit Dice preserve prior expenditure. Level-up
  does not revive a character at 0 HP. Existing leveling rules and class choices remain.
- Unbound character creation remains adjustable. The character sheet shows creation vs
  earned advancement and disables unearned upgrade. It retries with the same request ID.
- Existing saves may explicitly import milestones already authored in their module;
  only the owner/room host can do this, current levels remain, and repeated import is a
  no-op. A visible character-sheet button appears when import is available. A legacy
  module with no milestones cannot grant in-game levels until its author defines them.

Validation:
- Rest/details/full-flow/happy-path/check integration: 66 passed
  (`work/core-rest-details.log`); corresponding UI subset: 40 passed.
- Earned progression + existing progression endpoints: 39 passed
  (`work/core-progression.log`). Legacy import was added afterward.
- Final progression/import/rest/foundation/StateApplicator/context/condition subset:
  35 passed (`work/core-progression-final.log`). An earlier invocation named a nonexistent
  test file and ran no tests; the corrected invocation is the evidence.
- Final character-sheet/retry/rest/actions/preview subset: 37 passed
  (`work/core-progression-ui-final2.log`). Production build passed; large dice bundle
  warning persists. OpenAPI and generated API types refreshed.
- Counts overlap. The complete repository test suite has NOT been rerun since P1.

### Batch 5 — Controller handoff and authorization (2026-10-08, local work)

- Added a character-control service. Current human/AI control is separate from the
  historical owner and the character's identity, resources and membership seat.
  Room claim/leave/kick/fill-AI/host transfer stage this state in their existing
  revisioned transaction. These mutations share the gameplay session lock with
  actions/checks/rests. Retrying the same claim does not invalidate rest consent.
- AI authority uses the existing presence-based driver selection; an absent previous
  owner is no longer required to confirm rests or spend Hit Dice. An actual control
  change cancels the old rest proposal, without time/resource benefits, and requires
  fresh consent. Existing cancelled IDs return their cancelled receipt.
- Unfinished authoritative checks and exploration-reaction prompts follow the
  character's current operator. Committed dice are retained. Continuation explicitly
  loads the original acting character rather than the operator's own membership sheet.
  Actor-scoped private checks are projected on reads without persisting presence changes.
  New controller tests cover transfer, private projection, retry and original-actor context.
- Character-sheet writes and combat actions use current control. Unclaimed legacy
  player sheets require a claim before either writing or acting. The prior access test
  permitted host exhaustion edits while the combat test rejected acting; the former
  now asserts rejection until explicit claim. Historical ownership alone grants no
  mutation rights after AI delegation.
- Party identity and AI-companion selection are separate. A manual companion stays
  in the party but is excluded from automatic companion reactions. Rogue adjacency
  context now includes the full party. Multiplayer session snapshots include all
  other party characters and server-provided controlled_character_ids for rest UI.
- Initiative snapshots, AI-turn authorization and DM character snapshots project the
  controller. Membership changes update persisted initiative and combat revision;
  room/control WS changes refresh the combat client. Room snapshots expose the AI
  driver. Added a control-switch API (human/AI assist/automatic); multiplayer users
  can change only their claimed seat. **Its UI and complete exploration automation
  are not delivered yet.**
- OpenAPI/types regenerated (87 paths). Frontend controller-related subset: 95 passed;
  lint and build passed. Existing large dice-bundle warning remains.
- Final check/rest/controller subset after the last retry/no-op fixes: 34 passed
  (`work/core-controllers-final-checks.log`). Broader room/access/combat/roster/context/
  reaction regression: 293 passed (`work/core-controllers-final.log`), before the final
  no-op-claim test was added; the 34-test rerun covers that addition and the continuation
  refresh fix. Counts overlap. Full repository suites are still outstanding.
  Earlier failures were corrected; intermediate logs are not final passing evidence.

### Batch 6 — Playable exploration control and recoverable AI (2026-10-08)

- Adventure now offers an acting-character selector, human/AI control buttons, and
  a one-action AI assist button. Multiplayer users can switch only their own seat;
  the existing offline-speaker button uses the same AI workflow. Session refresh
  follows every handoff. Pending checks remain actionable by their current operator
  even when that operator is not the current speaker seat.
- PlayerActionRequest.character_id selects the acting sheet. It participates in
  idempotency fingerprints, is checked against controller and party membership, and
  is saved as last_actor_character_id. Stored DM choices stay bound to their actor.
  Continuation always uses the original check actor; the UI does not override it.
  Optional check-resource availability uses the check character's sheet.
- The AI takeover service shares the session mutation lock and supports explicit
  solo AI characters, delegated multiplayer characters and offline human seats.
  An online human cannot be commandeered. Delegation retains identity and ownership;
  reconnecting players can explicitly take back their own character with the UI.
- Takeover request IDs persist declaration/continuation state and completion receipts.
  The bounded flow generates one intent, resolves an issued check on the server,
  narrates its saved outcome and handles an eligible AI reaction. Model failure after
  the roll retains it for the same request's retry. Online human reactions wait for
  their own decision; resolving one completes the waiting takeover receipt.
  Speaker rotation follows the character's seat; check authorization follows the
  current operator. Model-thinking broadcasts are retained for multiplayer clients.
- Exploration reactions now have unique occurrence IDs and bounded result receipts.
  The frontend submits prompt_id; concurrent retries return the same outcome and do
  not respend spell slots or damage the target again. Changing a completed decision
  fails. Replaying an old ID cannot answer a newer prompt. Legacy requests without
  IDs may answer the current prompt but cannot recover a completed response.
- AI Feather Fall prompt creation uses the actual operator. In exploration, an LLM
  feather_fall_caster_id hint cannot itself spend a reaction; the controller resolves
  the saved prompt. The older combat-specific trap path remains for the combat audit.
- Legacy saved check proposals are adopted before a character handoff and keep their
  server DC. Unknown old multiplayer visibility defaults to private actor scope.
  Human-controlled room sheets cannot be claimed by another member merely because
  their membership link is absent.

Validation (overlapping counts):
- Extended check/controller/reaction/trap + multiplayer flow + combat rules subset:
  139 passed (`work/core-handoff-regression.log`).
- After adding the online-human reaction scenario and final legacy/privacy fixes:
  46 passed (`work/core-handoff-final.log`).
- Adventure page, action/check hooks and response UI: 47 passed
  (`work/core-handoff-ui-final2.log`), including selecting a second solo hero.
- Production build passed; existing dice-bundle size warning remains. OpenAPI/types
  refreshed (87 paths). Final lint passed (`work/core-handoff-lint-final2.log`).
- Final claim/write-boundary/offline-takeover recheck after thinking-broadcast and
  ownership fixes: 18 passed, 88 deselected (`work/core-handoff-multiplayer-final.log`).
- No live model calls or deployment. Full repository suites remain outstanding.

### Batch 7 — Playable combat control and private recovery (2026-10-08)

- Combat selects an authorized pending reactor first, otherwise the current controlled
  initiative actor. It loads that sheet's class, spells, resources and skill bar and
  clears fields missing from the next sheet. An explicit empty controlled-ID list
  grants no actions. Multiplayer member identity no longer overrides this selection.
  Realtime initiative/reaction changes refresh the paired resource snapshot.
- The combat page now exposes the same human/AI handoff buttons as Adventure. Solo
  users may switch party sheets; multiplayer users see only their own seat's toggle.
  This provides an in-combat recovery path after reconnect. The pending reactor can
  change control without rerolling the attack that generated its prompt.
- All combat HTTP mutations acquire the shared gameplay session lock before loading
  dependencies/ORM state, through CombatMutationRoute. Existing initiative locks are
  nested inside it. Internal combat services do not re-enter the lock when invoked
  by an already-locked game action. Read queries and prediction remain unlocked.
  This covers control-versus-combat races in the current single-worker deployment;
  it does NOT add distributed coordination or completed-request receipts.
- Single-player attacks now enforce initiative too. Text combat actions and class
  features select the current character. Divine Smite accepts a character ID and the
  UI submits its acting Paladin, while still requiring that sheet's saved hit window.
  Ending a turn derives control from the controller rather than a stale initiative
  flag; delaying AI turns requires the actual AI driver.
- HTTP and WebSocket private turn-state/event projections use all currently controlled
  party sheets. Ready actions, pending reactions, enemy-inspection knowledge and
  character-scoped world facts follow the current controller. Other players' knowledge
  remains hidden. The legacy single-viewer knowledge field is retained when applicable.
  An unclaimed human sheet must be claimed before its inventory can be modified.
- Damage-reaction scanning now includes controlled companions whose historical
  is_player flag is false. Bardic save prompts use the current operator rather than
  old ownership. Monster/AI drivers use the server-reported driver in the client,
  and turn labels reflect explicit AI delegation.

Validation (overlapping counts):
- Initial controller/domain/visibility regression: 53 passed
  (`work/core-combat-control-second.log`).
- Frontend snapshot/runtime/loader/special-action/derived helpers: 103 passed
  (`work/core-combat-control-ui-second.log`). Additional flow/page-action/runtime
  checks: 88 passed (`work/core-combat-control-ui-paths.log`).
- Combat and Adventure page interactions, including combat handoff: 44 passed
  (`work/core-combat-control-page.log`).
- New backend combat-controller paths and lock contention: 8 passed
  (`work/core-combat-control-lock.log`). Covers second-hero actions, features, Smite,
  turn completion, damage reaction/refresh, private knowledge and controller transfer.
- Final combat endpoint/write-auth/realtime/WS-schema/controller regression: 289 passed
  (`work/core-combat-controllers-final.log`), after the shared mutation route was added.
- Final skill-bar/current-driver/turn-label and Combat/Adventure UI set: 89 passed
  (`work/core-combat-controllers-ui-final.log`). Final lint and production build passed
  (`work/core-combat-controllers-lint-final.log`, `work/core-combat-controllers-build-final.log`);
  the pre-existing large dice bundle warning remains. OpenAPI/types refreshed (87 paths),
  compileall and git diff --check passed.
- Earlier failures were corrected; intermediate failing logs are not passing evidence.
  This is targeted regression, not the final full repository or live-play acceptance.

### Batch 8 — authoritative weapon attacks and recovery (2026-10-08)

Implemented:
- `/attack-roll` now requires a request ID, combat ID and expected turn token. All
  attack, advantage/disadvantage, Lucky and Bardic dice come from the server. The
  legacy dice fields explicitly reject non-null values. `/damage-roll` takes only
  the saved attack identity; client damage values are rejected too.
- Attack and damage receipts are persisted in the same transaction as costs, HP,
  turn state, logs and revisions. Repeated requests return the committed response;
  changed intent with the same ID fails. Damage receipts survive combat cleanup.
  Receipt reads recheck the current operator. Public snapshots omit these records.
  Keep 64 complete responses and compact spent-identity tombstones thereafter.
- A hit cannot be overwritten or skipped by another combat mutation or narrative
  action. Unsuccessful attacks leave no pending damage. Finishing an already-landed
  hit remains possible after controller handoff or later attacker incapacitation.
  The shared lock continues to cover the HTTP boundary before DB state is loaded.
- Damage now rolls the weapon's saved number and size of dice (including 2d6 weapons),
  with all base weapon dice rolled again on critical hits and the modifier added once.
  Actual advantage/disadvantage dice retain their original order. The automatic Lucky
  choice selects the best available d20 and records the extra roll, including repeats.
- Frontend submits intent, displays server dice, preserves uncertain requests in
  session storage by session/actor/combat, and suppresses duplicate clicks. Reload
  offers “继续结算攻击”; a new controller can finish a saved hit. Receipts do not overwrite
  a newer local snapshot. Authoritative refresh restores resources and Smite windows.
  AI scheduling and normal controls wait while a hit needs completion.
- Existing HTTP scenario tests now choose server RNG in a dedicated fixture instead
  of sending dice. Updated miss/confirmation expectations preserve rules assertions.
  Combat narrator's bound LLM import is explicitly mocked during tests, closing a
  collection-order gap in the previous test isolation.

Validation (overlapping suites, not additive unique test counts):
- Combat/rules/access/realtime/single-player/four-player/seed/controller/helper suite:
  300 passed (`work/core-attack-compat-final.log`).
- Authoritative attack integration plus dice/prepare/damage unit regressions: 153
  passed (`work/core-attack-rules-final.log`), including the final Lucky dice metadata.
- Authentication and WebSocket schema regression: 64 passed
  (`work/core-attack-auth-final.log`).
- Attack flow, controller runtime, loader, snapshots and Combat page: 92 passed
  (`work/core-attack-ui-final.log`). Covers lost responses, remount, actor changes,
  repeated clicks, takeover, pending-hit recovery and saved Smite prompts.
- Frontend lint/build passed; the existing large dice bundle warning remains.
  OpenAPI/types refreshed (87 paths); compileall and git diff --check passed.
- Intermediate compatibility failures were fixed; early logs are not passing evidence.
  These tests use model stubs and do not establish live-model or full-game acceptance.

Rules references checked for this batch:
- [2014 Basic Rules: critical hits](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat#CriticalHits).
- [Sage Advice Compendium for the 2014 rules, Lucky](https://media.wizards.com/2019/dnd/downloads/SA-Compendium.pdf).
  Current UI selects optional resources before submission and uses automatic best-die
  choice. It does not yet implement every tabletop after-roll decision window.

Next required work, in priority order:
1. Extend authoritative RNG, actor/combat/turn context and repeat-safe receipts to
   spells, Smite, saving throws, reactions, inspections and remaining direct actions.
   Schemas for these paths still accept client dice (and inspection DC); their pending
   states and retry behavior need the same audit. Do not claim the whole combat API
   is authoritative based on the two-step weapon path.
   Audit alternative character/inventory writes, end-of-turn saves and the older
   combat trap/Feather Fall hint path. Weapon modifier/finesse/offhand and optional
   resource decision timing also need review against the declared supported rules.
2. Rules/profile UI, structured module parsing/import for the new fields, and the small
   acceptance adventure. Confirm authored world/milestones survive the user-facing
   module workflow, not only seeded DB fixtures. Test complete solo, mixed and
   multiplayer scenes including failure consequences and reconnect.
3. Final full repository regressions/required gates, live/UI evidence, and deliverable
   report. Current changes and tests do not prove complete gameplay acceptance.
   No commit, push or deployment has been made. Live-model acceptance is still pending.

### Batch 9 — authoritative spell commands and recovery (2026-10-08)

Implemented:
- `/spell-roll` now requires request ID, combat ID and turn token. Server RNG resolves
  spell attacks; `/spell-confirm` resolves damage/healing and optional Bardic dice.
  HTTP requests with explicit client dice are rejected. Internal deterministic test
  seams remain separate from the public request boundary.
- Preparation and confirmation each persist a receipt in the business transaction.
  The old `/spell` endpoint delegates to the same two steps. Repeated requests return
  their original outcomes, including after a winning spell removes CombatState.
  Mismatched retry payloads fail without spending resources again. Replays still
  require the current controller of the saved actor.
- Pending spells carry their combat/turn context and block new combat mutations,
  end-turn/AI advancement and narrative actions. Already prepared spells can finish
  if the caster becomes incapacitated; new actions still fail the action gate.
- Multiplayer Bardic save decisions bind to a pending spell ID and the target actor.
  Their optional die comes from the server; the matching decision is the permitted
  reaction while the spell waits. Its final transaction upgrades the caster's waiting
  receipt so reconnect/retry retrieves the completed result. Private prompts remain
  scoped to the reactor. The same context check applies when answering the prompt.
- Spell UI stores intent before submission and pending ID before confirmation, blocks
  duplicate clicks, restores pending casts from snapshots and reloads paired combat/
  character state. Added a continuation/progress button, pending-aware action guards,
  actor selection and AI scheduling. Server dice, including Wild Magic, are displayed
  without client rerolls. Bardic choices and declines submit the pending spell ID;
  caster spell slots are no longer applied to the reactor's sheet.
- Migrated existing spell scenario tests from HTTP dice overrides to deterministic
  server RNG. Added eight HTTP command tests and twelve frontend flow tests, covering
  concurrent retry, lost acknowledgements, remount, pending recovery, waiting, forged
  dice, changed intent, winning cleanup, AoE targeting and authoritative display.
  Full frontend testing also found one leftover exploration Bardic test from the old
  client-dice contract; it now verifies server-issued check intent and single spending.

Validation:
- Backend attack/spell commands, combat endpoints/rules, access boundaries, realtime
  WebSockets and write authorization: **321 passed**, `work/core-spell-backend-final.log`.
- The final added spell-save combat/turn guard: **2 passed**,
  `work/core-spell-reaction-context-final.log` (overlaps the larger suite).
- Frontend spell/flow/reaction/runtime/loader/snapshot/page components: **120 passed**,
  `work/core-spell-ui-regression.log` (before the final snapshot-refresh placement tweak).
- Final full frontend regression: **1,273 passed across 184 files**,
  `work/core-spell-frontend-all-final.log`, including the final snapshot-refresh change
  and the corrected exploration Bardic contract test.
- OpenAPI exported (87 paths), TypeScript API declarations regenerated, lint and build
  passed. Build retains the known approximately 4.3 MB dice vendor chunk warning.
  Logs: `work/core-spell-types.log`, `core-spell-lint-final.log`, `core-spell-build-final.log`.
- Tests use mocked narration/model responses; these are not live-provider acceptance.

Still required before the goal is complete:
1. Finish remaining command/RNG boundaries: Smite, death/end-turn saves, other reactions,
   inspections, direct actions and alternative character/inventory writes. Audit shared
   pending-state ordering and finish all resource-choice windows. The inherited Bardic
   spell-save dispatcher currently waits for one eligible other-controller target;
   multiple eligible targets and after-roll choice timing still need a complete policy.
   Spell access/preparation eligibility, authoritative AoE targeting and weapon-specific
   critical/ability modifiers also need review against the declared 2014 scope.
2. Rules/profile UI, module import/parsing into the world/time/milestone structures and
   the acceptance adventure, including solo, mixed and multiplayer reconnection.
3. Final backend/repository gates, live/UI acceptance and a user-facing report. No commit,
   push or deployment has been made. The goal remains active.

### Batch 10 — shared death-save lifecycle (2026-10-08)

Implemented:
- Added `combat_death_save_service`: human HTTP commands and AI companion turns use
  the same server-generated death save. Commands bind combat, actor and current turn,
  reject supplied dice and revalidate current ownership when reading a receipt. The
  receipt key is the actor turn; a different client request ID cannot roll again.
- Capture starting HP and life state on combat creation and both turn-advance paths.
  Characters knocked out during their turn, or stable at the start and damaged later,
  wait until next turn. End-turn cannot bypass a due save. Legacy combats without a
  start snapshot use current life state for their first resumed turn.
- Preserve natural 1/20 outcomes; stabilization resets success/failure counters.
  Optional Bardic dice are validated/generated on the server and spent once with the
  save. Failed resource validation leaves no spent save or receipt.
- AI-controlled dying characters resolve the save before normal actions. Natural 20
  rebuilds their actor context at 1 HP and allows a normal turn. The save commits before
  model action generation, so later AI errors cannot reroll it. AI currently conserves
  optional Bardic resources unless an explicit command uses one.
- Frontend persists original resource choices across lost responses/remounts, displays
  server results, blocks duplicate in-flight clicks and refreshes paired snapshots.
  The death panel disables extra saves and handles mid-turn knockouts.
- Existing tests now advance actual turns between successive saves. Added 12 HTTP
  cases for retry, next turn, natural rolls, stabilization, stale/out-of-turn requests,
  forged dice, Bardic resources, mid-turn damage, AI saves and AI natural-20 actions.

Validation:
- Combat endpoints/rules/controllers/realtime and solo, multiplayer, seeded smoke paths:
  **277 passed**, `work/core-death-backend-regression.log`.
- Final death-save refinements: **20 passed**, `work/core-death-final.log`, overlapping
  the broader suite; includes final Bardic validation and start-life rules.
- Frontend flow/runtime/loader/panel/page subset: **72 passed**,
  `work/core-death-ui-final.log`; final changed hook/panel: **11 passed**,
  `work/core-death-ui-final-refinement.log` (overlapping subsets).
- OpenAPI (87 paths) and API types regenerated; production build passed with the existing
  dice vendor chunk warning. Logs: `work/core-death-types.log`, `core-death-build.log`.
- Final lint, Python compilation and `git diff --check` passed; lint evidence:
  `work/core-death-lint-final.log`.
- Source checked: [2014 Basic Rules, death saving throws](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat#DeathSavingThrows).
  Model calls are mocked; these checks are not live-model/full-game acceptance.

Continue the Batch 9 completion list, starting with Divine Smite. Inspection found
client damage overrides, local-only cancellation and an incorrect higher-slot base
damage cap. Bind spend/decline to a persisted confirmed hit and support retry/recovery,
then continue other reactions/end-turn saves and rules/module/acceptance work. No Smite
rewrite has been applied in this batch. Goal remains active; no commit/push/deployment.

### Batch 11 — confirmed-hit Divine Smite decisions (2026-10-08)

Implemented:
- Smite spend/decline commands bind actor, combat, turn and a server-issued hit ID.
  Both choices save a receipt in the same transaction as their effects. Replays check
  current control, cannot change the original choice, and survive victory cleanup.
  Legacy pending hits receive a stable projected identity without writes during GET.
- Reject all client damage dice. Server rolls use the 2014 base cap of 5d8, an extra
  die against undead/fiends (maximum 6d8), then double dice on a critical hit. Available
  slot levels are validated explicitly; no silent clamping. Radiant defenses now apply.
- New windows require a level 2+ Paladin, an available slot, a melee hit and a surviving
  enemy target. Ranged attacks, defeated targets and empty slots do not open a window.
  The confirmed rider may be finished after attacker retaliation damage incapacitates
  the Paladin. Other combat mutations wait for spending or declining the pending rider.
- Frontend keeps the original choice through lost responses/remounts, displays server
  dice, prevents duplicate in-flight clicks and refreshes paired session/combat state.
  Declining is persisted; uncertain outcomes expose a retry of the same choice. The
  modal previews capped dice, critical hits and undead/fiend bonuses. Owned companion
  pending hits are selected on reload; stale responses cannot overwrite another actor.
- Added 14 HTTP cases for concurrent replay, declining, conflicting/stale requests,
  action ordering, caps/critical dice/defenses, victory and ineligible hit windows; six
  hook cases cover recovery/duplicate clicks/actor changes. Migrated earlier Smite
  scenarios to server RNG and valid command envelopes, retaining multiplayer privacy.

Validation:
- Authoritative attacks/spells/death saves/Smite, combat endpoints/rules/controllers,
  access/write authorization, multiplayer realtime and feature units: **420 passed**,
  `work/core-smite-backend-regression.log`.
- Frontend Smite/attack/recovery, snapshot/loader/runtime/flow and combat page subset:
  **122 passed across 10 files**, `work/core-smite-ui-final.log`.
- Final lint, production build, OpenAPI export (87 paths), API type generation and
  `git diff --check` passed. Logs: `work/core-smite-lint-final.log`,
  `core-smite-build.log`, `core-smite-openapi.log`, `core-smite-types.log`.
  Existing large dice vendor bundle warning remains. These are targeted regressions,
  with mocked narration, not current full-repository or live-game acceptance.
- Rule source: [2014 Paladin, Divine Smite](https://www.dndbeyond.com/classes/4-paladin)
  and [2014 PHB errata](https://media.wizards.com/2020/dnd/downloads/PH-Errata.pdf).

Remaining / next batch:
- Smite currently extends the existing enemy-target weapon flow. Automatic AI spending,
  opportunity-hit Smite offers, party-target riders and a fully unified simultaneous
  damage/reaction window remain outside this batch. Keep these limitations visible.
- Continue reaction/turn trust boundaries: Cutting Words still accepts a client die;
  Hellish Rebuke's frontend rolls a separate display result; end-turn Bardic saves and
  inspection checks still accept client outcomes. Preserve reaction ordering and bind
  spend/decline/retry to the saved trigger when converting them.
- Continue the Batch 9 completion list, full rule choice windows, module/rules UI,
  structured acceptance adventure, full regression and live solo/mixed/multiplayer play.
- User added a frontend game-design assessment **after refactoring and playable
  acceptance**. Work-sequence item 6 records its scope and deliverable; do not silently
  substitute this incremental Smite UI fix for that assessment.
- Goal remains active. No commit, push or deployment has been made.

### Batch 12 — bound reaction decisions and recovery (2026-10-08)

Implemented:
- Incoming-attack and Counterspell triggers now carry an identity. Reaction use and
  decline bind to that trigger, combat and controlled actor; wrong targets and stale
  triggers fail. Receipts commit with effects and are checked before pending-state
  guards, so an old retry cannot consume a new trigger or spend another resource.
  Victory cleanup also preserves the original result. Replays revalidate control.
- Snapshot projection restores identities/options for saved reactions and stable IDs
  for legacy saves without mutating them during GET. Private state stays scoped to
  the current controller. Unavailable legacy triggers do not block combat; available
  choices prevent unrelated actions and turn advancement until resolved.
- Cutting Words dice on the reaction endpoint now come from the server. Hellish
  Rebuke displays its actual raw dice, applies fire defenses after the Dexterity save,
  updates both actors correctly and checks victory. It requires a conscious reactor
  and a visible living attacker within 60 feet. Client reaction dice are rejected.
- Frontend stores the original choice before submission, preserves it through lost
  responses/remounts, deduplicates clicks and offers a retry of that same choice.
  Decline is a persisted command. Failure cannot schedule the next AI turn; confirmed
  results refresh paired snapshots. Late responses cannot replace another actor's
  resources. The recovery prompt also works when the selected character changes.
- Added 11 HTTP cases and seven hook cases for concurrency, changed intent, replay,
  stale triggers, legacy recovery, actual dice, fire defenses, victory, incapacitation,
  range and actor changes. Existing multiplayer and authorization tests now use the
  required command envelope. Counterspell responses reflect the current turn state,
  including restoration of a reaction when the reactor's next turn has just begun.

Validation:
- Authoritative reactions/attacks/spells/Smite/death saves, combat endpoints/rules/
  controllers, access/write authorization and multiplayer realtime/happy paths:
  **367 passed**, `work/core-reaction-backend-regression-final.log`.
- Reaction/AI/grapple helper units: **36 passed**, `work/core-reaction-units.log`.
- Frontend reaction/special-action/runtime/flow/snapshot/modal/page subset:
  **120 passed across nine files**, `work/core-reaction-ui-final.log`.
- Final lint, production build, OpenAPI export (87 paths), API type generation, Python
  compilation and `git diff --check` passed. Logs: `work/core-reaction-lint-final.log`,
  `core-reaction-build.log`, `core-reaction-openapi.log`, `core-reaction-types.log`.
  The existing approximately 4.3 MB dice vendor chunk warning remains.
- Rule source: [2014 Hellish Rebuke](https://www.dndbeyond.com/spells/2142-hellish-rebuke).
  These checks use mocked narration and are not full-repository/live-game acceptance.

Remaining / next batch:
- Reaction timing still includes inherited post-damage restoration. Attack damage,
  concentration and other dependent effects must wait for the appropriate decision;
  multiple attacks need per-roll windows. Trigger identity alone does not solve this.
- Finish the remaining trust boundaries: end-turn Bardic saves, inspection dice/DC,
  grapple Cutting Words and other direct action/character-inventory writes. Generic
  reaction RNG is fixed; the grapple endpoint's separate client die is still present.
- Complete declared 2014 resource-choice timing, reaction eligibility and spell-slot
  choices. Counterspell's refreshed prompt currently has minimal option metadata.
  Do not expand this into implementing every D&D feature; keep unsupported behavior
  explicit in the rules profile and acceptance report.
- Continue rules/profile UI, authored module/world/milestone import, a small acceptance
  adventure, full regression and live solo/mixed/multiplayer play. Then carry out the
  user's frontend game-design assessment from work-sequence item 6, with play evidence,
  prioritized recommendations and key interface sketches in `outputs/`.
- Goal remains active. No commit, push or deployment has been made.

### Batch 13 — per-hit incoming attack windows (2026-10-08)

Implemented:
- Ordinary AI attacks against party characters now capture each hit before applying
  damage. A human-controlled defender's available defensive reaction pauses that hit
  with HP, temporary/wild-shape HP, death saves, concentration and retaliation intact.
  Declining or using the reaction settles only that hit, atomically with its receipt.
- Added `combat_incoming_attack_service` for hit capture and damage/concentration/
  retaliation application. Concentration checks run for each damaging hit, including
  when no reaction is available, instead of once for the attack sequence's total.
  A blocked hit does not trigger Armor of Agathys; a hit reduced to zero by immunity
  still can. Critical-hit facts survive capture.
- Persist remaining AI attacks, their original decision and ready-action preservation
  state. Resumption skips a new model decision, turn reset and recharge; no subsequent
  attack, post-attack reposition, condition tick or turn advance occurs while the
  reaction waits. Reposition still occurs after a last-hit reaction. Lair timing is
  reached when the resumed turn actually ends, rather than before the defender chooses.
- Hellish Rebuke uses a distinct post-damage trigger, with a new identity. It is not
  offered before damage, against an unseen/out-of-range attacker, after zero damage,
  or to an incapacitated defender. A lethal Rebuke preserves its receipt and ends the
  fight before remaining attacks can run. Replaying a defensive decline cannot consume
  the new post-damage trigger or the next hit's trigger.
- Public snapshots expose only `reaction_pending` for another player's private choice;
  AI continuation details are private. The driver waits without reading guest options
  or repeatedly submitting blocked AI turns, then resumes from a fresh snapshot.
- UI distinguishes pending damage from already-applied damage. HP previews subtract
  the remaining damage from pre-hit HP, accounting for temporary/wild-shape buffers;
  they no longer clamp HP to zero and then incorrectly add all prevented damage as HP.
  Updated live HTTP/WebSocket fixtures assert unchanged pre-choice HP and correct
  post-choice HP. Existing saved post-damage triggers retain their compatibility path.

Validation:
- Incoming timing, authoritative attacks/spells/Smite/death saves/reactions, combat
  endpoints/rules/controllers, access/write authorization, solo/multiplayer realtime
  and helper units: **405 passed**, `work/core-hit-timing-backend-final.log`.
- Final public-wait marker, privacy, resumption/reposition and zero-damage refinements:
  **42 passed**, `work/core-hit-timing-final-refinement.log`. This overlaps the broad
  suite and includes the final eight new incoming-timing HTTP cases; do not sum counts.
- Frontend prompt math/modal, reaction/AI/loader/runtime/special-action hooks and combat
  page: **108 passed across eight files**, `work/core-hit-timing-ui-final.log`.
- Final lint/build, OpenAPI export (87 paths), API types, Python compilation and
  `git diff --check` passed. Logs: `work/core-hit-timing-lint-final.log`,
  `core-hit-timing-build-final.log`, `core-hit-timing-openapi.log`,
  `core-hit-timing-types.log`. The existing large dice vendor chunk warning remains.
- Sources checked: [2014 combat/reactions](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat),
  [2014 spellcasting/concentration](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/spellcasting)
  and [2014 Shield](https://www.dndbeyond.com/spells/2247-shield).
  Tests mock model calls; no live-model/full-game acceptance is claimed.

Remaining / next batch:
- Reuse the incoming-hit lifecycle for legendary attacks and the other attack/damage
  entry points. Legendary attacks and old saved triggers still use post-damage repair;
  AI spell/recharge/hazard/opportunity flows need their own trigger-stage audit.
- Finish 2014 before/after-roll resource choices, effect expiration at the correct
  start/end of turn (including Shield), and damage reduction versus resistance order.
  The new hit capture currently retains the existing precomputed defense calculation;
  this batch does not establish correct stacking for every reduction/resistance pair.
- Continue the remaining end-turn save, inspection, grapple and alternative write
  boundaries from Batch 12; then rules/profile UI, authored module import, structured
  acceptance adventure, full repository regression and live solo/mixed/multiplayer play.
- After refactor/playable acceptance, complete the requested frontend game-design
  assessment with actual play evidence and prioritized interface recommendations.
- Goal remains active. No commit, push or deployment has been made.

### Batch 14 — legendary hit timing and Shield expiration (2026-10-08)

Implemented:
- Legendary attacks against party characters now reuse the per-hit incoming attack
  service. Defensive reactions wait before HP, concentration and Armor of Agathys;
  an available Hellish Rebuke is a separate post-damage window. Declines and reactions
  use the existing trigger identity and receipt. Legendary attack damage now applies
  the character's existing resistance/immunity/vulnerability helper.
- Persist the legendary resource spend before resolving effects, in the same
  transaction. Do not replace newer game state after concentration cleanup or
  retaliation. Immediate retaliation can end combat; HTTP and realtime responses
  carry the victory and no longer present a deleted combat snapshot.
- Legendary HTTP snapshots and top-level prompts use the caller's controlled
  characters. A guest's private reaction is delivered only to that guest; the driver
  sees the public waiting marker. Added a real HTTP/WebSocket regression including
  refresh recovery and rejection of the host attempting the guest's reaction.
- Move Shield's +5 AC into the shared attack roll and pass defender conditions
  through the common attack resolver, removing the ordinary AI path's duplicate
  adjustment. Legendary attacks now respect an already-active Shield too.
- Shield expires at its caster's next turn start, before turn-start effects, using
  the existing once-per-turn start recorder. End-of-turn ticks preserve it, including
  a Shield cast during the caster's own turn. New durations carry a start boundary
  and application turn; numeric legacy Shield durations use the same start boundary.
  Elapsed-time rest ticks still remove it. Other condition timing is unchanged.
- The frontend waits for another player's reaction after a legendary action and
  shows retaliation victory without attempting to resume the finished combat.

Validation:
- Broad backend run: **1,627 passed, one failed** in
  `work/core-legendary-timing-backend.log`. The failure was an encounter-setup test
  using partial character stubs: a stub could win initiative but lacked HP and
  condition fields required for the start snapshot. Those fixtures now include the
  fields; the final affected-path regression passed **104 tests**, recorded in
  `work/core-legendary-timing-backend-final.log`. Counts overlap; do not sum them.
  The corrected encounter fixture forces a companion to start so the regression
  cannot disappear with a different initiative roll; all eight setup tests passed
  in `work/core-legendary-timing-setup-final.log`. The final-path run also exposed an
  older multiplayer death-save fixture that sometimes changed HP during the already
  recorded opening turn. It now explicitly starts a new turn at 0 HP before requesting
  the save, preserving the rule that a mid-turn knockout does not grant a death save.
- An independent full unit run passed **1,247 tests**
  (`work/core-legendary-timing-unit-failure.log`). That run started before the fixture
  correction; the original failure depended on which character won initiative, so
  this earlier green run alone does not establish the fixture correction.
- Final incoming-hit HTTP cases: **14 passed**, including six legendary cases;
  `work/core-legendary-timing-final-targeted.log`. Additional timing tests cover
  legacy durations, own-turn casting, rest expiration and exactly one +5 AC bonus.
- Full frontend suite: **1,298 passed across 186 files**,
  `work/core-legendary-timing-ui-full.log`; the focused 62-test run overlaps it.
- Lint, production build, OpenAPI export (87 paths), generated API types, Python
  compilation and whitespace checks passed. Evidence uses the
  `work/core-legendary-timing-{lint,build,openapi,types}.log` files. The existing
  large dice-vendor chunk warning remains. Model/narration calls are mocked in tests;
  no live-model or full-game acceptance is claimed.
- Rules checked against [2014 Shield](https://www.dndbeyond.com/spells/2247-shield).

Remaining / next batch:
- Legendary action initiation/skip still need an authoritative window identity and
  command replay receipt; this batch establishes reaction receipts, not safe replay
  of the legendary action command itself. Lair, AI spell/recharge, opportunity and
  other damage paths still require their corresponding trigger-stage audit.
- Complete damage reduction versus resistance ordering, other effects' expiration
  (including Absorb Elements), Shield against Magic Missile, and 2014 before/after-roll
  resource choices. Shared attack-roll AC does not establish every spell/feature rule.
- Continue the remaining end-turn save, inspection, grapple and alternative-write
  boundaries, rules/profile UI and authored module import. Then run the structured
  adventure, full repository regression and live solo/mixed/multiplayer acceptance.
- Afterwards deliver the requested frontend game-design assessment with actual play
  evidence, prioritized improvements and interface sketches in `outputs/`.
- Goal remains active. No commit, push or deployment has been made.

### Batch 15 — authoritative legendary/lair commands (2026-10-08)

Implemented:
- Legendary and lair use/skip now require the persisted combat/window identity.
  The server checks the offered actor, action and targets; a missing, changed or
  already-consumed window cannot be used to introduce another action. New windows
  carry a turn identity; legacy snapshots receive stable IDs without a GET mutation.
- Use and skip share one receipt key. Repeated identical requests return the original
  committed result without repeating damage, resource spending, logging or broadcasts.
  A different choice for that window conflicts. Receipts remain usable after victory
  cleanup and while a reaction or later window is open, without clearing the newer state.
- Receipt access rechecks the current AI driver. Cached combat snapshots are public;
  top-level reaction options are projected for the current viewer. A real HTTP/WS
  case covers host disconnection, driver handoff and private guest options.
- Ordinary combat actions and turn advancement wait for the current boss window.
  Resolutions of already-pending hits retain their own completion paths. Lair attack
  effects reuse the incoming-hit service, preserve concentration/retaliation changes,
  and report combat completion from immediate retaliation.
- Frontend persists the original choice before submission. Uncertain responses or
  failed snapshot refreshes offer only a retry of that same choice, including after
  remount. Confirmed results load a fresh snapshot before continuation; old receipts
  do not overwrite newer state, duplicate narration or advance a new choice window.
- Existing mechanics-only fixtures explicitly declare a window; new HTTP admission
  tests open windows by advancing actual turns. Removed obsolete client-target helpers.

Validation:
- Full unit suite plus affected combat/controller/access/multiplayer integrations:
  **1,645 passed**, `work/core-boss-command-backend-broad.log`. This includes 16 new
  real-window/legacy HTTP cases and the extended live-socket driver-handoff test.
- Full frontend suite: **1,306 passed across 187 files**,
  `work/core-boss-command-ui-full.log`. The earlier focused 37 cases overlap this run.
- Lint, production build, OpenAPI export (87 paths), generated API types, Python
  compilation and `git diff --check` passed. Logs use the
  `work/core-boss-command-{lint,build,openapi}.log` prefix. The existing dice-vendor
  bundle warning remains. Model calls are mocked; this is not live/full-game acceptance.

Remaining / next work:
- Turn advancement still runs some next-actor start effects before the boss prompt;
  window identity does not correct all 2014 boundary ordering or queue multiple
  legendary actors. Lair save/AoE, AI spell/recharge, opportunity and hazard paths
  still need a scoped timing audit. Boss range/visibility checks are not complete.
- Finish remaining exposed client dice (end-turn Bardic saves, inspection, grapple),
  replay boundaries and explicit supported-rule limitations. Avoid turning this into
  implementing every optional D&D feature; record unsupported mechanics honestly.
- Continue rules/profile UI and authored module import, structured solo/mixed/multi
  acceptance adventure, full repository regression and actual play. Then deliver
  the user's frontend game-design assessment with evidence, prioritized improvements
  and interface sketches in `outputs/`.
- Goal remains active. No commit, push or deployment has been made.

### Batch 16 — remaining ancillary dice and grapple admission (2026-10-08)

Implemented:
- Inspection rejects client DC/d20 values and uses the server's CR-based DC, skill
  proficiency, conditions and RNG. End-turn Bardic Inspiration and grapple/escape
  Cutting Words reject submitted dice and roll their resource die on the server.
  Internal deterministic helper seams remain separate from HTTP input.
- Grapple/shove resolves the current turn's character in solo as well as multiplayer.
  This fixes human-controlled companions incorrectly spending the original hero's
  attack. Missing actors fail explicitly, and an already-spent action cannot grapple.
- Successful grapples persist their source on both character and enemy conditions.
  Escape uses that saved source, checks encounter membership, requires a whole unused
  action and checks the reaction budget before Cutting Words. A client cannot choose
  an easier opponent or substitute one when legacy metadata is absent. Missing source
  metadata returns 409; an automatic repair policy is still needed for those old saves.
- Grapple/shove/escape ties preserve the previous state, including a tie after Cutting
  Words. This follows the 2014 contest rule instead of treating ties as success.
- Frontend now displays returned Cutting Words, end-turn Bardic and superiority dice.
  Second Wind and Portent use their actual returned feature result. Removed separate
  local random rolls, including decorative rolls for features whose metadata represents
  a DC or HP amount. Failed requests do not display an invented roll or update resources.
- Closed a related admission gap: natural-language combat actions also wait for the
  active legendary/lair window, consistent with the dedicated combat endpoints.

Validation:
- First complete backend run since the core changes: **1,939 passed, two failed,
  eight skipped**, `work/core-minor-dice-backend-full.log`. The failures were old test
  contracts: the route inventory omitted the three new core APIs, and a concurrent
  action test expected immediate rejection instead of the session queue's replay.
  The updated concurrency test explicitly releases the first request, checks that the
  duplicate waited, gets identical results and verifies one DM call and one copy of
  each action/narration log. It does not accept a model-timeout fallback as success.
- Final state-restoration, import/route smoke, boss-window and new ancillary-check
  regression: **76 passed**, `work/core-minor-dice-final-backend.log`. This includes
  the final 20 new ancillary HTTP cases and the natural-language window guard.
  The earlier 22-case mechanics run overlaps these and the full run. Do not sum counts
  or describe the earlier full run as an entirely green run.
- All eight skips were PostgreSQL migration cases: `TEST_MIGRATION_POSTGRES_URL` was
  not configured for that invocation. SQLite cases ran. This is not PostgreSQL evidence.
- Final frontend actions/turns/special-actions/page/skill regression: **127 passed
  across five files**, `work/core-minor-dice-ui-final.log`. The prior batch's 1,306-case
  frontend run predates these changes; the full frontend suite was not repeated here.
- Final lint/build passed (`work/core-minor-dice-{lint,build}-final.log`), as did
  OpenAPI/types, Python compilation and `git diff --check`. The final build emitted
  a **2,672.10 kB** dice-vendor chunk, down from **4,337.17 kB** earlier in this batch;
  the former 3,000 kB warning did not recur. This is a bundle measurement, not measured
  browser loading performance. Models/narration remain stubbed in these tests.
- Rule reference: [2014 ability checks and contests](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/using-ability-scores#Contests)
  and [2014 grappling and escaping](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat#Grappling).

Remaining / next work:
- Ancillary actions still need combat/turn-bound replay receipts and persistent UI
  retry recovery; action-budget rejection is not a replacement for returning the
  original result. In particular, repeated grapples can consume another Extra Attack.
  End-turn tokens are still optional, and client recovery must not skip a later turn.
- Before/after-roll resource decisions, grapple reach/size/free-hand and incapacitated
  target rules, multiple grapplers, other damage timing, feature semantics, and
  alternative character/inventory writes need the scoped support/authority audit.
  The changed dice display does not certify the underlying legacy feature rules.
- Deliver the rules/profile UI and a validated authored-module import path. Inspection
  and delay behavior must be identified as explicit project rules; the current profile
  only models the opt-in exploration ability-check critical outcome rule.
- Run a structured adventure through the actual creation/import/solo/mixed/multiplayer
  flows, including consequences, rest, earned progression and recovery. Then produce
  the user's frontend game-design assessment with actual play evidence, priorities
  and interface sketches under `outputs/`. That assessment remains a separate required
  deliverable, not a synonym for these dice-display fixes.
- Goal remains active. No commit, push or deployment has been made.

### Batch 17 — rules UI, authored import and real browser entry (2026-10-08)

Implemented:
- Solo creation and multiplayer room creation now expose the persisted 2014 rules
  profile. Exploration natural-20/natural-1 outcomes remain off by default. Rules
  are shown read-only in the waiting room before readiness and in the adventure.
  Inspection/delay are explicitly labelled project rules, with supported-rule limits.
- `/modules/upload` accepts versioned JSON adventure packages. Validation happens
  before writing files or records: edition/version, strict world/progression shapes,
  scene ordering, key/id consistency, milestone duplicates, entity-state fields,
  location references and fresh-world clock/event state. Duplicate JSON keys and
  non-standard constants are rejected. Authored party/DM visibility cannot refer
  to save-specific character IDs. Existing prose uploads retain their AI parser.
- Authored content is stored directly, marked done and deterministically chunked for
  RAG without a model rewrite. The home library can use a completed import immediately.
  NPC/monster/item dictionaries still use the legacy flexible contract; package
  validation is not a certification of every creature ability or encounter balance.
- Added `examples/modules/the-last-beacon.json`, its JSON schema and
  `docs/authored-modules.md`: a short adventure with alternative approaches, a fog
  event interrupting rest at minute 30, a hidden NPC motive and a level-2 milestone.
  Lighting the beacon is the specific milestone; alternate narrative rescue outcomes
  do not automatically satisfy that achievement.
- Real browser inspection found a pre-existing WebSocket lifecycle race: delayed
  events from a discarded StrictMode/previous-room socket changed the replacement's
  status and heartbeat and scheduled further reconnects. Handlers now accept events
  only from the current live socket. Added late-close/open/error/message and room-switch
  regression tests. This fixes the observed repeated room synchronization pause.

Validation:
- Full backend: **1,961 passed, eight skipped**, 461.22 seconds,
  `work/core-authored-module-backend-full.log`. All skips require the absent
  `TEST_MIGRATION_POSTGRES_URL`; SQLite migration cases ran. No PostgreSQL claim.
  This run includes the corrected Batch 16 test contracts and the final Batch 17 API
  changes. Earlier focused **103 passed** overlaps it and is not an additional total.
- Final full frontend after the WebSocket fix: **1,314 passed across 187 files**,
  `work/core-authored-module-ui-final.log`. Earlier 48/32-case focused runs and the
  pre-fix 1,312-case full run overlap; do not sum them.
- Final lint/build passed, OpenAPI export (87 paths) and generated API types updated.
  Final build keeps the 2,672.10 kB dice chunk; plugin timing output is not a failure.
- Real HTTP upload + Codex in-app browser: isolated SQLite data under
  `work/core-ui-preview`, test-account login, authored module ready in library, room
  creation with opt-in rule, refresh persistence and readable saved rules. After the
  socket fix, accepted-connection/snapshot log counters stayed unchanged across
  observations, and the UI stayed online. Evidence:
  `work/core-authored-module-browser.json` and
  `outputs/refactor-rules-room-preview.jpg` (workspace outputs, outside repository).
  The preview had its LLM key disabled; no live model/gameplay acceptance is claimed.
- API workflow cases also exercise two users joining/claiming/readying/starting an
  imported module and the solo rest interruption / snapshot privacy / earned milestone
  chain. DM output is fixed test data. These are not two-browser or full-game evidence.

Remaining / next work:
- Close the ancillary combat-command retry boundary (especially Extra Attack grapple
  retries and stale end-turn requests), then a bounded support/authority audit. The
  specific unsupported-rule notes from Batch 16 remain; do not expand this to every
  optional 5e feature or describe the entire ruleset as certified.
- Run the authored adventure through actual solo/mixed and multiplayer play with the
  configured provider, including check failure consequences, combat, rest, progression
  and reconnect. The current frontend still only offers 2–4 party members; pure
  one-character solo creation is a concrete entry gap (API supports no companions).
- Then deliver the user's separate frontend game-design assessment: observed player
  decisions, feedback/timing, rules visibility, solo/multiplayer cooperation, prioritized
  recommendations and UI sketches in workspace outputs. Entry screenshots alone are
  not that assessment. Goal stays active; no commit, push or deployment.

### Batch 18 — replay-safe turn advancement (2026-10-08)

Implemented:
- End-turn and the explicit delay house rule require a request ID, combat ID and
  expected turn token. Fresh commands check current pending work and actor authority;
  retries authorize the original actor/controller and return its receipt before
  examining a later turn. Reusing an ID for another choice or changing battle/turn
  is rejected. Full receipts and eviction tombstones use the existing shared store.
- The receipt, condition/end-save effects, next turn and revision commit together.
  A combat-ending receipt survives CombatState deletion; an old receipt cannot
  advance a newly started battle. A retry does not rebroadcast or reroll effects.
  Serialization still uses the supported single-worker session lock.
- Frontend stores the original end/delay placement and Bardic choice in sessionStorage,
  including the command context. Network/5xx or snapshot failure retains it across
  remount. Recovery always refreshes authoritative combat/session data and does not
  apply old receipt turn indices, resources or victory over a current battle.
- A dedicated confirmation control precedes new manual actions. Receipt recovery
  remains available when the new turn already has an unfinished attack or reaction;
  it preserves that new work. A terminal combat response from the loader is a
  confirmed outcome, allowing the old request to clear. Automatic AI progression
  is not globally frozen merely because this local confirmation is outstanding.
- Updated all direct test callers and the Stage 7.5 mutating smoke's attack/end-turn
  contracts. Smoke attacks now use server dice, settle damage only on a hit and
  check unchanged HP on a miss. Evidence records the outcome; a passing miss does
  not claim browser damage-path coverage. Historical fixed-dice smoke descriptions
  should not be interpreted as the current contract.
- Generated OpenAPI/types updated. Frontend and backend must be upgraded together;
  missing command context now returns 422 rather than advancing an arbitrary turn.
  Existing stored combat/session data needs no new database migration for this batch.

Validation:
- Backend endpoint/condition/boss/death-save/minor-check group: **201 passed**,
  `work/core-turn-command-backend-initial.log`.
- Backend multiplayer/WS/controllers/reactions/Smite/rules/solo/smoke/new turn-command
  group: **210 passed**, `work/core-turn-command-regression.log`.
- Additional attack/spell admission and import smoke: **44 passed**,
  `work/core-turn-command-guards.log`.
- Turn-command tests after adding transaction failure and post-commit response loss:
  **18 passed**, `work/core-turn-command-atomic.log`. Fifteen cases overlap the
  210-case run; these are not another 18 independent passing cases.
- Final frontend turn controls, flow/runtime/loader, Combat page, launch smoke and
  Stage 8 helper tests: **115 passed across seven files**,
  `work/core-turn-command-ui-final.log`. This includes remount/changed choice,
  stale completion, pre-render double-click, new pending-hit preservation and
  terminal cleanup. Earlier focused runs overlap and must not be summed.
- Strict lint, build, OpenAPI export (87 paths), generated API types and diff
  whitespace checks passed. Logs: `work/core-turn-command-{lint,build,openapi,types}.log`.
  The 2,672.10 kB dice chunk remains. No new full-suite, live-provider or browser-play
  claim; the last full-suite results are Batch 17.

Remaining / next work:
- Bind ancillary checks/actions (especially Extra Attack grapple and inspection)
  to replay-safe commands and recover their original frontend choices.
- Perform the bounded 2014 support/alternative-write authority audit from Batch 17;
  document limits instead of extending scope to every optional rule. Add the actual
  one-character creation path before solo acceptance (backend already supports it).
- Complete real solo/mixed and multiplayer play with the authored adventure and
  configured provider, including failure consequences, combat, rests, earned
  progression and reconnect. Then deliver the user's separate frontend game-design
  assessment, prioritized proposals and interface sketches in workspace outputs.
  This assessment is still required; current recovery changes do not fulfill it.
- Goal remains active. No commit, push or deployment.

### Batch 19 — recoverable checks and one-character entry (2026-10-08)

Implemented:
- Grapple, shove, escape and inspection now share the combat/turn-bound command
  admission and atomic receipt store from Batch 18. Retries return the original
  result even after later pending work or combat deletion; changed ID/context or
  choices cannot reuse the original authorization. Extra Attack is not spent twice
  by duplicate grapple/shove requests. Inspection requires a whole unused action,
  including when the first attack of an Extra Attack action was already spent.
- Added a shared frontend check-command hook. It freezes actor, target, skill,
  shove choice and combat/turn context before a Cutting Words dialog; stores the
  resolved resource choice before sending; prevents pre-render duplicate clicks;
  retains uncertain requests across remount and refresh failure. An unmounted
  dialog cannot submit an unconfirmed action. Only server-returned dice are shown.
- Recovery uses the latest accepted snapshot instead of merging historical combat,
  turn or resource fields. The dedicated recovery control works despite newer
  pending hits and preserves them. Confirmed terminal snapshots clear the command.
  The snapshot loader may resume the currently authorized AI driver when safe.
- Solo creation now offers 1–4 total characters. Saving a hero leads to party
  choice before any companion model call; a one-character party submits an empty
  companion list. For mixed parties, generation is explicit, can be retried from
  an empty result, and must match the selected count. Changing size clears the old
  party, and generation locks size changes to prevent mismatched late responses.
  This keeps AI-DM hosting and does not add encounter auto-balancing.
- Began the bounded alternative-write audit, recorded in
  `docs/gameplay-authority-audit.md`. Source inspection confirms unresolved paths
  through item-use client flags and arbitrary character resource/equipment patches.
  These findings must be fixed before complete playable acceptance; this batch's
  passing combat tests do not close them.

Validation:
- Related backend combat/rules/ownership/auth/multiplayer realtime group:
  **321 passed**, `work/core-check-command-backend.log`.
- Final ancillary-command, turn-command and import smoke group: **67 passed**,
  `work/core-check-command-replay-final.log`. It overlaps the 321-case group.
  Cases cover duplicate commands with server RNG exhausted after one resolution,
  later pending work, combat deletion, Extra Attack, control handoff and private
  inspection receipt access. Solo AI remains operated by its owner; the authority
  handoff case transfers to another actual room operator.
- Focused frontend check/page/runtime/skill tests: **124 passed in five files**,
  `work/core-check-command-ui-final.log`; later full frontend:
  **1,335 passed across 188 files**, `work/core-check-solo-ui-full.log`.
  Creation tests now use the actual party-choice component, including solo without
  a generation call, switching away from an existing party and failed-generation
  retry. Earlier focused counts overlap the full run.
- Strict lint and final build passed: `work/core-check-solo-{lint,build}.log`.
  OpenAPI export (87 paths) and API type regeneration passed:
  `work/core-check-command-{openapi,types}.log`. Known dice bundle size remains.
- Full backend completed: **1,985 passed, 8 skipped** in 406.38 seconds,
  `work/core-check-solo-backend-full.log`. All eight skips require the absent
  PostgreSQL test configuration; SQLite migration cases ran. No browser or
  live-provider gameplay was performed in this batch.

Remaining / next work:
- Finish the campaign character/item/resource authority findings in the audit,
  including combat item use from every UI entry, serialized revisions and pending
  adjudication/rest constraints. Inspect the generic off-hand/narrative attack
  paths for bypass of the authoritative reaction lifecycle.
- Complete the bounded 2014 mechanics/support review. Then run the authored
  adventure in real solo, mixed and multiplayer play with the configured provider.
  Deliver the separate frontend game-design report, priorities and interface
  sketches after that acceptance. Goal remains active; no commit/push/deployment.

## Batch 20 — campaign inventory commands and authoritative item actions

- Character inventory, shop, transfer, equipment and preparation writes now enter
  the same gameplay session queue as combat/rest/control changes. Effects, command
  receipts and monotonic revisions commit together; multiplayer notification occurs
  after commit and a failed delivery cannot undo a completed operation.
- Campaign writes require a request ID and current session revision. Combat items
  additionally bind to the combat ID and turn token. Replay checks the current
  controller before returning the private original result; it does not re-run the
  item, trade or newer pending work, even after combat deletion. Full receipts share
  the existing bounded private ledger and retain spent identity tombstones.
- Item use derives combat from the actor's actual session. A false/omitted client
  flag cannot grant a free action; a foreign session or stale turn is rejected.
  Partial Extra Attack already occupies the action and blocks a full-action item.
  Pending checks, rest consent, attacks, spells, Smite and reactions block new use.
- A healer's kit can stabilize another player's character in the same party.
  Combat requires that ally to participate and occupy a known adjacent square.
  This requires control of the actor, not ownership of the ally being rescued.
- Direct gold/ammunition/full-equipment/exhaustion patches are rejected for campaign
  characters. The unbound character authoring APIs remain available. Equipment
  organization/trading/preparation are presently downtime-only; this is a supported
  UI boundary, not a claim that 2014 forbids every in-combat object interaction.
- The client stores original campaign character commands in sessionStorage before
  posting, rejects concurrent clicks/new intents until uncertainty is resolved, and
  exposes a recovery button in the sheet and combat inventory. A fresh character
  read follows a receipt; the combat page reloads its revision-checked snapshot
  instead of applying a historical turn, HP or inventory. Clearing a command does
  not authorize replaying it with a new ID.
- Quick inventory and the potion shortcut now use the controlled party member.
  Page integration caught incomplete combat entity summaries hiding that actor's
  inventory; roster data now fills the missing equipment. Switching character or
  unmounting an inventory view prevents late responses updating its replacement.
  Campaign ammo edits and combat-time organization/trading controls are hidden or
  disabled with an explanation.

Validation:
- Backend inventory/access/controllers/progression/item group **87 passed**,
  `work/core-character-authority-focused.log`.
- Final command-specific group **16 passed**, including commit failure, committed
  response loss, operator handoff, concurrency, transfer, stale context, blocked
  pending work, range and actual action consumption;
  `work/core-character-receipts-final.log`. Fourteen overlap the 87-case group.
- Frontend initial focused group **78 passed** across seven files;
  `work/core-character-ui-focused.log`. Final page/inventory group **48 passed**
  across three files, `work/core-character-ui-integration.log`; overlapping counts.
- Initial full frontend found the missing-equipment integration issue (**1 failure,
  1,350 passed**), `work/core-character-ui-full.log`. This has been fixed and the
  affected page test now verifies the original turn context and authoritative reload.
- OpenAPI export (87 paths) and API types regenerated successfully:
  `work/core-character-{openapi,types}.log`. Final build passed:
  `work/core-character-build-final.log`; final strict lint passed:
  `work/core-character-lint-final.log`.
- Full backend **1,999 passed, 8 skipped** in 460.37 seconds,
  `work/core-character-backend-full.log`. The eight skips require the absent
  `TEST_MIGRATION_POSTGRES_URL`; SQLite migration checks ran. This full collection
  preceded the final two additional receipt tests, which passed in the 16-case
  focused group above. Do not describe 2,001 as a single full-suite run.
- Final full frontend **1,352 passed across 189 files** in 80.41 seconds,
  `work/core-character-ui-full-final.log`. Existing DiceRollerOverlay act warnings
  remain in test output. Git whitespace validation also passed.
- No local servers/browser tabs were launched for this batch. Automated tests mock
  the model; this is not yet real-provider or complete game acceptance.

Remaining work is bounded by `docs/gameplay-authority-audit.md`: prepare spells
according to the 2014 rest/preparation window, close the generic off-hand and parsed
narrative attack bypasses, finish the stated rules admission review, then perform
real solo/mixed/multiplayer play with the configured provider. The user's separate
frontend game-design assessment follows playable acceptance and must include
observed decision/feedback/control problems, priorities and UI sketches. No commit,
push, deployment, final game acceptance or goal completion is claimed here.

### Batch 21 — preparation timing and shared attack entry points (2026-10-08)

Implemented:
- Daily prepared/spellbook casters receive preparation windows at initial setup and
  after an eligible completed long rest. Continuing the adventure closes them.
  Old saves keep their prepared list until their next eligible window. Preparation
  advances world time by the total selected spell levels, can be interrupted by
  authored events and preserves the old list on interruption. Party members retain
  separate windows. Duplicate selections fail; a same-list update is a no-op.
  Existing English spellbook names resolve their preparation time.
- Character/adventure snapshots expose preparation availability. The modal explains
  blocked timing, prevents overlapping saves and offers command recovery; the
  adventure reloads the actual prepared list and elapsed time.
- Offhand UI uses the shared recoverable attack hook. The backend selects the other
  light weapon, retains negative damage modifiers and the selected damage type, and
  records eligibility from the main-hand attack. Old mid-turn saves lacking weapon
  history assume the first equipped weapon was the main hand; this is a compatibility
  assumption. A spent non-Attack action cannot be reused for a weapon attack.
- Legacy `/combat/{id}/action` weapon attacks require request/battle/turn identity.
  They compose shared hit/damage commands atomically and emit one committed result.
  Receipts survive terminal cleanup. The ordinary UI retains its two-step flow.
- Assassinate now distinguishes opening advantage from surprise: acting before a
  target does not alone grant a critical hit. The shared flow checks saved surprise.
- Text combat requires idempotency/battle/turn context and invokes shared movement,
  attack and basic-action commands. Effects, receipts and revisions commit together.
  Smite/reaction choices stop subsequent commands. A spent action is reported while
  legal preceding movement remains; an invalid target rolls the declaration back,
  including opportunity damage and logs. Receipts still require current control.
- Parser-proposed DCs, damage dice and arbitrary effects no longer write combat.
  Unsupported creative/spell declarations explicitly report non-execution and point
  to dedicated operations or DM adjudication. Spell buttons remain available. This
  is not full arbitrary natural-language combat. The old parsed executor remains a
  historical helper/test surface, but the HTTP route no longer invokes it.
- Internal command composition defers commits/broadcasts and preserves one revision
  for the transaction, including subcommand receipts. No new database table is needed.

Rule references: [2014 combat](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/combat),
[2014 classes](https://www.dndbeyond.com/sources/dnd/basic-rules-2014/classes), and
[2014 Assassin](https://www.dndbeyond.com/monsters/16790-assassin).

Validation (overlapping groups, not additive):
- Shared attack/unit/endpoint group: **237 passed**, `work/core-shared-attack-focus.log`.
- Text/preparation/attack group: **27 passed**, `work/core-text-preparation-focus.log`.
  Later text/attack/revision group: **34 passed**, `work/core-text-commands-final.log`;
  covers rollback, committed response loss, controller handoff and revision consistency.
- Focused frontend: **48 passed / 4 files**, `work/core-preparation-ui-final.log`.
  Full frontend: **1,355 passed / 189 files**, 80.52 seconds,
  `work/core-preparation-attacks-ui-full.log`. Later lint cleanup only removed unused
  skill-handler dependencies. Strict lint and final build pass:
  `work/core-preparation-attacks-{lint,build}-final.log`.
- OpenAPI export (87 paths) and generated types pass:
  `work/core-preparation-attacks-{openapi,types}.log`.
- Initial full backend: **2,010 passed, 8 failed, 8 skipped**, 431.11 seconds,
  `work/core-preparation-attacks-backend-full.log`. Failures exposed obsolete request
  fixtures/direct-attack mocks, compatibility metadata and classless domain fixtures.
  After repairs, compatibility group had 7 passing / 1 failing; the remaining metadata
  case subsequently passed in `work/core-legacy-attack-ws-final.log`. It verifies
  committed delivery, failed WebSocket send/rejoin and terminal cleanup.
- Final full backend: **2,019 passed, 8 skipped**, 397.71 seconds,
  `work/core-preparation-attacks-backend-final.log`. Skips require the absent
  `TEST_MIGRATION_POSTGRES_URL`; SQLite migration checks ran. This final run covers
  the atomic legacy adapter, public compatibility metadata and controller checks.
  Git whitespace validation also passes.

Live-provider check: `/models` lists `gpt-6-luna`, but generation returns HTTP 500
`get_channel_failed`, reporting no available channel in the account's provider group.
See `work/core-provider-preacceptance.json`, `work/core-provider-model-diagnostic.json`
and `work/core-provider-chat-diagnostic.json`. Credentials/model settings were not
changed or exposed. This does not count as live gameplay.

Remaining: the bounded grapple admission/source and supported reaction damage-order
review, then complete solo/mixed/multiplayer play and the requested frontend assessment.
The observation protocol is `docs/frontend-game-design-acceptance.md`. No browser
playthrough, final assessment, commit, push, deployment or goal completion is claimed.

### Batch 22 — grapple admission and incoming reaction damage (2026-10-08)

Implemented:
- Grapple/shove admission now checks target identity, positions, reach and relative
  size before rolling or spending optional resources. Grapples additionally require
  a free hand, including equipped weapons, shields and existing held targets.
  Missing old size metadata defaults to Medium, with Small halfling/gnome fallback.
- Grappled conditions retain all known sources. Escaping removes only the selected
  authoritative source; repeat requests retrieve their receipt. Unknown legacy
  source metadata is rejected for further grappling rather than silently overwritten.
- New incoming hits retain raw typed damage components until the defender's choice.
  Flat prevention and Uncanny Dodge precede resistance/vulnerability; temporary HP,
  concentration and retaliation still follow settled damage. Absorb Elements uses
  its granted resistance once. Old pending hits retain their already-defended basis.
- Rage now participates in the same defense calculation as other resistances and
  vulnerability. AI and legendary incoming attacks pass raw damage; reaction UI
  previews use the authoritative post-defense result rather than raw damage as HP loss.
- Explicit limits remain: complex grappler movement/release, all optional mixed-type
  reaction eligibility, hand occupation during subsequent weapon attacks and other
  unimplemented optional features are not certified. RulesPanel describes the
  supported scope and the old-save assumptions.

Validation (overlapping groups, not additive):
- Focused rules/endpoint group: **88 passed**, `work/core-grapple-reaction-focus-final.log`.
- Frontend **1,356 passed / 189 files**, `work/core-grapple-reaction-ui-full.log`;
  strict lint, build, OpenAPI and generated types passed in
  `work/core-grapple-reaction-{lint,build,openapi,types}.log`.
- Initial full backend: 2,038 passed / 2 failed / 8 skipped. Corrected an obsolete
  out-of-reach WebSocket grapple fixture and resistance/vulnerability ordering.
  Their affected group then had **134 passed**, `work/core-grapple-reaction-repair.log`.
- Next full backend: 2,039 passed / 1 failed / 8 skipped. The remaining DM-failure
  WebSocket test also failed alone. Coroutine diagnostics showed real Chroma retrieval
  running before the stub DM, contrary to the test isolation contract. The test
  fixture now supplies the RAG stub at ContextBuilder's default-service boundary;
  production retrieval is unchanged. No timeout was relaxed.
- WebSocket, context and full-flow regression after that repair: **115 passed**,
  `work/core-grapple-reaction-ws-isolated.log`. Final full backend: **2,040 passed,
  8 skipped** in 460.44 seconds, `work/core-grapple-reaction-backend-verified.log`.
  Skips require `TEST_MIGRATION_POSTGRES_URL`; SQLite migration checks ran.

Provider and actual-play evidence:
- The user changed the endpoint to `https://downstream.jbbtoken.cn/v1`. Its actual
  project client still returned 500/get_channel_failed for `gpt-6-luna`.
- At the user's request the ignored local .env now uses **gpt-6.1-sol**. A minimal
  actual-project-client call returned `DND_READY` successfully in **15.38 seconds**
  at 2026-10-08 15:26 UTC; `work/core-provider-sol-project-client.json`.
- Initial browser work used the actual frontend and server RNG, with explicitly
  marked fixed narrative after provider failures. Solo creation, interrupted rest,
  pending-check refresh and resolved dice have screenshots in workspace
  `outputs/frontend-assessment-evidence/`. These are not a complete live playthrough.
- Acceptance backend has now been restarted with the real main app and new model,
  isolated acceptance database and a separate live narrative-memory file. New solo
  play is underway. Mixed/multiplayer play, complete loop and final frontend report
  remain open. No commit, push, deployment or goal completion is claimed.

### Batch 23 — live acceptance repairs (in progress, 2026-10-08)

The new `gpt-6.1-sol` save was created entirely through the actual six-step UI:
`c7426f11-f691-46c0-9a62-35c78b735df6`, Human Fighter 1, solo, default 2014 rules.
The real provider generated its opening. The first movement/dialogue action was
rejected safely because the model nested `time_cost_minutes` inside `world_changes`.
The persisted LangGraph output confirmed this precise mismatch; no action was committed.

- The mechanics prompt now specifies the full field path and allowed world keys.
  The JSON example includes time and world fields at the correct sibling level.
  Strict writer validation remains enabled; no invalid data is silently accepted.
- Retrying the same movement/dialogue after restart succeeded. The receipt shows
  15:38:51.919 UTC to 15:40:17.642 UTC, **85.72 seconds** for the complete action
  pipeline (not a model-only latency measurement). Refresh restored the scene,
  clue and follow-up choices. A Vite development reload during this wait interrupted
  the local view; the committed server result was retained.
- The previous controlled-narrative combat exposed an empty weapon selector despite
  the saved starter equipment. `useCombatDerivedState` used only the compact combat
  entity. It now merges the matching party sheet by character ID, with current combat
  values taking precedence. A regression checks companion-to-hero switching and HP.
- Backend output/world regression: **22 passed**, `work/core-live-world-contract.log`.
  Frontend affected hooks/page: **35 passed / 3 files**,
  `work/core-live-combat-sheet-ui.log`. Broad frontend from Batch 22 predates the
  additional sheet regression; counts must not be conflated. Final strict lint and
  build passed: `work/core-live-acceptance-{lint,build}.log`. Browser verification
  confirmed the Longsword option returned. Clicking the enemy initiative chip also
  successfully selected the offscreen enemy; the narrow map is a usability finding,
  not evidence that enemy selection is impossible.

Live screenshots: `09-live-sol-opening.jpg` and `10-live-sol-action-restored.jpg`
in workspace `outputs/frontend-assessment-evidence/`. The live persuasion check
rolled **5 + 0 versus DC 12**, a failure. Real-model continuation respected the
failure: Loy became wary and retreated upstairs with the wick, without attacking.
The interface now shows the task branch, consequence, alternative route and NPC
memory. Screenshot `12-live-sol-failed-check-consequence.jpg` records this; screenshot
11 verifies the earlier fixture battle's restored weapon display, not a live battle.
Complete solo/mixed/multiplayer acceptance and the frontend assessment remain open.

#### Action delivery recovery and further live play — 2026-10-09

- Exploration actions now persist their original actor, text, source and request key
  in session storage, partitioned by signed-in user and session. A private read-only
  receipt endpoint distinguishes completed, pending, missing and expired/unknown
  requests. A completed receipt loads the latest snapshot; only a missing receipt
  retries the identical command. Unknown outcomes require review without replay.
  Expired receipts wait for the current session writer before reporting uncertainty.
- Reload reconciles completed delivery automatically. Otherwise the recovery panel
  retains the original action; new choices, input, rest, controller changes and other
  gameplay writes stay blocked. HTTP failures also preserve the free-action draft.
  Combat text actions retain their existing command flow.
- Browser screenshots 13 and 14 demonstrate reload while pending and subsequent
  recovery of the real NPC dialogue. The completed receipt for the conciliatory
  action spans 16:05:04.926–16:06:15.857 UTC (70.93 seconds). No second settlement was
  observed. These timings cover the action pipeline, not just provider generation.
- Further live server dice: persuasion **20 + 0 vs 12**, followed by investigation
  **16 - 1 vs 15**. Persuasion continuation returned the wick while explicitly
  leaving the beacon unlit and the level cap at 1. Investigation narration then
  timed out twice at the configured 90-second DM limit; its committed success remains
  available for continuation. Checkpoint timestamps localize both waits to
  `explore_dm`; preceding graph nodes completed in milliseconds. This does not
  establish that the provider is globally unavailable.
- A separate read-only call to `explore_dm` using the same saved checkpoint also
  timed out at **150.02 seconds** (`work/core-live-narration-timing.json`); it did not
  write any game state. The subsequent minimal project-client call succeeded in
  **13.38 seconds** at 16:21:12 UTC (`work/core-provider-sol-latest.json`). Therefore
  neither a globally unreachable endpoint nor the old unavailable-model-channel
  error explains all current behavior. Long-generation latency remains unresolved;
  no timeout setting or model was changed to disguise the failed acceptance.
  Screenshot 15 shows the successful check still recoverable after another reload.
  `work/core-live-solo-progress.json` records one persisted player log for the recovered
  action, revision 10, elapsed world time 6 minutes and beacon still unlit.
- Live choice previews exposed generic/alternate tag kinds falling back to WIS even
  for Investigation and Stealth. Preview resolution now uses the recognized skill
  or label and aliases; unknown checks show no invented probability. Server roll
  evidence independently confirmed Investigation uses INT (-1 for this character).
- Receipt/backend affected regression: **46 passed**, including 8 new endpoint
  cases, `work/core-adventure-recovery-backend-final.log`. No new full backend run
  is claimed; Batch 22's 2,040-pass run predates these endpoint tests.
- Recovery/UI integration: **63 passed / 7 files**;
  `work/core-adventure-recovery-ui-verified.log`. Choice-preview affected group:
  **46 passed / 4 files**, `work/core-live-choice-preview.log` (overlapping groups).
  Final full frontend: **1,376 passed / 191 files** in 157.21 seconds,
  `work/core-adventure-recovery-ui-full-verified.log`. An earlier overlapping run
  read changing preview sources and had four stale-module assertions plus one
  combat-page timing failure; the final run used unchanged sources and passed.
  Strict lint/build passed in `work/core-live-choice-preview-{lint,build}.log`.
  OpenAPI (88 paths)/types passed in `work/core-adventure-recovery-{openapi,types}.log`.

The live solo scene, mixed/multiplayer acceptance, final frontend assessment and
overall Goal remain unfinished. No commit, push or deployment was performed.

#### Live narration, earned advancement and private-module room creation — 2026-10-09

- Added optional `LLM_REASONING_EFFORT` to the shared factory; blank/whitespace omits
  the parameter, preserving providers that do not support it. The ignored local
  configuration now uses `low` with the user's `gpt-6.1-sol` and endpoint. No key,
  model, endpoint or 90-second DM timeout was changed by this latency adjustment.
  Factory tests: 3 passed (`work/core-llm-reasoning-config.log`).
- The saved long narration checkpoint produced zero stream chunks before a
  90.01-second default-effort timeout. The otherwise equivalent low-effort probe
  completed in 53.14 seconds; first content arrived at 53.12 seconds, so streaming
  itself did not provide meaningful early feedback. Both probes are read-only:
  `work/core-live-stream-{default,low}.json`. This is a small diagnostic sample,
  not a provider availability or latency guarantee.
- Real saved investigation continuation then completed in 55.31 seconds; the next
  ignition action completed in 75.94 seconds. Beacon `lit=true`, world minute 11
  and the earned level-two milestone persisted. UI advancement produced level 2,
  HP 20 and AC 19 after choosing Defense; level 3 remains gated. Screenshots 17–18.
- Two-user UI acceptance found a release-blocking room path: guests attempted to
  read the host's private module (403), the page stayed on its loading screen, and
  the existing create endpoint would independently reject the same guest. Added
  `/game/rooms/{session_id}/character-setup` with an explicit five-field summary
  (id, name, min/max level, recommended party size). `room_session_id` on character
  creation requires current membership and a matching module. Full module reads
  and standalone creation remain owner-protected; no adventure content is exposed.
  Loading failures now offer error, retry and return-to-room actions; stale loads
  cannot replace the current route's data.
- New integration coverage verifies host/guest summaries, guest create-and-claim,
  denied full-module reads, denied standalone private-module creation, anonymous /
  outsider / departed member denial and module substitution denial. UI coverage
  verifies room metadata, create/claim context, retry and mismatch recovery.
  Real guest creation, ownership, readiness sync and two-player live opening passed;
  screenshot 19 records both players ready. Later turns and shared rest still need
  completion.
- Final full frontend: **1,379 passed / 191 files** in 402.78 seconds with two
  workers, `work/core-room-character-frontend-full-verified.log`. Strict lint/build
  passed, `work/core-room-character-{lint,build}.log`; OpenAPI (89 paths) and types
  regenerated successfully. An initial unconstrained concurrent run had timeouts;
  the simultaneous backend run reported Windows WMI error `0x8007000e`. The local
  server also became unresponsive with a native access-violation message; its
  health check recovered after restarting the isolated process. These are local
  runtime incidents, not provider-outage evidence. The isolated backend full rerun
  completed with **2,055 passed, 8 skipped, 1 failed** in 472.28 seconds. The only
  failure was the stale game-route contract list omitting the previously added
  action-receipt endpoint. Updating that list and rerunning smoke/access/factory
  checks produced **43 passed** in 15.43 seconds. Logs:
  `work/core-room-character-backend-full-verified.log` and
  `work/core-room-character-backend-final.log`. Do not label the first log all-green
  or sum overlapping groups. The eight skips require an absent PostgreSQL URL.
- In the controlled-narrative combat fixture, an actual server crossbow attack hit
  (11 vs AC 10), dealt 5 damage and spent one bolt (20→19). Screenshot 16. The
  preview still assumes a fixed slashing/STR damage template and ignores the
  selected weapon; carry this confirmed presentation defect into the frontend
  assessment. Do not describe this fixture encounter as a live-model combat scene.

#### Further browser acceptance and layout blocker

- Actual 1280×720 multiplayer UI had a **0px-high dialogue panel**: the fixed grid
  row allocation was exhausted by rules/controller/cooperation panels, leaving the
  send button outside its visible hit area. Its accessible tree alone concealed
  the defect. The main stack now sizes rows to their content and scrolls vertically.
  Measured dialogue height became **288px**, and the same visible button delivered
  the first real multiplayer action. Screenshot 20. Focused adventure/style checks
  **23 passed / 3 files**, followed by successful build:
  `work/core-multiplayer-layout-{ui,build}.log`. Full 1,379-pass frontend run precedes
  this CSS-only fix; no additional full run is claimed.
- The host's real Perception check was **15 + 3 = 18 vs DC 12**, and its continuation
  completed before handing the speaker to the guest. A guest-page reload retained
  the shared scene and speaker information. Screenshot 22.
- Guest proposed a short rest; the host saw **1/2** consent and confirmed separately
  (screenshot 23). World time advanced from minute 3 to minute 30; the authored fog
  event interrupted the rest after **27 minutes**, with zero healing/Hit Dice spent
  for both characters. Screenshot 24; persisted rest status is `interrupted`.
- The fixture battle's second actual attack hit **14 vs AC 10** for **5 damage**,
  won the encounter and returned to exploration. Ammunition persisted at 18 and
  `combat_active=false`. The enemy's model decision timed out and used the existing
  fallback, so this does not establish reliable AI tactics. Screenshot 21.
- The solo action interrupted by the local runtime remained pending, expired to
  unknown, loaded the authoritative save and was explicitly acknowledged without
  replay. Its beacon/level/world state was unchanged. A new storage-room inspection
  then requested Investigation: **4 - 1 = 3 vs DC 15**, failure. Real continuation
  preserved uncertainty about safety instead of granting a safe rest. Complete
  safe-rest recovery and mixed human/AI controller acceptance still remain.

Current credential-free state evidence: `work/core-live-acceptance-progress.json`.
The Goal remains active; no commit, push or deployment was performed.

### Final acceptance and handoff (2026-10-09)

- User-selected `gpt-6.1-sol` remains at the replacement endpoint, with optional low
  reasoning effort. Latest actual project-client probe: **4.44 seconds**, DND_READY.
- Real Investigation17-1=16 versusDC15 survived a world-format rejection. The model
  wrote a string instead of a `WorldEntity.state` object; clarified the prompt's
  contract/example, retained strict validation, and continued the same saved dice.
  No manual world-state edits. Focused output/world/control tests: **46 passed**,
  `work/core-live-world-control-final.log` (16.57s).
- Solo beacon remains lit, earned level2/HP20/AC19. Legal long rest: minute31 to511;
  repeated long rest denied by the daily rule; zero-Hit-Dice short rest:511 to571.
  Reload/reopen retained the completed window without advancing time again.
  Screenshots25,27,29. Injured healing/individual Hit Dice are integration-test
  evidence; the live actor was full HP.
- Mixed control: guest delegated the same character, host triggered AI once,
  server Persuasion13-1=12 versus12. The combined request exceeded frontend timeout.
  Guest reclaimed control and continued that result in53.34s. Both clients reloaded;
  identity/owner/dice persisted, speaker returned to host, and the host selector no
  longer offered the guest character. Screenshots26,28. This verifies recovery,
  not consistently fast unattended AI turns.
- Final backend full: **2,056 passed,8 skipped**,459.42s,
  `work/core-final-backend-full.log`. Skips require absent PostgreSQL migration URL.
  Frontend full: **1,379 passed/191files**; subsequent CSS-only repair:23 focused
  cases plus build. Strict lint and89-path OpenAPI/types passed. Counts overlap.
- Frontend assessment delivers observed problems, player-decision impact, priorities,
  implementation scope and acceptance tasks, plus interactive exploration/combat/
  shared-decision sketches. It labels fixed-narrative combat evidence explicitly.
- Original requirement audit is complete: versioned rules/house rules and old saves;
  authoritative actions/checks/reactions and recovery; persistent world/time/rest/
  earned progression; shared human/AI control; preserved combat/network/save paths;
  appropriate regression and frontend game-design report. The user-facing report
  records evidence and limitations for each, without claiming full 2014 coverage.
- Remaining product backlog: model pacing, selected-weapon preview, log ordering,
  unavailable-action explanations, onboarding and presentation. Full optional rules,
  complex grapple movement/release, every mixed-type reaction, production concurrency
  and public release remain outside this bounded refactor. No commit/push/deployment.

### Original check implementation trace (historical)

Trace these integration points before editing:
- `game_exploration_service._persist_last_turn` stores checks/choices and advances the
  multiplayer speaker even when a check is pending; retain the actor through resolution.
- `DialogueChoices.jsx` currently creates a local pending check from generated choice
  tags without calling `/action`. Bind those choices to server-issued check IDs (or route
  them through adjudication); never accept an arbitrary client DC as a new check.
- `/game/skill-check` must consume a persisted proposal, generate dice server-side,
  preserve requested advantage/disadvantage, spend optional resources only once, and
  return the same stored result on retry. Old saved `last_turn.needs_check` needs a safe
  compatibility path, while free-standing checks with no server proposal must fail.
- `useSkillCheck` currently rolls client dice and returns a string; `useAdventureActions`
  sends that string as `system_action`. Replace with an authoritative resolution ID and
  server-authored continuation, keeping recovery possible if the model fails afterward.
- `/action` already has idempotency records and before_commit hooks. Tie completion of
  a resolution to the same business transaction, reject forged system continuations,
  block conflicting actions while a check/reaction is pending, and serialize same-session
  mutations within the current single-worker deployment boundary.
- Keep 3D animation honest: show the server result. Existing `diceRoller.js` has no
  fixed-result option and uses random fallback; don't silently display a different roll.
- Keep private checks/results out of shared snapshots and broadcasts.
