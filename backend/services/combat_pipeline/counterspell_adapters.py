"""Saved parent behavior for instant Counterspell and its movement resumptions."""
from importlib import import_module

from services.combat_pipeline.counterspell_registry import (
    MOVEMENT_FAMILY_BINDER_REGISTRY,
    CounterspellParentAdapter,
    CounterspellParentRegistry,
    MovementFamilyBinderRegistry,
)


def _lazy(module, name):
    def call(*args, **kwargs):
        return getattr(import_module(f"services.{module}"), name)(*args, **kwargs)

    return call


def _origin_session(module):
    check = _lazy(module, "require_origin_receipt")
    return lambda db, session, combat, window, req: check(session, window)


def _origin_combat(module, name="require_origin_receipt"):
    check = _lazy(module, name)
    return lambda db, session, combat, window, req: check(session, combat, window)


def _origin_db(module):
    check = _lazy(module, "require_origin_receipt")
    return lambda db, session, combat, window, req: check(db, session, combat, window)


def _origin_frame(module):
    check = _lazy(module, "require_origin_receipt")
    return lambda db, session, combat, window, req: check(session, window, combat=combat)


def _origin_db_frame(module):
    check = _lazy(module, "require_origin_receipt")
    return lambda db, session, combat, window, req: check(db, session, window, combat=combat)


def _check_when_paying(origin, participants):
    async def check(db, session, combat, window, req):
        from fastapi import HTTPException
        from services.combat_pipeline.counterspell_registry import _maybe_await

        await _maybe_await(origin(db, session, combat, window, req))
        if req.reaction_type != "decline":
            ok, reason = await _maybe_await(participants(db, session, combat, window, {}))
            if not ok:
                raise HTTPException(409, reason)

    return check


def _participants(module, index, reason):
    find = _lazy(module, "participants")

    async def check(db, session, combat, window, actors):
        available = bool((await find(db, session, window))[index])
        return available, None if available else reason

    return check


async def _active_absorb_participants(db, session, combat, window, actors):
    from services.combat_active_damage_service import active_absorb_participants_available

    available = await active_absorb_participants_available(db, session, window)
    return available, None if available else "原武器伤害参与者已离场，可结束本次反制。"


def _boss_shield_participants(db, session, combat, window, actors):
    from services.combat_enemy_boss_shield_service import participants_present

    available = participants_present(session, combat, window)
    return available, None if available else "原传奇或巢穴攻击参与者已离场，可结束本次反制。"


def _scene_caster(db, session, combat, window, actors):
    from services.banishment_world_service import present_in_scene

    caster = actors.get(window.caster_id)
    available = caster is not None and present_in_scene(caster, session)
    return available, None if available else "原施法者已离场，可结束本次反制。"


def _ai_return_target(db, session, combat, window, actors):
    from services.banishment_world_service import present_in_scene
    from services.combat_core_spell_service import field

    # A departed target makes the paid retaliation impossible to advance.
    target = actors.get(window.cast_state.get("target_id"))
    available = (target is not None and present_in_scene(target, session)
                 and int(field(target, "hp_current", 0) or 0) > 0)
    return available, None


def _confusion_receipt(db, session, combat, window, req):
    from services.combat_confusion_shield_service import require_counter_receipts

    return require_counter_receipts(db, session, combat, window, paying=req.reaction_type != "decline")


def _flag(key):
    return lambda window: {key: True}


def _movement_owner(window):
    return {"movement_owner_id": window.cast_state["movement_owner_id"]}


def _movement_flags(flag):
    return lambda window: {flag: True, **_movement_owner(window)}


def _sweep_flags(flag):
    return lambda window: {
        flag: True,
        "active_after_damage_owner_id": window.cast_state["attacker_id"],
        "pending_attack_id": window.cast_state["attack_id"],
    }


