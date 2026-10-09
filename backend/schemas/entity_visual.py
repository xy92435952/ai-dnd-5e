"""Explicit author-owned appearances; a picture never grants rules or knowledge."""
import json
from pathlib import Path

from pydantic import Field, field_validator

from schemas.character_appearance import PortraitCrop
from schemas.gameplay import DomainModel, FactVisibility

_DATA = Path(__file__).resolve().parents[1] / "data"
WORLD_ART_CATALOG = json.loads((_DATA / "world_art_catalog.json").read_text(encoding="utf-8"))
CHARACTER_ART_CATALOG = json.loads((_DATA / "character_art_catalog.json").read_text(encoding="utf-8"))
ENTITY_ART_ASSETS = {a["id"]: a for c in (CHARACTER_ART_CATALOG, WORLD_ART_CATALOG) for a in c["assets"]}


class EntityVisual(DomainModel):
    asset_id: str = Field(max_length=100, json_schema_extra={"enum": sorted(ENTITY_ART_ASSETS)})
    crop: PortraitCrop | None = None
    visibility: FactVisibility = Field(default_factory=FactVisibility)
    requires_fact: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("asset_id")
    @classmethod
    def known_asset(cls, value):
        if value not in ENTITY_ART_ASSETS:
            raise ValueError("asset_id must identify a built-in character, NPC or creature illustration")
        return value
