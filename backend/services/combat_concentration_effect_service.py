from __future__ import annotations

from typing import Any
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.character_roster import CharacterRoster
from services.spell_effect_identity_service import effect_identity_fields, same_effect_spell, concentration_metadata

CONDITION_SOURCES_KEY = "condition_sources"
CONCENTRATION_SOURCE_TYPE = "concentration"
INDEPENDENT_SOURCE_TYPES = {"maneuver", "absorb_elements", "banishment"}
_UNSPECIFIED_DURATION = object()


def _target_id(target: Any) -> str | None:
    if isinstance(target, dict):
        value = target.get("id")
    else:
        value = getattr(target, "id", None)
    return str(value) if value is not None else None


def _target_name(target: Any) -> str | None:
    if isinstance(target, dict):
        return target.get("name") or target.get("target_name")
    return getattr(target, "name", None)


def _conditions(target: Any) -> list[str]:
    if isinstance(target, dict):
        return list(target.get("conditions") or [])
    return list(getattr(target, "conditions", None) or [])


def _set_conditions(target: Any, conditions: list[str]) -> None:
    if isinstance(target, dict):
        target["conditions"] = conditions
    else:
        target.conditions = conditions
        if hasattr(target, "_sa_instance_state"): flag_modified(target, "conditions")


def _durations(target: Any) -> dict[str, Any]:
    if isinstance(target, dict):
        return dict(target.get("condition_durations") or {})
    return dict(getattr(target, "condition_durations", None) or {})


def _set_durations(target: Any, durations: dict[str, Any]) -> None:
    if isinstance(target, dict):
        target["condition_durations"] = durations
    else:
        target.condition_durations = durations
        if hasattr(target, "_sa_instance_state"): flag_modified(target, "condition_durations")


def _source_map(target: Any) -> dict[str, list[dict[str, Any]]]:
    if isinstance(target, dict):
        raw = dict(target.get(CONDITION_SOURCES_KEY) or {})
    else:
        resources = dict(getattr(target, "class_resources", None) or {})
        raw = dict(resources.get(CONDITION_SOURCES_KEY) or {})

    normalized: dict[str, list[dict[str, Any]]] = {}
    for condition, records in raw.items():
        if isinstance(records, dict):
            records = [records]
        if not isinstance(records, list):
            continue
        clean_records = [deepcopy(record) for record in records if isinstance(record, dict)]
        if clean_records:
            normalized[str(condition)] = clean_records
    return normalized


def _set_source_map(target: Any, sources: dict[str, list[dict[str, Any]]]) -> None:
    clean_sources = {condition: records for condition, records in sources.items() if records}
    if isinstance(target, dict):
        if clean_sources:
            target[CONDITION_SOURCES_KEY] = clean_sources
        else:
            target.pop(CONDITION_SOURCES_KEY, None)
        return

    resources = dict(getattr(target, "class_resources", None) or {})
    if clean_sources:
        resources[CONDITION_SOURCES_KEY] = clean_sources
    else:
        resources.pop(CONDITION_SOURCES_KEY, None)
    target.class_resources = resources
    if hasattr(target, "_sa_instance_state"): flag_modified(target, "class_resources")


def _same_source(record: dict[str, Any], *, caster_id: str, spell_name: str | None,
                 source_type: str = CONCENTRATION_SOURCE_TYPE, spell_identity=None, condition_instance_id=None) -> bool:
    if condition_instance_id is not None and record.get('condition_instance_id') != condition_instance_id:
        return False
    if str(record.get("caster_id")) != str(caster_id):
        return False
    if record.get("source_type") != source_type:
        return False
    if spell_name is None:
        return True
    if source_type in {'concentration', 'spell'}:
        return same_effect_spell(record, {'spell_name': spell_name,
            **({'spell_identity': spell_identity} if spell_identity is not None else {})})
    return _spell_matches(record.get("spell_name"), spell_name)


