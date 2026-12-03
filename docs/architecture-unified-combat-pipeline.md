# Unified Combat Event & Reaction Pipeline Architecture

> Status: Active Refactoring Baseline (`refactor/unified-combat-pipeline`)
> Purpose: Eliminate the $O(M \times N \times K)$ cross-product explosion across `backend/services/` and `backend/api/combat/`.

## 1. Root Cause Diagnosed (Batch 509 Baseline)

By Batch 509, `backend/services/` grew to **723 Python files (~150k LOC)** because every combination of `(Trigger Source × Reaction Spell × Counterspell × AI/Human × Combat/Exploration)` was wired via hand-coded cross-product `if/elif` switchboards and bespoke glue files:

1. **8-way Monolithic `parent_kind` Switchboard**: `instant_counterspell_service.py` (1,510 LOC) and `defense_counterspell_service.py` (317 LOC) duplicated 35+ `if window.cast_state.get('parent_kind') == ...` checks across `root_pending`, `matches`, `prompt`, `project`, `advance`, `stage_choice`, `_apply_saved_choice`, `continue_cast`, and `remember_choices`.
2. **Monolithic Reaction Router**: `api/combat/reactions.py` (1,457 LOC) stacked a 6-layer hand-nested middleware closure chain and 35+ inline `if/elif` dispatchers for `control_damage_save`, `fall_damage`, and `*_owner_id`.
3. **Hardcoded Post-Damage Save Hooks**: Damage-triggered repeat saves (`Hideous Laughter`, future `Charm Person`, `Hypnotic Pattern`, etc.) lacked a central `PostDamageHookRegistry`.
4. **Duplicated Feather Fall Counterspell Adapters**: 10 separate `*_feather_fall_counterspell_service.py` modules repeated identical window validation, cancellation flags, and enemy backup caster loops.

## 2. Target Architecture (`backend/services/combat_pipeline/`)

All combat interruption, counterspell parent routing, reaction routing, and post-damage hooks now converge on declarative registries so adding a new mechanic is $O(1)$ registration instead of editing 8+ core files:

```text
backend/services/combat_pipeline/
├── __init__.py                  # Public exports
├── counterspell_registry.py     # CounterspellParentAdapter + COUNTERSPELL_PARENT_REGISTRY + MovementFamilyBinderRegistry
├── counterspell_adapters.py     # Declarative registration of all 35+ defense/counterspell parent adapters
├── reaction_registry.py         # ReactionMiddlewareChain + ControlDamageSave / FallDamage / PendingAttackOwner registries
├── post_damage_hooks.py         # Extensible PostDamageHookRegistry for damage-triggered repeat saves & effects
└── feather_fall_counter_base.py # Shared Feather Fall counterspell window validation, cancellation & enemy fallback helpers
```

### Core Architectural Invariants (Enforced by `test_combat_pipeline_architecture.py`)

1. **Single Source of Truth for Counterspell Parents**: Every `defense` counterspell `parent_kind` MUST register one `CounterspellParentAdapter` in `counterspell_adapters.py`. `instant_counterspell_service.py` and `defense_counterspell_service.py` MUST dispatch through `COUNTERSPELL_PARENT_REGISTRY` rather than adding inline `if parent_kind == ...` branches.
2. **Unified Participant Availability Check**: `project()` and `advance()` MUST share the exact same `adapter.participants_available` predicate so UI projection and state advancement can never drift.
3. **Declarative Reaction Routing**: `api/combat/reactions.py` MUST dispatch middleware chains, `control_damage_save` sources, `fall_damage` parent markers, and `pending_attack_reaction` owner keys through `reaction_registry.py`.
4. **No New Cross-Product Glue Files**: New spells or reactions MUST register hooks/adapters on `combat_pipeline` instead of creating bespoke `<a>_<b>_<c>_counterspell_service.py` files.

## 3. Pragmatic Product Delivery Tiers (Stopping Unbounded Scope Creep)

- **Tier 1 (Core Deterministic Combat Spells & Reactions)**: Maintain strict transactional rules, receipts, replay, and multiplayer privacy via `combat_pipeline`.
- **Tier 2 (Exploration / Illusion / Long-Tail Utility Spells)**: Leverage the LangGraph DM Agent + Guided Adjudication (engine-validated resource cost, DC, duration clock, and bounded choices) instead of hand-coding 20+ combat micro-interactions per utility spell.
- **Release Discipline**: Never leave hundreds of unpushed commits local-only; verify smoke + core regression suites and ship playable milestones regularly.
