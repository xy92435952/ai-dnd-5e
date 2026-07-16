# ESLint Zero and Documentation Baseline Design

> Date: 2026-07-16
> Status: draft for user review
> Scope: frontend maintainability and repository documentation accuracy

## 1. Objective

Make the frontend lint gate strict and clean, then update repository-maintained
documentation to describe the verified state of the resulting commit.

The batch is complete only when:

1. all 16 current ESLint errors are resolved;
2. all 13 current ESLint warnings are resolved;
3. `npm run lint -- --max-warnings 0` exits successfully;
4. behavior-sensitive changes have focused regression coverage;
5. the full frontend test suite and production build pass; and
6. maintained baseline documents report the final commit and fresh test counts.

This is a structural cleanup. It must not reach zero by broadly disabling rules,
ignoring application files, or converting warnings into hidden debt.

## 2. Current Findings

The verified starting point is 29 lint findings: 16 errors and 13 warnings.

### 2.1 Errors

- Four CLI-oriented test files use Node's `process` global while the current
  flat ESLint configuration declares only browser globals.
- `CharacterCreateStepFeats.test.jsx` mutates an outer variable while its mock
  component renders, which violates React's render-purity rule.
- `CombatHudSkillBar.test.jsx` retains five unused `container` bindings.

### 2.2 Warnings

- Four component modules export non-component helpers, triggering React Fast
  Refresh warnings:
  - dialogue-history conversion;
  - dice-result normalization and 3D dice runtime;
  - tutorial markup/progress helpers; and
  - combat concentration-label formatting.
- `Tutorial.jsx`, `PrepareSpellsModal.jsx`, `CharacterCreate.jsx`, and `Home.jsx`
  have incomplete Hook dependency lists.
- `InventoryPanel.jsx` creates an unstable fallback value before a memoized
  calculation.

### 2.3 Documentation drift

- `AGENTS.md` and `docs/state-reliability-roadmap.md` report an older commit and
  older backend/frontend test totals.
- `doc/Update_Roadmap.md` still lists a design-preview lint exclusion as future
  work even though the ESLint ignore configuration already contains it.

The final documentation values are intentionally not hard-coded in this design.
They must be collected from the final implementation commit's verification run.

## 3. Chosen Approach

Fix each finding at its ownership boundary:

- configuration describes execution environments;
- tests observe state without mutating during React render;
- component files export components only;
- reusable pure logic lives in utility modules; and
- Hook dependencies accurately describe the values used by the effect or memo.

This gives the repository a maintainable zero-warning gate without weakening
the lint policy.

## 4. ESLint Environment Boundary

Keep browser globals as the application default. Add a narrow flat-config
override for only the four Node-executed CLI test files:

- `frontend/src/__tests__/featherFallBrowserSmoke.test.js`
- `frontend/src/__tests__/stage7EvidenceVerifier.test.js`
- `frontend/src/__tests__/stage7PostdeployHealthcheck.test.js`
- `frontend/src/__tests__/stage8ComprehensiveGate.test.js`

The override declares the required Node globals through the existing `globals`
dependency. It does not enable Node globals for browser source or for every
frontend test.

No lint rule is disabled for this batch. Existing generated/design-preview
ignores remain unchanged unless verification proves they are inaccurate.

## 5. Test Harness Cleanup

### 5.1 Character-create feat state

Replace the render-time assignment in each local state harness with a DOM
observation probe that serializes the current `chosenFeats` value. Assertions
read and parse that rendered probe after interactions. This observes React state
without mutating outer scope or invoking an observation callback during render,
while the component continues to receive the same props as production code.

The test must continue to prove the original behavior: feat selections and
related state are propagated correctly. The cleanup must not reduce assertions
merely to satisfy the rule.

### 5.2 Combat HUD skill bar

Remove the five unused render-result bindings. Keep the renders and assertions
that exercise the skill bar unchanged.

These are test-only changes and should not alter production bundles.

## 6. Fast Refresh Module Boundaries

React component modules should export React components only. Move current pure
helpers into colocated utility modules, preserving their public behavior and
giving each helper a direct unit-testable import path.

The planned ownership is:

- dialogue-history transformation moves from `DialogueHistoryView.jsx` to an
  adventure/dialogue-history utility;
- dice normalization and 3D dice execution move from `DiceRollerOverlay.jsx` to
  a dice utility/runtime module;
- tutorial markup rendering and progress calculation move from `Tutorial.jsx`
  to a tutorial utility; and
- concentration-label formatting moves from `CombatHudSlots.jsx` to a combat
  presentation utility.

