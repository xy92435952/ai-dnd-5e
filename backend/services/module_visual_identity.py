"""Stable identities for prose imports; no runtime guessing of revealed NPC names."""
from collections import Counter
import hashlib
import re


def _name(item):
    return re.sub(r'[（(][^()（）]*[）)]$', '', str(item.get('name') or '')).strip()


def prepare_visual_entities(data):
    for section, field, prefix in [('npcs', 'entity_id', 'npc'), ('monsters', 'id', 'monster')]:
        items = data.get(section) or []
        used = {str(item[field]) for item in items if item.get(field)}
        for index, item in enumerate(items):
            if not item.get(field):
                digest = hashlib.sha256(f'{item.get("name", "")}:{index}'.encode()).hexdigest()[:16]
                key = f'{prefix}-{digest}'
                while key in used:
                    key += '-new'
                item[field] = key
                used.add(key)
    # Share only an unambiguous named person with the exact same explicit appearance.
    # A disguise, different form, authored visual or differing demographic stays separate.
    npcs = data.get('npcs') or []
    counts = Counter(_name(npc) for npc in npcs)
    for monster in data.get('monsters') or []:
        name = _name(monster)
        if not name or counts[name] != 1 or not monster.get('appearance') or monster.get('visual'):
            continue
        npc = next(n for n in npcs if _name(n) == name)
        if npc.get('visual') or monster['appearance'] != npc.get('appearance'):
            continue
        if any(npc.get(f) and monster.get(f) and npc[f] != monster[f] for f in ('race', 'gender')):
            continue
        npc['art_subject_id'] = monster['art_subject_id'] = npc['entity_id']
    return data


def shared_art_key(item):
    """Explicit prepared identity plus appearance; changed forms cannot reuse old bytes."""
    subject = item.get('art_subject_id')
    if not subject or not item.get('appearance') or item.get('visual'):
        return None
    return str(subject), item['appearance']
