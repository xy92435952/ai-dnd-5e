"""Declarative reaction route registrations for api/combat/reactions.py.

Moves the 6-layer middleware chain and 23 inline if/elif dispatch branches out of
api/combat/reactions.py into registered, testable pipeline tables.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

from services.combat_pipeline.reaction_registry import (
    CONTROL_DAMAGE_SAVE_REGISTRY,
    FALL_DAMAGE_REACTION_REGISTRY,
    PENDING_ATTACK_OWNER_REGISTRY,
    REACTION_MIDDLEWARE_CHAIN,
    ControlDamageSaveRoute,
    FallDamageReactionRoute,
    PendingAttackOwnerRoute,
)

_BOOTSTRAPPED = False


def ensure_reaction_routes_registered() -> None:
    """Register all built-in combat reaction dispatchers once (idempotent)."""
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    _BOOTSTRAPPED = True
    _register_middleware_chain()
    _register_control_damage_save_routes()
    _register_fall_damage_routes()
    _register_pending_attack_owner_routes()


def _register_middleware_chain() -> None:
    def boss_return_mw(next_fn):
        async def _wrapped(session_id, req, db, user_id):
            from services.combat_banishment_return_boss_service import finish_boss_return_reaction

            return await finish_boss_return_reaction(
                db, session_id=session_id, req=req, user_id=user_id, resolve_reaction=next_fn
            )
        return _wrapped

    def active_after_damage_mw(next_fn):
        async def _wrapped(session_id, req, db, user_id):
            from api.combat.reactions import _use_reaction
            from services.combat_active_after_damage_service import finish_active_after_damage

            return await finish_active_after_damage(
                db, session_id=session_id, req=req, user_id=user_id,
                resolve_reaction=_use_reaction, resolve_other=next_fn,
            )
        return _wrapped

    def active_miss_mw(next_fn):
        async def _wrapped(session_id, req, db, user_id):
            from services.combat_active_miss_service import finish_active_miss

            return await finish_active_miss(
                db, session_id=session_id, req=req, user_id=user_id, resolve_reaction=next_fn
            )
        return _wrapped

    def active_protection_mw(next_fn):
        async def _wrapped(session_id, req, db, user_id):
            from services.combat_active_protection_service import finish_active_protection

            return await finish_active_protection(
                db, session_id=session_id, req=req, user_id=user_id, resolve_reaction=next_fn
            )
        return _wrapped

    def riposte_protection_mw(next_fn):
        async def _wrapped(session_id, req, db, user_id):
            from services.combat_riposte_protection_service import finish_riposte_protection

            return await finish_riposte_protection(
                session_id, req, db, user_id, resolve_reaction=next_fn
            )
        return _wrapped

    def ray_aftermath_mw(next_fn):
        async def _wrapped(session_id, req, db, user_id):
            from services.combat_ray_aftermath_service import finish_ray_aftermath

            return await finish_ray_aftermath(
                db, session_id=session_id, req=req, user_id=user_id,
                resolve_reaction=next_fn, resolve_other=next_fn,
            )
        return _wrapped

    for name, mw in (
        ("boss_return", boss_return_mw),
        ("active_after_damage", active_after_damage_mw),
        ("active_miss", active_miss_mw),
        ("active_protection", active_protection_mw),
        ("riposte_protection", riposte_protection_mw),
        ("ray_aftermath", ray_aftermath_mw),
    ):
        REACTION_MIDDLEWARE_CHAIN.add(name, mw)


def _register_control_damage_save_routes() -> None:
    async def _missile(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_magic_missile_continuation_service import resolve_missile_control_save
        return await resolve_missile_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    async def _single(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_single_spell_service import resolve_single_control_save
        return await resolve_single_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    async def _ray(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_ray_concentration_service import resolve_ray_control_save
        return await resolve_ray_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    async def _hazard_boss_fall(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_boss_save_damage_service import resolve_reaction
        return await resolve_reaction(db, session, combat, character, req, {}, user_id, control_prompt=prompt)

    async def _hazard_recharge_fall(db, *, session, combat, character, req, prompt, user_id):
        from api.combat.reactions import _resolve_recharge_reaction
        return await _resolve_recharge_reaction(db, session, combat, character, req, {}, user_id, control_prompt=prompt)

    async def _hazard_default(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_hazard_control_save_service import resolve_hazard_control_save
        return await resolve_hazard_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    async def _opportunity(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_opportunity_control_save_service import resolve_opportunity_control_save
        return await resolve_opportunity_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    async def _ai_weapon(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_ai_weapon_control_save_service import resolve_weapon_control_save
        return await resolve_weapon_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    async def _shared_spell(db, *, session, combat, character, req, prompt, user_id):
        from services.combat_shared_spell_damage_service import resolve_shared_control_save
        return await resolve_shared_control_save(
            db, session=session, combat=combat, character=character, req=req, prompt=prompt, user_id=user_id
        )

    for route in (
        ControlDamageSaveRoute(("missile_spell_damage",), "missile_spell_damage", _missile),
        ControlDamageSaveRoute(("single_spell_damage",), "single_spell_damage", _single),
        ControlDamageSaveRoute(("ray_spell_damage",), "ray_spell_damage", _ray),
        ControlDamageSaveRoute(
            ("hazard_damage",),
            "hazard_damage",
            _hazard_default,
            hazard_subsources={
                "boss_fall_damage": _hazard_boss_fall,
                "ai_recharge_fall": _hazard_recharge_fall,
            },
        ),
        ControlDamageSaveRoute(("opportunity_damage",), "opportunity_damage", _opportunity),
        ControlDamageSaveRoute(("ai_weapon_damage",), "ai_weapon_damage", _ai_weapon),
        ControlDamageSaveRoute(("area_spell_damage", "acid_spell_damage"), "shared_spell_damage", _shared_spell),
    ):
        CONTROL_DAMAGE_SAVE_REGISTRY.register(route)


def _register_fall_damage_routes() -> None:
    async def _boss_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_boss_save_damage_service import resolve_reaction
        return await resolve_reaction(db, session, combat, player, req, incoming, user_id)

    async def _recharge_fall(db, *, session, combat, player, req, incoming, user_id):
        from api.combat.reactions import _resolve_recharge_reaction
        return await _resolve_recharge_reaction(db, session, combat, player, req, incoming, user_id)

    async def _arcane_charge_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.arcane_charge_feather_fall_counterspell_service import resolve_charge_fall
        return await resolve_charge_fall(db, session, combat, player, req, incoming)

    async def _return_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_banishment_return_fall_reaction_service import resolve_return_fall
        return await resolve_return_fall(db, session, combat, player, req, incoming)

    async def _linked_pushing_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_linked_pushing_fall_service import resolve_linked_pushing_fall
        return await resolve_linked_pushing_fall(
            db, session=session, combat=combat, caster=player, req=req, pending=incoming
        )

    async def _area_push_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_area_push_fall_service import resolve_area_push_fall
        return await resolve_area_push_fall(
            db, session=session, combat=combat, caster=player, req=req, pending=incoming
        )

    async def _reaction_move_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_reaction_move_fall_service import resolve_reaction_move_fall
        return await resolve_reaction_move_fall(
            db, session=session, combat=combat, caster=player, req=req, pending=incoming
        )

    async def _shove_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_shove_fall_service import resolve_shove_fall
        return await resolve_shove_fall(db, session, combat, player, req, incoming)

    async def _pushing_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_pushing_fall_service import resolve_pushing_fall
        return await resolve_pushing_fall(db, session, combat, player, req, incoming)

    async def _move_fall(db, *, session, combat, player, req, incoming, user_id):
        from services.combat_fall_move_service import resolve_move_fall
        return await resolve_move_fall(db, session, combat, player, req, incoming)

    # Order matches exact original precedence in api/combat/reactions.py.
    for route in (
        FallDamageReactionRoute("boss_fall", "boss_fall", _boss_fall),
        FallDamageReactionRoute("recharge_fall", "recharge_fall", _recharge_fall),
        FallDamageReactionRoute("arcane_charge_fall_owner_id", "arcane_charge_fall", _arcane_charge_fall, project_ai_prompts=True),
        FallDamageReactionRoute("return_fall_event_id", "return_fall", _return_fall, project_ai_prompts=True),
        FallDamageReactionRoute("linked_pushing_fall", "linked_pushing_fall", _linked_pushing_fall),
        FallDamageReactionRoute("area_push_fall", "area_push_fall", _area_push_fall),
        FallDamageReactionRoute("reaction_move_fall", "reaction_move_fall", _reaction_move_fall),
        FallDamageReactionRoute("shove_fall_owner_id", "shove_fall", _shove_fall, project_ai_prompts=True),
        FallDamageReactionRoute("active_aftermath_owner_id", "pushing_fall", _pushing_fall, project_ai_prompts=True),
        FallDamageReactionRoute(None, "move_fall", _move_fall),
    ):
        FALL_DAMAGE_REACTION_REGISTRY.register(route)


def _register_pending_attack_owner_routes() -> None:
    async def _active_damage(db, *, session, combat, character, req, user_id=None):
        from services.combat_active_damage_service import resolve_active_damage
        return await resolve_active_damage(db, session=session, combat=combat, character=character, req=req)

    async def _active_retaliation(db, *, session, combat, character, req, user_id=None):
        from services.combat_active_retaliation_service import resolve_active_retaliation
        return await resolve_active_retaliation(db, session=session, combat=combat, character=character, req=req)

    async def _ready_spell_hit(db, *, session, combat, character, req, user_id=None):
        from services.combat_ready_spell_hit_service import resolve_ready_spell_hit
        return await resolve_ready_spell_hit(db, session=session, combat=combat, character=character, req=req)

    async def _ai_spell_hit(db, *, session, combat, character, req, user_id=None):
        from services.combat_ai_spell_hit_service import resolve_ai_spell_hit
        return await resolve_ai_spell_hit(db, session=session, combat=combat, character=character, req=req, user_id=user_id)

    async def _spell_hit(db, *, session, combat, character, req, user_id=None):
        from services.combat_spell_hit_reaction_service import resolve_spell_hit
        return await resolve_spell_hit(db, session=session, combat=combat, character=character, req=req)

    for route in (
        PendingAttackOwnerRoute("active_damage_owner_id", "active_damage", _active_damage),
        PendingAttackOwnerRoute("active_aftermath_owner_id", "active_retaliation", _active_retaliation),
        PendingAttackOwnerRoute("ready_spell_hit_owner_id", "ready_spell_hit", _ready_spell_hit),
        PendingAttackOwnerRoute("ai_spell_hit_owner_id", "ai_spell_hit", _ai_spell_hit, pass_user_id=True),
        PendingAttackOwnerRoute("spell_hit_owner_id", "spell_hit", _spell_hit),
    ):
        PENDING_ATTACK_OWNER_REGISTRY.register(route)
