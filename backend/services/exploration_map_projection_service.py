"""Allow-listed exploration map. Never infer discovery from adjacency or authored order."""
from schemas.scene_visual import public_scene_visual
from services.character_visibility import viewer_character_ids
from services.encounter_template_service import template_environment_pressure


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _id(value):
    return '' if value is None else str(value)


def _known(row):
    return any(row.get(key) is True for key in ('discovered', 'revealed', 'public'))


def _visible(row, viewer):
    visibility = row.get('visibility') or {}
    scope = visibility.get('scope', 'party') if isinstance(visibility, dict) else visibility
    if scope == 'party':
        return True
    if scope != 'characters' or not isinstance(visibility, dict):
        return False
    return bool(viewer_character_ids(viewer).intersection(visibility.get('character_ids') or []))


def _fog_states(graph, entities, viewer):
    current = _id(graph.get('current_location_id'))
    discovered = {str(entity['id']) for entity in entities.values()
                  if entity.get('kind') == 'location' and _visible(entity, viewer)
                  and (entity.get('state') or {}).get('discovered') is True}
    states = {}
    for node in _rows(graph.get('nodes')):
        key = _id(node.get('id'))
        if not key or not _visible(node, viewer):
            continue
        if key == current:
            states[key] = 'current'
        elif node.get('visited') is True:
            states[key] = 'explored'
        elif _known(node) or key in discovered:
            states[key] = 'frontier'
    return states


def mask_undiscovered_places(graph, world, viewer):
    """Apply the same fog to the public world copy, including associated NPCs and facts."""
    if not isinstance(graph, dict) or not graph.get('nodes'):
        return
    entities = world['entities']
    states = _fog_states(graph, entities, viewer)
    hidden = {str(node.get('id')) for node in _rows(graph.get('nodes'))} - states.keys()
    for key, entity in list(entities.items()):
        if entity['id'] in hidden or entity.get('location_id') in hidden:
            del entities[key]
            hidden.add(entity['id'])
        elif entity['kind'] == 'location' and states.get(entity['id']) == 'frontier':
            entity['state'] = {'discovered': True}
    world['facts'] = {key: fact for key, fact in world['facts'].items() if fact['subject_id'] not in hidden}


def _pins(key, name, entities, clues, viewer):
    pins = {'npcs': [], 'objects': [], 'clues': []}
    for entity in entities.values():
        if _id(entity.get('location_id')) != key or not _visible(entity, viewer):
            continue
        kind = entity.get('kind')
        state = entity.get('state') or {}
        if kind == 'npc' and (state.get('present') is False or state.get('departed')
                or state.get('banishment_status') in {'active', 'return_pending', 'departed'}):
            continue
        if kind in ('npc', 'object'):
            pins[kind + 's'].append({'id': entity['id'], 'name': entity['name']})
    for clue in clues:
        location = _id(clue.get('location_id')) or _id(clue.get('scene_id'))
        names = (clue.get(k) for k in ('location', 'location_name', 'scene', 'scene_name'))
        matched = location == key if location else name in names
        if not matched:
            continue
        title = clue.get('title') or clue.get('text')
        if title:
            pins['clues'].append({'id': clue.get('id') or f"clue-{len(pins['clues'])}", 'title': str(title)[:120]})
    return pins


def _public_template(row, viewer):
    if not _visible(row, viewer) or row.get('status') == 'resolved' or row.get('resolved') or row.get('resolved_at'):
        return None
    announced = any(row.get(flag) is True for flag in ('triggered', 'claimed', 'declared', 'selected'))
    if not (_known(row) or announced or row.get('status') in {'triggered', 'claimed', 'declared'}):
        return None
    result = {k: row[k] for k in ('id', 'location_id', 'status', 'selected', 'name', 'difficulty_hint', 'xp_budget')
              if k in row and isinstance(row[k], (str, int, float))}
    if _known(row) or (announced and not row.get('selected')):
        result['public'] = True
    pressure = template_environment_pressure(row)
    if pressure.get('pressure') != 'none':
        result['environment_pressure'] = pressure
    return result


def project_public_location_graph(graph, raw_gameplay, public_gameplay, public_campaign, *, viewer_character_id=None):
    # Only the viewer projection can grant knowledge. Never look up a pin in raw_gameplay.
    if not isinstance(graph, dict):
        return {}
    entities = ((public_gameplay or {}).get('world') or {}).get('entities') or {}
    clues = _rows((public_campaign or {}).get('clues'))
    fog = _fog_states(graph, entities, viewer_character_id)
    if not fog:
        return {}
    current = _id(graph.get('current_location_id'))
    nodes, edges, templates = [], [], []
    for raw in _rows(graph.get('nodes')):
        key = _id(raw.get('id'))
        if key not in fog or not _visible(raw, viewer_character_id):
            continue
        name = str(raw.get('name') or f'地点 {len(nodes) + 1}')
        node = {'id': key, 'name': name, 'fog_state': fog[key], 'visited': fog[key] != 'frontier',
                'order': len(nodes), 'pins': _pins(key, name, entities, clues, viewer_character_id)}
        if node['visited']:
            node['description'] = str(raw.get('description') or '')[:500]
        else:
            node['discovered'] = True
        if key == current and (visual := public_scene_visual(raw.get('visual'))):
            node['visual'] = visual
        nodes.append(node)
    for edge in _rows(graph.get('edges')):
        start, end = _id(edge.get('from')), _id(edge.get('to'))
        if start not in fog or end not in fog or not _visible(edge, viewer_character_id):
            continue
        if edge.get('hidden') or edge.get('secret') or any(
                str(edge.get(k)).lower() in ('hidden', 'secret') for k in ('type', 'status')):
            continue
        safe = {k: edge[k] for k in ('id', 'type', 'label', 'name', 'locked', 'requires_key', 'status',
                                     'one_way', 'oneWay', 'dc', 'check_type')
                if k in edge and isinstance(edge[k], (str, int, float))}
        edges.append({'id': f'edge_{len(edges)}', 'type': 'route', **safe, 'from': start, 'to': end})
    version = graph.get('version')
    result = {'version': version if isinstance(version, int) else 1, 'current_location_id': current if current in fog else None,
              'nodes': nodes, 'edges': edges}
    for row in _rows(graph.get('encounter_templates')):
        if row.get('id') and str(row.get('location_id')) in fog and (safe := _public_template(row, viewer_character_id)):
            templates.append(safe)
    if templates:
        result['encounter_templates'] = templates
        for node in nodes:
            ids = [row['id'] for row in templates if str(row['location_id']) == node['id']]
            if ids:
                node['encounter_template_ids'] = ids
        selected = graph.get('selected_encounter_template_id')
        if selected and any(row['id'] == selected for row in templates):
            result['selected_encounter_template_id'] = selected
    return result
