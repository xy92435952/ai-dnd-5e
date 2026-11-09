"""Ray of Frost's hit rider, with one private original-caster clock per hit.

The caller owns the attack checkpoint, transaction and original receipt. Readers
never manufacture an effect from an old label or advance its source clock.
"""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, _conditions, _durations, _set_conditions,
    _set_durations, track_concentration_condition, clear_concentration_sources_from_target,
)
from services.spell_effect_identity_service import same_effect_spell

CONDITION = 'ray_of_frost'
SPELL = {'spell_name': 'Ray of Frost'}


def instantaneous_consequence(row):
    return row.get('spell_duration') == 'instantaneous' and same_effect_spell(row, SPELL)


def sources(target):
    return [row for row in _source_map(target).get(CONDITION, [])
        if row.get('source_type') == 'spell' and row.get('clock') == 'caster_turn'
        and row.get('condition_instance_id') and row.get('caster_id')
        and same_effect_spell(row, SPELL)
        and isinstance(row.get('ray_frost_clock'), dict)
        and row['ray_frost_clock'].get('version') == 1
        and row['ray_frost_clock'].get('combat_id')
        and row['ray_frost_clock'].get('applied_turn_token')
        and row.get('speed_reduction_ft') == 10]


def speed_reduction(target):
    # Identical fixed reductions never stack or inherit a save-DC comparator.
    return 10 if CONDITION in _conditions(target) and sources(target) else 0


def project_ray_of_frost(target):
    records = sources(target)
    if not records:
        return  # Generic exact-source cleanup preserves any unowned old baseline.
    source_map = _source_map(target)
    selected = records[-1]['condition_instance_id']
    for row in source_map[CONDITION]:
        if row.get('condition_instance_id') in {r['condition_instance_id'] for r in records}:
            row['condition_projection'] = row['condition_instance_id'] == selected
    _set_source_map(target, source_map)
    _set_conditions(target, list(dict.fromkeys([*_conditions(target), CONDITION])))
    duration = {'spell_name': 'Ray of Frost', 'speed_reduction_ft': 10,
        'expires_on': 'caster_turn_start', 'clock': 'caster_turn'}
    if _world_deadline(records[-1]) is not None:
        # A valid world-owned source has at most one six-second tick left. Its
        # private absolute deadline is never copied into the public duration.
        duration.update(expires_on='world_time', remaining_seconds=6)
    _set_durations(target, {**_durations(target), CONDITION: duration})


def sync_movement_budget(combat, target):
    """Recalculate existing speed allowances without refunding spent distance."""
    from services.combat_core_spell_service import field
    from services.combat_turn_limits_service import entity_movement_squares, reconcile_speed_budget
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    identity = str(field(target, 'id'))
    turn = get_turn_state(combat, identity)
    reconcile_speed_budget(turn, entity_movement_squares(target))
    if speed_reduction(target):
        turn['ray_frost_speed_reduction'] = 10
    else:
        turn.pop('ray_frost_speed_reduction', None)
    save_turn_state(combat, identity, turn)


async def apply_ray_of_frost_hit(db, *, session, combat, target_id, enemies,
                               caster_id, spell_name, spell):
    from services.spell_effect_identity_service import effect_identity_fields
    identity = {'spell_name': spell_name, **effect_identity_fields(spell_name, spell=spell)}
    if not same_effect_spell(identity, SPELL):
        return None
    if combat is None or not caster_id:
        raise ValueError('Ray of Frost requires an identified original caster turn')
    from services.combat_core_spell_service import resolve_target
    from services.combat_death_save_service import turn_token
    from services.combat_turn_state_service import get_turn_state
    target = await resolve_target(db, enemies, target_id)
    if target is None:
        return None
    durations = _durations(target)
    track_concentration_condition(target, CONDITION, caster_id=str(caster_id),
        spell_name=spell_name, spell_identity=identity.get('spell_identity'),
        spell_level=0, source_type='spell', condition_preexisting=CONDITION in _conditions(target),
        had_previous_duration=CONDITION in durations, previous_duration=durations.get(CONDITION))
    source_map = _source_map(target)
    source_map[CONDITION][-1].update(clock='caster_turn', speed_reduction_ft=10,
        spell_duration='instantaneous',
        ray_frost_clock={'version': 1, 'mode': 'combat', 'combat_id': str(combat.id),
                         'applied_turn_token': turn_token(combat)})
    _set_source_map(target, source_map)
    project_ray_of_frost(target)
    sync_movement_budget(combat, target)
    state = get_turn_state(combat, str(target_id))
    return {'conditions': _conditions(target), 'condition_durations': _durations(target),
            'turn_state': {key: state[key] for key in
                ('movement_used', 'movement_max', 'base_movement_max') if key in state}}


