# Frontend game-design assessment: protocol and evidence record

Requested after the core refactor. Target: solo and multiplayer D&D 5e 2014 with
explicit house rules. Completed report: workspace `outputs/frontend-game-design-report.html`
(2026-10-09), with three interactive sketches and a linked core verification report.
Chronological notes below retain the original plan and intermediate findings;
the final result at the end supersedes their pending status.

## Evidence and order

1. Finish the bounded review in `gameplay-authority-audit.md`.
2. Play the authored “雾港最后的灯火” through the actual frontend in an isolated
   database. Preserve existing saves and never publish credentials.
3. Cover solo, a human with an AI companion whose controller changes, and two human
   players in one room. Use actual model responses when available. Label any
   controlled narrative fixture used to reproduce an interface defect.
4. Record scene, actor, intended decision, visible information, actual result,
   screenshots and relevant network evidence. Separate observations, source findings
   and untested proposals. A one-evaluator walkthrough is not a player study.
5. Deliver the report, priorities and interface sketches in workspace `outputs/`.

## Tasks to observe

| Task | Player question | Success criterion |
| --- | --- | --- |
| Start solo | What must I choose before playing? | Start without accidentally creating companions; edition and house rules are visible. |
| Read the situation | Where am I, and what is at stake? | Immediate goal, relevant people/objects and possible actions are discoverable without reading every log. |
| Choose a route | What am I risking or spending? | Intention, proposed check and confirmed result are distinct; unknown outcomes are not promised. |
| Resolve and continue | Did my choice change anything? | Displayed dice match the saved result, consequences are legible and lead to the next decision. |
| Take a combat turn | Who acts, against whom, with which resources? | Actor/target, movement, Attack/Extra Attack, bonus action and reaction can be read together. |
| Resolve an interrupt | Why did play stop, and who must choose? | Hit damage, Smite, saves and reactions present a concrete decision and its responsible player. |
| Rest and prepare | What does recovery cost? | Eligibility, Hit Dice, world time, preparation and interruption are explained before commitment. |
| Recover/change controller | Was my previous action accepted? | Reload resumes the pending decision or retrieves its receipt; late results cannot affect another selected actor. |
| Coordinate two players | What can I do while someone else acts? | Shared focus, speaker/turn and party consent are clear; private information remains private. |
| Return after a break | What happened, and what is next? | Journal, objective and persistent facts provide a recap without revealing DM secrets. |

## Dimensions and priorities

Assess decision quality, situation awareness, pacing, feedback/recovery, solo/party
ownership, multiplayer participation, readability and immersion. Measure model wait,
network wait, animation and reading time separately. Do not invent completion rates
or assume a cosmetic redesign will fix unclear decisions.

- P0: prevents play, duplicates/corrupts a decision, leaks information or makes
  recovery unsafe. Fix within core acceptance when found.
- P1: repeatedly obscures tactical information, consequences or coordination.
- P2: improves friction, readability or atmosphere without blocking the game loop.

Each recommendation must connect an observed problem to a player's decision, a
concrete change, implementation scope and an observable validation task. Provide
exploration, combat and shared pending-decision sketches where findings justify
them. Reuse the existing frontend where practical. The assessment does not itself
authorize implementation of every proposed redesign.

## Current external dependency — 2026-10-08

`gpt-6-luna` returned HTTP 500 `get_channel_failed` on both the original endpoint
and the user's replacement `https://downstream.jbbtoken.cn/v1`. The user then
requested **gpt-6.1-sol**. At 2026-10-08 15:26 UTC the actual project client returned
`DND_READY` in 15.38 seconds. The ignored local configuration retains that model
and replacement endpoint. See `work/core-provider-sol-project-client.json`.

