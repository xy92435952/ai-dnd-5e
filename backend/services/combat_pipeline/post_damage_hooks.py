"""Extensible Post-Damage Hook Registry for damage-triggered saves and effects.

Decouples damage producers (weapons, spells, hazards, falls, boss actions) from
damage-triggered consumers (Hideous Laughter, future Charm Person, Hypnotic Pattern,
Polymorph overflow, etc.).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

HookCaptureFn = Callable[[Any, int], dict[str, Any] | None]


@dataclass(frozen=True)
class PostDamageHook:
    """A single declarative post-damage consumer registered on the combat pipeline."""

    name: str
    priority: int
    capture: HookCaptureFn


class PostDamageHookRegistry:
    """Ordered registry of post-damage hooks evaluated when actual damage lands."""

    def __init__(self) -> None:
        self._hooks: list[PostDamageHook] = []

    def register(self, hook: PostDamageHook) -> PostDamageHook:
        self._hooks = [h for h in self._hooks if h.name != hook.name]
        self._hooks.append(hook)
        self._hooks.sort(key=lambda h: (h.priority, h.name))
        return hook

    def hooks(self) -> tuple[PostDamageHook, ...]:
        return tuple(self._hooks)

    def capture_first(self, actor: Any, damage: int) -> dict[str, Any] | None:
        if damage <= 0:
            return None
        for hook in self._hooks:
            captured = hook.capture(actor, damage)
            if captured is not None:
                return captured
        return None

    def capture_all(self, actor: Any, damage: int) -> list[dict[str, Any]]:
        if damage <= 0:
            return []
        results: list[dict[str, Any]] = []
        for hook in self._hooks:
            captured = hook.capture(actor, damage)
            if captured is not None:
                results.append(captured)
        return results


POST_DAMAGE_HOOK_REGISTRY = PostDamageHookRegistry()
