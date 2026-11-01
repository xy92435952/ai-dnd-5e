"""Independent remaining time for ordinary spell condition sources.

Called only by authoritative elapsed-time/turn mutations, never by readers.
Special caster-turn clocks (Stoneskin, maneuvers, banishment) keep their owners.
Legacy timers are adopted only when their saved caster and spell identify them;
missing durations are never reconstructed from today's spell catalog.
"""
from copy import deepcopy


def ordinary(record):
    return record.get('source_type') in {'spell', 'concentration'} and record.get('clock') != 'caster_turn'


def has_clock(record):
    clock = record.get('condition_clock')
    return isinstance(clock, dict) and clock.get('version') == 1 and 'duration' in clock


def adopt_source_clocks(records, current):
    from services.combat_concentration_effect_service import _duration_from_sources
    candidates = [current, *(row.get('previous_duration') for row in reversed(records))]
    for row in records:
        if not ordinary(row):
            continue
        # The visible timer may have gained a save DC or another rule field.
        # Synchronize only the identified source, never a covered source's time.
        if _duration_from_sources(current, [row]):
            row['condition_clock'] = {**(row.get('condition_clock') or {}), 'version': 1, 'duration': deepcopy(current)}
        elif not has_clock(row):
            value = next((value for value in candidates if _duration_from_sources(value, [row])), None)
            if value is not None:
                row['condition_clock'] = {'version': 1, 'duration': deepcopy(value)}


def project_source_clock(target, condition):
    from services.combat_concentration_effect_service import _source_map, _durations, _set_durations
    records = [row for row in _source_map(target).get(condition, []) if ordinary(row)]
    if not records or not any(has_clock(row) for row in records):
        return
    latest = records[-1]
    durations = _durations(target)
    value = latest['condition_clock']['duration'] if has_clock(latest) else None
    if value is None:
        durations.pop(condition, None)
    else:
        durations[condition] = deepcopy(value)
    _set_durations(target, durations)


def tick_source_clocks(target, *, elapsed_rounds, turn_end, period=None, adopt_legacy_period=False):
    """Return handled conditions so their public projection is not ticked twice."""
    if elapsed_rounds <= 0:
        return set()
    from services.combat_condition_duration_service import (
        _decrement_duration_value, _duration_expired, _expires_at_turn_start)
    from services.combat_concentration_effect_service import (
        _source_map, _set_source_map, _conditions, _durations, _duration_from_sources,
        clear_concentration_sources_from_target)

    def advance(condition, value):
        if turn_end and elapsed_rounds == 1 and _expires_at_turn_start(condition, value):
            return deepcopy(value)
        updated = _decrement_duration_value(value, elapsed_rounds=elapsed_rounds)
        return deepcopy(value) if updated is None else updated

    handled = set()
    for condition in _conditions(target):
        sources = _source_map(target)
        records = sources.get(condition, [])
        if any(row.get('clock') == 'caster_turn' for row in records):
            continue
        adopt_source_clocks(records, _durations(target).get(condition))
        timed = [row for row in records if ordinary(row) and has_clock(row)]
        if not timed:
            continue
        handled.add(condition)
        for row in timed:
            clock = row['condition_clock']
            if adopt_legacy_period and period and not clock.get('period_tracking'):
                # A pre-upgrade active round has no evidence of which old turns
                # already aged this source. Preserve it once, never reconstruct history.
                clock['last_period'] = period
                row['previous_clock_period'] = period
            if period is None or clock.get('last_period') != period:
                clock['duration'] = advance(condition, clock['duration'])
                clock['last_period'] = period
            if period: clock['period_tracking'] = 1
        # Restoration links are snapshots, not extra time banks. Age external
        # baselines as well, and copy identified source clocks into their links.
        baseline_expired = False
        for row in records:
            if not row.get('had_previous_duration'):
                continue
            previous = row.get('previous_duration')
            owner = next((source for source in timed if _duration_from_sources(previous, [source])), None)
            value = (deepcopy(owner['condition_clock']['duration']) if owner else
                deepcopy(previous) if period is not None and row.get('previous_clock_period') == period else
                advance(condition, previous))
            row['previous_duration'] = value
            row['previous_clock_period'] = owner['condition_clock'].get('last_period') if owner else period
            if owner is None and _duration_expired(value):
                row['had_previous_duration'] = False
                row['previous_duration'] = None
                baseline_expired = True
        if baseline_expired and not any(row.get('added_condition') for row in records):
            records[0]['added_condition'] = True
        # Save both timers and the aged visible projection before source removal;
        # cleanup must not re-adopt the pre-tick public value.
        sources[condition] = records
        _set_source_map(target, sources)
        project_source_clock(target, condition)
        for row in timed:
            if _duration_expired(row['condition_clock']['duration']):
                clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
                    spell_name=row['spell_name'], source_type=row['source_type'],
                    spell_identity=row.get('spell_identity'), condition_instance_id=row.get('condition_instance_id'))
        project_source_clock(target, condition)
    return handled
