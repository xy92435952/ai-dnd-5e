"""Ray of Sickness's independent hit save and original-caster poison clock.

The caller owns the confirmed attack, damage checkpoint, paid parent and commit.
Its CON result only decides poisoned; it is never a damage saving throw. Readers
do not adopt old poison labels or reconstruct a cast from current spell data.
"""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, _conditions, _durations, _set_conditions, _set_durations,
    track_concentration_condition, clear_concentration_sources_from_target,
)
from services.spell_effect_identity_service import same_effect_spell

CONDITION = 'poisoned'
SPELL = {'spell_name': 'Ray of Sickness'}


def is_ray_of_sickness(spell_name, spell):
    from services.spell_effect_identity_service import effect_identity_fields
    return same_effect_spell({'spell_name': spell_name,
        **effect_identity_fields(spell_name, spell=spell)}, SPELL)


def is_ray_sickness_source(row):
    clock = row.get('ray_sickness_clock')
    return bool(row.get('source_type') == 'spell' and row.get('clock') == 'caster_turn'
        and same_effect_spell(row, SPELL) and row.get('condition_instance_id')
        and row.get('caster_id') and isinstance(clock, dict)
        and type(clock.get('version')) is int and clock['version'] == 1
        and clock.get('mode') in {'combat', 'world'} and clock.get('combat_id')
        and clock.get('target_id') and clock.get('applied_turn_token')
        and isinstance(clock.get('hit_instance_id'), str) and clock['hit_instance_id'])


def sources(target):
    return [row for row in _source_map(target).get(CONDITION, []) if is_ray_sickness_source(row)]


def instantaneous_consequence(row):
    return is_ray_sickness_source(row) and row.get('spell_duration') == 'instantaneous'


def _world_deadline(row):
    clock = row['ray_sickness_clock']
    handoff, deadline = clock.get('world_handoff_tick'), clock.get('world_expires_at_tick')
    if (clock.get('mode') == 'world' and type(handoff) is int and handoff >= 0
            and type(deadline) is int and deadline in (handoff, handoff + 1)):
        return deadline
    return None


def public_duration(row):
    """Expose the event, never source UUID, caster identity, DC or private ticks."""
    result = {'spell_name': 'Ray of Sickness', 'clock': 'caster_turn',
              'expires_on': 'caster_turn_end'}
    if _world_deadline(row) is not None:
        result.update(expires_on='world_time', remaining_seconds=6)
    return result


async def advance_ray_sickness_save(db, *, session, combat, caster_id, target_id,
        enemies, spell_name, spell, spell_save_dc, origin, phase=None,
        d20_roller=None, use_bardic_inspiration=False, bardic_inspiration_roll=None,
        bardic_target_id=None):
    """Reuse real saved choices, without changing the actual damage spell's save.

    Only a confirmed-hit caller may enter this phase. The original parent stores
    this returned phase and routes its existing ordinary/AI/Ready save choices.
    """
    if not is_ray_of_sickness(spell_name, spell):
        return None, None
    from services.combat_spell_save_phase_service import advance_spell_save_phase
    save_view = {**deepcopy(spell), 'type': 'control', 'save': 'con', 'condition': CONDITION}
    return await advance_spell_save_phase(db, session=session, combat=combat,
        caster_id=caster_id, spell_name=spell_name, spell=save_view,
        target_ids=[target_id], spell_save_dc=spell_save_dc, origin=origin,
        phase=phase, enemies=enemies, d20_roller=d20_roller,
        use_bardic_inspiration=use_bardic_inspiration,
        bardic_inspiration_roll=bardic_inspiration_roll, bardic_target_id=bardic_target_id)


def project_ray_sickness(target):
    from services.condition_source_clock_service import project_source_clock
    project_source_clock(target, CONDITION)


def _normalize_unowned_baseline(target):
    """A new hit may unify one exact old label, never infer a spell source.

    This is not a reader migration. Ambiguous multiple duration/source keys are
    left untouched rather than choosing one saved lifetime over another.
    """
    from services.dnd_character_rules import normalize_condition
    conditions, durations, records = _conditions(target), _durations(target), _source_map(target)
    aliases = {key for key in conditions if normalize_condition(key) == CONDITION}
    if not aliases or aliases == {CONDITION}:
        return
    timer_keys = [key for key in durations if normalize_condition(key) == CONDITION]
    if len(timer_keys) > 1 or any(records.get(key) for key in aliases):
        return
    _set_conditions(target, list(dict.fromkeys(CONDITION if key in aliases else key for key in conditions)))
    if timer_keys and timer_keys[0] != CONDITION:
        durations[CONDITION] = durations.pop(timer_keys[0])
        _set_durations(target, durations)


