"""Saved spell conditions that expire at the original caster's next turn end."""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    _conditions, _durations, _set_source_map, _source_map, clear_concentration_sources_from_target,
)
from services.spell_effect_identity_service import same_effect_spell

RULES = (
    ('poisoned', 'Ray of Sickness', 'ray_sickness_clock'),
    ('blinded', 'Color Spray', 'color_spray_clock'),
)


def caster_end_clock(row, spell_name=None):
    if (row.get('source_type') != 'spell' or row.get('clock') != 'caster_turn'
            or not row.get('condition_instance_id') or not row.get('caster_id')):
        return None
    for condition, name, key in RULES:
        clock = row.get(key)
        if (spell_name not in (None, name) or not isinstance(clock, dict)
                or type(clock.get('version')) is not int or clock['version'] != 1
                or clock.get('mode') not in {'combat', 'world'} or not clock.get('target_id')):
            continue
        exploration_cast = key == 'color_spray_clock' and clock.get('origin') == 'exploration'
        if exploration_cast:
            if not clock.get('action_id') or _world_deadline(clock) is None:
                continue
        elif not clock.get('combat_id') or not clock.get('applied_turn_token'):
            continue
        if key == 'ray_sickness_clock' and (
                not isinstance(clock.get('hit_instance_id'), str) or not clock['hit_instance_id']):
            continue
        if same_effect_spell(row, {'spell_name': name}):
            return condition, name, clock
    return None


def sources(target, spell_name=None):
    for condition, records in _source_map(target).items():
        for row in records:
            match = caster_end_clock(row, spell_name)
            if match and match[0] == condition:
                yield condition, row, match[2]


def _world_deadline(clock):
    handoff, deadline = clock.get('world_handoff_tick'), clock.get('world_expires_at_tick')
    if (clock['mode'] == 'world' and type(handoff) is int and handoff >= 0
            and type(deadline) is int and deadline in (handoff, handoff + 1)):
        return deadline
    return None


def public_duration(row):
    _, name, clock = caster_end_clock(row)
    result = {'spell_name': name, 'clock': 'caster_turn', 'expires_on': 'caster_turn_end'}
    if _world_deadline(clock) is not None:
        result.update(expires_on='world_time', remaining_seconds=6)
    return result


def needed_caster_end_entities(actors, spell_name=None):
    from services.combat_core_spell_service import field
    return {identity for target in actors for _, row, _ in sources(target, spell_name)
            for identity in (str(field(target, 'id')), str(row['caster_id']))}


def _clear(target, row):
    clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
        spell_name=row['spell_name'], source_type='spell',
        spell_identity=row.get('spell_identity'), condition_instance_id=row['condition_instance_id'])


async def _actors(db, session):
    from services.character_roster import CharacterRoster
    from services.stoneskin_presence_service import retained_entities
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    return [*await CharacterRoster(db, session).party(), *enemies, *retained_entities(session, enemies)], enemies


async def _save_changed(db, session, enemies):
    from services.stoneskin_presence_service import prune_retained
    session.game_state = {**session.game_state, 'enemies': enemies}
    flag_modified(session, 'game_state')
    await prune_retained(db, session)


def _reproject(target, conditions):
    from services.combat_core_spell_service import field
    from services.condition_source_clock_service import project_source_clock
    for condition in sorted(conditions):
        project_source_clock(target, condition)
    return {'target_id': str(field(target, 'id')), 'conditions': _conditions(target),
        'condition_durations': _durations(target)}


async def advance_caster_end_turn(db, session, combat, *, caster_id, phase, spell_name=None):
    if phase not in {'start', 'end'}:
        raise ValueError("Invalid caster turn boundary")
    if combat is None or caster_id is None:
        return []
    from services.combat_death_save_service import turn_token

    current = turn_token(combat)
    actors, enemies = await _actors(db, session)
    changes = []
    for target in actors:
        matching = [(condition, row, clock) for condition, row, clock in sources(target, spell_name)
            if str(row['caster_id']) == str(caster_id) and clock['mode'] == 'combat'
            and clock['combat_id'] == str(combat.id)]
        touched = set()
        if phase == 'start':
            ledger = _source_map(target)
            for condition, row, clock in matching:
                if clock['applied_turn_token'] != current and not clock.get('next_caster_turn_token'):
                    for saved in ledger[condition]:
                        if saved.get('condition_instance_id') == row['condition_instance_id']:
                            caster_end_clock(saved)[2]['next_caster_turn_token'] = current
                    touched.add(condition)
            if touched:
                _set_source_map(target, ledger)
        else:
            for condition, row, clock in matching:
                if clock.get('next_caster_turn_token') == current:
                    _clear(target, row)
                    touched.add(condition)
        if touched:
            changes.append(_reproject(target, touched))
    if changes:
        await _save_changed(db, session, enemies)
    return changes


async def handoff_caster_end_conditions(db, session, combat, *, final_elapsed_rounds, spell_name=None):
    if type(final_elapsed_rounds) is not int or final_elapsed_rounds not in (0, 1):
        raise ValueError('Caster turn handoff requires the final zero or one interval')
    if combat is None:
        return []
    from services.long_casting_clock_service import world_tick
    from services.combat_core_spell_service import field

    now = world_tick(session)
    actors, enemies = await _actors(db, session)
    changes = []
    for target in actors:
        touched = set()
        ledger = _source_map(target)
        for condition, records in ledger.items():
            for row in records:
                match = caster_end_clock(row, spell_name)
                if not match or match[0] != condition:
                    continue
                _, _, clock = match
                if clock['mode'] == 'combat' and clock['combat_id'] == str(combat.id):
                    clock.update(mode='world', world_handoff_tick=now,
                        world_expires_at_tick=now + 1 - final_elapsed_rounds)
                    touched.add(condition)
        if touched:
            _set_source_map(target, ledger)
            _reproject(target, touched)
            changes.append({'target_id': str(field(target, 'id')), 'world_timed_conditions': sorted(touched)})
    if changes:
        await _save_changed(db, session, enemies)
    return [*changes, *await advance_world_caster_end_conditions(db, session, spell_name=spell_name)]


async def advance_world_caster_end_conditions(db, session, *, combat=None, spell_name=None):
    from services.long_casting_clock_service import world_tick

    now = world_tick(session)
    actors, enemies = await _actors(db, session)
    changes = []
    for target in actors:
        expired = [(condition, row) for condition, row, clock in sources(target, spell_name)
            if (deadline := _world_deadline(clock)) is not None and deadline <= now]
        for _, row in expired:
            _clear(target, row)
        if expired:
            changes.append(_reproject(target, {condition for condition, _ in expired}))
    if changes:
        await _save_changed(db, session, enemies)
    return changes
