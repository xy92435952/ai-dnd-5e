# Gameplay authority audit — bounded local review completed

Final status (2026-10-09): the original authority findings were closed in Batches20–22,
with live acceptance repairs and final regression in Batch23. Final backend:2,056
passed/8 PostgreSQL-environment skips. Frontend:1,379 passed plus23 CSS-fix cases.
Solo, multiplayer, mixed control and recoverable outcomes were observed; combat used
a clearly labelled narrative fixture with actual server rules. The final requirement
matrix and frontend assessment are in workspace outputs/core-refactor-report.html and
outputs/frontend-game-design-report.html. Historical open findings below describe
their original state, not newly reopened work. Documented optional-rule limits remain.

This is the bounded audit required by the core gameplay refactor. It checks existing
entry points that can bypass the new adjudication, combat or resource rules. It is
not a proposal to implement every optional 2014 feature. These findings are source
observations until their regression cases and fixes are recorded below.

## Open findings from the Batch 19 source review

| Entry point | Current evidence | Required behavior / next verification |
| --- | --- | --- |
| Character item use | `api/character_inventory_use_item.py` only calls `prepare_combat_item_action` when client `use_in_combat` is true; its public default is false. The inventory panel submits without that flag. | Derive combat from the character's actual session; check controller, turn, action budget and pending work regardless of client flags or supplied session ID. Consume item/effect/action/revision together; recover a lost result without duplicate consumption. Cover character sheet and combat quick inventory. |
| Full equipment / gold / ammo edits | `api/character_inventory_equipment.py` replaces full equipment or applies caller-provided deltas after ownership authorization. | A campaign character must not mint resources or replace acquired equipment through an arbitrary sheet patch. Keep the supported acquisition/spend paths and make any retained manual-edit rule explicit, with authorization distinct from normal player control. |
| Exhaustion patch | `api/character_progression.py` accepts a caller-provided exhaustion change. | Do not let ordinary campaign play erase exhaustion to bypass rest rules. Preserve legitimate rule-driven recovery and explicit migration/authoring behavior. |
| Preparation / equip / shop / transfer | Current helpers use `db.commit()` and do not all enter the gameplay session queue or update/broadcast revisions. Prepared spells can be edited without checking combat/rest state. | Serialize with combat/rest/controller changes, enforce supported timing and pending-work constraints, and publish committed revisions. Cross-character transfers must be atomic and remain inside one campaign. |
| Legacy action routes | `combatSkillActions.js` still routes off-hand attacks through the generic combat action endpoint. Narrative combat has a separate executor. | Verify these do not bypass the authoritative hit/reaction/Smite lifecycle. Route supported weapon attacks through the same command flow; test actual client entry points. |

## Batch 20 implementation status

- Item use now derives actual combat, validates actor/turn/context and pending work,
  consumes a whole action (including partial Extra Attack rejection), and atomically
  persists its effect, inventory, receipt and revisions. All three frontend entry
  points use character commands; combat refreshes current snapshots after receipts.
- Campaign arbitrary gold/ammo/equipment/exhaustion edits are blocked. The retained
  manual endpoints apply only to unbound character authoring. Existing legitimate
  rule rewards, rest recovery and trades use their dedicated paths.
- Equip/shop/transfer/preparation now serialize with gameplay, block pending work,
  publish revisions and retain retry receipts. In-combat organization/trading is
  explicitly unavailable. **Preparation after long rest / initial preparation timing
  is still open**, so the preparation finding is only partly closed.
- Backend regression covers concurrency, rollback, response loss after commit,
  stale revisions/turns, control handoff, transfer and healing another controller's
  adjacent ally. Frontend tests cover persistent recovery and fresh-state acceptance.
  See the Batch 20 validation entry in `core-gameplay-refactor.md` for counts/logs.
- Inspection of `combat_offhand_attack_service.resolve_offhand_attack` confirms it
  rolls and applies damage directly, outside the newer defender-reaction/Smite flow.
  `combatSkillActions.js` still sends `off_attack` there through generic `/action`.
  `game_combat_action_service.execute_natural_language_combat_action` also dispatches
  through its legacy parsed-action executor. These are the next concrete entry
  points to consolidate; the presence of server RNG alone does not close them.

