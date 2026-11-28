"""Ray of Sickness's independent hit save and original-caster poison clock.

The caller owns the confirmed attack, damage checkpoint, paid parent and commit.
Its CON result only decides poisoned; it is never a damage saving throw. Readers
do not adopt old poison labels or reconstruct a cast from current spell data.
"""
from copy import deepcopy

from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, _conditions, _durations, _set_conditions, _set_durations,
    track_concentration_condition,
)
from services.spell_effect_identity_service import same_effect_spell

CONDITION = 'poisoned'
SPELL = {'spell_name': 'Ray of Sickness'}


def is_ray_of_sickness(spell_name, spell):
    from services.spell_effect_identity_service import effect_identity_fields
    return same_effect_spell({'spell_name': spell_name,
        **effect_identity_fields(spell_name, spell=spell)}, SPELL)


def is_ray_sickness_source(row):
    from services.combat_caster_end_condition_service import caster_end_clock
    return caster_end_clock(row, 'Ray of Sickness') is not None


def sources(target):
    return [row for row in _source_map(target).get(CONDITION, []) if is_ray_sickness_source(row)]


def instantaneous_consequence(row):
    return is_ray_sickness_source(row) and row.get('spell_duration') == 'instantaneous'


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
    from services.combat_caster_end_condition_service import needed_caster_end_entities
    return needed_caster_end_entities(actors, spell_name='Ray of Sickness')


async def advance_ray_sickness_caster_turn(db, session, combat, *, caster_id, phase):
    from services.combat_caster_end_condition_service import advance_caster_end_turn
    return await advance_caster_end_turn(db, session, combat, caster_id=caster_id,
        phase=phase, spell_name='Ray of Sickness')


async def handoff_ray_sickness_sources(db, session, combat, *, final_elapsed_rounds):
    from services.combat_caster_end_condition_service import handoff_caster_end_conditions
    return await handoff_caster_end_conditions(db, session, combat, final_elapsed_rounds=final_elapsed_rounds,
        spell_name='Ray of Sickness')


async def advance_world_ray_sickness(db, session, *, combat=None):
    from services.combat_caster_end_condition_service import advance_world_caster_end_conditions
    return await advance_world_caster_end_conditions(db, session, combat=combat, spell_name='Ray of Sickness')
