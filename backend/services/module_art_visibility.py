"""Project only current / revealed art; bytes use this same authorization path."""
from sqlalchemy import select

from api.deps import assert_session_access
from models import Module, ModuleArtJob, ModuleArtAsset
from services.character_roster import CharacterRoster
from services.character_control_service import character_operator
from services.gameplay_domain import public_gameplay_state
from services.location_graph_service import ensure_location_graph_state
from services.module_content import get_module_content
from services.module_art_plan import source_items, source_hash
from services.entity_visual_service import public_entity_portrait


async def visible_art(db, session, user_id):
    await assert_session_access(session, user_id, db)
    party = await CharacterRoster(db, session).party()
    controlled = {c.id for c in party if await character_operator(db, session, c) == user_id}
    public = public_gameplay_state(session, viewer_character_id=controlled)
    world = public.get('world') or {}
    known_npcs = {k for k, v in (world.get('entities') or {}).items() if v.get('kind') == 'npc'}
    parsed = get_module_content(await db.get(Module, session.module_id))
    sources = {(kind, key): item for kind, key, item in source_items(parsed)}
    state = ensure_location_graph_state(session.game_state, parsed)
    graph = state.get('location_graph') or {}
    current = next((n for n in graph.get('nodes', []) if n.get('id') == graph.get('current_location_id')), None)
    scene_key = None
    if current:
        matches = [(key, item) for (kind, key), item in sources.items() if kind == 'scene' and
                   key == str(current.get('id')) and (item.get('id') or current.get('name') ==
                   (item.get('title') or item.get('name') or item.get('location')))]
        if not matches:
            matches = [(key, item) for (kind, key), item in sources.items() if kind == 'scene' and
                       current.get('name') == (item.get('title') or item.get('name') or item.get('location'))]
        if len(matches) == 1:
            scene_key = matches[0][0]
    rows = (await db.scalars(select(ModuleArtAsset).where(
        ModuleArtAsset.module_id == session.module_id, ModuleArtAsset.status == 'ready'))).all()
    portraits, scene = {}, None
    for asset in rows:
        source = sources.get((asset.kind, asset.target_key))
        if source is None or source_hash(source) != asset.source_hash:
            continue
        if source.get('visual') and asset.kind != 'scene' and not public_entity_portrait(
                source['visual'], viewer_character_id=controlled, known_fact_ids=world.get('facts') or {}):
            continue
        ref = {'source': 'module', 'asset_id': asset.id, 'session_id': session.id,
               'crop': {'x': .5, 'y': 0, 'zoom': 1.8}}
        if asset.kind == 'scene' and scene_key == asset.target_key:
            scene = {'asset_id': asset.id, 'session_id': session.id,
                     'location_id': current['id'], 'location': current['name']}
        if asset.kind == 'npc' and source.get('entity_id') in known_npcs:
            portraits[source['entity_id']] = ref
        if asset.kind == 'monster' and session.combat_active:
            for enemy in state.get('enemies') or []:
                if source.get('id') and enemy.get('source_monster_id') == source['id']:
                    if enemy.get('visual') and not public_entity_portrait(enemy['visual'],
                            viewer_character_id=controlled, known_fact_ids=world.get('facts') or {}):
                        continue
                    portraits[str(enemy['id'])] = ref
    pending = bool(await db.scalar(select(ModuleArtAsset.id).where(
        ModuleArtAsset.module_id == session.module_id,
        ModuleArtAsset.status.in_(['queued', 'generating'])).limit(1)))
    if not pending:
        job = await db.get(ModuleArtJob, session.module_id)
        pending = bool(job and job.status == 'waiting')
    return {'scene': scene, 'portraits': portraits, 'pending': pending}
