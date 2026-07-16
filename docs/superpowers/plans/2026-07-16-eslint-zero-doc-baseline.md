# ESLint Zero and Documentation Baseline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate all 16 frontend ESLint errors and 13 warnings without suppressions, preserve behavior through focused regressions, and synchronize maintained documentation to the verified implementation commit.

**Architecture:** Execution-environment differences are expressed through a narrow flat-config override; render-purity and unused-variable errors are fixed in their tests. Non-component exports move from React component modules into focused utilities, and Hook dependency fixes stabilize the values whose lifetimes matter instead of hiding warnings.

**Tech Stack:** React 19, Vite 8, ESLint 9 flat config, eslint-plugin-react-hooks 7, eslint-plugin-react-refresh, Vitest 4, Testing Library, Zustand, FastAPI/pytest verification.

## Global Constraints

- The final command `npm run lint -- --max-warnings 0` must report zero errors and zero warnings.
- Do not add an ESLint ignore, blanket rule suppression, file-level suppression, or compatibility re-export from a component module.
- Preserve the current UI, API, database, and WebSocket contracts; this batch has no backend feature or schema change.
- Behavior-sensitive fixes use a red/green cycle; the existing failing lint gate is valid red evidence for dependency/configuration-only changes.
- Documentation records the verified implementation commit, not the later documentation commit, to avoid a self-referential hash.
- Local gates must remain explicitly distinct from public Stage 8 evidence, PostgreSQL real-data migration proof, and production readiness.
- Do not push to GitHub without separate user authorization.

## File Responsibility Map

- `frontend/eslint.config.js` — browser default plus the exact Node-test environment override.
- `frontend/src/utils/dialogueHistory.js` — pure conversion of restored game logs to dialogue-history entries.
- `frontend/src/utils/diceRoller.js` — DiceBox lifetime, pending-roll coordination, normalization, and roll execution.
- `frontend/src/utils/tutorialMarkup.js` — allowlisted tutorial markup conversion to React nodes without becoming a component module.
- `frontend/src/utils/tutorialProgress.js` — defensive local-storage progress count.
- `frontend/src/utils/combatConcentration.js` — concentration label normalization for the combat HUD.
- Existing `.jsx` modules — React components only, importing the new utilities.
- Existing focused tests plus new utility tests — preserve the moved logic and state/effect behavior.
- `AGENTS.md`, `docs/state-reliability-roadmap.md`, `doc/Update_Roadmap.md` — verified baseline and lint-gate status.

---

### Task 1: Clear environment and test-only ESLint errors

**Files:**
- Modify: `frontend/eslint.config.js`
- Modify: `frontend/src/components/character-create/__tests__/CharacterCreateStepFeats.test.jsx`
- Modify: `frontend/src/components/combat/__tests__/CombatHudSkillBar.test.jsx`
- Verify: `frontend/src/__tests__/featherFallBrowserSmoke.test.js`
- Verify: `frontend/src/__tests__/stage7EvidenceVerifier.test.js`
- Verify: `frontend/src/__tests__/stage7PostdeployHealthcheck.test.js`
- Verify: `frontend/src/__tests__/stage8ComprehensiveGate.test.js`

**Interfaces:**
- Consumes: ESLint's existing `globals` package and the current browser-default flat configuration.
- Produces: Node globals for only the four listed CLI test files; no production interface.

- [ ] **Step 1: Reproduce the exact failing lint slice**

Run from `frontend`:

```powershell
npx eslint eslint.config.js src/__tests__/featherFallBrowserSmoke.test.js src/__tests__/stage7EvidenceVerifier.test.js src/__tests__/stage7PostdeployHealthcheck.test.js src/__tests__/stage8ComprehensiveGate.test.js src/components/character-create/__tests__/CharacterCreateStepFeats.test.jsx src/components/combat/__tests__/CombatHudSkillBar.test.jsx --max-warnings 0
```

Expected: exit 1 with nine `process is not defined` errors, two `react-hooks/globals` errors, and five `no-unused-vars` errors.

- [ ] **Step 2: Add the exact Node environment override**

Append a second config object after the existing `**/*.{js,jsx}` object:

```js
{
  files: [
    'src/__tests__/featherFallBrowserSmoke.test.js',
    'src/__tests__/stage7EvidenceVerifier.test.js',
    'src/__tests__/stage7PostdeployHealthcheck.test.js',
    'src/__tests__/stage8ComprehensiveGate.test.js',
  ],
  languageOptions: {
    globals: globals.node,
  },
},
```

Do not change the browser globals or existing rules.

- [ ] **Step 3: Replace render-time outer mutation with a DOM state probe**

Add this helper above the feat-test `describe` block:

```jsx
function ChosenFeatsProbe({ value }) {
  return <output data-testid="chosen-feats-probe">{JSON.stringify(value)}</output>
}

function readChosenFeats() {
  return JSON.parse(screen.getByTestId('chosen-feats-probe').textContent)
}
```

In each local `Harness`, remove `let latestFeats = []` and the assignment
`latestFeats = chosenFeats`, then render the component and probe together:

```jsx
return (
  <>
    <CharacterCreateStepFeats ctx={makeCtx(chosenFeats, setChosenFeats)} />
    <ChosenFeatsProbe value={chosenFeats} />
  </>
)
```

For the Resilient case, keep its existing `optionOverrides` argument in the
`makeCtx(...)` call. Replace every `latestFeats` assertion with
`readChosenFeats()` while preserving the expected payloads.

- [ ] **Step 4: Remove unused Combat HUD render bindings**

Replace each of the five forms:

```jsx
const { container } = render(<CombatHudSkillBar {...props} />)
```

with:

```jsx
render(<CombatHudSkillBar {...props} />)
```

Do not change the render props or assertions.

- [ ] **Step 5: Run the focused tests and lint slice**

Run from `frontend`:

```powershell
npm test -- src/__tests__/featherFallBrowserSmoke.test.js src/__tests__/stage7EvidenceVerifier.test.js src/__tests__/stage7PostdeployHealthcheck.test.js src/__tests__/stage8ComprehensiveGate.test.js src/components/character-create/__tests__/CharacterCreateStepFeats.test.jsx src/components/combat/__tests__/CombatHudSkillBar.test.jsx
npx eslint eslint.config.js src/__tests__/featherFallBrowserSmoke.test.js src/__tests__/stage7EvidenceVerifier.test.js src/__tests__/stage7PostdeployHealthcheck.test.js src/__tests__/stage8ComprehensiveGate.test.js src/components/character-create/__tests__/CharacterCreateStepFeats.test.jsx src/components/combat/__tests__/CombatHudSkillBar.test.jsx --max-warnings 0
```

Expected: all six test files pass and ESLint exits 0 with no findings.

- [ ] **Step 6: Commit the test/configuration cleanup**

```powershell
git add frontend/eslint.config.js frontend/src/components/character-create/__tests__/CharacterCreateStepFeats.test.jsx frontend/src/components/combat/__tests__/CombatHudSkillBar.test.jsx
git commit -m "test: clear frontend lint errors"
```

---

### Task 2: Extract dialogue-history and concentration presentation utilities

**Files:**
- Create: `frontend/src/utils/dialogueHistory.js`
- Create: `frontend/src/utils/combatConcentration.js`
- Create: `frontend/src/utils/__tests__/combatConcentration.test.js`
- Modify: `frontend/src/components/DialogueHistoryView.jsx`
- Modify: `frontend/src/components/__tests__/DialogueHistoryView.test.jsx`
- Modify: `frontend/src/components/combat/CombatHudSlots.jsx`
- Test: `frontend/src/components/combat/__tests__/CombatHudSlots.test.jsx`

**Interfaces:**
- Produces: `logsToHistoryEntries(logs = [], player)` and `formatConcentrationLabel(value)`.
- Consumes: `formatAdventureDiceLog(diceResult)` from `frontend/src/utils/adventureDiceLog.js`.

- [ ] **Step 1: Redirect tests to the desired utility interfaces**

Change the dialogue-history test imports to:

```js
import DialogueHistoryView from '../DialogueHistoryView'
import { logsToHistoryEntries } from '../../utils/dialogueHistory'
```

Create `frontend/src/utils/__tests__/combatConcentration.test.js`:

```js
import { describe, expect, it } from 'vitest'
import { formatConcentrationLabel } from '../combatConcentration'

describe('formatConcentrationLabel', () => {
  it('normalizes ready-spell prefixes without changing ordinary concentration', () => {
    expect(formatConcentrationLabel('Ready Spell: Magic Missile')).toBe('准备法术 Magic Missile')
    expect(formatConcentrationLabel('准备法术: Shield')).toBe('准备法术 Shield')
    expect(formatConcentrationLabel('Bless')).toBe('Bless')
    expect(formatConcentrationLabel('')).toBe('')
  })
})
```

- [ ] **Step 2: Verify the new modules are genuinely missing**

Run from `frontend`:

```powershell
npm test -- src/components/__tests__/DialogueHistoryView.test.jsx src/utils/__tests__/combatConcentration.test.js
```

Expected: FAIL because `dialogueHistory` and `combatConcentration` cannot be resolved.

- [ ] **Step 3: Move dialogue conversion into its utility**

Move these functions unchanged from `DialogueHistoryView.jsx` into
`frontend/src/utils/dialogueHistory.js`:

```text
hasDiceResult
diceRows
diceRowToHistoryEntry
appendDiceEntries
logsToHistoryEntries
stripJsonWrapper
```

