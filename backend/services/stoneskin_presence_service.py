"""Keep ongoing condition sources/targets when an encounter roster is replaced.

These are private mechanical records, never extra combatants or consent grants.
Only an unambiguous authored world NPC ID permits re-entry as the same creature.
"""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field
from services.concentration_identity_service import INSTANCE_KEY, concentration_expiration_tick
from services.spell_effect_identity_service import same_effect_spell

LEDGER = '_stoneskin_entities'


def needed_entities(actors, session=None):
    # Keep the persisted ledger key for old saves. It also owns ordinary timed
    # conditions now; an NPC must not disappear just because Stoneskin expired.
    from services.combat_concentration_effect_service import _source_map, _conditions
    from services.condition_source_clock_service import ordinary
    from services.combat_condition_duration_service import shield_handoff_deadline
    from services.combat_sleep_wake_service import has_magical_sleep
    from services.ray_of_frost_service import needed_ray_of_frost_entities
    actors = list(actors)
    needed = needed_ray_of_frost_entities(actors)
    from services.combat_chill_touch_service import needed_chill_touch_entities
    from services.combat_caster_end_condition_service import needed_caster_end_entities
    needed.update(needed_chill_touch_entities(actors))
    needed.update(needed_caster_end_entities(actors))
    from services.combat_shocking_grasp_service import needed_shocking_grasp_entities
    needed.update(needed_shocking_grasp_entities(actors))
    # World Banishment keeps its exact NPC source/recipients alive in the shared
    # offboard store so ordinary conditions and other effects keep aging too.
    continuations = (getattr(session, 'game_state', None) or {}).get('_banishment_continuations') or {}
    for row in continuations.get('casts', {}).values():
        if row['phase'] != 'finished':
            needed.update((row['cast']['caster_id'], *row['cast']['targets']))
    for actor in actors:
        if isinstance(actor, dict) and (shield_handoff_deadline(actor) is not None
                or concentration_expiration_tick(actor) is not None or has_magical_sleep(actor)):
            needed.add(str(actor['id']))
        if timer := timer_for(actor):
            needed.update((str(field(actor, 'id')), str(timer['target_id'])))
        for condition, rows in _source_map(actor).items():
            if condition not in _conditions(actor): continue
            for row in rows:
                if not ordinary(row): continue
                needed.add(str(field(actor, 'id')))
                if row.get('source_type') == 'concentration': needed.add(str(row.get('caster_id')))
    return needed


def timer_for(entity):
    instance = (field(entity, 'class_resources', {}) or {}).get(INSTANCE_KEY) or {}
    timer = instance.get('timed_effect') or {}
    if (timer.get('condition') == 'stoneskin' and timer.get('duration_rounds', 0) > 0
            and instance.get('spell_name') == field(entity, 'concentration')
            and same_effect_spell(instance, {'spell_name': 'Stoneskin'})):
        return timer
    return {}


def retained_entities(session, enemies=None):
    live = (session.game_state or {}).get('enemies', []) if enemies is None else enemies
    ids = {str(e.get('id')) for e in live}
    return [record['actor'] for key, record in ((session.game_state or {}).get(LEDGER) or {}).items()
            if key not in ids]


def save_retained(session, ledger=None):
    state = dict(session.game_state or {})
    ledger = (state.get(LEDGER) or {}) if ledger is None else ledger
    if ledger:
        state[LEDGER] = dict(ledger)
    else:
        state.pop(LEDGER, None)
    session.game_state = state
    if hasattr(session, '_sa_instance_state'):
        flag_modified(session, 'game_state')


def _keep_retained(key, row, needed):
    return key in needed or bool(row.get('world_entity_id') and (
        row.get('preserve_identity') or 'prone' in (row['actor'].get('conditions') or [])))


async def prune_retained(db, session, *, enemies=None):
    ledger = (session.game_state or {}).get(LEDGER) or {}
    if not ledger:
        return
    from services.character_roster import CharacterRoster
    enemies = (session.game_state or {}).get('enemies', []) if enemies is None else enemies
    actors = [*await CharacterRoster(db, session).party(), *enemies, *retained_entities(session, enemies)]
    needed = needed_entities(actors, session)
    save_retained(session, {key: row for key, row in ledger.items() if _keep_retained(key, row, needed)})


async def resolve_stoneskin_entity(db, session, enemies, entity_id):
    from services.combat_core_spell_service import resolve_target
    live = await resolve_target(db, enemies, entity_id)
    return live if live is not None else next((e for e in retained_entities(session, enemies)
                                              if str(e['id']) == str(entity_id)), None)


def explicit_world_npc_id(world, actor, roster):
    from services.world_entity_reconciliation import unique_enemy_source_id
    source = unique_enemy_source_id(actor, roster)
    npc = world.world.entities.get(source) if source else None
    return source if npc and npc.kind == 'npc' else None


