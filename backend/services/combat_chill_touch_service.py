"""Chill Touch's two hit effects, owned by one original-caster source.

The damage caller supplies a confirmed hit and owns the checkpoint/transaction.
Healing ends at the next caster start; the undead rider ends at that turn's end.
Readers neither adopt old labels nor reconstruct missing source facts.
"""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, _conditions, _durations, _set_conditions,
    _set_durations, track_concentration_condition, clear_concentration_sources_from_target,
)
from services.spell_effect_identity_service import same_effect_spell

CONDITION = 'chill_touch'
SPELL = {'spell_name': 'Chill Touch'}


def sources(target):
    return [row for row in _source_map(target).get(CONDITION, [])
        if row.get('source_type') == 'spell' and row.get('clock') == 'caster_turn'
        and row.get('condition_instance_id') and row.get('caster_id')
        and same_effect_spell(row, SPELL)
        and isinstance(row.get('chill_touch_clock'), dict)
        and type(row['chill_touch_clock'].get('version')) is int
        and row['chill_touch_clock']['version'] == 1
        and row['chill_touch_clock'].get('mode') in {'combat', 'world'}
        and row['chill_touch_clock'].get('combat_id')
        and row['chill_touch_clock'].get('applied_turn_token')
        and type(row.get('prevents_healing')) is bool
        and type(row.get('undead_attack_disadvantage')) is bool]


def _active_source(target, effect):
    if CONDITION not in _conditions(target):
        return None
    return next((row for row in reversed(sources(target)) if row[effect]), None)


def healing_blocked(target):
    return _active_source(target, 'prevents_healing') is not None


def undead_attack_disadvantage(attacker, defender_id):
    row = _active_source(attacker, 'undead_attack_disadvantage')
    return bool(row and defender_id is not None and str(defender_id) == str(row['caster_id']))


def project_chill_touch(target):
    records = sources(target)
    if not records:
        return  # Exact-source cleanup owns restoration of an unowned old baseline.
    source_map = _source_map(target)
    known = {row['condition_instance_id'] for row in records}
    for row in source_map[CONDITION]:
        if row.get('condition_instance_id') in known:
            row['condition_projection'] = row['condition_instance_id'] == records[-1]['condition_instance_id']
    _set_source_map(target, source_map)
    _set_conditions(target, list(dict.fromkeys([*_conditions(target), CONDITION])))
    healing = _active_source(target, 'prevents_healing')
    undead = _active_source(target, 'undead_attack_disadvantage')
    duration = {'spell_name': 'Chill Touch', 'clock': 'caster_turn',
        'prevents_healing': bool(healing), 'undead_attack_disadvantage': bool(undead)}
    for part, row, event in [('healing', healing, 'caster_turn_start'),
                             ('undead', undead, 'caster_turn_end')]:
        if row:
            duration[f'{part}_expires_on'] = event
            if _world_deadline(row) is not None:
                duration[f'{part}_expires_on'] = 'world_time'
                duration[f'{part}_remaining_seconds'] = 6
    _set_durations(target, {**_durations(target), CONDITION: duration})


def _undead_at_hit(target):
    from services.dnd_character_rules import _character_creature_type
    kind = _character_creature_type(target).strip().casefold()
    return any(label in kind for label in ('undead', '亡灵', '不死'))


async def apply_chill_touch_hit(db, *, session, combat, target_id, enemies,
                              caster_id, spell_name, spell):
    from services.spell_effect_identity_service import effect_identity_fields
    identity = {'spell_name': spell_name, **effect_identity_fields(spell_name, spell=spell)}
    if not same_effect_spell(identity, SPELL):
        return None
    if combat is None or not caster_id:
        raise ValueError('Chill Touch requires an identified original caster turn')
    from services.combat_core_spell_service import resolve_target
    from services.combat_death_save_service import turn_token
    target = await resolve_target(db, enemies, target_id)
    if target is None:
        return None
    durations = _durations(target)
    track_concentration_condition(target, CONDITION, caster_id=str(caster_id),
        spell_name=spell_name, spell_identity=identity.get('spell_identity'),
        spell_level=0, source_type='spell', condition_preexisting=CONDITION in _conditions(target),
        had_previous_duration=CONDITION in durations, previous_duration=durations.get(CONDITION))
    source_map = _source_map(target)
    source_map[CONDITION][-1].update(clock='caster_turn', spell_duration='1 round',
        prevents_healing=True, undead_attack_disadvantage=_undead_at_hit(target),
        chill_touch_clock={'version': 1, 'mode': 'combat', 'combat_id': str(combat.id),
            'applied_turn_token': turn_token(combat), 'next_caster_turn_token': None})
    _set_source_map(target, source_map)
    project_chill_touch(target)
    return {'conditions': _conditions(target), 'condition_durations': _durations(target)}


def needed_chill_touch_entities(actors):
    from services.combat_core_spell_service import field
    needed = set()
    for target in actors:
        for row in sources(target):
            needed.update((str(field(target, 'id')), str(row['caster_id'])))
    return needed