The new file begins with:

```js
import { formatAdventureDiceLog } from './adventureDiceLog'
```

Only `logsToHistoryEntries` is exported. Remove the old helper definitions and
the `formatAdventureDiceLog` import from `DialogueHistoryView.jsx`, then import:

```js
import { logsToHistoryEntries } from '../utils/dialogueHistory'
```

The component's `useMemo` call remains:

```js
const allEntries = useMemo(
  () => logsToHistoryEntries(session?.logs || [], player),
  [session, player],
)
```

- [ ] **Step 4: Move concentration label normalization into its utility**

Create `frontend/src/utils/combatConcentration.js` with the existing prefix
array and function body from `CombatHudSlots.jsx`:

```js
const READY_SPELL_CONCENTRATION_PREFIXES = [
  '准备法术: ',
  '准备法术：',
  'Ready Spell: ',
]

export function formatConcentrationLabel(value) {
  const text = String(value || '').trim()
  if (!text) return ''
  const prefix = READY_SPELL_CONCENTRATION_PREFIXES.find(item => text.startsWith(item))
  if (!prefix) return text
  const spellName = text.slice(prefix.length).trim()
  return spellName ? `准备法术 ${spellName}` : '准备法术'
}
```

Remove those definitions from `CombatHudSlots.jsx` and add:

```js
import { formatConcentrationLabel } from '../../utils/combatConcentration'
```

- [ ] **Step 5: Run focused tests and strict file lint**

Run from `frontend`:

```powershell
npm test -- src/components/__tests__/DialogueHistoryView.test.jsx src/components/combat/__tests__/CombatHudSlots.test.jsx src/utils/__tests__/combatConcentration.test.js
npx eslint src/components/DialogueHistoryView.jsx src/components/__tests__/DialogueHistoryView.test.jsx src/components/combat/CombatHudSlots.jsx src/components/combat/__tests__/CombatHudSlots.test.jsx src/utils/dialogueHistory.js src/utils/combatConcentration.js src/utils/__tests__/combatConcentration.test.js --max-warnings 0
```

Expected: three files pass; ESLint exits 0 with no Fast Refresh warning.

- [ ] **Step 6: Commit the presentation utility boundaries**

```powershell
git add frontend/src/utils/dialogueHistory.js frontend/src/utils/combatConcentration.js frontend/src/utils/__tests__/combatConcentration.test.js frontend/src/components/DialogueHistoryView.jsx frontend/src/components/__tests__/DialogueHistoryView.test.jsx frontend/src/components/combat/CombatHudSlots.jsx
git commit -m "refactor: separate component presentation helpers"
```

---

### Task 3: Extract the shared dice runtime from the React component

**Files:**
- Create: `frontend/src/utils/diceRoller.js`
- Modify: `frontend/src/components/DiceRollerOverlay.jsx`
- Modify: `frontend/src/components/__tests__/DiceRollerOverlay.test.jsx`
- Modify: `frontend/src/hooks/useCombatAttackFlow.js`
- Modify: `frontend/src/hooks/useCombatDeathSave.js`
- Modify: `frontend/src/hooks/useCombatPageActions.js`
- Modify: `frontend/src/hooks/useCombatPlayerActions.js`
- Modify: `frontend/src/hooks/useCombatSpecialActions.js`
- Modify: `frontend/src/hooks/useCombatSpellFlow.js`
- Modify: `frontend/src/hooks/useCombatTurnControls.js`
- Modify: `frontend/src/hooks/useSkillCheck.js`
- Modify: the matching nine hook tests under `frontend/src/hooks/__tests__/`
- Modify: `frontend/src/pages/__tests__/Adventure.smoke.test.jsx`
- Modify: `frontend/src/pages/__tests__/Combat.smoke.test.jsx`

**Interfaces:**
- Produces: `normalizeDiceRollResult(results, faces = 20, count = 1)`, `rollDice3D(faces = 20, count = 1)`, `clearDiceBox()`, `getPendingRollConfig(fallback = null)`, and `completePendingDiceRoll(config)`.
- Consumes: `useGameStore.getState().showDicePrompt({ faces, count })` and the persistent DOM container `#dice-roller-persistent`.

- [ ] **Step 1: Point the normalization regression at the new owner**

Change only the named import in `DiceRollerOverlay.test.jsx`:

```js
import { normalizeDiceRollResult } from '../../utils/diceRoller'
import DiceRollerOverlay from '../DiceRollerOverlay'
```

- [ ] **Step 2: Verify the desired dice utility is missing**

Run from `frontend`:

```powershell
npm test -- src/components/__tests__/DiceRollerOverlay.test.jsx
```

Expected: FAIL because `../../utils/diceRoller` cannot be resolved.

- [ ] **Step 3: Move the DiceBox runtime and define the component bridge**

