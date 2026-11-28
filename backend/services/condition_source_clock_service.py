"""Independent remaining time for ordinary spell condition sources.

Called only by authoritative elapsed-time/turn mutations, never by readers.
Special caster-turn clocks (Stoneskin, maneuvers, banishment) keep their owners.
Legacy timers are adopted only when their saved caster and spell identify them;
missing durations are never reconstructed from today's spell catalog.
"""
from copy import deepcopy


def ordinary(record):
    return record.get('source_type') in {'spell', 'concentration'} and record.get('clock') != 'caster_turn'


def projection_source(record):
    """Allow one audited special clock to share an ordinary condition label.

    It participates in source selection/restoration, never ordinary countdown.
    Other special clocks retain their existing independent projection owners.
    """
    if ordinary(record):
        return True
    from services.combat_ray_sickness_service import is_ray_sickness_source
    return is_ray_sickness_source(record)


def has_clock(record):
    clock = record.get('condition_clock')
    return isinstance(clock, dict) and clock.get('version') == 1 and 'duration' in clock


def projected_source(records, current):
    """Identify the private owner of the public timer; never guess old duplicates."""
    from services.combat_concentration_effect_service import _duration_from_sources
    candidates = [row for row in records if projection_source(row)
                  and (_duration_from_sources(current, [row])
                       or not ordinary(row) and row.get('condition_projection') is True)]
    if any('condition_projection' in row for row in records if projection_source(row)):
        if sum(row.get('condition_projection') is True for row in records if projection_source(row)) != 1:
            return None
        candidates = [row for row in candidates if row.get('condition_projection') is True]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    instance = row.get('condition_instance_id')
    if instance and sum(source.get('condition_instance_id') == instance for source in records) != 1:
        return None
    return row


def previous_source(records, link):
    """Resolve a restoration link using its private instance when available."""
    from services.combat_concentration_effect_service import _duration_from_sources
    candidates = [row for row in records if row is not link and projection_source(row)
                  and (_duration_from_sources(link.get('previous_duration'), [row])
                       or not ordinary(row) and link.get('previous_condition_instance_id') == row.get('condition_instance_id'))]
    if 'previous_condition_instance_id' in link:
        candidates = [row for row in candidates
                      if row.get('condition_instance_id') == link['previous_condition_instance_id']]
    return candidates[0] if len(candidates) == 1 else None


def adopt_source_clocks(records, current):
    active = projected_source(records, current)
    for row in records:
        if not ordinary(row):
            continue
        # The visible timer may have gained a save DC or another rule field.
        # Synchronize only the identified source, never a covered source's time.
        if row is active:
            row['condition_clock'] = {**(row.get('condition_clock') or {}), 'version': 1, 'duration': deepcopy(current)}
        elif not has_clock(row):
            value = next((link.get('previous_duration') for link in reversed(records)
                          if previous_source(records, link) is row), None)
            if value is not None:
                row['condition_clock'] = {'version': 1, 'duration': deepcopy(value)}


def _saved_control_strength(value, condition):
    """Initial-save facts describe this executor's effect, not a repeat trigger."""
    from services.dnd_character_rules import normalize_condition
    fields = {'version', 'effect', 'condition', 'save_ability', 'save_dc', 'timing'}
    if (not isinstance(value, dict) or set(value) != fields
            or type(value['version']) is not int or value['version'] != 1
            or value['effect'] != 'ordinary_condition' or value['timing'] != 'on_application'):
        return None
    saved_condition, ability, dc = value['condition'], value['save_ability'], value['save_dc']
    if (not isinstance(saved_condition, str) or not saved_condition.strip()
            or normalize_condition(saved_condition) != normalize_condition(condition)
            or not isinstance(ability, str) or ability.strip().lower() not in {'str', 'dex', 'con', 'int', 'wis', 'cha'}
            or type(dc) is not int or dc <= 0):
        return None
    return dc, ('ordinary_condition', 1, normalize_condition(condition), 'on_application', ability.strip().lower())


def _saved_save_strength(record, condition):
    """Read comparable save rules from this instance, without catalog defaults."""
    if 'source_control_save' in record:
        # Invalid private facts are unknown, even if stray public repeat fields
        # exist. Old sources without this field retain the repeat-save reader.
        return _saved_control_strength(record['source_control_save'], condition)
    if not has_clock(record) or not isinstance(record['condition_clock']['duration'], dict):
        return None
    value = record['condition_clock']['duration']
    dc = value.get('save_dc', value.get('dc'))
    if type(dc) is not int or dc <= 0:
        return None
    ability, timing, requires = (value.get(key) for key in ('save_ability', 'repeat_save', 'repeat_save_requires'))
    if not isinstance(ability, str) or ability.strip().lower() not in {'str', 'dex', 'con', 'int', 'wis', 'cha'}:
        return None
    if not isinstance(timing, str) or not timing.strip():
        return None
    if requires is not None and (not isinstance(requires, str) or not requires.strip()):
        return None
    return dc, (ability.strip().lower(), timing.strip().lower(), requires.strip().lower() if requires else None)


