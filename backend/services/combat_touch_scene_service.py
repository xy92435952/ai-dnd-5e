"""Retain verified final combat geometry for world contact."""
from pydantic import ValidationError

from schemas.physical_damage import PhysicalScene, PhysicalSceneAnchor, TouchPosition
from schemas.physical_space import AuthoredPhysicalSpace
from services.banishment_continuation_service import scope
from services.banishment_world_service import AWAY, present_in_scene
from services.character_roster import CharacterRoster
from services.combat_ai_movement_service import GRID_HEIGHT, GRID_WIDTH
from services.combat_core_spell_service import field
from services.combat_sleep_wake_service import has_magical_sleep
from services.dnd_character_rules import is_dead
from services.dnd_rules import normalize_conditions
from services.exploration_ground_item_service import combat_ground_in_scope, release_combat_ground_items
from services.long_casting_clock_service import world_tick
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.world_entity_reconciliation import enemy_life_state, unique_enemy_source_id


def _terrain(grid):
    terrain = {}
    for key, value in (grid or {}).items():
        if key in {'_battlefield_theme', '_banishment_return_command', '_turn_start_effects'}:
            continue
        if isinstance(value, dict) and value.keys() <= {'terrain', 'label', 'description'}:
            value = value.get('terrain')
        if key.startswith('_') or not isinstance(value, str) or value not in {'', 'wall', 'total_cover', 'difficult'}:
            return None
        if value:
            terrain[key] = value
    return terrain


def _world_identity(actor, enemies):
    return actor.get('physical_entity_id') or unique_enemy_source_id(actor, enemies)


def combat_contact_anchor(session, combat, world):
    anchor = scope(session)
    if str(combat.session_id) != str(session.id) or not (anchor['scene'] or anchor['location_id']):
        return None
    previous = world.physical_scene
    if previous is not None:
        terrain = _terrain(combat.grid_data)
        enemies = (session.game_state or {}).get('enemies') or []
        combat_entities = {_world_identity(actor, enemies) for actor in enemies}
        if (previous.model_dump(include=set(anchor)) != anchor
                or (previous.width, previous.height) != (GRID_WIDTH, GRID_HEIGHT)
                or terrain is None or any(terrain.get(key) != value for key, value in previous.grid_data.items())
                or (previous.positions.keys() & world.entities.keys()) - combat_entities):
            return None
    return PhysicalSceneAnchor.model_validate(anchor)


def _sleeping(actor, session):
    return (present_in_scene(actor, session) and has_magical_sleep(actor)
        and 'unconscious' in normalize_conditions(field(actor, 'conditions', []) or []))


async def retain_combat_touch_scene(db, session, combat, contact_anchor, *, retain_illusion_geometry=False):
    """Use actual final cells for creatures and ground belongings that need contact."""
    state = read_gameplay_state(session)
    enemies = (session.game_state or {}).get('enemies') or []
    constructs = any(actor.get('physical_entity_id') for actor in enemies)
    anchor = scope(session)
    bound = (contact_anchor is not None and contact_anchor.model_dump() == anchor
        and str(combat.session_id) == str(session.id))
    if not constructs and not bound:
        return

    party = await CharacterRoster(db, session).party()
    retain_sleep = bound and (any(_sleeping(actor, session) and not is_dead(actor) for actor in party)
        or any(_sleeping(actor, session) and enemy_life_state(actor) != 'dead' for actor in enemies))
    retain_ground = bound and bool(combat_ground_in_scope(session,combat,anchor))
    illusions = [effect for effect in state.adjudication.narrative_cantrips.values()
        if bound and effect.spell == 'minor-illusion' and effect.anchor.model_dump() == anchor
        and (effect.combat_id == str(combat.id) or (retain_illusion_geometry and effect.combat_id is None))]
    tick = world_tick(session)
    retain_disguise = bound and any(present_in_scene(actor, session)
        and (effect := state.adjudication.disguises.get(str(actor.id))) is not None
        and effect.expires_at_tick > tick for actor in party)
    if bound and not retain_disguise:
        from services.exploration_disguise_service import named_battle_npc, subject_disguise
        retain_disguise = any(named_battle_npc(session, state, actor)
            and subject_disguise(session, state, actor, combat) is not None for actor in enemies)
    if not (constructs or retain_sleep or retain_ground or illusions or retain_disguise):
        return
    retain_contact = retain_sleep or retain_ground or bool(illusions) or retain_disguise
    combat_positions = combat.entity_positions or {}
    actor_ids = [str(field(actor, 'id')) for actor in [*party, *enemies]]
    if retain_contact and (len(set(actor_ids)) != len(actor_ids) or combat_positions.keys() - set(actor_ids)):
        return
    terrain = _terrain(combat.grid_data)
    if terrain is None:
        return
    positions = {}
    try:
        for actor in party:
            if present_in_scene(actor, session):
                positions[str(actor.id)] = TouchPosition.model_validate(combat_positions.get(str(actor.id)))
        for actor in enemies:
            body = state.world.entities.get(_world_identity(actor, enemies))
            if not present_in_scene(actor, session):
                if body and body.physical_creature:
                    body.state.update(present=False)
                continue
            if body is None or body.kind != 'npc' or body.id in positions:
                return
            actor_id = str(actor.get('id'))
            conditions = set(normalize_conditions(actor.get('conditions') or []))
            if body.physical_creature:
                if body.physical_creature.actor_id != actor_id:
                    return
                body.location_id = anchor['location_id']
                body.state.update(current_plane=anchor['plane'], present=True,
                    hidden='hidden' in conditions, invisible='invisible' in conditions)
            elif retain_contact:
                if (body.location_id != anchor['location_id']
                        or body.state.get('current_plane', anchor['plane']) != anchor['plane']
                        or body.state.get('present') is False or body.state.get('departed') is True
                        or body.state.get('banishment_status') in AWAY):
                    return
                for condition in conditions & {'hidden', 'invisible'}:
                    body.state[condition] = True
            positions[body.id] = TouchPosition.model_validate(combat_positions.get(actor_id))
        layout = AuthoredPhysicalSpace(width=GRID_WIDTH, height=GRID_HEIGHT, plane=anchor['plane'],
            party_start=[positions[str(actor.id)] for actor in party if str(actor.id) in positions],
            entities={key: value for key, value in positions.items() if key in state.world.entities},
            grid_data=terrain)
        scene = PhysicalScene(**anchor, positions=positions, grid_data=terrain,
            width=layout.width, height=layout.height)
    except ValidationError:
        return
    state.world.physical_scene = scene
    for effect in illusions:
        effect.combat_id = None
    write_gameplay_state(session, state)
    if retain_ground:
        release_combat_ground_items(session,combat,scene,anchor)