Move module state and functions from `DiceRollerOverlay.jsx` into
`frontend/src/utils/diceRoller.js`: `diceBoxInstance`, `initPromise`, the HMR
disposer, `ensureDiceBox`, pending resolve/config state,
`normalizeDiceRollResult`, `extractRollValues`, `rollDice3D`, and `_executeRoll`.
Import the store at the top:

```js
import { useGameStore } from '../store/gameStore'
```

Rename `_executeRoll` to the private `executeRoll` and add these complete bridge
functions:

```js
export function clearDiceBox() {
  if (!diceBoxInstance) return
  try { diceBoxInstance.clear() } catch {}
}

export function getPendingRollConfig(fallback = null) {
  return _pendingRollConfig || fallback
}

export async function completePendingDiceRoll(config) {
  if (!config) return null
  const result = await executeRoll(config.faces, config.count || 1)
  const resolve = _pendingRollResolve
  _pendingRollResolve = null
  _pendingRollConfig = null
  resolve?.(result)
  return result
}
```

Use `clearDiceBox()` inside the HMR disposer. The existing DiceBox options,
fallback random rolls, result bounding, timeout, and warning behavior remain
unchanged.

In `DiceRollerOverlay.jsx`, retain React/store imports and import:

```js
import {
  clearDiceBox,
  completePendingDiceRoll,
  getPendingRollConfig,
} from '../utils/diceRoller'
```

Replace every direct `diceBoxInstance.clear()` block with `clearDiceBox()`. The
throw handler becomes:

```js
const handleThrow = async () => {
  if (phase !== 'waiting') return
  const currentPrompt = getPendingRollConfig(dicePrompt)
  if (!currentPrompt) return

  setPhase('rolling')
  hideDicePrompt()
  await completePendingDiceRoll(currentPrompt)
}
```

- [ ] **Step 4: Redirect every dice consumer and mock**

In the eight production hooks, replace:

```js
import { rollDice3D } from '../components/DiceRollerOverlay'
```

with:

```js
import { rollDice3D } from '../utils/diceRoller'
```

In these hook tests, change every mock/import path from
`../../components/DiceRollerOverlay` to `../../utils/diceRoller`:

```text
useCombatAttackFlow.test.js
useCombatDeathSave.test.js
useCombatPageActions.test.js
useCombatPlayerActions.test.js
useCombatSpecialActions.test.js
useCombatSpellFlow.test.js
useCombatTurnControls.test.js
useSkillCheck.bardic.test.js
useSkillCheck.test.js
```

In both page smoke tests, keep the component mock as default-only:

```js
vi.mock('../../components/DiceRollerOverlay', () => ({
  default: () => null,
}))
```

and add the runtime mock:

```js
vi.mock('../../utils/diceRoller', () => ({
  rollDice3D: rollDice3DMock,
}))
```

- [ ] **Step 5: Run the dice component, consumers, and page regressions**

Run from `frontend`:

```powershell
npm test -- src/components/__tests__/DiceRollerOverlay.test.jsx src/hooks/__tests__/useCombatAttackFlow.test.js src/hooks/__tests__/useCombatDeathSave.test.js src/hooks/__tests__/useCombatPageActions.test.js src/hooks/__tests__/useCombatPlayerActions.test.js src/hooks/__tests__/useCombatSpecialActions.test.js src/hooks/__tests__/useCombatSpellFlow.test.js src/hooks/__tests__/useCombatTurnControls.test.js src/hooks/__tests__/useSkillCheck.bardic.test.js src/hooks/__tests__/useSkillCheck.test.js src/pages/__tests__/Adventure.smoke.test.jsx src/pages/__tests__/Combat.smoke.test.jsx
npx eslint src/utils/diceRoller.js src/components/DiceRollerOverlay.jsx src/components/__tests__/DiceRollerOverlay.test.jsx src/hooks src/pages/__tests__/Adventure.smoke.test.jsx src/pages/__tests__/Combat.smoke.test.jsx --max-warnings 0
```

Expected: all 12 selected files pass; ESLint exits 0 and the two component-file
Fast Refresh warnings are gone.

- [ ] **Step 6: Commit the dice runtime boundary**

```powershell
git add frontend/src/utils/diceRoller.js frontend/src/components/DiceRollerOverlay.jsx frontend/src/components/__tests__/DiceRollerOverlay.test.jsx frontend/src/hooks frontend/src/pages/__tests__/Adventure.smoke.test.jsx frontend/src/pages/__tests__/Combat.smoke.test.jsx
git commit -m "refactor: separate shared dice runtime"
```

---

### Task 4: Extract tutorial utilities and stabilize Home/Tutorial effects