def _select_projection(records, condition):
    """Apply the project's saved-DC rule only within one identified spell effect."""
    from services.combat_concentration_effect_service import _duration_from_sources
    from services.spell_effect_identity_service import same_effect_spell
    latest = records[-1]
    if sum(row.get('condition_projection') is True for row in records) > 1:
        return latest
    # A high DC must not give ambiguous old records ownership they never had.
    # Reuse the established latest-source fallback for unknown/unequal rules.
    candidates = []
    for row in records:
        instance = row.get('condition_instance_id')
        if (not isinstance(instance, str) or not instance.strip()
                or sum(other.get('condition_instance_id') == instance for other in records) != 1
                or type(row.get('condition_projection')) is not bool or not has_clock(row)
                or not row.get('caster_id')
                or not _duration_from_sources(row['condition_clock']['duration'], [row])):
            continue
        if same_effect_spell(row, latest):
            candidates.append(row)
    if not any(row is latest for row in candidates):
        return latest
    strengths = [_saved_save_strength(row, condition) for row in candidates]
    if any(value is None for value in strengths) or any(value[1] != strengths[0][1] for value in strengths):
        return latest
    # The source ledger retains application order; a tie goes to the latest.
    index = max(range(len(candidates)), key=lambda i: (strengths[i][0], i))
    return candidates[index]


def project_source_clock(target, condition):
    from services.combat_concentration_effect_service import _source_map, _set_source_map, _durations, _set_durations
    sources = _source_map(target)
    records = [row for row in sources.get(condition, []) if projection_source(row)]
    if not records or not any(has_clock(row) for row in records):
        return
    selected = _select_projection(records, condition)
    durations = _durations(target)
    value = selected['condition_clock']['duration'] if has_clock(selected) else None
    # Only explicitly tracked or uniquely identifiable old instances may claim
    # a projection. Duplicate legacy identities remain unresolved.
    instance = selected.get('condition_instance_id')
    unique_instance = instance and sum(row.get('condition_instance_id') == instance for row in records) == 1
    conflicting = sum(row.get('condition_projection') is True for row in records) > 1
    if unique_instance and not conflicting and ('condition_projection' in selected or projected_source(records, value) is selected):
        for row in records:
            if row is selected or 'condition_projection' in row:
                row['condition_projection'] = row is selected
        _set_source_map(target, sources)
    if not ordinary(selected):
        from services.combat_ray_sickness_service import public_duration
        value = public_duration(selected)
    if value is None:
        durations.pop(condition, None)
    else:
        durations[condition] = deepcopy(value)
    _set_durations(target, durations)


def tick_source_clocks(target, *, elapsed_rounds, turn_end, period=None, adopt_legacy_period=False, shared_time=False):
    """Return handled conditions so their public projection is not ticked twice."""
    if elapsed_rounds <= 0:
        return set()
    from services.combat_condition_duration_service import (
        _decrement_duration_value, _duration_expired, _expires_at_turn_start)
    from services.combat_concentration_effect_service import (
        _source_map, _set_source_map, _conditions, _durations,
        clear_concentration_sources_from_target)
    from services.dnd_character_rules import normalize_condition

    def advance(condition, value):
        if turn_end and elapsed_rounds == 1 and _expires_at_turn_start(condition, value):
            return deepcopy(value)
        updated = _decrement_duration_value(value, elapsed_rounds=elapsed_rounds)
        return deepcopy(value) if updated is None else updated

    handled = set()
    active_conditions = {normalize_condition(condition) for condition in _conditions(target)}
    for condition in _source_map(target):
        if normalize_condition(condition) not in active_conditions:
            continue
        sources = _source_map(target)
        records = sources.get(condition, [])
        special = [row for row in records if row.get('clock') == 'caster_turn']
        if any(not projection_source(row) for row in special):
            continue
        adopt_source_clocks(records, _durations(target).get(condition))
        timed = [row for row in records if ordinary(row) and has_clock(row)]
        if not timed and not special:
            continue
        handled.add(condition)
        for row in timed:
            clock = row['condition_clock']
            if clock.get('shared_time') and not shared_time:
                continue  # This source expires on elapsed world time, not its target's turn.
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
            owner = previous_source(records, row)
            if owner is not None and not has_clock(owner):
                owner = None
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
        # Expiration has an exact saved row even when an old ledger has no UUID.
        # Bind that row in this mutation before cleanup; passing None would end
        # every same-caster spell instance. This does not claim save projection.
        expired = [row for row in timed if _duration_expired(row['condition_clock']['duration'])]
        for row in expired:
            if not isinstance(row.get('condition_instance_id'), str) or not row['condition_instance_id'].strip():
                from uuid import uuid4
                row['condition_instance_id'] = str(uuid4())
        # Save both timers and the aged visible projection before source removal;
        # cleanup must not re-adopt the pre-tick public value.
        sources[condition] = records
        _set_source_map(target, sources)
        project_source_clock(target, condition)
        for row in expired:
            if sum(source.get('condition_instance_id') == row['condition_instance_id'] for source in records) == 1:
                clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
                    spell_name=row['spell_name'], source_type=row['source_type'],
                    spell_identity=row.get('spell_identity'), condition_instance_id=row.get('condition_instance_id'))
        project_source_clock(target, condition)
    return handled