The acceptance backend now runs the real application with this configuration.
Screenshots 01–08 in workspace `outputs/frontend-assessment-evidence/` include
the earlier provider failure and an explicitly marked fixed-narrative walkthrough;
they must not be described as a live-model playthrough. Screenshots 09–10 show the
new live solo save's opening and persisted movement/dialogue result. Its initial
world-format error was repaired by clarifying the prompt contract; the successful
retry took 85.72 seconds across the entire action pipeline. The first persuasion
check failed (5 + 0 versus DC 12); real continuation preserved that failure and
updated task branch, NPC memory and an alternative route (screenshot 12). Screenshot
11 verifies the weapon selector repair in the earlier fixture combat. Complete
solo/mixed/multiplayer acceptance and the final design assessment remain in progress.

On 2026-10-09, action delivery recovery survived refresh (screenshots 13–14).
Further live dice produced persuasion 20 vs 12 and investigation 16 - 1 vs 15.
The wick was returned without prematurely completing the beacon milestone. The
investigation continuation hit the 90-second narration limit twice; the saved check
remains resolved. Checkpoint evidence places the wait inside `explore_dm`.
These failures are part of the live pacing evidence, not a completed solo loop.
The same checkpoint's narration also timed out in a separate read-only 150-second
probe, while a subsequent minimal project-client call succeeded in 13.38 seconds.
Treat this as unresolved long-request latency, not proof of a global provider outage.
Screenshot 15 confirms that refresh retains the already-resolved investigation.

Optional low reasoning effort subsequently completed the saved long narration
probe in 53.14 seconds, with first content at 53.12 seconds. The real investigation
continuation (55.31 seconds) and beacon ignition (75.94 seconds) also completed.
Screenshots 17–18 show the completed objective and earned level-two advancement;
the next level remains unavailable. This closes the solo objective/advancement
segment, not the rest, combat or mixed-party acceptance.

The two-user walkthrough exposed a P0 guest creation failure (private-module 403
and hidden loading error). It is repaired with member-authorized minimal setup
metadata and a room-bound creation request, preserving full module confidentiality.
Two real browser sessions then created/claimed characters, synchronized readiness
and received a live opening; screenshot 19 records both ready. Multiplayer action,
reconnect, shared rest and mixed human/AI observations are still in progress.

A concurrent verification run exhausted local resources and hit a Windows WMI
native exception; the local backend health check also stopped responding. Restart
restored health. Distinguish this local interruption from model latency in any
final availability assessment. The solo pending intent stayed recoverable and the
earned milestone remained intact.

## Observations to carry into the final assessment

These are evidence notes, not the completed report or approval for a broad redesign.

- Six-step creation exposes solo mode and the saved 2014 rule profile correctly.
  Mixed English/Chinese labels and unlabeled skill abilities remain visible friction.
- Initial objective is only "continue adventuring" despite the urgent opening.
  After the live failed persuasion, structured quest consequences and an alternative
  route did appear. Do not claim those systems are absent; their initialization and
  salience need work.
- The successful live action took 85.72 seconds across retrieval and the DM pipeline.
  The waiting copy is atmospheric and does not identify which phase is taking time.
  During check continuation the button says to wait for sync recovery, although
  the pending work is model narration.
- Runtime logs duplicate a DM passage after reading the theatre dialogue. On refresh,
  the duplicate vanishes, while persisted DM text sorts before its triggering player
  declaration. Internal check continuation instructions also leak into player logs.
  Investigate log identity/order and presentation separately from state settlement.
- Invalid model world data was safely rejected, but that HTTP error cleared the free
  action input. The standard retryable provider-error response preserves input.
  This has now been repaired: the original draft and delivery key persist, and the
  player can confirm the previous action before new actions are enabled. The normal
  in-flight view still displays a disabled recovery panel alongside the DM overlay;
  simplify this duplicated wait feedback in the design proposal.
- Investigation/Stealth choice previews incorrectly used WIS for generic or alternate
  tag kinds. The preview now resolves the skill label and known aliases; unsupported
  metadata does not fabricate a modifier or probability. The real investigation
  settlement used INT correctly. Decision previews must match the rules engine.