## Batch 21 implementation status

- Preparation timing now uses initial/eligible-long-rest windows, including time
  cost, interruption, old-save retention and party-member independence. UI exposes
  timing and uncertain-request recovery.
- Offhand UI and the legacy one-step endpoint use shared hit/damage commands. The
  adapter commits stages/receipts together and emits a post-commit public event.
  WebSocket verification includes failed delivery, rejoin and terminal cleanup.
- Text combat uses shared movement/attack/basic-action commands with an atomic outer
  receipt. Pending reactions/Smite stop subsequent commands; invalid declarations
  roll back. An AI-proposed DC/damage die cannot directly create an effect.
- Unsupported creative/spell declarations explicitly return without execution;
  dedicated spell/grapple/shove controls remain. This closes the identified HTTP
  offhand/direct/text attack bypasses; it does not certify arbitrary freeform
  adjudication, every optional 2014 feature or player-versus-player reactions.
- Counts and final regression status are in `core-gameplay-refactor.md`.

## Scoped 2014 support review still needed

Source observations confirmed while Batch 21 regression ran (not yet repaired):
- `combat_grapple_service.resolve_grapple_shove` validates action budget and charm,
  but does not yet enforce reach, relative size or a free hand before spending/rolling.
  `_add_condition_to_grapple_target` replaces the recorded grapple source, so a second
  grappler can overwrite the first. Reuse the existing escape/movement metadata
  readers when correcting this; do not introduce a separate condition system.
- `combat_incoming_attack_service.settle_incoming_hit` explicitly receives damage
  after defenses and then subtracts reaction prevention. Verify flat reductions
  against the 2014 order (modifiers, then resistance/vulnerability), retaining the
  already tested temporary-HP, concentration and post-damage reaction lifecycle.

- Check supported grapple/shove admission against reach, size and free-hand rules;
  decide and expose an honest policy for old grapples missing source metadata and
  multiple grapple sources. Repeat-safe receipts are already implemented, not a
  certification of these mechanical rules.
- Review the supported before/after-roll resource choices and the order of incoming
  damage, reactions, temporary HP and concentration. Record explicit limitations for
  optional features not covered by the supported acceptance scenario.
- Keep inspection and delay labelled as project rules, and keep natural 1/20 ability
  check outcomes opt-in. Do not present these as the default 2014 rules.

## Batch 22 implementation status

- Grapple/shove admission checks reach, size, self targeting and valid positions
  before dice/resource consumption. Grapple additionally accounts for free hands.
  Sources accumulate; escaping removes only the authoritative selected source.
  Old missing-source grapples cannot be silently overwritten. Complex movement,
  release and subsequent attack hand occupation remain outside this bounded repair.
- New incoming hits preserve raw damage components until reaction settlement.
  Prevention precedes resistance/vulnerability, while old pending-hit compatibility
  avoids defending twice. Absorb Elements is not stacked with its preview reduction.
  Rage shares the ordinary defense calculation. Existing temporary HP and
  concentration settlement are retained; not every optional mixed-type reaction
  eligibility is certified.
- The focused rules group passed 88 cases, frontend full suite 1,356. An unrelated
  reproducible WebSocket timeout exposed unisolated Chroma retrieval in the test
  fixture; after isolation the WebSocket/context/flow group passed 115. The final
  broad backend result is tracked in the Batch 22 entry of the core refactor log.
- The user's replacement model `gpt-6.1-sol` responded successfully through the
  actual project client. Live frontend acceptance resumes with a fresh save.

## Completion evidence still required

Focused API/UI regression must demonstrate each closed authority finding, followed
by the appropriate broad suite. Then run the authored adventure using the actual
frontend and configured model for solo, mixed control and multiplayer: consequences,
combat, legal rests, earned advancement and reconnect. The separate frontend game
design assessment and sketches follow that acceptance, not this source audit.
