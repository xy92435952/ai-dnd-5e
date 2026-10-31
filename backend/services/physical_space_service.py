"""Bind authored arrival slots only when creating or actually entering a scene.

Never called by a GET. No guessed positions, partial party layouts, or reset of
world damage. Narrative movement inside a scene still invalidates its geometry.
"""
from pydantic import ValidationError

from schemas.authored_module import AuthoredContent
from schemas.physical_damage import PhysicalScene
from services.banishment_world_service import AWAY, present_in_scene
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.module_content import get_module_content
from services.weapon_bond_service import plane_of
from services.world_state_service import current_location_id


def is_authored_module(module):
    parsed = get_module_content(module)
    return (getattr(module, 'file_type', None) == 'json'
        and type(parsed.get('authored_schema_version')) is int and parsed['authored_schema_version'] == 1
        and parsed.get('ruleset_id') == 'dnd5e-2014')


def rename_physical_scene(session, previous_scene):
    """A display-name correction without travel must not lose known positions."""
    state = read_gameplay_state(session)
    scene = state.world.physical_scene
    if scene is None or (scene.scene, scene.location_id, scene.plane) != (
            previous_scene, current_location_id(session), plane_of(None, session)):
        return False
    if scene.scene == session.current_scene:
        return False
    scene.scene = session.current_scene
    write_gameplay_state(session, state)
    return True


def bind_authored_physical_scene(session, module, party):
    """Caller owns the campaign lock/creation transaction and arrival decision."""
    if session.combat_active or not is_authored_module(module):
        return False
    parsed = get_module_content(module)
    try:
        content = AuthoredContent.model_validate({key: parsed[key] for key in AuthoredContent.model_fields
            if key in parsed}, strict=True)
    except ValidationError:
        # Old or damaged module definitions must never create trusted geometry.
        return False
    location_id = current_location_id(session)
    matches = [scene for index, scene in enumerate(content.scenes) if (scene.id or f'scene_{index}') == location_id]
    if len(matches) != 1 or matches[0].physical_space is None:
        return False
    layout = matches[0].physical_space
    if plane_of(None, session) != layout.plane or not party or len(party) > len(layout.party_start):
        return False
    identities = [str(character.id) for character in party]
    state = read_gameplay_state(session)
    if len(set(identities)) != len(identities) or set(identities).intersection(state.world.entities):
        return False
    if state.world.physical_scene is not None:
        # Invalidation belongs to the transition, never to a read or rebind.
        return False
    positions = {str(character.id): layout.party_start[index] for index, character in enumerate(party)
        if present_in_scene(character, session)}
    if not positions:
        return False
    for identity, position in layout.entities.items():
        entity = state.world.entities.get(identity)
        if entity is None or entity.kind not in {'object', 'npc'} or entity.location_id != location_id:
            continue
        if entity.physical_part and (entity.physical_part.item_id or entity.physical_part.joined):
            continue
        if (entity.state.get('present') is False or entity.state.get('departed') is True
                or entity.state.get('banishment_status') in AWAY
                or entity.state.get('current_plane', plane_of(None, session)) != layout.plane):
            continue
        positions[identity] = position
    state.world.physical_scene = PhysicalScene(scene=session.current_scene, location_id=location_id,
        plane=layout.plane, positions=positions, grid_data=layout.grid_data, width=layout.width, height=layout.height)
    write_gameplay_state(session, state)
    return True