def _hazard_flags(window, *, enemy=False):
    flags = {"hazard_absorb_counterspell": True}
    if enemy:
        flags.update(enemy_hazard_absorb_counterspell=True, hazard_target_id=window.caster_id)
        continuation = window.cast_state["continuation"]
        if continuation["source"] == "area_push":
            flags["area_push_pending"] = True
        elif continuation["source"] == "pushing" and continuation.get("movement_depth") is None:
            flags.update(pending_pushing=True, active_aftermath_owner_id=continuation["owner_id"],
                         pending_attack_id=continuation["pending_attack_id"])
    if owner := window.pending_snapshot.get("movement_owner_id"):
        flags["movement_owner_id"] = owner
    return flags


def _ai_spell_flags(flag, *, rays=False):
    def flags(window):
        result = {flag: True}
        if rays and window.cast_state.get("ray_index"):
            result["ray_progress"] = {
                "current": window.cast_state["ray_index"],
                "total": len(window.pending_snapshot["ray_sequence"]["targets"]),
            }
        return result

    return flags


def _ready_spell_flags(window):
    return {
        **_movement_flags("ready_enemy_spell_shield_counterspell")(window),
        **MOVEMENT_FAMILY_BINDER_REGISTRY.prompt_flags(window.cast_state.get("movement_family")),
    }


def _ready_spell_named(window):
    return (window.cast_state.get("defense") == "absorb_elements"
            or window.cast_state.get("movement_family") in MOVEMENT_FAMILY_BINDER_REGISTRY.families())


def _ready_weapon_flags(extra_flag):
    return lambda window: {
        **_movement_flags("ready_enemy_weapon_shield_counterspell")(window),
        **({extra_flag: True} if extra_flag else {}),
    }


def _return_fall_flags(window):
    flags = {"return_feather_fall_counterspell": True}
    if window.cast_state.get("automatic_enemy"):
        flags["hazard_target_id"] = window.pending_snapshot["target_id"]
    return flags


_FALL_PARENTS = (
    ("boss_feather_fall", "combat_boss_feather_fall_counterspell_service",
     _flag("boss_feather_fall_counterspell"), _origin_frame),
    ("recharge_feather_fall", "combat_recharge_feather_fall_counterspell_service",
     _flag("recharge_feather_fall_counterspell"), _origin_frame),
    ("arcane_charge_feather_fall", "arcane_charge_feather_fall_counterspell_service",
     _flag("arcane_charge_feather_fall_counterspell"), _origin_frame),
    ("return_feather_fall", "combat_banishment_return_fall_reaction_service",
     _return_fall_flags, _origin_frame),
    ("move_feather_fall", "move_feather_fall_counterspell_service", lambda window: {
        "move_feather_fall_counterspell": True,
        "movement_owner_id": window.pending_snapshot["movement_owner_id"],
    }, _origin_frame),
    ("pushing_feather_fall", "pushing_feather_fall_counterspell_service", lambda window: {
        "pushing_feather_fall_counterspell": True,
        "pending_pushing": True,
        "active_aftermath_owner_id": window.cast_state["owner_id"],
        "pending_attack_id": window.cast_state["attack_id"],
    }, _origin_frame),
    ("linked_pushing_feather_fall", "linked_pushing_feather_fall_counterspell_service",
     _movement_flags("linked_pushing_feather_fall_counterspell"), _origin_db_frame),
    ("area_push_feather_fall", "area_push_feather_fall_counterspell_service", lambda window: {
        "area_push_feather_fall_counterspell": True,
        "area_push_pending": True,
        **_movement_owner(window),
    }, _origin_db_frame),
    ("reaction_move_feather_fall", "reaction_move_feather_fall_counterspell_service",
     _movement_flags("reaction_move_feather_fall_counterspell"), _origin_db_frame),
    ("shove_feather_fall", "shove_feather_fall_counterspell_service", lambda window: {
        "shove_feather_fall_counterspell": True,
        "shove_fall_owner_id": window.cast_state["owner_id"],
    }, _origin_frame),
)
FALL_COUNTER_PARENTS = {kind for kind, _, _, _ in _FALL_PARENTS}