def _clear(target, row):
    return clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
        spell_name=row['spell_name'], source_type='spell',
        spell_identity=row.get('spell_identity'), condition_instance_id=row['condition_instance_id'])


def _world_deadline(row):
    clock = row['chill_touch_clock']
    handoff, deadline = clock.get('world_handoff_tick'), clock.get('world_expires_at_tick')
    if (clock.get('mode') == 'world' and type(handoff) is int and handoff >= 0
            and type(deadline) is int and deadline in (handoff, handoff + 1)):
        return deadline
    return None


async def _actors(db, session):
    from services.character_roster import CharacterRoster
    from services.stoneskin_presence_service import retained_entities
    enemies = deepcopy((session.game_state or {}).get('enemies') or [])
    return ([*await CharacterRoster(db, session).party(), *enemies,
             *retained_entities(session, enemies)], enemies)


async def _save_changed(db, session, enemies):
    session.game_state = {**session.game_state, 'enemies': enemies}
    flag_modified(session, 'game_state')
    from services.stoneskin_presence_service import prune_retained
    await prune_retained(db, session)


async def advance_chill_touch_caster_turn(db, session, combat, *, caster_id, phase):
    if phase not in {'start', 'end'}:
        raise ValueError('Chill Touch requires a caster start or end event')
    if combat is None or caster_id is None:
        return []
    from services.combat_death_save_service import turn_token
    from services.combat_core_spell_service import field
    current = turn_token(combat)
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        records = [row for row in sources(target)
            if str(row['caster_id']) == str(caster_id)
            and row['chill_touch_clock'].get('mode') == 'combat'
            and row['chill_touch_clock']['combat_id'] == str(combat.id)]
        touched = set()
        for row in records:
            clock = row['chill_touch_clock']
            if phase == 'start' and clock['applied_turn_token'] != current and not clock.get('next_caster_turn_token'):
                row['prevents_healing'] = False
                clock['next_caster_turn_token'] = current
                touched.add(row['condition_instance_id'])
            elif phase == 'end' and clock.get('next_caster_turn_token') == current:
                row['undead_attack_disadvantage'] = False
                touched.add(row['condition_instance_id'])
        if not touched:
            continue
        source_map = _source_map(target)
        updates = {row['condition_instance_id']: row for row in records if row['condition_instance_id'] in touched}
        source_map[CONDITION] = [updates.get(row.get('condition_instance_id'), row)
                                 for row in source_map[CONDITION]]
        _set_source_map(target, source_map)
        for row in updates.values():
            if not row['prevents_healing'] and not row['undead_attack_disadvantage']:
                _clear(target, row)
        project_chill_touch(target)
        changed.append({'target_id': str(field(target, 'id')), 'conditions': _conditions(target),
                        'condition_durations': _durations(target)})
    if changed:
        await _save_changed(db, session, enemies)
    return changed


async def handoff_chill_touch_sources(db, session, combat, *, final_elapsed_rounds):
    """143 user policy: remaining parts retain zero-time, expire after one tick."""
    if type(final_elapsed_rounds) is not int or final_elapsed_rounds not in (0, 1):
        raise ValueError('Chill Touch handoff requires the actual final zero/one interval')
    if combat is None:
        return []
    from services.long_casting_clock_service import world_tick
    from services.combat_core_spell_service import field
    now = world_tick(session)
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        matching = {row['condition_instance_id'] for row in sources(target)
            if row['chill_touch_clock']['mode'] == 'combat'
            and row['chill_touch_clock']['combat_id'] == str(combat.id)}
        if not matching:
            continue
        source_map = _source_map(target)
        for row in source_map[CONDITION]:
            if row.get('condition_instance_id') in matching:
                row['chill_touch_clock'].update(mode='world', world_handoff_tick=now,
                    world_expires_at_tick=now + 1 - final_elapsed_rounds)
        _set_source_map(target, source_map)
        project_chill_touch(target)
        changed.append({'target_id': str(field(target, 'id')), 'world_timed_conditions': [CONDITION]})
    if changed:
        await _save_changed(db, session, enemies)
    return [*changed, *await advance_world_chill_touch(db, session, combat=combat)]


async def advance_world_chill_touch(db, session, *, combat=None):
    """Use saved absolute deadlines, including after reentry, without GET adoption."""
    from services.long_casting_clock_service import world_tick
    from services.combat_core_spell_service import field
    now = world_tick(session)
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        expired = [row for row in sources(target)
            if _world_deadline(row) is not None and _world_deadline(row) <= now]
        for row in expired:
            _clear(target, row)
        if expired:
            project_chill_touch(target)
            changed.append({'target_id': str(field(target, 'id')), 'conditions': _conditions(target),
                            'condition_durations': _durations(target)})
    if changed:
        await _save_changed(db, session, enemies)
    return changed
