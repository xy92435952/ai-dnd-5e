"""Project only explicitly authored and currently revealed appearances."""
from copy import deepcopy

from pydantic import ValidationError

from schemas.entity_visual import ENTITY_ART_ASSETS, EntityVisual
from services.character_visibility import viewer_character_ids


def public_entity_portrait(raw, *, viewer_character_id=None, known_fact_ids=()):
    try:
        visual = EntityVisual.model_validate(raw)
    except (ValidationError, TypeError):
        return None
    scope = visual.visibility
    if scope.scope == "dm" or (scope.scope == "characters" and not
            viewer_character_ids(viewer_character_id).intersection(scope.character_ids)):
        return None
    if visual.requires_fact and visual.requires_fact not in known_fact_ids:
        return None
    crop = visual.crop.model_dump() if visual.crop else ENTITY_ART_ASSETS[visual.asset_id].get(
        "crop", {"x": .5, "y": 0, "zoom": 1.8},
    )
    return {"source": "builtin", "asset_id": visual.asset_id, "crop": deepcopy(crop)}


def public_npc_portraits(parsed, public_gameplay, *, viewer_character_id=None):
    """Join by stable world entity ID, never infer a portrait from a person's name."""
    world = public_gameplay.get("world") or {}
    entities = world.get("entities") or {}
    sources = {npc["entity_id"]: npc for npc in parsed.get("npcs", [])
               if isinstance(npc, dict) and isinstance(npc.get("entity_id"), str)}
    result = []
    for entity in entities.values():
        if entity.get("kind") != "npc":
            continue
        npc = {"id": entity["id"], "name": entity["name"],
               "location_id": entity.get("location_id")}
        status = (entity.get('state') or {}).get('banishment_status')
        if status in {'active', 'return_pending', 'departed'}:
            npc['banishment'] = {'status': status}
        source = sources.get(entity["id"], {})
        portrait = public_entity_portrait(source.get("visual"),
            viewer_character_id=viewer_character_id, known_fact_ids=world.get("facts", {}))
        if portrait:
            npc["portrait"] = portrait
        npc["facts"] = [{"id": fact["id"], "text": fact["text"]}
                        for fact in (world.get("facts") or {}).values()
                        if fact.get("subject_id") == entity["id"]][:8]
        # Locations must themselves be visible before their name is sent.
        location = entities.get(entity.get("location_id"))
        if location and location.get("kind") == "location":
            npc["location_name"] = location["name"]
        else:
            npc.pop("location_id", None)
        result.append(npc)
    return result