**Files:**
- Create: `frontend/src/utils/tutorialMarkup.js`
- Create: `frontend/src/utils/tutorialProgress.js`
- Create: `frontend/src/utils/__tests__/tutorialMarkup.test.jsx`
- Create: `frontend/src/utils/__tests__/tutorialProgress.test.js`
- Modify: `frontend/src/components/Tutorial.jsx`
- Modify: `frontend/src/pages/Home.jsx`
- Modify: `frontend/src/pages/__tests__/Home.responsive.test.jsx`
- Test: `frontend/src/components/__tests__/Tutorial.test.jsx`

**Interfaces:**
- Produces: `renderTutorialMarkup(markup)` and `getTutorialProgress()`.
- Consumes: browser `DOMParser`/`localStorage`; falls back safely when unavailable or malformed.

- [ ] **Step 1: Add direct utility regressions before moving code**

Create `frontend/src/utils/__tests__/tutorialMarkup.test.jsx`:

```jsx
import { describe, expect, it } from 'vitest'
import { render } from '@testing-library/react'
import { renderTutorialMarkup } from '../tutorialMarkup'

describe('renderTutorialMarkup', () => {
  it('keeps allowlisted markup and removes executable markup', () => {
    const { container } = render(
      <div>{renderTutorialMarkup('Use <span class="coach-highlight">cover</span><br/><script>bad()</script>')}</div>,
    )

    expect(container.querySelector('.coach-highlight')).toHaveTextContent('cover')
    expect(container.querySelectorAll('br')).toHaveLength(1)
    expect(container).not.toHaveTextContent('bad()')
  })
})
```

Create `frontend/src/utils/__tests__/tutorialProgress.test.js`:

```js
import { afterEach, describe, expect, it } from 'vitest'
import { getTutorialProgress } from '../tutorialProgress'

describe('getTutorialProgress', () => {
  afterEach(() => localStorage.removeItem('tutorial_progress'))

  it('counts saved chapters and tolerates malformed storage', () => {
    localStorage.setItem('tutorial_progress', JSON.stringify({ intro: 'done', create: 'done' }))
    expect(getTutorialProgress()).toBe(2)
    localStorage.setItem('tutorial_progress', '{bad json')
    expect(getTutorialProgress()).toBe(0)
  })
})
```

- [ ] **Step 2: Verify both new utility imports fail**

Run from `frontend`:

```powershell
npm test -- src/utils/__tests__/tutorialMarkup.test.jsx src/utils/__tests__/tutorialProgress.test.js
```

Expected: FAIL because both utility modules are missing.

- [ ] **Step 3: Move tutorial markup rendering without creating another component file**

Create `frontend/src/utils/tutorialMarkup.js` by moving
`TUTORIAL_ALLOWED_MARKUP_CLASSES`, `renderTutorialMarkupNodes`, and
`renderTutorialMarkup` from `Tutorial.jsx`. Replace JSX construction with
`createElement` so this pure utility does not look like a component module:

```js
import { createElement, Fragment } from 'react'

const TUTORIAL_ALLOWED_MARKUP_CLASSES = new Set(['coach-highlight', 'coach-key'])

function renderTutorialMarkupNodes(nodes, keyPrefix = 'tutorial-markup') {
  return Array.from(nodes).map((node, index) => {
    const key = `${keyPrefix}-${index}`
    if (node.nodeType === 3) return node.textContent
    if (node.nodeType !== 1) return null

    const tag = node.tagName.toLowerCase()
    if (tag === 'script' || tag === 'style') return null
    if (tag === 'br') return createElement('br', { key })

    const children = renderTutorialMarkupNodes(node.childNodes, key)
    if (tag === 'span') {
      const className = Array.from(node.classList).find(item => (
        TUTORIAL_ALLOWED_MARKUP_CLASSES.has(item)
      ))
      return className
        ? createElement('span', { key, className }, children)
        : createElement(Fragment, { key }, children)
    }
    if (tag === 'i' || tag === 'em') return createElement('i', { key }, children)
    return createElement(Fragment, { key }, children)
  })
}

export function renderTutorialMarkup(markup) {
  if (!markup) return null
  const text = String(markup)
  if (!text.includes('<')) return text
  if (typeof DOMParser === 'undefined') {
    return text.replace(/<br\s*\/?>/gi, '\n').replace(/<[^>]*>/g, '')
  }
  const doc = new DOMParser().parseFromString(text, 'text/html')
  return renderTutorialMarkupNodes(doc.body.childNodes)
}
```

Remove `Fragment` and the moved definitions from `Tutorial.jsx`, and import:

```js
import { renderTutorialMarkup } from '../utils/tutorialMarkup'
```

- [ ] **Step 4: Move progress reading and correct the tutorial step effect**

Create `frontend/src/utils/tutorialProgress.js`:

```js
export function getTutorialProgress() {
  try {
    const raw = JSON.parse(localStorage.getItem('tutorial_progress') || '{}')
    return Object.keys(raw).length
  } catch {
    return 0
  }
}
```

