import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from schemas.authored_module import AuthoredModule
from schemas.entity_visual import EntityVisual, WORLD_ART_CATALOG
from schemas.gameplay import GameplayState, WorldEntity, WorldFact
from services.authored_module_service import authored_rag_chunks
from services.campaign_visibility_service import public_game_state
from services.entity_visual_service import public_entity_portrait, public_npc_portraits
from services.gameplay_domain import public_gameplay_state

ART = "monster-mimic-v1"


@pytest.mark.parametrize("value", ["https://example.com/x.webp", "../../secret", "missing", "", None])
def test_entity_art_rejects_non_catalog_values(value):
    with pytest.raises(ValidationError):
        EntityVisual(asset_id=value)


def test_visual_visibility_and_reveal_fact_are_both_required():
    raw = {"asset_id": ART, "requires_fact": "revealed",
           "visibility": {"scope": "characters", "character_ids": ["alice"]}}
    assert public_entity_portrait(raw, viewer_character_id="alice") is None
    assert public_entity_portrait(raw, viewer_character_id="bob", known_fact_ids={"revealed"}) is None
    result = public_entity_portrait(raw, viewer_character_id={"alice", "companion"}, known_fact_ids={"revealed"})
    assert result["asset_id"] == ART
    assert set(result) == {"source", "asset_id", "crop"}
    assert public_entity_portrait({"asset_id": ART, "visibility": {"scope": "dm"}}) is None
    assert public_entity_portrait(None) is None


def test_private_world_facts_do_not_unlock_art_or_leak_raw_visual():
    state = GameplayState()
    state.world.facts["secret"] = WorldFact(id="secret", subject_id="mimic", text="真身",
        visibility={"scope": "characters", "character_ids": ["alice"]})
    raw = {"gameplay": state.model_dump(), "enemies": [{"id": "e", "visual": {
        "asset_id": ART, "requires_fact": "secret"}}]}
    other = public_game_state(raw, {}, viewer_character_id="bob")
    mine = public_game_state(raw, {}, viewer_character_id="alice")
    assert ART not in json.dumps(other)
    assert mine["enemies"][0]["portrait"]["asset_id"] == ART
    assert "visual" not in mine["enemies"][0]
    assert "visual" in raw["enemies"][0]  # read projection never changes save


def test_npc_join_is_by_id_and_only_uses_public_entities_and_facts():
    state = GameplayState()
    state.world.entities = {
        "a": WorldEntity(id="a", kind="npc", name="同名人物"),
        "b": WorldEntity(id="b", kind="npc", name="同名人物", visibility={"scope": "dm"}),
    }
    state.world.facts["secret"] = WorldFact(id="secret", subject_id="a", text="秘密",
                                          visibility={"scope": "dm"})
    parsed = {"npcs": [
        {"entity_id": "a", "name": "作者内部名称", "visual": {"asset_id": "npc-guard-v1"}},
        {"entity_id": "b", "name": "同名人物", "visual": {"asset_id": "npc-noble-v1"}},
    ]}
    public = public_gameplay_state(SimpleNamespace(game_state={"gameplay": state.model_dump()}))
    result = public_npc_portraits(parsed, public)
    assert len(result) == 1 and result[0]["name"] == "同名人物"
    assert result[0]["portrait"]["asset_id"] == "npc-guard-v1"
    assert result[0]["facts"] == []
    assert "秘密" not in json.dumps(result, ensure_ascii=False)
    assert public_npc_portraits({"npcs": [{"name": "同名人物", "visual": {"asset_id": ART}}]}, public)[0].get("portrait") is None


@pytest.mark.parametrize('status', ['active', 'return_pending', 'departed'])
def test_absent_npc_portrait_projects_status_without_plane_or_private_record(status):
    public = {'world': {'entities': {'guard': {'id': 'guard', 'kind': 'npc', 'name': 'Guard',
        'state': {'banishment_status': status, 'current_plane': 'secret-plane'}, 'location_id': None}}}}
    result = public_npc_portraits({}, public)
    assert result == [{'id': 'guard', 'name': 'Guard', 'banishment': {'status': status}, 'facts': []}]


def test_authored_visual_validation_and_rag_exclusion():
    root = Path(__file__).parents[3]
    raw = json.loads((root / "examples/modules/the-last-beacon.json").read_text(encoding="utf-8"))
    raw["content"]["monsters"][0].update(id="loy", visual={"asset_id": "monster-bandit-v1"})
    parsed = AuthoredModule.model_validate(raw).content.model_dump(mode="json")
    assert "monster-bandit-v1" not in json.dumps(authored_rag_chunks(parsed))
    raw["content"]["monsters"][0]["visual"]["asset_id"] = "../../secret"
    with pytest.raises(ValidationError):
        AuthoredModule.model_validate(raw)


def test_catalog_copies_and_recommended_crop_bounds():
    root = Path(__file__).parents[3]
    for path in ["frontend/src/data/worldArtCatalog.json", "frontend/public/assets/world-library-v1/catalog.json"]:
        assert json.loads((root / path).read_text(encoding="utf-8")) == WORLD_ART_CATALOG
    for asset in WORLD_ART_CATALOG["assets"]:
        assert (root / "frontend/public" / asset["path"].lstrip("/")).is_file()
        assert 0 <= asset["crop"]["x"] <= 1 and 0 <= asset["crop"]["y"] <= 1
        assert 1 <= asset["crop"]["zoom"] <= 3


@pytest.mark.parametrize("identity", [[], {}, 42, "", "a" * 101])
def test_author_entity_identity_has_safe_shape_even_without_art(identity):
    raw = json.loads((Path(__file__).parents[3] / "examples/modules/the-last-beacon.json").read_text(encoding="utf-8"))
    raw["content"]["npcs"][0] = {"name": "守卫", "entity_id": identity}
    with pytest.raises(ValidationError):
        AuthoredModule.model_validate(raw)


def test_duplicate_author_npc_identity_rejected():
    raw = json.loads((Path(__file__).parents[3] / "examples/modules/the-last-beacon.json").read_text(encoding="utf-8"))
    raw["content"]["npcs"].append({"name": "同一人", "entity_id": "ayla"})
    with pytest.raises(ValidationError):
        AuthoredModule.model_validate(raw)