def _normalized_spell(value: str | None) -> str:
    return str(value or "").strip().lower()


def _spell_matches(left: str | None, right: str | None) -> bool:
    left_key = _normalized_spell(left)
    right_key = _normalized_spell(right)
    return bool(left_key and right_key and left_key == right_key)


def _duration_from_sources(duration, records):
    if (not isinstance(duration, dict) or not duration.get('spell_name')
            or duration.get('source_type') not in {None, 'concentration', 'spell'}):
        return False
    caster = str(duration.get('source_id') or duration.get('caster_id') or '')
    return any(str(record.get('caster_id') or '') == caster and same_effect_spell(duration, record)
        for record in records if record.get('source_type') in {'concentration', 'spell'})


def track_concentration_condition(
    target: Any,
    condition: str,
    *,
    caster_id: str | None,
    spell_name: str | None,
    condition_preexisting: bool,
    previous_duration: Any = None,
    had_previous_duration: bool = False,
    source_type: str = CONCENTRATION_SOURCE_TYPE,
    spell_level: int | None = None,
    spell_identity=None,
    duration_value=_UNSPECIFIED_DURATION,
    source_control_save: dict[str, Any] | None = None,
    shared_time: bool = False,
) -> None:
    """Track a condition source; the default keeps existing spell callers stable."""
    if not caster_id or not spell_name or not condition:
        return

    sources = _source_map(target)
    from services.condition_source_clock_service import adopt_source_clocks, project_source_clock, projected_source
    from services.condition_period_service import previous_period
    from uuid import uuid4
    adopt_source_clocks(sources.get(condition, []), previous_duration)
    previous_owner = projected_source(sources.get(condition, []), previous_duration)
    inherited_period = previous_period(target, condition, previous_duration, sources.get(condition, []))
    identity_fields = effect_identity_fields(spell_name, pin=spell_identity) if source_type in {'concentration', 'spell'} else {}
    previous = next((record for record in sources.get(condition, [])
        if _same_source(record, caster_id=str(caster_id), spell_name=spell_name, source_type=source_type,
            spell_identity=identity_fields.get('spell_identity'))), None) if source_type != 'spell' else None
    records = [
        record
        for record in sources.get(condition, [])
        if source_type == 'spell' or not _same_source(record, caster_id=str(caster_id), spell_name=spell_name, source_type=source_type,
            spell_identity=identity_fields.get('spell_identity'))
    ]
    if source_type in {'spell', 'concentration'}:
        from services.condition_source_clock_service import projection_source
        for record in records:
            if projection_source(record) and 'condition_projection' in record:
                record['condition_projection'] = False
    previous_instance = (previous.get('previous_condition_instance_id') if previous else
                         previous_owner.get('condition_instance_id') if previous_owner else None)
    records.append({
        "source_type": source_type,
        "caster_id": str(caster_id),
        "spell_name": spell_name,
        **({'condition_instance_id': str(uuid4()), 'condition_projection': True}
           if source_type in {'spell', 'concentration'} else {}),
        **identity_fields,
        **({'spell_level': spell_level} if type(spell_level) is int and 0 <= spell_level <= 9 else {}),
        "target_id": _target_id(target),
        "added_condition": previous.get('added_condition', not condition_preexisting) if previous else not condition_preexisting,
        "had_previous_duration": previous.get('had_previous_duration', False) if previous else had_previous_duration,
        "previous_duration": previous.get('previous_duration') if previous else previous_duration,
        **({'previous_condition_instance_id': previous_instance} if previous_instance else {}),
        "previous_clock_period": previous.get('previous_clock_period') if previous else
            inherited_period,
        **({'condition_clock': {'version': 1, 'duration': deepcopy(duration_value), 'period_tracking': 1,
            **({'shared_time': True} if shared_time else {})}}
           if duration_value is not _UNSPECIFIED_DURATION and source_type in {'spell', 'concentration'} else {}),
        **({'source_control_save': deepcopy(source_control_save)}
           if source_control_save is not None and source_type in {'spell', 'concentration'} else {}),
    })
    sources[condition] = records
    _set_source_map(target, sources)
    if duration_value is not _UNSPECIFIED_DURATION:
        project_source_clock(target, condition)


