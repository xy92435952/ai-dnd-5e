"""Exploration uses the original ground ledger and the current trusted layout."""
from collections import Counter
from copy import deepcopy

from pydantic import ValidationError

from schemas.physical_damage import TouchPosition
from services.banishment_continuation_service import scope
from services.combat_fear_service import can_see_fear_source
from services.combat_held_item_service import GROUND_ITEMS, ITEM_CATEGORIES


def _point(entry, scene):
    try:
        point = TouchPosition.model_validate(entry.get('position'))
    except ValidationError:
        return None
    if (point.x < scene.width and point.y < scene.height
            and scene.grid_data.get(f'{point.x}_{point.y}') not in {'wall','total_cover'}):
        return point.model_dump()
    return None


def _available_in_scope(entry, anchor):
    return (entry.get('status') == 'available' and entry.get('holder') == 'ground'
        and entry.get('location_id') == anchor['location_id'] and entry.get('plane') == anchor['plane'])


def combat_ground_in_scope(session, combat, anchor):
    """One exact combat's still available ground entries, before exit."""
    return [entry for entry in (session.game_state or {}).get(GROUND_ITEMS, [])
        if isinstance(entry, dict) and entry.get('combat_id') == str(combat.id)
        and _available_in_scope(entry, anchor)]


def release_combat_ground_items(session, combat, scene, anchor):
    """Bind only points from the actual board that survived the clock handoff."""
    accepted = {entry['id'] for entry in combat_ground_in_scope(session, combat, anchor)
        if isinstance(entry.get('id'), str) and _point(entry,scene)}
    if not accepted:
        return
    entries = deepcopy((session.game_state or {}).get(GROUND_ITEMS, []))
    counts = Counter(entry.get('id') for entry in entries if isinstance(entry,dict) and isinstance(entry.get('id'),str))
    for entry in entries:
        if isinstance(entry,dict) and entry.get('id') in accepted and counts[entry['id']] == 1:
            entry['scene'] = scene.scene
    session.game_state = {**(session.game_state or {}), GROUND_ITEMS:entries}


def visible_exploration_ground(session, actor, scene, origin):
    """Map only public item identities to private coordinates and instance facts."""
    anchor = scope(session)
    if (session.combat_active or scene.width is None or scene.height is None
            or scene.model_dump(include=set(anchor)) != anchor or not (scene.scene or scene.location_id)):
        return {}
    entries = [entry for entry in (session.game_state or {}).get(GROUND_ITEMS, [])
        if isinstance(entry,dict) and isinstance(entry.get('id'),str)]
    counts = Counter(entry['id'] for entry in entries)
    visible = {}
    for entry in entries:
        item = entry.get('item') or {}
        if (counts[entry['id']] != 1 or not 1 <= len(entry['id']) <= 100 or 'scene' not in entry
                or entry['scene'] != scene.scene or not _available_in_scope(entry,anchor)
                or entry.get('category') not in ITEM_CATEGORIES
                or not isinstance(item,dict) or not isinstance(item.get('name'),str) or not item['name']
                or any(source.get(key) for source in (entry,item) for key in ('hidden','invisible','inaccessible'))):
            continue
        point = _point(entry, scene)
        if point and can_see_fear_source(actor, {}, origin, point, scene.grid_data):
            visible[entry['id']] = entry, point
    return visible