def sync_explicit_npc_health(actor, npc, *, authored_statistics=False):
    """Use saved health only for a resolved individual, never a shared template."""
    state = npc.state
    live_hp = state.get('hp_current', state.get('hp'))
    if type(live_hp) is int and live_hp >= 0:
        actor['hp_current'] = live_hp
    elif authored_statistics and npc.statistics and npc.statistics.hp_current is not None:
        actor['hp_current'] = npc.statistics.hp_current
    if state.get('dead') is True or state.get('life_state') == 'dead':
        actor['dead'] = True
    if state.get('life_state') == 'surrendered':
        actor.update(life_state='surrendered', surrendered=True, dead=False)
    if state.get('life_state') in {'unconscious', 'stable'}:
        actor['life_state'] = state['life_state']
        actor['conditions'] = list(dict.fromkeys([*(actor.get('conditions') or []), 'unconscious']))


async def retain_encounter_stoneskin(db, session, new_enemies):
    from services.character_roster import CharacterRoster
    from services.gameplay_domain import read_gameplay_state
    old_enemies = list((session.game_state or {}).get('enemies') or [])
    ledger = deepcopy((session.game_state or {}).get(LEDGER) or {})
    world = read_gameplay_state(session)
    actors = [*await CharacterRoster(db, session).party(), *old_enemies,
              *(row['actor'] for row in ledger.values())]
    needed = needed_entities(actors, session)
    for actor in old_enemies:
        key = str(actor['id'])
        row = {'actor':actor, 'world_entity_id':explicit_world_npc_id(world, actor, old_enemies)}
        if _keep_retained(key, row, needed):
            ledger[key] = deepcopy(row)
    # An authored monster template is not an individual; never match names or a
    # shared monster ID without a unique world NPC on both sides.
    for index, enemy in enumerate(new_enemies):
        world_id = explicit_world_npc_id(world, enemy, new_enemies)
        matches = [key for key, row in ledger.items() if world_id and row.get('world_entity_id') == world_id]
        if len(matches) == 1:
            row = ledger.pop(matches[0])
            previous = row['actor']
            if row.get('authored_only'):
                # A first encounter supplies the full stat block. The world
                # record supplies the individual and its ongoing conditions.
                enemy.update(id=previous['id'], conditions=previous['conditions'],
                    condition_durations=previous.get('condition_durations') or {})
                if 'equipment' in previous:
                    enemy['equipment'] = previous['equipment']
                new_enemies[index] = enemy
            else:
                new_enemies[index] = previous
            sync_explicit_npc_health(new_enemies[index], world.world.entities[world_id],
                authored_statistics=row.get('authored_only', False))
    save_retained(session, {key: row for key, row in ledger.items() if _keep_retained(key, row, needed)})


async def reconcile_retained_stoneskin(db, session, *, enemies=None):
    """A world event can incapacitate/kill an absent source without a new turn."""
    ledger = (session.game_state or {}).get(LEDGER) or {}
    if not ledger:
        return
    from services.gameplay_domain import read_gameplay_state
    from services.stoneskin_service import advance_stoneskin_clock
    world = read_gameplay_state(session)
    for row in list(ledger.values()):
        actor = row['actor']
        npc = world.world.entities.get(row.get('world_entity_id'))
        if npc:
            authored_only = row.get('authored_only', False)
            sync_explicit_npc_health(actor, npc, authored_statistics=authored_only)
            if authored_only:
                resources = actor['class_resources']
                resources['current_location_id'] = npc.location_id
                resources['current_plane'] = npc.state.get('current_plane') or resources['current_plane']
        from services.dnd_rules import get_incapacitating_reasons
        if field(actor, 'concentration') and (field(actor, 'dead', False) or get_incapacitating_reasons(actor)):
            from services.combat_concentration_effect_service import set_concentration_with_cleanup
            await set_concentration_with_cleanup(db, session, actor, None, enemies=enemies)
        await advance_stoneskin_clock(db, session, actor, elapsed_rounds=0, enemies=enemies)
    await prune_retained(db, session)


async def advance_offboard_stoneskin_round(db, session, combat):
    """One six-second interval at an actual round wrap; present sources tick on their turns."""
    from services.character_roster import CharacterRoster
    from services.stoneskin_service import advance_stoneskin_clock
    await reconcile_retained_stoneskin(db, session)
    on_board = {str(row['character_id']) for row in combat.turn_order or []}
    enemies = list((session.game_state or {}).get('enemies') or [])
    for actor in [*await CharacterRoster(db, session).party(), *enemies, *retained_entities(session, enemies)]:
        if str(field(actor, 'id')) not in on_board:
            await advance_stoneskin_clock(db, session, actor, enemies=enemies)
    await prune_retained(db, session)