def clear_concentration_sources_from_target(
    target: Any,
    *,
    caster_id: str,
    spell_name: str | None = None,
    source_type: str = CONCENTRATION_SOURCE_TYPE,
    spell_identity=None,
    condition_instance_id=None,
) -> list[str]:
    """Clear conditions that were introduced by one caster's concentration."""
    sources = _source_map(target)
    if not sources:
        return []

    conditions = _conditions(target)
    durations = _durations(target)
    removed_conditions: list[str] = []
    changed = False

    for condition, records in list(sources.items()):
        from services.condition_source_clock_service import adopt_source_clocks, projected_source, previous_source
        adopt_source_clocks(records, durations.get(condition))
        projection_owner = projected_source(records, durations.get(condition))
        matching = [
            record
            for record in records
            if _same_source(record, caster_id=str(caster_id), spell_name=spell_name, source_type=source_type, spell_identity=spell_identity, condition_instance_id=condition_instance_id)
        ]
        if not matching:
            continue

        remaining = [
            record
            for record in records
            if not _same_source(record, caster_id=str(caster_id), spell_name=spell_name, source_type=source_type, spell_identity=spell_identity, condition_instance_id=condition_instance_id)
        ]
        changed = True

        if remaining:
            if source_type in {'concentration', 'spell'}:
                # A later source can remember an ended effect in its restoration
                # chain. Remove that link, and restore the remaining source's own
                # saved clock/save DC when the current duration belonged to us.
                baseline = matching[0]
                for other in remaining:
                    if previous_source(records, other) in matching:
                        other['previous_duration'] = deepcopy(baseline.get('previous_duration'))
                        other['had_previous_duration'] = baseline.get('had_previous_duration', False)
                        other['previous_clock_period'] = baseline.get('previous_clock_period')
                        if baseline.get('previous_condition_instance_id'):
                            other['previous_condition_instance_id'] = baseline['previous_condition_instance_id']
                        else:
                            other.pop('previous_condition_instance_id', None)
                if projection_owner in matching:
                    previous = next((record.get('previous_duration') for record in reversed(matching)
                        if previous_source(records, record) in remaining), None)
                    if previous is not None:
                        durations[condition] = deepcopy(previous)
                    else:
                        durations.pop(condition, None)
            # Independently timed effects have their own source-turn clocks. A concentration
            # duration must not remain attached to them after the spell ends.
            if source_type == CONCENTRATION_SOURCE_TYPE and all(r.get('source_type') in INDEPENDENT_SOURCE_TYPES for r in remaining):
                previous = next((r for r in matching if r.get('had_previous_duration')), None)
                if previous:
                    durations[condition] = previous['previous_duration']
                else:
                    durations.pop(condition, None)
            if any(record.get("added_condition") for record in matching):
                remaining[0]["added_condition"] = True
                remaining[0]["had_previous_duration"] = matching[0].get("had_previous_duration", False)
                remaining[0]["previous_duration"] = matching[0].get("previous_duration")
                remaining[0]['previous_clock_period'] = matching[0].get('previous_clock_period')
                if matching[0].get('previous_condition_instance_id'):
                    remaining[0]['previous_condition_instance_id'] = matching[0]['previous_condition_instance_id']
                else:
                    remaining[0].pop('previous_condition_instance_id', None)
            sources[condition] = remaining
            continue

        sources.pop(condition, None)
        if source_type in INDEPENDENT_SOURCE_TYPES and condition in durations:
            # A separately timed, untracked effect can have been applied after
            # this source. Independent sources never own the ordinary duration key.
            continue
        if any(record.get("added_condition") for record in matching):
            from services.dnd_character_rules import normalize_condition
            conditions = [current for current in conditions
                          if normalize_condition(current) != normalize_condition(condition)]
            durations.pop(condition, None)
            removed_conditions.append(condition)
            continue

        restore_record = next(
            (record for record in reversed(matching) if record.get("had_previous_duration")),
            None,
        )
        if restore_record:
            durations[condition] = restore_record.get("previous_duration")
            from services.condition_period_service import remember_period
            remember_period(target, condition, durations[condition], restore_record.get('previous_clock_period'))
        elif source_type not in INDEPENDENT_SOURCE_TYPES:
            durations.pop(condition, None)

    if changed:
        _set_conditions(target, conditions)
        _set_durations(target, durations)
        _set_source_map(target, sources)
        from services.condition_source_clock_service import project_source_clock
        for condition in sources:
            project_source_clock(target, condition)
        if any(r.get('clock') == 'caster_turn' for r in sources.get('stoneskin', [])) or 'stoneskin' in removed_conditions:
            from services.stoneskin_service import project_stoneskin
            project_stoneskin(target)
        if sources.get('ray_of_frost'):
            from services.ray_of_frost_service import project_ray_of_frost
            project_ray_of_frost(target)
        if sources.get('chill_touch'):
            from services.combat_chill_touch_service import project_chill_touch
            project_chill_touch(target)
        if sources.get('shocking_grasp'):
            from services.combat_shocking_grasp_service import project_shocking_grasp
            project_shocking_grasp(target)
    return removed_conditions


