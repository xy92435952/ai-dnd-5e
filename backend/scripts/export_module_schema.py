"""Export the strict authoring contract without loading the application."""
import json
import sys
from pathlib import Path

backend = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(backend))
from schemas.authored_module import AuthoredModule  # noqa: E402
from schemas.entity_visual import EntityVisual  # noqa: E402
from schemas.enemy_behavior import EnemyBehavior  # noqa: E402

destination = backend.parent / "examples/modules/module.schema.json"
schema = AuthoredModule.model_json_schema()
# NPC/monster stat blocks intentionally retain extensible fields; publish the
# runtime-validated visual contract inside those open objects for JSON editors.
visual = EntityVisual.model_json_schema()
schema["$defs"].update(visual.pop("$defs", {}))
schema["$defs"]["EntityVisual"] = visual
schema['$defs']['EnemyBehavior'] = EnemyBehavior.model_json_schema()
for section, identity in (("npcs", "entity_id"), ("monsters", "id")):
    schema["$defs"]["AuthoredContent"]["properties"][section]["items"].update({
        "properties": {identity: {"anyOf": [{"type": "string", "minLength": 1, "maxLength": 100}, {"type": "null"}]},
                       "visual": {"anyOf": [{"$ref": "#/$defs/EntityVisual"}, {"type": "null"}]}},
        "if": {"required": ["visual"], "properties": {"visual": {"type": "object"}}},
        "then": {"required": [identity], "properties": {identity: {"type": "string", "minLength": 1, "maxLength": 100}}},
    })
schema['$defs']['AuthoredContent']['properties']['monsters']['items']['properties']['ai_behavior'] = {'$ref': '#/$defs/EnemyBehavior'}
schema['$defs']['AuthoredContent']['properties']['monsters']['items']['properties']['inorganic_body'] = {
    'anyOf': [{'type': 'boolean'}, {'type': 'null'}],
    'description': 'Explicit trusted author fact for Shatter. Names and creature types do not establish body material.'}
schema['$defs']['AuthoredContent']['properties']['monsters']['items']['properties']['physical_damage'] = {
    'anyOf': [{'$ref':'#/$defs/PhysicalDamage'}, {'type':'null'}],
    'description':'Only explicit construct templates with unique IDs. Runtime validation rejects shared fragment references and conflicting world identities.'}
destination.write_text(json.dumps(schema, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
print("Exported examples/modules/module.schema.json")