def _register_defense(registry, kind, module, *, parent="parent_matches",
                      resume="continue_cast", **options):
    kinds = (kind,) if isinstance(kind, str) else kind
    registry.register(CounterspellParentAdapter(
        kinds, kinds[0], parent_matches=_lazy(module, parent),
        continue_cast=_lazy(module, resume), **options,
    ))


def _register_enemy_weapons(registry):
    module = "enemy_shield_counterspell_service"
    participants = _participants(module, 2, "原攻击或敌方施法者已离场，可结束本次反制。")
    _register_defense(registry, "enemy_weapon_shield", module,
                      participants_available=participants,
                      require_origin_receipt=_origin_session(module), follow_replay=True)

    module = "enemy_active_weapon_absorb_service"
    _register_defense(registry, "enemy_active_weapon_absorb", module,
                      participants_available=participants, named_defense=True,
                      require_origin_receipt=_origin_combat(module), follow_replay=True)

    for kind, module, flags in (
        ("enemy_allied_ai_weapon_absorb", "enemy_allied_ai_weapon_absorb_service",
         _flag("enemy_allied_weapon_absorb_counterspell")),
        ("enemy_allied_ai_weapon_shield", "enemy_allied_ai_weapon_absorb_service",
         _flag("enemy_allied_weapon_shield_counterspell")),
        ("enemy_commanders_weapon_absorb", "enemy_commanders_weapon_absorb_service", None),
        ("enemy_commanders_weapon_shield", "enemy_commanders_weapon_absorb_service",
         _flag("enemy_commanders_weapon_shield_counterspell")),
        ("enemy_riposte_weapon_absorb", "enemy_riposte_weapon_absorb_service",
         _flag("enemy_riposte_absorb_counterspell")),
        ("enemy_riposte_weapon_shield", "enemy_riposte_weapon_absorb_service",
         _flag("enemy_riposte_shield_counterspell")),
        ("enemy_active_sweep_absorb", "enemy_active_sweep_absorb_service",
         _sweep_flags("enemy_sweep_absorb_counterspell")),
        ("enemy_active_sweep_shield", "enemy_active_sweep_absorb_service",
         _sweep_flags("enemy_sweep_shield_counterspell")),
    ):
        _register_defense(registry, kind, module, participants_available=participants,
                          require_origin_receipt=_origin_combat(module), prompt_flags=flags,
                          named_defense=True, follow_policy="none")


def _register_spell_and_ready_defenses(registry):
    module = "enemy_spell_shield_counterspell_service"
    participants = _participants(module, 2, "原法术参与者已离场，可结束本次反制。")
    for kind in ("enemy_spell_shield", "enemy_spell_absorb"):
        _register_defense(registry, kind, module, participants_available=participants,
                          require_origin_receipt=_origin_session(module), follow_replay=True,
                          named_defense=kind == "enemy_spell_absorb")

    module = "ai_spell_enemy_shield_service"
    participants = _participants(module, 2, "原法术参与者已离场，可结束本次反制。")
    for kind, flag, named, rays in (
        ("ai_ray_enemy_shield", "ai_ray_enemy_shield_counterspell", False, True),
        ("ai_enemy_spell_shield", "ai_enemy_spell_shield_counterspell", True, False),
        ("ai_enemy_spell_absorb", "ai_enemy_spell_absorb_counterspell", True, True),
    ):
        _register_defense(registry, kind, module, participants_available=participants,
                          require_origin_receipt=_origin_combat(module, "require_ai_shield_origin"),
                          prompt_flags=_ai_spell_flags(flag, rays=rays), named_defense=named,
                          follow_replay=True)

    module = "ready_enemy_weapon_shield_service"
    participants = _participants(module, 2, "原准备攻击参与者已离场，可结束本次反制。")
    for kinds, extra_flag, named in (
        (("ready_enemy_weapon_shield",), None,
         lambda window: (window.cast_state.get("parent_frame") or {}).get("source") == "opportunity"),
        (("enemy_movement_weapon_absorb", "enemy_movement_sweep_absorb"),
         "enemy_movement_weapon_absorb_counterspell", True),
        (("enemy_movement_sweep_shield",), "enemy_movement_sweep_shield_counterspell", True),
    ):
        _register_defense(registry, kinds, module, participants_available=participants,
                          require_origin_receipt=_origin_db(module),
                          prompt_flags=_ready_weapon_flags(extra_flag), named_defense=named,
                          follow_policy="movement_receipt")

    module = "ready_enemy_spell_shield_counterspell_service"
    _register_defense(
        registry, "ready_enemy_spell_shield", module,
        participants_available=_participants(module, 2, "原准备法术参与者已离场，可结束本次反制。"),
        require_origin_receipt=_origin_db(module), prompt_flags=_ready_spell_flags,
        named_defense=_ready_spell_named, follow_policy="movement_receipt",
    )