def discard_condition_sources(target: Any, condition: str) -> bool:
    """Remove source metadata when a condition is manually or temporally removed."""
    sources = _source_map(target)
    if not sources or condition not in sources:
        return False
    sources.pop(condition, None)
    _set_source_map(target, sources)
    return True


def expire_timed_condition_sources(target: Any, condition: str) -> bool:
    """Expire the ordinary timer, keeping independently timed sources.

    Return whether the condition remains. Explicit cures still use discard.
    """
    sources = _source_map(target)
    independent = [dict(record, added_condition=True, had_previous_duration=False, previous_duration=None)
                   for record in sources.get(condition, []) if record.get('source_type') in INDEPENDENT_SOURCE_TYPES]
    if independent:
        sources[condition] = independent
    else:
        sources.pop(condition, None)
    _set_source_map(target, sources)
    return bool(independent)


def _concentration_effect_update(target: Any, removed_conditions: list[str], *, is_enemy: bool) -> dict[str, Any]:
    return {
        "target_id": _target_id(target),
        "target_name": _target_name(target),
        "is_enemy": is_enemy,
        "removed_conditions": removed_conditions,
        "conditions": _conditions(target),
        "condition_durations": _durations(target),
    }


async def _session_characters(db, session) -> list[Any]:
    if not hasattr(session, "is_multiplayer"):
        return []
    try:
        return await CharacterRoster(db, session).party()
    except Exception:
        return []


