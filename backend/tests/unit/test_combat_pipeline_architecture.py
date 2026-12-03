"""Unit tests and architectural regression guards for backend/services/combat_pipeline."""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.combat_pipeline.feather_fall_counter_base import (
    cancelled_feather_fall_flags,
    party_feather_fall_header_matches,
    stage_enemy_fall_with_backup_casters,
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
from services.combat_pipeline.reaction_routes import ensure_reaction_routes_registered


@pytest.mark.asyncio
async def test_reaction_middleware_chain_preserves_order():
    events: list[str] = []
    chain = ReactionMiddlewareChain()

    def make_mw(label: str):
        def _mw(next_fn):
            async def _wrapped(session_id, req, db, user_id):
                events.append(f"before:{label}")
                out = await next_fn(session_id, req, db, user_id)
                events.append(f"after:{label}")
                return out
            return _wrapped
        return _mw

    chain.add("outer", make_mw("outer"))
    chain.add("inner", make_mw("inner"))

    async def terminal(session_id, req, db, user_id):
        events.append("terminal")
        return {"ok": True}

    fn = chain.build(terminal)
    res = await fn("s1", None, None, "u1")
    assert res == {"ok": True}
    assert events == ["before:outer", "before:inner", "terminal", "after:inner", "after:outer"]


def test_default_reaction_registries_populated_and_ordered():
    ensure_reaction_routes_registered()
    assert REACTION_MIDDLEWARE_CHAIN.names() == (
        "boss_return",
        "active_after_damage",
        "active_miss",
        "active_protection",
        "riposte_protection",
        "ray_aftermath",
    )

    assert CONTROL_DAMAGE_SAVE_REGISTRY.sources() >= {
        "missile_spell_damage",
        "single_spell_damage",
        "ray_spell_damage",
        "hazard_damage",
        "opportunity_damage",
        "ai_weapon_damage",
        "area_spell_damage",
        "acid_spell_damage",
    }
    assert CONTROL_DAMAGE_SAVE_REGISTRY.resolve_handler({"source": "hazard_damage"}) is not None
    assert (
        CONTROL_DAMAGE_SAVE_REGISTRY.resolve_handler(
            {"source": "hazard_damage", "hazard_parent": {"source": "boss_fall_damage"}}
        )
        is not CONTROL_DAMAGE_SAVE_REGISTRY.resolve_handler({"source": "hazard_damage"})
    )

    # Fall damage route precedence: boss_fall before fallback move_fall
    assert FALL_DAMAGE_REACTION_REGISTRY.match({"boss_fall": True}).name == "boss_fall"
    assert FALL_DAMAGE_REACTION_REGISTRY.match({"shove_fall_owner_id": "c1"}).name == "shove_fall"
    assert FALL_DAMAGE_REACTION_REGISTRY.match({}).name == "move_fall"

    # Pending attack owner routing
    assert PENDING_ATTACK_OWNER_REGISTRY.match({"active_damage_owner_id": "c1"}).name == "active_damage"
    assert PENDING_ATTACK_OWNER_REGISTRY.match({"spell_hit_owner_id": "c1"}).name == "spell_hit"
    assert PENDING_ATTACK_OWNER_REGISTRY.match({}) is None


def test_post_damage_hook_registry_priority_and_default_hook():
    import services.combat_control_damage_save_service  # noqa: F401

    assert any(h.name == "control_effect_damage_save" for h in POST_DAMAGE_HOOK_REGISTRY.hooks())

    reg = PostDamageHookRegistry()
    reg.register(PostDamageHook(name="low", priority=200, capture=lambda a, d: {"tag": "low", "d": d}))
    reg.register(PostDamageHook(name="high", priority=10, capture=lambda a, d: {"tag": "high", "d": d}))

    assert reg.capture_first({}, 0) is None
    assert reg.capture_first({}, 5) == {"tag": "high", "d": 5}
    assert [x["tag"] for x in reg.capture_all({}, 5)] == ["high", "low"]


@pytest.mark.asyncio
async def test_feather_fall_counter_base_helpers():
    combat = SimpleNamespace(id="combat-1")
    stack_frame = SimpleNamespace(caster_id="c1", side="party", spell_name="羽落术", spell_level=1)
    window = SimpleNamespace(
        engine="defense",
        combat_id="combat-1",
        turn_token="t1",
        caster_id="c1",
        cast_state={
            "parent_kind": "shove_feather_fall",
            "payment": {"slot_level_number": 1},
            "origin": {"payload": {"reaction_type": "feather_fall", "character_id": "c1"}},
        },
        stack=[stack_frame],
    )
    assert party_feather_fall_header_matches(
        combat, window, parent_kind="shove_feather_fall", check_turn_token=True, turn_token_fn=lambda _: "t1"
    )
    assert not party_feather_fall_header_matches(combat, window, parent_kind="move_feather_fall")

    flags = cancelled_feather_fall_flags(closing_combat=True, reaction_effect={"outcome": "cancelled"})
    assert flags["cancelled"] is True
    assert flags["combat_over"] is True
    assert flags["pending_counterspell"] is False

    attempts = []

    async def begin(seen):
        if len(seen) >= 2:
            return None
        return SimpleNamespace(caster_id=f"enemy-{len(seen) + 1}")

    async def open_counter(win):
        attempts.append(win.caster_id)
        if win.caster_id == "enemy-1":
            return {"outcome": "countered", "counterspelled": True}, None
        return {"outcome": "resolved", "counterspelled": False}, None

    effect, prompt = await stage_enemy_fall_with_backup_casters(
        begin_window=begin,
        open_counter=open_counter,
        is_countered=lambda eff: bool(eff.get("counterspelled")),
    )
    assert attempts == ["enemy-1", "enemy-2"]
    assert effect == {"outcome": "resolved", "counterspelled": False}
    assert prompt is None


def test_reactions_router_uses_declarative_registries():
    reactions_py = Path(__file__).resolve().parents[2] / "api" / "combat" / "reactions.py"
    src = reactions_py.read_text(encoding="utf-8")
    assert "REACTION_MIDDLEWARE_CHAIN.build(_use_reaction)" in src
    assert "CONTROL_DAMAGE_SAVE_REGISTRY.resolve_handler" in src
    assert "FALL_DAMAGE_REACTION_REGISTRY.match" in src
    assert "PENDING_ATTACK_OWNER_REGISTRY.match" in src
    # Ensure old 6-layer closure onion is gone
    assert "resolve_with_riposte" not in src
    assert "resolve_with_protection" not in src


@pytest.mark.parametrize("module_name", (
    "move_feather_fall_counterspell_service",
    "pushing_feather_fall_counterspell_service",
    "shove_feather_fall_counterspell_service",
    "arcane_charge_feather_fall_counterspell_service",
    "linked_pushing_feather_fall_counterspell_service",
    "area_push_feather_fall_counterspell_service",
    "reaction_move_feather_fall_counterspell_service",
    "combat_boss_feather_fall_counterspell_service",
    "combat_recharge_feather_fall_counterspell_service",
    "combat_banishment_return_fall_reaction_service",
))
def test_feather_fall_adapter_delegates_to_shared_base(module_name):
    service = Path(__file__).resolve().parents[2] / "services" / f"{module_name}.py"
    tree = ast.parse(service.read_text(encoding="utf-8"))
    base_names = {
        imported.asname or imported.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "services.combat_pipeline"
        for imported in node.names
        if imported.name == "feather_fall_counter_base"
    }
    shared_calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name) and node.func.value.id in base_names
    }
    assert shared_calls >= {
        "party_feather_fall_header_matches",
        "cancelled_feather_fall_flags",
        "require_feather_fall_payment",
    }
