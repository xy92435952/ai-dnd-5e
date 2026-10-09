from copy import deepcopy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from schemas.authored_module import AuthoredScene
from schemas.scene_visual import SCENE_ART_CATALOG
from services.location_graph_service import build_location_graph_from_module, ensure_location_graph_state, apply_location_update, public_location_graph
from services.authored_module_service import authored_rag_chunks


def module():
    return {"scenes": [
        {"id": "arrival", "name": "旅人的歇脚处", "order": 0, "description": "普通酒馆", "visual": {"environment": "tavern"}},
        {"id": "future", "name": "未公开的地点", "order": 1, "description": "隐藏场景", "visual": {"asset_id": "cave-v1"}},
    ]}


@pytest.mark.parametrize("visual", [
    {"environment": "unknown"}, {"asset_id": "missing"},
    {"asset_id": "https://example.invalid/tracker.png"}, {"asset_id": "../../secret"},
    {"environment": "tavern", "hidden_note": "do not expose"},
])
def test_author_invalid_visual_is_rejected(visual):
    with pytest.raises(ValidationError):
        AuthoredScene.model_validate({"name": "place", "description": "scene", "order": 0, "visual": visual}, strict=True)


def test_all_catalog_assets_validate_and_frontend_catalog_agrees():
    root = Path(__file__).resolve().parents[3]
    assert json.loads((root / "frontend/src/data/sceneArtCatalog.json").read_text(encoding="utf-8")) == SCENE_ART_CATALOG
    assert json.loads((root / "frontend/public/assets/scene-art-catalog.json").read_text(encoding="utf-8")) == SCENE_ART_CATALOG
    for asset in SCENE_ART_CATALOG["assets"]:
        AuthoredScene.model_validate({"name": "place", "description": "scene", "order": 0,
                                      "visual": {"asset_id": asset["id"], "environment": asset["environment"]}}, strict=True)
        for width in (640, 1280):
            assert (root / "frontend/public/assets" / asset["library"] / f"{asset['id']}-{width}.webp").is_file()


def test_only_current_scene_visual_is_public_and_travel_switches_it():
    parsed = module()
    graph = build_location_graph_from_module(parsed)
    assert graph["nodes"][1]["visual"] == {"asset_id": "cave-v1"}
    public = public_location_graph(graph)
    assert public["nodes"][0]["visual"] == {"environment": "tavern"}
    assert "cave-v1" not in json.dumps(public)
    state = apply_location_update({"location_graph": graph}, parsed, location_id="future")
    public = public_location_graph(state["location_graph"])
    assert public["nodes"][1]["visual"] == {"asset_id": "cave-v1"}
    assert "visual" not in public["nodes"][0]
    state = apply_location_update(state, parsed, location_name="新发现的旷野")
    public = public_location_graph(state["location_graph"])
    assert all("visual" not in node for node in public["nodes"])


def test_old_save_rebinds_without_mutating_and_ignores_unmatched_or_injected_visuals():
    parsed = module()
    old = {"location_graph": build_location_graph_from_module(parsed)}
    for node in old["location_graph"]["nodes"]:
        node.pop("visual", None)
    untouched = deepcopy(old)
    projected = ensure_location_graph_state(old, parsed)
    assert projected["location_graph"]["nodes"][0]["visual"] == {"environment": "tavern"}
    assert old == untouched
    projected["location_graph"]["nodes"][0]["visual"] = {"asset_id": "harbor-v1"}
    assert ensure_location_graph_state(projected, parsed)["location_graph"]["nodes"][0]["visual"] == {"environment": "tavern"}
    assert all("visual" not in node for node in ensure_location_graph_state(projected, {})["location_graph"]["nodes"])


def test_ambiguous_names_and_new_scene_names_do_not_inherit_other_scene_visuals():
    parsed = module()
    parsed["scenes"][1]["name"] = parsed["scenes"][0]["name"]
    state = {"location_graph": {"nodes": [{"id": "legacy", "name": "旅人的歇脚处", "visited": True}], "edges": [], "current_location_id": "legacy"}}
    assert "visual" not in ensure_location_graph_state(state, parsed)["location_graph"]["nodes"][0]
    parsed["scenes"] = [{"name": "新地点", "visual": {"asset_id": "harbor-v1"}}]
    state["location_graph"]["nodes"][0]["id"] = "scene_0"
    assert "visual" not in ensure_location_graph_state(state, parsed)["location_graph"]["nodes"][0]


def test_visual_metadata_is_not_in_narrative_rag():
    chunks = authored_rag_chunks({**module(), "setting": "setting", "plot_summary": "plot"})
    assert "asset_id" not in json.dumps(chunks)
    assert "visual" not in json.dumps(chunks)