async def clear_concentration_effects_for_caster(
    db,
    session,
    caster_id: str | None,
    *,
    spell_name: str | None = None,
    characters: list[Any] | None = None,
    enemies: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Remove tracked concentration spell conditions for a caster across the session."""
    if not caster_id or session is None:
        return []

    from services.long_casting_service import interrupt_long_casting
    interrupt_long_casting(session, caster_id, concentration_name=spell_name)

    removed: list[dict[str, Any]] = []
    state = dict(getattr(session, "game_state", None) or {})
    enemies = list(state.get("enemies") or []) if enemies is None else enemies
    characters = characters if characters is not None else await _session_characters(db, session)
    from services.stoneskin_presence_service import retained_entities, save_retained
    retained = retained_entities(session, enemies)
    caster = next((entity for entity in [*characters, *enemies, *retained] if _target_id(entity) == str(caster_id)), None)
    identity = concentration_metadata(caster, spell_name).get('spell_identity') if caster is not None and spell_name else None
    enemies_changed = False

    for enemy in enemies:
        before = deepcopy(enemy)
        target_removed = clear_concentration_sources_from_target(
            enemy,
            caster_id=str(caster_id),
            spell_name=spell_name,
            spell_identity=identity,
        )
        if enemy != before:
            enemies_changed = True
            removed.append(_concentration_effect_update(enemy, target_removed, is_enemy=True))

    if enemies_changed:
        state["enemies"] = enemies
        session.game_state = {**(session.game_state or state), 'enemies': enemies}
        try:
            flag_modified(session, "game_state")
        except Exception:
            pass

    for entity in retained:
        # Absent recipients are updated privately, never emitted as new combatants.
        clear_concentration_sources_from_target(entity, caster_id=str(caster_id),
            spell_name=spell_name, spell_identity=identity)
    if retained:
        save_retained(session)

    for character in characters:
        before = deepcopy((_conditions(character), _durations(character), _source_map(character)))
        target_removed = clear_concentration_sources_from_target(
            character,
            caster_id=str(caster_id),
            spell_name=spell_name,
            spell_identity=identity,
        )
        if before != (_conditions(character), _durations(character), _source_map(character)):
            removed.append(_concentration_effect_update(character, target_removed, is_enemy=False))

    from services.combat_banishment_hooks import on_banishment_concentration_end
    removed.extend(await on_banishment_concentration_end(db, session, caster_id, spell_name,
        characters=characters, enemies=enemies, spell_identity=identity))
    from services.stoneskin_presence_service import prune_retained
    await prune_retained(db, session, enemies=enemies)
    return removed


async def set_concentration_with_cleanup(
    db,
    session,
    caster,
    spell_name: str | None,
    *,
    caster_id: str | None = None,
    spell=None,
    enemies=None,
) -> list[dict[str, Any]]:
    """Replace a caster's concentration and clear effects from the previous spell."""
    resolved_caster_id = caster_id or _target_id(caster)
    previous_spell = (
        caster.get("concentration")
        if isinstance(caster, dict)
        else getattr(caster, "concentration", None)
    )
    removed = []
    if previous_spell:
        removed = await clear_concentration_effects_for_caster(
            db,
            session,
            resolved_caster_id,
            spell_name=previous_spell,
            enemies=enemies,
        )

    from services.concentration_identity_service import record_concentration_transition, end_concentration_identity
    if spell_name is None:
        # Banishment cleanup may already have closed it. Do not rotate again or
        # erase the ended spell pin needed by later cleanup in this transaction.
        end_concentration_identity(caster)
    else:
        if isinstance(caster, dict):
            caster["concentration"] = spell_name
        else:
            caster.concentration = spell_name
        from services.combat_confusion_cast_service import CONFUSION_DURATION_ROUNDS, is_confusion
        from services.combat_slow_cast_service import SLOW_DURATION_ROUNDS, is_slow
        from services.combat_hideous_laughter_service import DURATION_ROUNDS as LAUGHTER_DURATION, is_hideous_laughter
        expires_at_tick = None
        if session is not None and (is_confusion(spell) or is_slow(spell) or is_hideous_laughter(spell)):
            from services.long_casting_clock_service import world_tick
            duration = (spell.get('_metamagic_duration') or SLOW_DURATION_ROUNDS if is_slow(spell)
                else spell.get('_metamagic_duration') or LAUGHTER_DURATION if is_hideous_laughter(spell)
                else CONFUSION_DURATION_ROUNDS)
            expires_at_tick = world_tick(session) + duration
        record_concentration_transition(caster, spell_name, spell=spell, expires_at_tick=expires_at_tick)
    if session is not None:
        from services.stoneskin_presence_service import prune_retained
        await prune_retained(db, session, enemies=enemies)
    return removed
