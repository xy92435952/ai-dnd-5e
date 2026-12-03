"""Unified combat event, reaction, counterspell, and post-damage pipeline."""
from services.combat_pipeline.counterspell_registry import (
    COUNTERSPELL_PARENT_REGISTRY,
    MOVEMENT_FAMILY_BINDER_REGISTRY,
    CounterspellParentAdapter,
    CounterspellParentRegistry,
    MovementFamilyBinderRegistry,
)
from services.combat_pipeline.post_damage_hooks import (
    POST_DAMAGE_HOOK_REGISTRY,
    PostDamageHook,
    PostDamageHookRegistry,
)
from services.combat_pipeline.reaction_registry import (
    CONTROL_DAMAGE_SAVE_REGISTRY,
    FALL_DAMAGE_REACTION_REGISTRY,
    PENDING_ATTACK_OWNER_REGISTRY,
    REACTION_MIDDLEWARE_CHAIN,
    ReactionMiddlewareChain,
)

__all__ = [
    "COUNTERSPELL_PARENT_REGISTRY",
    "MOVEMENT_FAMILY_BINDER_REGISTRY",
    "CounterspellParentAdapter",
    "CounterspellParentRegistry",
    "MovementFamilyBinderRegistry",
    "POST_DAMAGE_HOOK_REGISTRY",
    "PostDamageHook",
    "PostDamageHookRegistry",
    "CONTROL_DAMAGE_SAVE_REGISTRY",
    "FALL_DAMAGE_REACTION_REGISTRY",
    "PENDING_ATTACK_OWNER_REGISTRY",
    "REACTION_MIDDLEWARE_CHAIN",
    "ReactionMiddlewareChain",
]