Remove `getTutorialProgress` from `Tutorial.jsx`. In the enter/leave effect,
replace `[chapterId, stepIdx]` with `[step]`, because the effect reads only the
current immutable step object and its callbacks/unlock payload.

- [ ] **Step 5: Update Home ownership and keep initialization single-shot**

Change Home imports to:

```js
import { TutorialEntryCard, TutorialHost } from '../components/Tutorial'
import { getTutorialProgress } from '../utils/tutorialProgress'
```

Move the two one-time API loaders into the initialization effect and include the
stable Zustand action dependency:

```js
useEffect(() => {
  resetGame()

  const loadModules = async () => {
    try { setModules(await modulesApi.list()) } catch (e) { console.error(e) }
  }
  const loadSessions = async () => {
    try { setSessions(await gameApi.listSessions()) } catch (e) { console.error(e) }
  }

  loadModules()
  loadSessions()
}, [resetGame])
```

Delete the old component-level `loadModules` and `loadSessions` functions.

In `Home.responsive.test.jsx`, remove `getTutorialProgress` from the Tutorial
component mock and add:

```js
vi.mock('../../utils/tutorialProgress', () => ({
  getTutorialProgress: getTutorialProgressMock,
}))
```

In the first Home test, after content loads, add:

```js
expect(modulesListMock).toHaveBeenCalledTimes(1)
expect(sessionsListMock).toHaveBeenCalledTimes(1)
```

- [ ] **Step 6: Run tutorial/Home regressions and strict lint**

Run from `frontend`:

```powershell
npm test -- src/utils/__tests__/tutorialMarkup.test.jsx src/utils/__tests__/tutorialProgress.test.js src/components/__tests__/Tutorial.test.jsx src/pages/__tests__/Home.responsive.test.jsx
npx eslint src/utils/tutorialMarkup.js src/utils/tutorialProgress.js src/utils/__tests__/tutorialMarkup.test.jsx src/utils/__tests__/tutorialProgress.test.js src/components/Tutorial.jsx src/components/__tests__/Tutorial.test.jsx src/pages/Home.jsx src/pages/__tests__/Home.responsive.test.jsx --max-warnings 0
```

Expected: four selected files pass; ESLint exits 0 with no tutorial Fast Refresh,
tutorial dependency, or Home dependency warning.

- [ ] **Step 7: Commit tutorial and Home lifetime boundaries**

```powershell
git add frontend/src/utils/tutorialMarkup.js frontend/src/utils/tutorialProgress.js frontend/src/utils/__tests__/tutorialMarkup.test.jsx frontend/src/utils/__tests__/tutorialProgress.test.js frontend/src/components/Tutorial.jsx frontend/src/pages/Home.jsx frontend/src/pages/__tests__/Home.responsive.test.jsx
git commit -m "refactor: separate tutorial utilities"
```

---

### Task 5: Correct the remaining Hook dependency lifetimes

**Files:**
- Modify: `frontend/src/components/adventure/PrepareSpellsModal.jsx`
- Test: `frontend/src/components/adventure/__tests__/PrepareSpellsModal.test.jsx`
- Modify: `frontend/src/components/inventory/InventoryPanel.jsx`
- Test: `frontend/src/components/inventory/__tests__/InventoryPanel.test.jsx`
- Modify: `frontend/src/pages/CharacterCreate.jsx`
- Modify: `frontend/src/pages/__tests__/CharacterCreate.smoke.test.jsx`

**Interfaces:**
- Produces: stable option loading and choice-pruning effects with unchanged component props and API calls.
- Consumes: `buildCharacterCreateModel`, `pruneUnavailableChoices`, `charactersApi.options`, and Zustand's stable `setSelectedModule` action.

- [ ] **Step 1: Preserve loading call-count behavior in the character-create regression**

In `CharacterCreate.smoke.test.jsx`, extend the first test after the page loads:

```js
expect(moduleGetMock).toHaveBeenCalledTimes(1)
expect(optionsMock).toHaveBeenCalledTimes(1)
```

Run from `frontend`:

```powershell
npm test -- src/pages/__tests__/CharacterCreate.smoke.test.jsx
```

Expected: PASS, establishing the behavior that the dependency correction must
preserve.

- [ ] **Step 2: Confirm the remaining dependency warnings are still red**

Run from `frontend`:

```powershell
npx eslint src/components/adventure/PrepareSpellsModal.jsx src/components/inventory/InventoryPanel.jsx src/pages/CharacterCreate.jsx --max-warnings 0
```

Expected: exit 1 with one PrepareSpells warning, one InventoryPanel warning,
and three CharacterCreate warnings.

- [ ] **Step 3: Depend on the memoized spell-name collection directly**