Existing imports and tests that consume these helpers will move to the utility
entry points. Compatibility re-exports from component files are not retained,
because they would preserve the Fast Refresh warning.

Pure logic remains independent of React. Browser-only runtime work may stay in a
dedicated runtime utility, but it must not execute merely because a test imports
the module.

## 7. Hook Dependency Corrections

Hook warnings are behavior-sensitive. Each fix follows this sequence:

1. capture the current intended behavior in a focused test when coverage is
   absent or indirect;
2. identify the actual value lifetime expected by the component;
3. stabilize callbacks or derived collections with `useCallback`/`useMemo`
   where identity is semantically relevant; and
4. declare the complete dependency list.

The batch covers:

- tutorial step-dependent effects;
- prepared-spell name derivation;
- inventory equipment fallback stability;
- character-create data loading and available spell/cantrip collections; and
- home-page game reset behavior.

Blindly appending dependencies is not sufficient if it creates repeated API
loads, resets user state, or produces render loops. If a dependency should not
retrigger an effect, the underlying function or state boundary must be made
stable and the reason captured in the implementation tests.

No `eslint-disable` comment is added for these warnings.

## 8. Testing and Verification

Implementation follows test-driven development for behavior-sensitive changes.

### 8.1 Focused tests

- add or adjust utility tests before extracting component helpers;
- add regression tests for Hook changes that can affect loading, resets,
  selected values, or effect invocation counts;
- run the existing feat and combat HUD test files after their harness cleanup;
  and
- run the Stage 7/8 CLI test files after applying the Node environment override.

For pure moves already covered by direct tests, changing the import to the new
utility path is the initial failing step: the test fails until the new ownership
module exists.

### 8.2 Final gates

Run, in order:

1. `npm run lint -- --max-warnings 0` in `frontend`;
2. the complete frontend Vitest suite;
3. the Vite production build;
4. relevant OpenAPI/TypeScript contract diff or status checks;
5. the complete backend pytest suite if repository documentation reports its
   count as current for the final commit; and
6. `git diff --check` plus a clean worktree check.

The existing Vite large-chunk advisory is recorded if it remains, but it is not
an ESLint finding and is outside this batch unless the build fails.

## 9. Documentation Synchronization

Documentation is updated only after final code verification so it cannot
advertise intermediate counts. The implementation sequence is:

1. commit the lint/configuration/refactor/test changes;
2. run the final gates on that implementation commit;
3. record that verified implementation commit and the observed test totals in
   the maintained documents; and
4. commit the documentation synchronization separately.

This avoids a self-referential document commit hash while keeping the claimed
code baseline reproducible.

Update:

- `AGENTS.md` with the verified implementation commit baseline, current phase
  summary, and fresh backend/frontend verification totals;
- `docs/state-reliability-roadmap.md` with the matching verified totals and the
  lint-zero result; and
- `doc/Update_Roadmap.md` to close the already-completed design-preview ignore
  item and reflect the strict lint gate.

Where a document distinguishes local verification from public deployment
evidence, preserve that distinction. A local lint/test/build pass does not prove
public Stage 8 health, deterministic public multiplayer synchronization, or
PostgreSQL production migration readiness.

## 10. Failure and Rollback Rules

- If a Hook fix causes a render loop, duplicate network request, or state reset,
  revert that local approach and repair the ownership/lifetime boundary before
  proceeding.
- If helper extraction creates a circular dependency, move the pure helper
  farther down the dependency graph rather than re-exporting it from a component.
- If a test count changes, document the observed final count rather than the
  expected count from this design.
- Documentation must not claim a gate passed unless the corresponding command
  was run successfully on the implementation commit.

All changes are source-compatible refactors or test/configuration corrections.
There is no database migration and no API contract change.

## 11. Non-goals

This batch does not include:

- public deployment or Stage 8 public evidence generation;
- PostgreSQL seed/reset or real-data migration proof;
- Vite chunk splitting or bundle-size optimization;
- broad `CharacterCreate` architectural decomposition beyond the dependency
  corrections required for lint correctness;
- replacing the frontend test framework or ESLint configuration style;
- backend feature work; or
- pushing to GitHub without separate user authorization.

## 12. Completion Criteria

The work is ready to merge only when:

1. ESLint reports zero errors and zero warnings under `--max-warnings 0`;
2. no new ignore, blanket rule suppression, or component-file compatibility
   re-export hides a finding;
3. focused regressions demonstrate preserved behavior for test harness, helper,
   and Hook changes;
4. the full frontend suite and production build pass;
5. every test total or implementation commit hash written into documentation
   comes from fresh final verification;
6. local results are not presented as public deployment evidence; and
7. the implementation branch is reviewed before merge into `main`.
