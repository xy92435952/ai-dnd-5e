"""Declarative registry replacing 8 monolithic parent_kind switchboards.

Every defense/counterspell parent_kind registers a single CounterspellParentAdapter
declaring how to validate its parent frame, check participant availability (shared
by both project() and advance()), enforce origin receipts, build prompt flags,
continue resolution, and follow parent receipts on replay.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, Literal

FollowPolicy = Literal["origin", "none", "movement_receipt", "ai_ready_turn"]

ParentMatcher = Callable[[Any, Any], bool]
ReceiptMatcher = Callable[[Any, Any], bool]
ParticipantsChecker = Callable[[Any, Any, Any, Any, dict[str, Any]], Awaitable[tuple[bool, str | None]] | tuple[bool, str | None]]
OriginReceiptChecker = Callable[[Any, Any, Any, Any, Any], Awaitable[None] | None]
ContinueHandler = Callable[[Any, Any, Any, Any], Awaitable[tuple[dict[str, Any], Any]]]
PromptFlagsBuilder = Callable[[Any], dict[str, Any]]
NamedDefensePredicate = Callable[[Any], bool]
PostChoiceBinder = Callable[[Any, Any, Any, list[dict[str, Any]]], None]


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


@dataclass(frozen=True)
class CounterspellParentAdapter:
    """Unified contract for a single defense/counterspell parent_kind family."""

    parent_kinds: tuple[str, ...]
    name: str
    parent_matches: ParentMatcher | None = None
    receipt_matches: ReceiptMatcher | None = None
    participants_available: ParticipantsChecker | None = None
    project_participants_available: ParticipantsChecker | None = None
    advance_participants_available: ParticipantsChecker | None = None
    require_origin_receipt: OriginReceiptChecker | None = None
    continue_cast: ContinueHandler | None = None
    prompt_flags: PromptFlagsBuilder | None = None
    named_defense: bool | NamedDefensePredicate = False
    atomic_batch: bool = True
    follow_policy: FollowPolicy = "origin"
    follow_replay: bool = False
    uses_movement_receipt_follow: bool = False
    extra_advance_check: ParticipantsChecker | None = None
    receipt_before_engine_checks: bool = False
    player_root: Callable[[Any, Any], Any] | None = None
    player_cancel: Callable[..., Awaitable[Any]] | None = None
    participants_before_roster: bool = False

    def is_named_defense(self, window: Any) -> bool:
        if callable(self.named_defense):
            return bool(self.named_defense(window))
        return bool(self.named_defense)

    def build_prompt_flags(self, window: Any) -> dict[str, Any]:
        if self.prompt_flags is None:
            return {}
        return dict(self.prompt_flags(window) or {})

    async def check_participants(
        self,
        db: Any,
        session: Any,
        combat: Any,
        window: Any,
        actors: dict[str, Any],
        *,
        phase: Literal["project", "advance"] = "project",
    ) -> tuple[bool, str | None]:
        checker = (
            self.project_participants_available if phase == "project" else self.advance_participants_available
        ) or self.participants_available
        if checker is None:
            return True, None
        return await _maybe_await(checker(db, session, combat, window, actors))

    async def check_advance_only(self, db, session, combat, window, actors) -> bool:
        if self.extra_advance_check is None:
            return True
        available, _ = await _maybe_await(self.extra_advance_check(db, session, combat, window, actors))
        return available

    async def verify_origin_receipt(
        self,
        db: Any,
        session: Any,
        combat: Any,
        window: Any,
        req: Any,
    ) -> None:
        if self.require_origin_receipt is None:
            return
        await _maybe_await(self.require_origin_receipt(db, session, combat, window, req))


class CounterspellParentRegistry:
    """Thread-safe declarative registry for defense/counterspell parent_kinds."""

    def __init__(self) -> None:
        self._adapters: dict[str, CounterspellParentAdapter] = {}
        self._registered_groups: list[CounterspellParentAdapter] = []
        self._bootstrapped = False

    def ensure_loaded(self) -> None:
        if not self._bootstrapped:
            self._bootstrapped = True
            from services.combat_pipeline import counterspell_adapters  # noqa: F401
            counterspell_adapters.register_default_adapters(self)

    def register(self, adapter: CounterspellParentAdapter) -> CounterspellParentAdapter:
        if not adapter.parent_kinds:
            raise ValueError(f"Adapter {adapter.name!r} must declare at least one parent_kind.")
        for kind in adapter.parent_kinds:
            if kind in self._adapters:
                existing = self._adapters[kind]
                if existing.name == adapter.name:
                    continue
                raise ValueError(
                    f"Duplicate CounterspellParentAdapter for parent_kind={kind!r}: "
                    f"{existing.name!r} vs {adapter.name!r}"
                )
            self._adapters[kind] = adapter
        if adapter not in self._registered_groups:
            self._registered_groups.append(adapter)
        return adapter

    def get(self, parent_kind: str | None) -> CounterspellParentAdapter | None:
        self.ensure_loaded()
        if not parent_kind:
            return None
        return self._adapters.get(parent_kind)

    def all_kinds(self) -> frozenset[str]:
        self.ensure_loaded()
        return frozenset(self._adapters)

    def all_adapters(self) -> tuple[CounterspellParentAdapter, ...]:
        self.ensure_loaded()
        return tuple(self._registered_groups)

    def uses_atomic_batch(self, parent_kind: str | None) -> bool:
        adapter = self.get(parent_kind)
        return bool(adapter and adapter.atomic_batch)

    def parent_matches(self, combat: Any, window: Any) -> bool:
        adapter = self.get((window.cast_state or {}).get("parent_kind"))
        if adapter is None or adapter.parent_matches is None:
            return True
        return bool(adapter.parent_matches(combat, window))

    def receipt_matches(self, session: Any, window: Any) -> bool:
        adapter = self.get((window.cast_state or {}).get("parent_kind"))
        if adapter is None or adapter.receipt_matches is None:
            return True
        return bool(adapter.receipt_matches(session, window))

    async def check_participants(
        self,
        db: Any,
        session: Any,
        combat: Any,
        window: Any,
        actors: dict[str, Any],
        *,
        phase: Literal["project", "advance"] = "project",
    ) -> tuple[bool, str | None]:
        adapter = self.get((window.cast_state or {}).get("parent_kind"))
        if adapter is None:
            return True, None
        return await adapter.check_participants(db, session, combat, window, actors, phase=phase)

    async def verify_origin_receipt(
        self,
        db: Any,
        session: Any,
        combat: Any,
        window: Any,
        req: Any,
    ) -> None:
        adapter = self.get((window.cast_state or {}).get("parent_kind"))
        if adapter is None:
            return
        await adapter.verify_origin_receipt(db, session, combat, window, req)

    async def continue_cast(
        self,
        db: Any,
        session: Any,
        combat: Any,
        window: Any,
    ) -> tuple[bool, Any]:
        adapter = self.get((window.cast_state or {}).get("parent_kind"))
        if adapter is None or adapter.continue_cast is None:
            return False, None
        return True, await adapter.continue_cast(db, session, combat, window)


class MovementFamilyBinderRegistry:
    """Declarative registry mapping movement_family -> post-choice shield binder."""

    def __init__(self) -> None:
        self._binders: dict[str, PostChoiceBinder] = {}
        self._prompt_flags: dict[str, dict[str, Any]] = {}
        self._bootstrapped = False

    def ensure_loaded(self) -> None:
        if not self._bootstrapped:
            self._bootstrapped = True
            from services.combat_pipeline import counterspell_adapters  # noqa: F401
            counterspell_adapters.register_default_movement_families(self)

    def register(
        self,
        family: str,
        *,
        binder: PostChoiceBinder,
        prompt_flag: str,
    ) -> None:
        self._binders[family] = binder
        self._prompt_flags[family] = {prompt_flag: True}

    def families(self) -> frozenset[str]:
        self.ensure_loaded()
        return frozenset(self._binders)

    def prompt_flags(self, family: str | None) -> dict[str, Any]:
        self.ensure_loaded()
        if not family:
            return {}
        return dict(self._prompt_flags.get(family) or {})

    def bind_after_choices(
        self,
        family: str | None,
        session: Any,
        combat: Any,
        reaction_prompt: Any,
        choices: Iterable[dict[str, Any]],
    ) -> bool:
        self.ensure_loaded()
        if not family or family not in self._binders:
            return False
        self._binders[family](session, combat, reaction_prompt, list(choices))
        return True


COUNTERSPELL_PARENT_REGISTRY = CounterspellParentRegistry()
MOVEMENT_FAMILY_BINDER_REGISTRY = MovementFamilyBinderRegistry()