async def expire_ray_of_frost_source(db, session, combat, *, source_id):
    from services.character_roster import CharacterRoster
    from services.combat_death_save_service import turn_token
    from services.stoneskin_presence_service import retained_entities, save_retained
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    retained = retained_entities(session, enemies)
    actors = [*await CharacterRoster(db, session).party(), *enemies, *retained]
    changed = False
    for target in actors:
        expired = [row for row in sources(target)
            if str(row['caster_id']) == str(source_id)
            and row['ray_frost_clock'].get('mode', 'combat') == 'combat'
            and row['ray_frost_clock']['combat_id'] == str(combat.id)
            and row['ray_frost_clock']['applied_turn_token'] != turn_token(combat)]
        for row in expired:
            clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
                spell_name=row['spell_name'], source_type='spell',
                spell_identity=row.get('spell_identity'),
                condition_instance_id=row['condition_instance_id'])
        if expired:
            sync_movement_budget(combat, target)
            changed = True
    if changed:
        session.game_state = {**session.game_state, 'enemies': enemies}
        flag_modified(session, 'game_state')
        if retained:
            save_retained(session)


def _world_deadline(row):
    clock = row['ray_frost_clock']
    handoff = clock.get('world_handoff_tick')
    deadline = clock.get('world_expires_at_tick')
    if (clock.get('mode') == 'world' and type(handoff) is int and handoff >= 0
            and type(deadline) is int and deadline in (handoff, handoff + 1)):
        return deadline
    return None


def needed_ray_of_frost_entities(actors):
    """Keep exact recipients and original NPC casters across roster changes."""
    from services.combat_core_spell_service import field
    needed = set()
    for target in actors:
        for row in sources(target):
            needed.update((str(field(target, 'id')), str(row['caster_id'])))
    return needed


async def _world_actors(db, session):
    from services.character_roster import CharacterRoster
    from services.stoneskin_presence_service import retained_entities
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    actors = [*await CharacterRoster(db, session).party(), *enemies,
              *retained_entities(session, enemies)]
    return actors, enemies


def _save_world_actors(session, enemies):
    # Retained actors are references into the existing private ledger. Preserve
    # that ledger and explicitly flag its enclosing JSON in the same transaction.
    session.game_state = {**session.game_state, 'enemies': enemies}
    flag_modified(session, 'game_state')


def _sync_present_budget(combat, target):
    from services.combat_core_spell_service import field
    if combat is not None and str(field(target, 'id')) in (combat.entity_positions or {}):
        sync_movement_budget(combat, target)


async def handoff_ray_of_frost_sources(db, session, combat, *, final_elapsed_rounds):
    """Transfer only this combat's saved sources after the actual final interval.

    D1 project policy uses the existing six-second world clock. No elapsed final
    interval keeps one tick; an elapsed interval consumes it. Re-entry or another
    handoff never renews a world-owned source or replaces its original identity.
    The caller owns the lock, transaction and command receipt.
    """
    if type(final_elapsed_rounds) is not int or final_elapsed_rounds not in (0, 1):
        raise ValueError('Ray of Frost handoff requires the actual final zero/one interval')
    if combat is None:
        return []
    from services.combat_core_spell_service import field
    from services.long_casting_clock_service import world_tick
    now = world_tick(session)
    actors, enemies = await _world_actors(db, session)
    changed = []
    for target in actors:
        matching = {row['condition_instance_id'] for row in sources(target)
            if row['ray_frost_clock'].get('mode', 'combat') == 'combat'
            and row['ray_frost_clock']['combat_id'] == str(combat.id)}
        if not matching:
            continue
        source_map = _source_map(target)
        for row in source_map[CONDITION]:
            if row.get('condition_instance_id') not in matching:
                continue
            row['ray_frost_clock'].update(mode='world', world_handoff_tick=now,
                world_expires_at_tick=now + 1 - final_elapsed_rounds)
            changed.append({'target_id': str(field(target, 'id')),
                'world_timed_conditions': [CONDITION]})
        _set_source_map(target, source_map)
        project_ray_of_frost(target)
    if changed:
        _save_world_actors(session, enemies)
    expired = await advance_world_ray_of_frost(db, session, combat=combat)
    return [*changed, *expired]


async def advance_world_ray_of_frost(db, session, *, combat=None):
    """Expire saved world deadlines; never infer time or adopt old records on GET."""
    from services.combat_core_spell_service import field
    from services.long_casting_clock_service import world_tick
    now = world_tick(session)
    actors, enemies = await _world_actors(db, session)
    changed = []
    for target in actors:
        world_sources = [row for row in sources(target) if _world_deadline(row) is not None]
        for row in world_sources:
            if _world_deadline(row) > now:
                continue
            removed = clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
                spell_name=row['spell_name'], source_type='spell',
                spell_identity=row.get('spell_identity'),
                condition_instance_id=row['condition_instance_id'])
            changed.append({'target_id': str(field(target, 'id')),
                'removed_conditions': removed})
        if world_sources:
            # A new combat starts with fresh allowances, even when no deadline
            # elapsed. Synchronize only actual on-board recipients.
            _sync_present_budget(combat, target)
    if changed:
        _save_world_actors(session, enemies)
        from services.stoneskin_presence_service import prune_retained
        await prune_retained(db, session)
    return changed
