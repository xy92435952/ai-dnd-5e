"""Import authored data without asking a model to reinterpret mechanics."""
import json

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.authored_module import AuthoredModule


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f"non-JSON numeric constant: {value}")


def parse_authored_module(content: bytes) -> AuthoredModule:
    try:
        raw = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_object,
                         parse_constant=_reject_constant)
        return AuthoredModule.model_validate(raw, strict=True)
    except ValidationError as error:
        # Do not echo entire world data or arbitrary uploaded values in an error.
        errors = [
            {"loc": ["file", *item["loc"]], "msg": item["msg"], "type": item["type"]}
            for item in error.errors(include_input=False, include_context=False)[:20]
        ]
        raise HTTPException(422, detail=errors) from error
    except (ValueError, UnicodeError, RecursionError) as error:
        raise HTTPException(422, "模组包必须是有效的 UTF-8 JSON，且不能有重复字段") from error


def authored_rag_chunks(parsed: dict) -> list[dict]:
    """Deterministic narrative chunks; timed effects stay in the world engine."""
    chunks = [{"chunk_id": "setting", "source_type": "setting",
               "content": parsed["setting"] + "\n" + parsed["plot_summary"]}]
    for section, kind in (("scenes", "scene"), ("npcs", "npc"),
                          ("monsters", "monsters_overview"), ("magic_items", "magic_item")):
        for index, item in enumerate(parsed.get(section, [])):
            if section in ("scenes", "npcs", "monsters"):
                item = {key: value for key, value in item.items() if key not in {"visual", "combat_start", "physical_space", "physical_damage", "physical_creature", "physical_entity_id"}}
            if section == "scenes":
                item.pop("passive_whispers", None)
                if isinstance(item.get("battlefield"), dict):
                    battlefield = item["battlefield"]
                    item["battlefield"] = {**battlefield, "cells": [
                        {key: value for key, value in cell.items() if key not in {"fall_from_z_ft", "landing_z_ft"}}
                        for cell in battlefield.get("cells", [])]}
            chunks.append({"chunk_id": f"{section}_{index}", "source_type": kind,
                           "content": json.dumps(item, ensure_ascii=False)})
    return chunks
