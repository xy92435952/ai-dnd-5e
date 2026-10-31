"""Trusted exploration geometry and one shared six-second reaction budget.

This is not a CombatState or an initiative round. Exploration uses the existing
discrete-time convention; real combat still refreshes reactions on actual turns.
"""
from copy import deepcopy

from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from schemas.long_casting_reaction import ExplorationReactionClock


def budget(session):
    from services.long_casting_clock_service import world_tick
    row = read_gameplay_state(session).adjudication.exploration_reaction_clock
    tick = world_tick(session)
    return row if row and row.world_tick == tick else ExplorationReactionClock(world_tick=tick)


def save_budget(session, row):
    state = read_gameplay_state(session)
    state.adjudication.exploration_reaction_clock = row
    write_gameplay_state(session, state)


class ExplorationCounterContext:
    mode = 'exploration'
    turn_order = ()
    current_turn_index = 0

    def __init__(self, session):
        from services.long_casting_clock_service import world_tick
        from services.world_state_service import current_location_id
        from services.weapon_bond_service import plane_of
        from services.world_entity_reconciliation import unique_enemy_source_id
        self.session = session
        self.id = f'exploration:{session.id}:{world_tick(session)}'
        self.entity_positions, self.grid_data, self.anchor = {}, {}, None
        self.world_actors = {}
        state = read_gameplay_state(session)
        scene = state.world.physical_scene
        self.turn_states = {identity: {'reaction_used': True} for identity in budget(session).used}
        if scene is None or (scene.scene, scene.location_id, scene.plane) != (
                session.current_scene, current_location_id(session), plane_of(None, session)):
            return
        self.anchor = [scene.scene, scene.location_id, scene.plane]
        self.grid_data = deepcopy(scene.grid_data)
        self.entity_positions = {key: value.model_dump() for key,value in scene.positions.items()}
        enemies = (session.game_state or {}).get('enemies') or []
        # A world entity key can equal an actor ID. Only validated identity
        # mapping below may grant that enemy a position in this context.
        for actor in enemies:
            self.entity_positions.pop(str(actor.get('id')), None)
        for actor in enemies:
            identity = actor.get('physical_entity_id') or unique_enemy_source_id(actor, enemies)
            entity = state.world.entities.get(identity)
            if (entity is None or entity.kind != 'npc' or entity.location_id != scene.location_id
                    or entity.state.get('present') is False or entity.state.get('departed') is True
                    or entity.state.get('current_plane', scene.plane) != scene.plane
                    or entity.state.get('hidden') or entity.state.get('invisible')
                    or entity.state.get('visible') is False):
                continue
            if entity.physical_creature and entity.physical_creature.actor_id != str(actor.get('id')):
                continue
            if sum((row.get('physical_entity_id') or unique_enemy_source_id(row, enemies)) == identity for row in enemies) != 1:
                continue
            if identity in scene.positions:
                self.entity_positions[str(actor['id'])] = scene.positions[identity].model_dump()
                self.world_actors[str(actor['id'])] = entity

    def visible_to(self, observer, caster):
        from services.combat_core_spell_service import field
        entity = self.world_actors.get(str(field(caster, 'id')))
        return (entity is None or isinstance(observer, dict) or entity.visibility.scope == 'party'
            or entity.visibility.scope == 'characters' and str(observer.id) in entity.visibility.character_ids)


def context_token(context):
    if isinstance(context, ExplorationCounterContext):
        return context.id
    from services.combat_death_save_service import turn_token
    return turn_token(context)


def save_counter_turn(context, actor_id, turn):
    if not isinstance(context, ExplorationCounterContext):
        from services.combat_turn_state_service import save_turn_state
        save_turn_state(context, actor_id, turn)
        return
    context.turn_states = {**context.turn_states, str(actor_id): deepcopy(turn)}
    if turn.get('reaction_used'):
        row = budget(context.session)
        if str(actor_id) not in row.used:
            row.used.append(str(actor_id))
            save_budget(context.session, row)


def context_matches(session, context, window):
    if window.mode == 'exploration':
        return (not session.combat_active and isinstance(context, ExplorationCounterContext)
            and context.anchor is not None and context.anchor == window.exploration_anchor
            and window.combat_id == context.id and window.turn_token == context.id)
    return bool(session.combat_active and not isinstance(context, ExplorationCounterContext)
        and window.combat_id == str(context.id) and window.turn_token == context_token(context))
