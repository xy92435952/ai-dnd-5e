"""Sync backend and bundled frontend allowlists from the public art manifest."""
import argparse
import json
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument("--check", action="store_true")
args = parser.parse_args()
source = root / "frontend/public/assets/world-library-v1/catalog.json"
catalog = json.loads(source.read_text(encoding="utf-8"))
assert len({a["id"] for a in catalog["assets"]}) == len(catalog["assets"])
for target in ["backend/data/world_art_catalog.json", "frontend/src/data/worldArtCatalog.json"]:
    path = root / target
    if args.check:
        assert json.loads(path.read_text(encoding="utf-8")) == catalog, target
    else:
        path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"World catalog: {len(catalog['assets'])} assets, {'verified' if args.check else 'synced'}")