- At 1280×720 the combat HUD crowds the map. An enemy outside the camera view can be
  selected from its initiative chip; selection is available, but offscreen location
  and melee reach are not clear before choosing the attack.
- The empty weapon selector was repaired by merging the matching character sheet
  with current combat values. Browser screenshot 11 confirms Longsword is selectable.
- A level-one Fighter sees Action Surge disabled as "already used this long rest",
  although the feature has not been learned. Availability needs level-aware wording.
- The live narrative moved from night to dusk without a corresponding mechanical
  time reversal. World clock and atmospheric time labels need a coherent presentation.
- Interrupted short rest initially only said "30 minutes, interrupted"; the authored
  event's consequence was not prominent. The journal exposed a raw provider error.
- In the fixture combat, crossbow attack settled as 11 vs AC 10, 5 damage and one
  spent bolt. Its preview instead showed 4–11 slashing damage; source inspection
  confirms selected weapon is omitted and the prediction template uses STR/1d8
  slashing. Fix preview calculations against the actual selected weapon and cancel
  stale preview requests; verify weapon, damage type and ammunition together.
- The creation wizard allows advancing with missing race/class/standard-array
  choices and only disables the final action. Explain missing choices at their
  step, retain back navigation and offer a valid recommended build. Once Fighter
  is selected its skill list correctly narrows; do not claim all skills are allowed.
- The live multiplayer opening displays raw room audit UUIDs in the player log,
  repeats the full opening in the timeline and still labels the objective merely
  "continue adventuring". The top speaker indicator itself correctly distinguishes
  the active host from the waiting guest.
- A second P0 was confirmed visually: the multiplayer dialogue panel measured 0px
  high at 1280×720, while the accessibility tree still exposed its send button.
  Content-sized grid rows and vertical scrolling restored it to 288px and actual
  sending worked (screenshot 20). Preserve the action area before allocating space
  to decorative portraits, repeated timelines and advanced coordination tools.
- Host Perception succeeded (15+3 vs 12), continuation retained host ownership until
  resolution and then handed the speaker to the guest (screenshot 22). A short rest
  required both players (1/2 consent, screenshot 23) and was interrupted at world
  minute 30 after 27 minutes, with no recovery (screenshot 24). Both demonstrate
  functional ownership/consent but the interruption explanation remains weak.
- Fixture battle completed with a second crossbow hit (14 vs 10, 5 damage), victory
  and ammunition 18 (screenshot 21). Enemy AI used its timeout fallback; separate
  rules reliability from tactical intelligence when reporting this evidence.
- The subsequent solo storage-room Investigation failed (4-1 vs 15); its live
  consequence retained unknown safety. Do not report a successful safe-rest loop.

## Final result — 2026-10-09

- Subsequent investigation with new illumination/assistance succeeded17-1=16.
  Its invalid entity-state string was rejected; clarifying the prompt allowed the
  same saved check to finish. Actual legal long rest then advanced31→511, repeated
  long rest was denied, and short rest with zero Hit Dice advanced511→571. Reopen
  after refresh retained the completed choice window. Screenshots25,27,29.
- Guest delegated to AI; host drove an action, server Persuasion13-1=12 succeeded.
  After a long-request timeout, guest reclaimed the same character and continued
  the existing result. Both clients refreshed; host could select only their own
  actor. Screenshots26,28. AI remains slow; recovery works.
- Further presentation findings: rest eligibility is explained only after a rejected
  submission; the old long-rest error persisted after successful short rest until
  reload. These join the P1 availability/feedback recommendations.
- The final HTML report contains nine prioritized findings, evidence/scope/acceptance
  criteria and interactive sketches. It preserves freedom of action while promoting
  situation, cost, consequence and clear decision ownership. It does not authorize
  or claim implementation of every recommendation, or represent a player study.