async def apply_ray_sickness_poison(db, *, session, combat, target_id, enemies,
        caster_id, spell_name, spell, spell_level, save_result, hit_instance_id):
    if not is_ray_of_sickness(spell_name, spell):
        return None
    if (combat is None or not caster_id or not isinstance(hit_instance_id, str)
            or not hit_instance_id):
        raise ValueError('Ray of Sickness needs the original caster, combat and saved hit identity')
    if (not isinstance(save_result, dict) or type(save_result.get('success')) is not bool
            or str(save_result.get('ability', '')).lower() != 'con'
            or type(save_result.get('dc')) is not int or save_result['dc'] <= 0):
        raise ValueError('Ray of Sickness requires a complete saved CON result')
    from services.combat_core_spell_service import resolve_target
    from services.combat_death_save_service import turn_token
    from services.combat_condition_immunity_service import is_condition_immune
    from services.spell_effect_identity_service import effect_identity_fields
    target = await resolve_target(db, enemies, target_id)
    if target is None or save_result['success'] or is_condition_immune(target, CONDITION):
        return None
    if any(str(row['caster_id']) == str(caster_id)
            and row['ray_sickness_clock']['combat_id'] == str(combat.id)
            and row['ray_sickness_clock']['target_id'] == str(target_id)
            and row['ray_sickness_clock']['hit_instance_id'] == hit_instance_id
            for row in sources(target)):
        return {'conditions': _conditions(target), 'condition_durations': _durations(target)}
    _normalize_unowned_baseline(target)
    identity = effect_identity_fields(spell_name, spell=spell)
    duration = {'spell_name': spell_name, **identity, 'source_type': 'spell',
                'source_id': str(caster_id), 'clock': 'caster_turn',
                'expires_on': 'caster_turn_end'}
    durations = _durations(target)
    track_concentration_condition(target, CONDITION, caster_id=str(caster_id),
        spell_name=spell_name, spell_identity=identity.get('spell_identity'),
        spell_level=spell_level, source_type='spell',
        condition_preexisting=CONDITION in _conditions(target),
        had_previous_duration=CONDITION in durations, previous_duration=durations.get(CONDITION),
        duration_value=duration, source_control_save={
            'version': 1, 'effect': 'ordinary_condition', 'condition': CONDITION,
            'save_ability': 'con', 'save_dc': save_result['dc'], 'timing': 'on_application'})
    source_map = _source_map(target)
    source_map[CONDITION][-1].update(clock='caster_turn', spell_duration='instantaneous',
        ray_sickness_clock={'version': 1, 'mode': 'combat', 'combat_id': str(combat.id),
            'target_id': str(target_id), 'applied_turn_token': turn_token(combat),
            'next_caster_turn_token': None, 'hit_instance_id': hit_instance_id})
    _set_source_map(target, source_map)
    _set_conditions(target, list(dict.fromkeys([*_conditions(target), CONDITION])))
    project_ray_sickness(target)
    return {'conditions': _conditions(target), 'condition_durations': _durations(target)}


def needed_ray_sickness_entities(actors):
    from services.combat_core_spell_service import field
    return {identity for target in actors for row in sources(target)
            for identity in (str(field(target, 'id')), str(row['caster_id']))}


def _clear(target, row):
    return clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
        spell_name=row['spell_name'], source_type='spell',
        spell_identity=row.get('spell_identity'), condition_instance_id=row['condition_instance_id'])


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


async def advance_ray_sickness_caster_turn(db, session, combat, *, caster_id, phase):
    if phase not in {'start', 'end'}:
        raise ValueError('Ray of Sickness requires an original caster start or end event')
    if combat is None or caster_id is None:
        return []
    from services.combat_death_save_service import turn_token
    from services.combat_core_spell_service import field
    current = turn_token(combat)
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        touched = False
        for row in sources(target):
            clock = row['ray_sickness_clock']
            if (str(row['caster_id']) != str(caster_id) or clock['mode'] != 'combat'
                    or clock['combat_id'] != str(combat.id)):
                continue
            if (phase == 'start' and clock['applied_turn_token'] != current
                    and not clock.get('next_caster_turn_token')):
                source_map = _source_map(target)
                for saved in source_map[CONDITION]:
                    if saved.get('condition_instance_id') == row['condition_instance_id']:
                        saved['ray_sickness_clock']['next_caster_turn_token'] = current
                _set_source_map(target, source_map)
                touched = True
            elif phase == 'end' and clock.get('next_caster_turn_token') == current:
                _clear(target, row)
                touched = True
        if touched:
            project_ray_sickness(target)
            changed.append({'target_id': str(field(target, 'id')), 'conditions': _conditions(target),
                            'condition_durations': _durations(target)})
    if changed:
        await _save_changed(db, session, enemies)
    return changed


async def handoff_ray_sickness_sources(db, session, combat, *, final_elapsed_rounds):
    """144 policy: retain with no elapsed time, expire after one six-second tick."""
    if type(final_elapsed_rounds) is not int or final_elapsed_rounds not in (0, 1):
        raise ValueError('Ray of Sickness handoff needs the actual final zero/one interval')
    if combat is None:
        return []
    from services.long_casting_clock_service import world_tick
    from services.combat_core_spell_service import field
    now = world_tick(session)
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        matching = {row['condition_instance_id'] for row in sources(target)
            if row['ray_sickness_clock']['mode'] == 'combat'
            and row['ray_sickness_clock']['combat_id'] == str(combat.id)}
        if not matching:
            continue
        source_map = _source_map(target)
        for row in source_map[CONDITION]:
            if row.get('condition_instance_id') in matching:
                row['ray_sickness_clock'].update(mode='world', world_handoff_tick=now,
                    world_expires_at_tick=now + 1 - final_elapsed_rounds)
        _set_source_map(target, source_map)
        project_ray_sickness(target)
        changed.append({'target_id': str(field(target, 'id')), 'world_timed_conditions': [CONDITION]})
    if changed:
        await _save_changed(db, session, enemies)
    return [*changed, *await advance_world_ray_sickness(db, session, combat=combat)]


async def advance_world_ray_sickness(db, session, *, combat=None):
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
            project_ray_sickness(target)
            changed.append({'target_id': str(field(target, 'id')), 'conditions': _conditions(target),
                            'condition_durations': _durations(target)})
    if changed:
        await _save_changed(db, session, enemies)
    return changed
