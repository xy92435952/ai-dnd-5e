"""Resolve fear against current positions; unseen sources still bar approach."""
from math import inf
import re

from services.combat_source_maneuver_service import MENACING


def _get(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def fear_source_entries(durations):
    entries = []
    ordinary = durations.get('frightened')
    if ordinary is not None:
        entries.append(ordinary)
    for key in ('frightened_source', 'frightened_source_position', 'frightened_source_id'):
        if durations.get(key) is not None:
            value = durations[key]
            entries.append({'source_position': value} if key.endswith('_position') else value)
    mark = durations.get(MENACING) or {}
    sources = [identity for identity in mark.get('source_order', [])
               if mark.get('sources', {}).get(identity, {}).get('turn_ends', 0) > 0]
    if sources:
        entries.append({'source_id': sources[-1]})
    return entries


def _sense_range(entity, sense):
    derived = _get(entity, 'derived', {}) or {}
    senses = _get(entity, 'senses') or derived.get('senses') or {}
    if isinstance(senses, dict):
        raw = senses.get(sense, derived.get(sense, 0))
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return 0
    labels = {'blindsight': '盲视', 'truesight': '真实视觉', 'darkvision': '黑暗视觉'}
    match = re.search(rf'(?:{sense}|{labels[sense]})\s*(\d+)', str(senses), re.I)
    if match:
        return int(match[1])
    try:
        return max(0, int(derived.get(sense, 0)))
    except (TypeError, ValueError):
        return 0


def can_see_fear_source(actor, source, origin, destination, grid, *, optical_only=False, luminous=False):
    from services.combat_banishment_service import is_banished
    if is_banished(actor) or is_banished(source):
        return False
    from services.dnd_rules import normalize_conditions
    from services.combat_tactical_service import terrain_kind
    dx, dy = destination['x'] - origin['x'], destination['y'] - origin['y']
    steps = max(abs(dx), abs(dy))
    origin_height, destination_height = origin.get('z', 0), destination.get('z', 0)
    valid_height = all(type(z) in (int, float) and 0 <= z < inf
        for z in (origin_height, destination_height))
    # An unknown elevation cannot extend a special sense. Obstruction rays remain planar.
    distance = max(steps * 5, abs(origin_height - destination_height)) if valid_height else inf
    blindsight, truesight, darkvision = (
        0 < (reach := _sense_range(actor, sense)) and distance <= reach
        for sense in ('blindsight', 'truesight', 'darkvision')
    )
    if optical_only:
        blindsight = False
    own = set(normalize_conditions(_get(actor, 'conditions', []) or []))
    other = set(normalize_conditions(_get(source, 'conditions', []) or []))
    if 'blinded' in own and not blindsight:
        return False
    if 'hidden' in other and not blindsight:
        return False
    if 'invisible' in other and not (blindsight or truesight):
        return False
    for index in range(steps + 1):
        x, y = (origin['x'] + round(dx * index / steps), origin['y'] + round(dy * index / steps)) if steps else (origin['x'], origin['y'])
        kind = terrain_kind((grid or {}).get(f'{x}_{y}', ''))
        if kind in {'wall', 'opaque', 'blocking', 'blocker', 'total_cover'}:
            return False
        if kind in {'fog', 'heavily_obscured'} and not blindsight:
            return False
        if kind == 'magical_darkness' and not (blindsight or truesight):
            return False
        # Unlit air is not opaque: a viewer in darkness can see a lit source.
        if index == steps and kind == 'darkness' and not (luminous or blindsight or truesight or darkvision):
            return False
    return True


async def fear_in_sight(db, actor, *, combat=None, session=None, positions=None, grid=None, enemies=None):
    from services.dnd_rules import normalize_conditions
    if 'frightened' not in normalize_conditions(_get(actor, 'conditions', []) or []):
        return False
    positions = positions if positions is not None else (getattr(combat, 'entity_positions', None) or {})
    grid = grid if grid is not None else (getattr(combat, 'grid_data', None) or {})
    enemies = enemies if enemies is not None else (getattr(session, 'game_state', None) or {}).get('enemies', [])
    origin = positions.get(str(_get(actor, 'id')))
    durations = _get(actor, 'condition_durations', {}) or {}
    entries = fear_source_entries(durations)
    # Old fear effects with no source remain conservative until repaired.
    if not origin or not entries:
        return True
    for entry in entries:
        if isinstance(entry, dict):
            ids = entry.get('source_ids') or entry.get('sourceIds')
            if not isinstance(ids, list):
                ids = [entry.get('source_id') or entry.get('sourceId') or entry.get('caster_id')]
            fixed = entry.get('source_position') or entry.get('sourcePosition')
        else:
            ids, fixed = [entry] if isinstance(entry, str) else [None], None
        if not any(ids) and not fixed:
            return True
        for identity in ids:
            destination = positions.get(str(identity)) if identity is not None else fixed
            if not destination:
                continue
            source = next((e for e in enemies if str(e.get('id')) == str(identity)), None)
            if source is None and identity is not None:
                from models import Character
                source = await db.get(Character, str(identity))
            if can_see_fear_source(actor, source or {}, origin, destination, grid):
                return True
    return False
