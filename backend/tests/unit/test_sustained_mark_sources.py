"""Caster-owned mark facts, independent of attack dice and persistent saves."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models import Character
from services.combat_spell_effect_service import (
    _apply_condition_to_character,
    _apply_condition_to_enemy,
)
from services.combat_sustained_source_service import (
    capture_sustained_damage_context,
    capture_sustained_damage_context_from_target,
    context_allows_mark,
    read_sustained_damage_context,
)


SPELLS = [("Hex", "hexed"), ("Hunter's Mark", "hunters_marked")]


def actor(actor_id, *, enemy=False, concentration=None):
    fields = dict(id=actor_id, concentration=concentration, conditions=[],
                  condition_durations={}, class_resources={})
    return fields if enemy else SimpleNamespace(**fields)


def field(entity, key):
    return entity[key] if isinstance(entity, dict) else getattr(entity, key)


def put(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)


def snapshot(entity):
    return deepcopy(entity if isinstance(entity, dict) else vars(entity))


def ledger(target):
    return (target["condition_sources"] if isinstance(target, dict)
            else target.class_resources["condition_sources"])


def mark(target, caster, spell="Hex", condition="hexed"):
    apply = _apply_condition_to_enemy if isinstance(target, dict) else _apply_condition_to_character
    apply(target, condition, 600, caster_id=field(caster, "id"), spell_name=spell,
          spell_level=1, is_concentration=True)


def capture(caster, subject, **overrides):
    return capture_sustained_damage_context_from_target(**{
        "attacker": caster, "attacker_id": field(caster, "id"),
        "target": subject, "target_id": field(subject, "id"), **overrides,
    })


def allowed(context, caster, target, spell="Hex"):
    return context_allows_mark(context, attacker_id=field(caster, "id"),
                               target_id=field(target, "id"), spell_name=spell)


@pytest.mark.parametrize("enemy", [False, True])
@pytest.mark.parametrize("spell,condition", SPELLS)
def test_two_casters_and_two_targets_never_borrow_the_other_casters_mark(enemy, spell, condition):
    first, second = [actor(name, enemy=enemy, concentration=spell) for name in ("first", "second")]
    left, right = [actor(name, enemy=enemy) for name in ("left", "right")]
    mark(left, first, spell, condition)
    mark(right, second, spell, condition)
    before = [snapshot(value) for value in (first, second, left, right)]

    for caster, own, foreign in ((first, left, right), (second, right, left)):
        own_context = capture(caster, own)
        assert own_context["marks"][condition] == {"owned": True, "projected": True}
        assert allowed(own_context, caster, own, spell)
        foreign_context = capture(caster, foreign)
        assert foreign_context["marks"][condition] == {"owned": False, "projected": False}
        assert not allowed(foreign_context, caster, foreign, spell)

    assert [snapshot(value) for value in (first, second, left, right)] == before


@pytest.mark.parametrize("enemy", [False, True])
@pytest.mark.parametrize("spell,condition", SPELLS)
def test_same_target_each_caster_keeps_own_mark_under_explicit_project_ruling(enemy, spell, condition):
    first, second = [actor(name, enemy=enemy, concentration=spell) for name in ("first", "second")]
    target = actor("target", enemy=enemy)
    mark(target, first, spell, condition)
    mark(target, second, spell, condition)

    older, current = capture(first, target), capture(second, target)
    assert older["marks"][condition] == {"owned": True, "projected": False}
    assert current["marks"][condition] == {"owned": True, "projected": True}
    assert allowed(older, first, target, spell)
    assert allowed(current, second, target, spell)


@pytest.mark.parametrize("enemy", [False, True])
@pytest.mark.parametrize("saved_name,canonical,condition", [
    ("诡异诅咒", "Hex", "hexed"),
    ("妖术", "Hex", "hexed"),
    ("猎手印记", "Hunter's Mark", "hunters_marked"),
])
def test_chinese_spell_labels_resolve_without_inventing_identity_pins(enemy, saved_name, canonical, condition):
    caster, target = actor("caster", enemy=enemy, concentration=saved_name), actor("target", enemy=enemy)
    mark(target, caster, saved_name, condition)
    result = capture(caster, target)
    assert result["attacker_concentration"] == saved_name
    assert result["spell_name"] == canonical
    assert allowed(result, caster, target, canonical)
    assert "spell_identity" not in ledger(target)[condition][0]


@pytest.mark.parametrize("enemy", [False, True])
@pytest.mark.parametrize("owner_key", ["source_id", "caster_id"])
def test_explicit_legacy_duration_proves_owner_without_get_migration(enemy, owner_key):
    caster, target = actor("caster", enemy=enemy, concentration="Hex"), actor("target", enemy=enemy)
    put(target, "conditions", ["hexed"])
    put(target, "condition_durations", {"hexed": {
        "duration_rounds": 5, owner_key: "caster", "spell_name": "诡异诅咒",
    }})
    before = snapshot(target)
    result = capture(caster, target)
    assert result["marks"]["hexed"] == {"owned": True, "projected": True}
    assert allowed(result, caster, target)
    assert snapshot(target) == before


@pytest.mark.parametrize("duration", [
    None,
    5,
    {"duration_rounds": 5, "spell_name": "Hex"},
    {"duration_rounds": 5, "source_id": "other", "spell_name": "Hex"},
    {"duration_rounds": 5, "source_id": "caster", "spell_name": "Hunter's Mark"},
    {"duration_rounds": 0, "source_id": "caster", "spell_name": "Hex"},
    {"duration_rounds": 5, "source_id": "caster", "spell_name": "Hex", "source_type": "spell"},
])
def test_bare_unknown_foreign_or_expired_legacy_mark_is_not_owned(duration):
    caster, target = actor("caster", concentration="Hex"), actor("target")
    target.conditions = ["hexed"]
    target.condition_durations = {"hexed": deepcopy(duration)} if duration is not None else {}
    before = snapshot(target)
    assert not allowed(capture(caster, target), caster, target)
    assert snapshot(target) == before


@pytest.mark.parametrize("enemy", [False, True])
@pytest.mark.parametrize("corruption", [
    "duplicate_uuid", "multiple_own", "multiple_legacy_own", "foreign_target",
    "malformed_target", "ordinary_source", "expired_clock", "bad_clock_version",
    "boolean_clock_version", "missing_clock_duration", "foreign_clock_owner",
])
def test_ambiguous_or_invalid_ledger_cannot_borrow_valid_public_duration(enemy, corruption):
    caster, target = actor("caster", enemy=enemy, concentration="Hex"), actor("target", enemy=enemy)
    mark(target, caster)
    rows = ledger(target)["hexed"]
    row = rows[0]
    if corruption == "duplicate_uuid":
        rows.append({**deepcopy(row), "caster_id": "other"})
    elif corruption in {"multiple_own", "multiple_legacy_own"}:
        rows.append({**deepcopy(row), "condition_instance_id": "another-instance"})
        if corruption == "multiple_legacy_own":
            for value in rows:
                value.pop("condition_instance_id")
    elif corruption == "foreign_target":
        row["target_id"] = "another-target"
    elif corruption == "malformed_target":
        row["target_id"] = []
    elif corruption == "ordinary_source":
        row["source_type"] = "spell"
    elif corruption == "expired_clock":
        row["condition_clock"]["duration"]["duration_rounds"] = 0
    elif corruption == "bad_clock_version":
        row["condition_clock"]["version"] = 2
    elif corruption == "boolean_clock_version":
        row["condition_clock"]["version"] = True
    elif corruption == "missing_clock_duration":
        row["condition_clock"].pop("duration")
    elif corruption == "foreign_clock_owner":
        row["condition_clock"]["duration"]["source_id"] = "other"
    before = snapshot(target)
    assert not allowed(capture(caster, target), caster, target)
    assert snapshot(target) == before


@pytest.mark.parametrize("location", ["source", "clock", "concentration"])
@pytest.mark.parametrize("pin", [
    {"version": 1, "spell_id": "5e_2014:spell:hex"},
    {"version": 9, "spell_id": "5e_2014:spell:web"},
    {"version": 1, "spell_id": "5e_2014:spell:web"},
])
def test_unknown_invalid_or_different_spell_pin_never_authorizes_a_mark(location, pin):
    # Hex/Hunter's Mark are not in the reviewed identity manifest. A plausible
    # string is deliberately not treated as a legal new identity in this test.
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    row = ledger(target)["hexed"][0]
    if location == "source":
        row["spell_identity"] = deepcopy(pin)
    elif location == "clock":
        row["condition_clock"]["duration"]["spell_identity"] = deepcopy(pin)
    else:
        caster.class_resources["_concentration_instance"] = {
            "spell_name": "Hex", "spell_identity": deepcopy(pin),
        }
    before = snapshot(caster), snapshot(target)
    assert not allowed(capture(caster, target), caster, target)
    assert (snapshot(caster), snapshot(target)) == before


@pytest.mark.parametrize("pin", [
    {"version": 99, "spell_id": "invalid"},
    {"version": 1, "spell_id": "5e_2014:spell:web"},
])
def test_corrupt_public_projection_pin_does_not_raise_or_rewrite_private_owner(pin):
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    target.condition_durations["hexed"]["spell_identity"] = deepcopy(pin)
    before = snapshot(target)
    result = capture(caster, target)
    assert result["marks"]["hexed"]["owned"]
    assert not result["marks"]["hexed"]["projected"]
    assert snapshot(target) == before


def test_legacy_ledger_with_explicitly_expired_owned_public_timer_is_not_active():
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    row = ledger(target)["hexed"][0]
    row.pop("condition_clock")
    row.pop("condition_instance_id")
    row.pop("condition_projection")
    target.condition_durations["hexed"]["duration_rounds"] = 0
    before = snapshot(target)
    assert not allowed(capture(caster, target), caster, target)
    assert snapshot(target) == before


def test_legacy_duration_with_explicit_wrong_target_cannot_prove_ownership():
    caster, target = actor("caster", concentration="Hex"), actor("target")
    target.conditions = ["hexed"]
    target.condition_durations = {"hexed": {
        "duration_rounds": 5, "source_id": "caster", "spell_name": "Hex",
        "target_id": "other-target",
    }}
    assert not allowed(capture(caster, target), caster, target)


@pytest.mark.parametrize("resources", [
    ["invalid-resources"],
    {"_concentration_instance": ["invalid-instance"]},
])
def test_unreadable_saved_caster_metadata_fails_closed_without_mutation(resources):
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    caster.class_resources = deepcopy(resources)
    before = snapshot(caster), snapshot(target)
    assert not allowed(capture(caster, target), caster, target)
    assert (snapshot(caster), snapshot(target)) == before


def test_snapshot_is_frozen_and_reader_returns_an_independent_deep_copy():
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    result = capture(caster, target)
    expected = deepcopy(result)
    copied = read_sustained_damage_context(result, attacker_id="caster", target_id="target")
    copied["marks"]["hexed"]["owned"] = False
    copied["attacker_concentration"] = "Bless"
    assert result == expected

    caster.concentration = None
    target.conditions.clear()
    ledger(target)["hexed"][0]["caster_id"] = "other"
    target.condition_durations.clear()
    assert result == expected and allowed(result, caster, target)
    assert not allowed(capture(caster, target), caster, target)


@pytest.mark.parametrize("overrides", [
    {"attacker_id": "other"}, {"target_id": "other"},
    {"attacker": None}, {"target": None},
])
def test_capture_is_bound_to_the_actual_actor_and_target(overrides):
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    result = capture(caster, target, **overrides)
    assert not result["marks"]["hexed"]["owned"]


@pytest.mark.parametrize("attacker_id,target_id", [("other", "target"), ("caster", "other"), ("", "target")])
def test_snapshot_cannot_be_reused_for_another_actor_or_target(attacker_id, target_id):
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    result = capture(caster, target)
    assert read_sustained_damage_context(result, attacker_id=attacker_id, target_id=target_id) is None
    assert not context_allows_mark(result, attacker_id=attacker_id, target_id=target_id, spell_name="Hex")


@pytest.mark.parametrize("enemy", [False, True])
async def test_async_capture_resolves_only_the_requested_target_kind(enemy):
    caster, target = actor("caster", concentration="Hex"), actor("target", enemy=enemy)
    mark(target, caster)
    db = SimpleNamespace(get=AsyncMock(return_value=target))
    result = await capture_sustained_damage_context(db, attacker=caster, attacker_id="caster",
        target_id="target", target_is_enemy=enemy, enemies=[target] if enemy else [])
    assert allowed(result, caster, target)
    if enemy:
        db.get.assert_not_awaited()
    else:
        db.get.assert_awaited_once_with(Character, "target")


@pytest.mark.parametrize("corruption", ["version", "extra_field", "integer_flag", "projected_without_owner", "wrong_spell"])
def test_malformed_saved_snapshot_is_rejected(corruption):
    caster, target = actor("caster", concentration="Hex"), actor("target")
    mark(target, caster)
    result = capture(caster, target)
    if corruption == "version":
        result["version"] = True
    elif corruption == "extra_field":
        result["unexpected"] = True
    elif corruption == "integer_flag":
        result["marks"]["hexed"]["owned"] = 1
    elif corruption == "projected_without_owner":
        result["marks"]["hexed"]["owned"] = False
    else:
        result["spell_name"] = "Hunter's Mark"
    assert read_sustained_damage_context(result, attacker_id="caster", target_id="target") is None
    assert not allowed(result, caster, target)