def _register_rebukes(registry):
    module = "rebuke_counterspell_service"
    ray_receipt_matches = _lazy("ray_rebuke_counterspell_service", "receipt_context_matches")
    for kind, options in (
        ("active_rebuke", {"prompt_flags": lambda window: {
            "active_after_damage_owner_id": window.cast_state["parent_id"],
            "pending_attack_id": window.pending_snapshot["pending_attack_id"],
        }}),
        ("incoming_rebuke", {}),
        ("movement_rebuke", {"prompt_flags": _movement_owner}),
        ("ray_rebuke", {
            "receipt_matches": lambda session, window: ray_receipt_matches(session, window.cast_state),
            "prompt_flags": lambda window: _movement_owner(window) if window.cast_state.get("movement_owner_id") else {},
        }),
        ("legendary_rebuke", {"receipt_matches": _lazy("legendary_rebuke_counterspell_service", "receipt_matches")}),
        (("riposte_rebuke", "commanders_rebuke"),
         {"receipt_matches": _lazy("maneuver_rebuke_counterspell_service", "receipt_matches")}),
        ("ai_return_rebuke", {
            "receipt_matches": _lazy("ai_return_rebuke_counterspell_service", "receipt_matches"),
            "extra_advance_check": _ai_return_target,
        }),
    ):
        _register_defense(registry, kind, module, atomic_batch=False, **options)