Delete `availableSpellKey` and replace the selection effect dependency list in
`PrepareSpellsModal.jsx` with:

```js
}, [availableSpellNames, knownCasterLocked, options])
```

Keep `availableSpellNames` as the existing `useMemo` result and retain the
`setsEqual` early return.

- [ ] **Step 4: Scope the inventory fallback inside its memo**

Replace the unstable top-level fallback and `sections` memo with:

```js
const sections = useMemo(() => {
  const equipment = character?.equipment || {}
  return {
    weapons: (equipment.weapons || []).map((item, index) => normalizeInventoryItem(item, 'weapon', index)),
    armor: (equipment.armor || []).map((item, index) => normalizeInventoryItem(item, 'armor', index)),
    shield: equipment.shield ? [normalizeInventoryItem(equipment.shield, 'shield', 0)] : [],
    gear: stackInventoryItems((equipment.gear || []).map((item, index) => normalizeInventoryItem(item, 'gear', index))),
  }
}, [character?.equipment])
```

- [ ] **Step 5: Stabilize CharacterCreate loading and use real array dependencies**

Add `useCallback` to the React import. Move `loadData` above its effect and
define it as:

```js
const loadData = useCallback(async () => {
  try {
    const [mod, opts] = await Promise.all([
      modulesApi.get(moduleId),
      charactersApi.options(),
    ])
    setModule(mod)
    setSelectedModule(mod)
    setOptions(normalizeCharacterOptions(opts))
    setForm(f => ({ ...f, level: mod.level_min || 1 }))
    setPartySize(mod.recommended_party_size || 4)
  } catch (e) {
    setError(e.message)
  }
}, [moduleId, setSelectedModule])

useEffect(() => {
  loadData()
}, [loadData])
```

Delete `availableCantripsKey` and `availableSpellsKey`. Use these dependency
lists for the pruning effects:

```js
}, [availableCantrips, cantripCount])
```

and:

```js
}, [availableSpells, spellCount])
```

The existing equality guard must continue returning `prev` when pruning makes
no change, preventing an update loop.

- [ ] **Step 6: Run focused regressions and strict lint**

Run from `frontend`:

```powershell
npm test -- src/components/adventure/__tests__/PrepareSpellsModal.test.jsx src/components/inventory/__tests__/InventoryPanel.test.jsx src/pages/__tests__/CharacterCreate.smoke.test.jsx
npx eslint src/components/adventure/PrepareSpellsModal.jsx src/components/inventory/InventoryPanel.jsx src/pages/CharacterCreate.jsx src/pages/__tests__/CharacterCreate.smoke.test.jsx --max-warnings 0
```

Expected: all three files pass, option-loading call counts remain one, and ESLint
exits 0 with no Hook dependency warnings.

- [ ] **Step 7: Commit the Hook lifetime corrections**

```powershell
git add frontend/src/components/adventure/PrepareSpellsModal.jsx frontend/src/components/inventory/InventoryPanel.jsx frontend/src/pages/CharacterCreate.jsx frontend/src/pages/__tests__/CharacterCreate.smoke.test.jsx
git commit -m "fix: stabilize frontend hook dependencies"
```

---

### Task 6: Run strict frontend and generated-contract gates

**Files:**
- Verify: all frontend source/tests
- Verify unchanged: `backend/openapi.json`
- Verify unchanged: `frontend/src/types/api.d.ts`

**Interfaces:**
- Consumes: the five independently committed cleanup slices.
- Produces: the verified implementation commit hash and final frontend test totals used by Task 7.

- [ ] **Step 1: Run the strict lint gate**

Run from `frontend`:

```powershell
npm run lint -- --max-warnings 0
```

Expected: exit 0 with no findings and no warning-budget output.

- [ ] **Step 2: Run the complete frontend suite**

```powershell
npm test
```

Expected: all 181 existing files plus the newly added utility-test files pass;
record the exact file and test totals from Vitest.

- [ ] **Step 3: Build the production frontend**

```powershell
npm run build
```

Expected: exit 0. Record the module count and the existing `vendor-dice`
large-chunk advisory if it remains.

- [ ] **Step 4: Prove API contracts did not drift**

Run from the repository root:

```powershell
$python = 'C:\Users\27161\Documents\Codex\2026-07-13\git-github-com-xy92435952-ai-dnd\.codex-test-artifacts\backend-venv\Scripts\python.exe'
Push-Location backend
& $python scripts/export_openapi.py
Pop-Location
npm --prefix frontend run types:api
git diff --exit-code -- backend/openapi.json frontend/src/types/api.d.ts
```

Expected: OpenAPI export and TypeScript generation exit 0; `git diff --exit-code`
returns 0 with no generated contract change.

- [ ] **Step 5: Capture the verified implementation commit**

```powershell
git diff --check
git status --short
git rev-parse --short HEAD
```

