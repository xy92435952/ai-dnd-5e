from pathlib import Path

from services.combat_pipeline.counterspell_registry import (
    CounterspellParentRegistry,
    MovementFamilyBinderRegistry,
)


EXPECTED_PARENTS = {
    "active_damage_absorb",
    "active_rebuke", "incoming_rebuke", "movement_rebuke", "ray_rebuke",
    "legendary_rebuke", "riposte_rebuke", "commanders_rebuke", "ai_return_rebuke",
    "active_retaliation", "riposte_hit", "commanders_hit", "legendary_hit", "movement_hit",
    "enemy_weapon_shield", "enemy_active_weapon_absorb", "enemy_boss_weapon_shield",
    "enemy_allied_ai_weapon_absorb", "enemy_allied_ai_weapon_shield",
    "enemy_commanders_weapon_absorb", "enemy_commanders_weapon_shield",
    "enemy_riposte_weapon_absorb", "enemy_riposte_weapon_shield",
    "enemy_active_sweep_absorb", "enemy_active_sweep_shield",
    "enemy_spell_shield", "enemy_spell_absorb",
    "ai_ray_enemy_shield", "ai_enemy_spell_shield", "ai_enemy_spell_absorb",
    "ready_enemy_weapon_shield", "ready_enemy_spell_shield",
    "enemy_movement_weapon_absorb", "enemy_movement_sweep_absorb", "enemy_movement_sweep_shield",
    "recharge_absorb", "boss_save_absorb", "incoming_rebuke_absorb", "incoming_agathys_absorb",
    "hazard_absorb", "enemy_hazard_absorb",
    "boss_feather_fall", "recharge_feather_fall", "arcane_charge_feather_fall", "return_feather_fall",
    "move_feather_fall", "pushing_feather_fall", "linked_pushing_feather_fall",
    "area_push_feather_fall", "reaction_move_feather_fall", "shove_feather_fall",
    "active_weapon_hit", "ready_weapon_hit", "ready_hit", "confusion_hit", "wild_magic_fireball",
}


def test_parent_registry_loads_each_expected_kind_once():
    registry = CounterspellParentRegistry()
    assert registry.all_kinds() == EXPECTED_PARENTS
    declared = [kind for adapter in registry.all_adapters() for kind in adapter.parent_kinds]
    assert len(declared) == len(set(declared)) == len(EXPECTED_PARENTS)


def test_movement_registry_loads_all_binders_once(monkeypatch):
    registry = MovementFamilyBinderRegistry()
    registered = []
    register = registry.register

    def record(family, *, binder, prompt_flag):
        assert callable(binder)
        registered.append(family)
        register(family, binder=binder, prompt_flag=prompt_flag)

    monkeypatch.setattr(registry, "register", record)
    expected_flags = {
        "area": "area_push_pending",
        "pushing": "pending_pushing",
        "maneuver_drag": "maneuver_drag_pending",
        "voluntary_drag": "voluntary_drag_pending",
        "shove": "shove_ready_pending",
        "linked_pushing": "linked_pushing_ready_pending",
    }
    assert registry.families() == expected_flags.keys()
    assert len(registered) == len(expected_flags)
    for family, flag in expected_flags.items():
        assert registry.prompt_flags(family) == {flag: True}


def test_counterspell_services_keep_parent_dispatch_in_registry():
    services = Path(__file__).resolve().parents[2] / "services"
    assert (services / "instant_counterspell_service.py").read_text(encoding="utf-8").count("parent_kind") <= 15
    assert (services / "defense_counterspell_service.py").read_text(encoding="utf-8").count("parent_kind") <= 4