def register_default_adapters(registry: CounterspellParentRegistry) -> None:
    _register_enemy_weapons(registry)
    _register_spell_and_ready_defenses(registry)
    _register_rebukes(registry)

    module = "combat_active_damage_service"
    _register_defense(
        registry, "active_damage_absorb", module, parent="active_absorb_parent_matches",
        resume="continue_active_absorb", participants_available=_active_absorb_participants,
        participants_before_roster=True,
        require_origin_receipt=_check_when_paying(
            _origin_combat(module, "require_active_absorb_receipts"), _active_absorb_participants),
    )
    module = "combat_enemy_boss_shield_service"
    _register_defense(
        registry, "enemy_boss_weapon_shield", module, participants_available=_boss_shield_participants,
        require_origin_receipt=_check_when_paying(_origin_frame(module), _boss_shield_participants),
    )
    module = "combat_recharge_absorb_service"
    _register_defense(registry, ("recharge_absorb", "boss_save_absorb"), module,
                      require_origin_receipt=_origin_frame(module), follow_replay=True)
    module = "incoming_rebuke_absorb_service"
    _register_defense(registry, "incoming_rebuke_absorb", module, resume="resume_cast",
                      receipt_matches=_lazy(module, "receipt_matches"),
                      require_origin_receipt=_origin_combat(module), named_defense=True, follow_replay=True)
    module = "hazard_absorb_counterspell_service"
    _register_defense(registry, "hazard_absorb", module, participants_available=_scene_caster,
                      require_origin_receipt=_origin_session(module), prompt_flags=_hazard_flags, atomic_batch=False)
    module = "enemy_hazard_absorb_service"
    _register_defense(
        registry, "enemy_hazard_absorb", module, participants_available=_scene_caster,
        require_origin_receipt=_origin_db(module), prompt_flags=lambda window: _hazard_flags(window, enemy=True),
        named_defense=True, follow_policy="none",
    )
    module = "incoming_agathys_absorb_service"
    _register_defense(
        registry, "incoming_agathys_absorb", module, participants_available=_scene_caster,
        require_origin_receipt=_origin_combat(module), named_defense=True, follow_policy="none",
        prompt_flags=lambda window: {"enemy_agathys_absorb_counterspell": True,
                                     "retaliation_target_id": window.caster_id},
    )
    for kind, module, prompt_flags, origin in _FALL_PARENTS:
        _register_defense(registry, kind, module, prompt_flags=prompt_flags,
                          require_origin_receipt=origin(module), follow_replay=True)

    for kind, module, prompt_flags in (
        ("active_retaliation", "retaliation_defense_counterspell_service", lambda window: {
            "active_aftermath_owner_id": window.cast_state["parent_id"],
            "pending_attack_id": window.pending_snapshot["pending_attack_id"],
        }),
        ("riposte_hit", "riposte_defense_counterspell_service", None),
        ("commanders_hit", "commanders_defense_counterspell_service", None),
        ("legendary_hit", "legendary_defense_counterspell_service", None),
        ("movement_hit", "movement_defense_counterspell_service", _movement_owner),
    ):
        _register_defense(registry, kind, module, prompt_flags=prompt_flags, atomic_batch=False)

    module = "weapon_shield_counterspell_service"
    participants = _participants(module, 1, "原武器攻击参与者已离场，可结束本次反制。")
    for kind, flags in (("active_weapon_hit", None),
                        ("ready_weapon_hit", _movement_flags("ready_weapon_shield_counterspell"))):
        registry.register(CounterspellParentAdapter(
            (kind,), kind, participants_available=participants, prompt_flags=flags,
            require_origin_receipt=_origin_combat(module), follow_replay=True,
        ))
    registry.register(CounterspellParentAdapter(
        ("ready_hit",), "ready_hit", prompt_flags=_movement_owner, atomic_batch=False,
    ))
    registry.register(CounterspellParentAdapter(
        ("confusion_hit",), "confusion_hit", require_origin_receipt=_confusion_receipt,
        receipt_before_engine_checks=True, follow_policy="none",
    ))
    module = "combat_wild_magic_continuation_service"
    registry.register(CounterspellParentAdapter(
        ("wild_magic_fireball",), "wild_magic_fireball", atomic_batch=False,
        player_root=_lazy(module, "counter_root"), player_cancel=_lazy(module, "finish_countered_child"),
    ))


def _bind_area_choices(session, combat, reaction_prompt, choices):
    from services.combat_area_spell_continuation_service import bind_area_shield_after_choices

    # The completed stack can expose a different defender. Bind its parent
    # using the receipts of the actual choices that completed this stack.
    bind_area_shield_after_choices(session, combat, reaction_prompt, [
        {"key": f"reaction:{choice['event_id']}", "actor_id": choice["actor_id"], "payload": choice["payload"]}
        for choice in choices
    ])


def register_default_movement_families(registry: MovementFamilyBinderRegistry) -> None:
    registry.register("area", binder=_bind_area_choices, prompt_flag="area_push_pending")
    for family, module, handler, flag in (
        ("pushing", "combat_pushing_move_continuation_service",
         "bind_pushing_shield_after_choices", "pending_pushing"),
        ("maneuver_drag", "combat_reaction_move_continuation_service",
         "bind_maneuver_shield_after_choices", "maneuver_drag_pending"),
        ("voluntary_drag", "combat_move_continuation_service",
         "bind_voluntary_drag_shield_after_choices", "voluntary_drag_pending"),
        ("shove", "combat_shove_ready_continuation_service",
         "bind_shove_shield_after_choices", "shove_ready_pending"),
        ("linked_pushing", "combat_reaction_move_continuation_service",
         "bind_linked_pushing_shield_after_choices", "linked_pushing_ready_pending"),
    ):
        registry.register(family, binder=_lazy(module, handler), prompt_flag=flag)
