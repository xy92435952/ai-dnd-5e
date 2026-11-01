"""Bind a repeat-save roll to the effect that actually supplied its DC.

Private references survive an Indomitable wait. A new cast of the same spell
must never inherit an older roll. Legacy untracked saves retain their original
snapshot; ambiguous tracked sources are preserved rather than broadly cured.
"""
from copy import deepcopy
from uuid import uuid4

from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, _durations, _conditions, _duration_from_sources,
    clear_concentration_sources_from_target)
from services.condition_source_clock_service import adopt_source_clocks, ordinary
from services.dnd_character_rules import normalize_condition

REFERENCE_KEY = '_condition_save_source'


def _identified_source(row):
    return (ordinary(row) and bool(str(row.get('caster_id') or '').strip())
            and bool(str(row.get('spell_name') or '').strip()))


def _legacy_snapshot(actor, condition):
    durations = _durations(actor)
    prefix = 'confusion' if condition == 'confused' else condition.replace('-', '_')
    return deepcopy({key: value for key, value in durations.items()
        if normalize_condition(str(key)) == condition or key.startswith(prefix + '_')
        or key in {'repeat_save_d20', 'repeat_save_eligible', 'source_visible'}})


def bind_condition_save(actor, condition, metadata):
    sources = _source_map(actor)
    records = sources.get(condition, [])
    candidates = [row for row in records if _identified_source(row) and _duration_from_sources(metadata, [row])]
    if len(candidates) == 1:
        row = candidates[0]
        if not isinstance(row.get('condition_instance_id'), str) or not row['condition_instance_id'].strip():
            row['condition_instance_id'] = str(uuid4())
        adopt_source_clocks(records, _durations(actor).get(condition))
        _set_source_map(actor, sources)
        return {'version': 1, 'kind': 'tracked', 'condition': condition,
                'instance_id': row['condition_instance_id']}
    if any(ordinary(row) for row in records):
        return {'version': 1, 'kind': 'unresolved', 'condition': condition}
    return {'version': 1, 'kind': 'legacy', 'condition': condition,
            'snapshot': _legacy_snapshot(actor, condition)}


def _reference(actor, result):
    reference = result.get(REFERENCE_KEY)
    if reference is not None:
        return reference
    # Older pending saves carry the rolled condition snapshot but no instance.
    # Do not adopt a source created since instance tracking was introduced.
    condition = result['condition']
    if any(row.get('condition_instance_id') for row in _source_map(actor).get(condition, []) if ordinary(row)):
        return {'kind': 'unresolved', 'condition': condition}
    saved = {'condition_durations': result.get('condition_durations', {})}
    if _legacy_snapshot(actor, condition) != _legacy_snapshot(saved, condition):
        return {'kind': 'unresolved', 'condition': condition}
    metadata = result.get('condition_durations', {}).get(condition)
    reference = bind_condition_save(actor, condition, metadata if isinstance(metadata, dict) else {})
    result[REFERENCE_KEY] = reference
    return reference


def condition_save_still_current(actor, result):
    reference = _reference(actor, result)
    condition = reference.get('condition')
    if condition not in [normalize_condition(value) for value in _conditions(actor)]:
        return False
    if reference.get('kind') == 'tracked':
        matches = [row for row in _source_map(actor).get(condition, [])
                   if row.get('condition_instance_id') == reference.get('instance_id')]
        return len(matches) == 1 and _identified_source(matches[0])
    if reference.get('kind') == 'legacy':
        return (not any(ordinary(row) for row in _source_map(actor).get(condition, []))
                and reference.get('snapshot') == _legacy_snapshot(actor, condition))
    return False


def finish_condition_save(actor, result, *, legacy_remove):
    """Return whether the rolled source is current; success ends just that source."""
    reference = _reference(actor, result)
    bound = {**result, REFERENCE_KEY: reference}
    if not condition_save_still_current(actor, bound):
        return False
    if not result['save'].get('success'):
        return True
    if reference['kind'] == 'legacy':
        legacy_remove(actor, result['condition'])
        return True
    row = next(row for row in _source_map(actor)[result['condition']]
               if row.get('condition_instance_id') == reference['instance_id'])
    clear_concentration_sources_from_target(actor, caster_id=row['caster_id'],
        spell_name=row['spell_name'], source_type=row['source_type'],
        spell_identity=row.get('spell_identity'), condition_instance_id=reference['instance_id'])
    return True
