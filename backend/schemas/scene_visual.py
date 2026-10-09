"""Author-owned decorative metadata; never a source of game mechanics."""
import json
from pathlib import Path

from pydantic import Field, field_validator

from schemas.gameplay import DomainModel

SCENE_ART_CATALOG = json.loads((Path(__file__).resolve().parents[1] / "data/scene_art_catalog.json").read_text(encoding="utf-8"))
SCENE_ASSET_IDS = {item["id"] for item in SCENE_ART_CATALOG["assets"]}
SCENE_ENVIRONMENTS = {item["environment"] for item in SCENE_ART_CATALOG["assets"]}


class SceneVisual(DomainModel):
    environment: str | None = Field(default=None, json_schema_extra={"enum": [None, "neutral", *sorted(SCENE_ENVIRONMENTS)]})
    asset_id: str | None = Field(default=None, json_schema_extra={"enum": [None, "none", *sorted(SCENE_ASSET_IDS)]})

    @field_validator("environment")
    @classmethod
    def known_environment(cls, value):
        if value is not None and value not in SCENE_ENVIRONMENTS | {"neutral"}:
            raise ValueError("environment must be a known scene environment")
        return value

    @field_validator("asset_id")
    @classmethod
    def known_asset(cls, value):
        if value is not None and value not in SCENE_ASSET_IDS | {"none"}:
            raise ValueError("asset_id must identify a built-in scene illustration or none")
        return value


def public_scene_visual(raw):
    """Tolerate old/future saves while exposing only recognized catalog values."""
    if not isinstance(raw, dict):
        return {}
    result = {}
    environment = raw.get("environment")
    asset = raw.get("asset_id")
    if isinstance(environment, str) and environment in SCENE_ENVIRONMENTS | {"neutral"}:
        result["environment"] = environment
    if isinstance(asset, str) and asset in SCENE_ASSET_IDS | {"none"}:
        result["asset_id"] = asset
    return result
