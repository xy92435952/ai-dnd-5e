"""Declarative reaction dispatchers replacing monolithic switchboards in api/combat/reactions.py."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

ReactionEndpointFn = Callable[[str, Any, Any, str], Awaitable[Any]]
ReactionMiddleware = Callable[[ReactionEndpointFn], ReactionEndpointFn]


class ReactionMiddlewareChain:
    """Ordered composable wrapper chain replacing hand-nested closure onions."""

    def __init__(self, middlewares: list[tuple[str, ReactionMiddleware]] | None = None) -> None:
        self._middlewares: list[tuple[str, ReactionMiddleware]] = list(middlewares or [])

    def add(self, name: str, middleware: ReactionMiddleware) -> None:
        if any(existing == name for existing, _ in self._middlewares):
            return
        self._middlewares.append((name, middleware))

    def names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self._middlewares)

    def build(self, terminal: ReactionEndpointFn) -> ReactionEndpointFn:
        handler = terminal
        for _, middleware in reversed(self._middlewares):
            handler = middleware(handler)
        return handler


@dataclass(frozen=True)
class ControlDamageSaveRoute:
    sources: tuple[str, ...]
    name: str
    handler: Callable[..., Awaitable[Any]]
    hazard_subsources: dict[str, Callable[..., Awaitable[Any]]] | None = None


class ControlDamageSaveRegistry:
    """Declarative router for control_damage_save reaction continuation sources."""

    def __init__(self) -> None:
        self._routes: dict[str, ControlDamageSaveRoute] = {}

    def register(self, route: ControlDamageSaveRoute) -> ControlDamageSaveRoute:
        for src in route.sources:
            if src in self._routes and self._routes[src].name != route.name:
                raise ValueError(f"Duplicate control_damage_save source {src!r}")
            self._routes[src] = route
        return route

    def resolve_handler(self, choice: dict[str, Any]) -> Callable[..., Awaitable[Any]] | None:
        source = choice.get("source")
        route = self._routes.get(source)
        if route is None:
            return None
        if route.hazard_subsources:
            sub = (choice.get("hazard_parent") or {}).get("source")
            if sub in route.hazard_subsources:
                return route.hazard_subsources[sub]
        return route.handler

    def sources(self) -> frozenset[str]:
        return frozenset(self._routes)


@dataclass(frozen=True)
class FallDamageReactionRoute:
    marker_key: str | None  # None = fallback default route
    name: str
    handler: Callable[..., Awaitable[Any]]
    project_ai_prompts: bool = False


class FallDamageReactionRegistry:
    """Ordered declarative router for combat fall_damage reaction markers."""

    def __init__(self) -> None:
        self._routes: list[FallDamageReactionRoute] = []

    def register(self, route: FallDamageReactionRoute) -> FallDamageReactionRoute:
        if any(r.name == route.name for r in self._routes):
            return route
        self._routes.append(route)
        return route

    def match(self, incoming: dict[str, Any]) -> FallDamageReactionRoute | None:
        fallback = None
        for route in self._routes:
            if route.marker_key is None:
                fallback = route
                continue
            if incoming.get(route.marker_key):
                return route
        return fallback

    def routes(self) -> tuple[FallDamageReactionRoute, ...]:
        return tuple(self._routes)


@dataclass(frozen=True)
class PendingAttackOwnerRoute:
    owner_key: str
    name: str
    handler: Callable[..., Awaitable[Any]]
    pass_user_id: bool = False


class PendingAttackOwnerRegistry:
    """Ordered declarative router for *_owner_id pending_attack_reaction payloads."""

    def __init__(self) -> None:
        self._routes: list[PendingAttackOwnerRoute] = []

    def register(self, route: PendingAttackOwnerRoute) -> PendingAttackOwnerRoute:
        if any(r.owner_key == route.owner_key for r in self._routes):
            return route
        self._routes.append(route)
        return route

    def match(self, pending_attack_reaction: dict[str, Any]) -> PendingAttackOwnerRoute | None:
        for route in self._routes:
            if pending_attack_reaction.get(route.owner_key):
                return route
        return None

    def owner_keys(self) -> tuple[str, ...]:
        return tuple(r.owner_key for r in self._routes)


REACTION_MIDDLEWARE_CHAIN = ReactionMiddlewareChain()
CONTROL_DAMAGE_SAVE_REGISTRY = ControlDamageSaveRegistry()
FALL_DAMAGE_REACTION_REGISTRY = FallDamageReactionRegistry()
PENDING_ATTACK_OWNER_REGISTRY = PendingAttackOwnerRegistry()