Expected: whitespace check passes, status is clean, and `HEAD` is the Task 5
implementation commit. Save this short hash for documentation.

---

### Task 7: Refresh backend evidence and synchronize maintained documentation

**Files:**
- Modify: `AGENTS.md`
- Modify: `docs/state-reliability-roadmap.md`
- Modify: `doc/Update_Roadmap.md`

**Interfaces:**
- Consumes: Task 6's implementation hash, exact frontend totals, lint result,
  build module count/advisory, and a fresh backend pytest total.
- Produces: documentation that accurately distinguishes local verification from release evidence.

- [ ] **Step 1: Run the complete backend suite on the implementation commit**

From the repository root:

```powershell
$python = 'C:\Users\27161\Documents\Codex\2026-07-13\git-github-com-xy92435952-ai-dnd\.codex-test-artifacts\backend-venv\Scripts\python.exe'
& $python -m pytest backend -q
```

Expected: the full backend suite passes. Record the exact passed count; do not
reuse the previous `1708` count without this run.

- [ ] **Step 2: Update AGENTS.md to the verified implementation baseline**

Set the header date to `2026-07-16`, set its code baseline to the short hash from
Task 6, and state that the current phase includes strict frontend lint cleanup.
In the local evidence section:

- replace the old backend/frontend totals with the fresh totals;
- replace `16 errors / 13 warnings` with the successful
  `npm run lint -- --max-warnings 0` result;
- retain the Vite advisory wording only if observed; and
- remove lint cleanup from the open maintenance priorities while preserving the
  three public deployment/PostgreSQL evidence priorities.

- [ ] **Step 3: Update the state-reliability roadmap evidence**

In `docs/state-reliability-roadmap.md`, change the verification date/baseline to
Task 6's implementation commit, replace both full-suite totals, add the strict
lint-zero gate, and remove the sentence that says lint remains red. Preserve the
release-boundary statement that local Stage 8 results are not public evidence.

- [ ] **Step 4: Close the obsolete Update Roadmap lint item**

In `doc/Update_Roadmap.md`:

- mark the lint cleanup item complete and say the full frontend now passes
  `npm run lint -- --max-warnings 0`;
- note that `public/design-preview` and `public/design-preview-*` are already
  ignored; and
- replace the known limitation saying lint is not a release gate with the
  current strict-gate status.

- [ ] **Step 5: Verify and commit documentation synchronization**

```powershell
rg -n "16 errors|13 warnings|1707 passed|1243 tests|321b695|lint.*not.*gate|lint.*不是发布门禁" AGENTS.md docs/state-reliability-roadmap.md doc/Update_Roadmap.md
git diff --check
git diff -- AGENTS.md docs/state-reliability-roadmap.md doc/Update_Roadmap.md
git add AGENTS.md docs/state-reliability-roadmap.md doc/Update_Roadmap.md
git commit -m "docs: refresh verified maintenance baseline"
```

Expected: the search finds no stale claim, whitespace passes, and the diff
contains only evidence/status updates supported by Tasks 6 and 7.

---

### Task 8: Final review, verification, and integration handoff

**Files:**
- Review: every change from `e1905e3` through branch `HEAD`
- Verify: clean branch and merge readiness

**Interfaces:**
- Consumes: all task commits and verification evidence.
- Produces: a reviewed branch ready for the finishing-development-branch workflow and merge into `main`.

- [ ] **Step 1: Review the complete branch diff**

```powershell
git diff --stat e1905e3...HEAD
git diff --check e1905e3...HEAD
git diff e1905e3...HEAD -- frontend/eslint.config.js frontend/src AGENTS.md docs/state-reliability-roadmap.md doc/Update_Roadmap.md
```

Review for accidental rule weakening, component-file non-component exports,
missed dice import paths, Hook loops, duplicated API loads, altered UI strings,
and unsupported release claims. Any finding must receive a focused regression
before its fix.

- [ ] **Step 2: Re-run the minimal final gates after review fixes**

From `frontend`:

```powershell
npm run lint -- --max-warnings 0
npm test
npm run build
```

Expected: strict lint exits 0, all frontend tests pass, and production build
passes. If review changed backend code or generated contracts, rerun the full
backend/contract gates; otherwise retain Task 7's fresh backend evidence.

- [ ] **Step 3: Confirm clean integration state**

```powershell
git status --short --branch
git log --oneline --decorate e1905e3..HEAD
```

Expected: clean `codex/eslint-zero-doc-sync` worktree containing the design,
plan, five code commits, and documentation synchronization commit.

- [ ] **Step 4: Use the finishing-development-branch workflow**

Follow `superpowers:finishing-a-development-branch`, using the user's standing
instruction to merge completed work into local `main`. Do not push. After the
merge, verify local `main` is clean and contains the branch commits.
