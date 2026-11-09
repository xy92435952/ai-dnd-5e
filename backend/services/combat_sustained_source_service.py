"""Freeze caster-owned damage marks when an attack first forms.

Read-only: no adoption, timer advancement, or new identity for ambiguous saves.
Completed damage frames keep their original dice and never call this again.
"""
from copy import deepcopy

from fastapi import HTTPException

from models import Character
from services.combat_concentration_effect_service import _source_map, _duration_from_sources
from services.combat_condition_duration_service import _duration_expired
from services.condition_source_clock_service import has_clock, projected_source
from services.dnd_character_rules import normalize_condition
from services.spell_effect_identity_service import concentration_metadata, effect_spell_name

MARKS = {'hexed': 'Hex', 'hunters_marked': "Hunter's Mark"}
_LEGACY_NAMES = {'妖术': 'Hex', '诡异诅咒': 'Hex', '猎手印记': "Hunter's Mark", '天界印记': 'Divine Favor'}


def _field(entity, name):
    return entity.get(name) if isinstance(entity, dict) else getattr(entity, name, None)


def _spell(record):
    try:
        name = effect_spell_name(record)
        return _LEGACY_NAMES.get(name, name)
    except (HTTPException, TypeError, ValueError):
        return None


def _belongs(value, records):
    try:
        return _duration_from_sources(value, records)
    except (HTTPException, TypeError, ValueError):
        return False


def capture_sustained_damage_context_from_target(*, attacker, attacker_id, target, target_id):
    context = {'version': 1, 'attacker_id': str(attacker_id), 'target_id': str(target_id),
        'attacker_concentration': None, 'spell_name': None,
        'marks': {condition: {'owned': False, 'projected': False} for condition in MARKS}}
    if attacker is None or str(_field(attacker, 'id') or '') != str(attacker_id):
        return context
    name = _field(attacker, 'concentration')
    if name is not None and not isinstance(name, str):
        return context
    actor_resources = _field(attacker, 'class_resources') or {}
    if (not isinstance(actor_resources, dict)
            or not isinstance(actor_resources.get('_concentration_instance') or {}, dict)):
        return context
    context['attacker_concentration'] = name
    context['spell_name'] = _spell(concentration_metadata(attacker)) if name else None
    if target is None or str(_field(target, 'id') or '') != str(target_id):
        return context
    conditions = {normalize_condition(value) for value in (_field(target, 'conditions') or [])}
    durations = _field(target, 'condition_durations') or {}
    resources = _field(target, 'class_resources') or {}
    if not isinstance(resources, dict) or not isinstance(durations, dict):
        return context
    raw = (_field(target, 'condition_sources') if isinstance(target, dict)
           else resources.get('condition_sources')) or {}
    if not isinstance(raw, dict):
        return context
    sources = _source_map(target)
    for condition, spell in MARKS.items():
        if condition not in conditions or context['spell_name'] != spell:
            continue
        keys = [key for key in raw if normalize_condition(key) == condition]
        rows = [row for key in keys for row in sources.get(key, [])]
        matching = []
        for row in rows:
            if (row.get('source_type') != 'concentration'
                    or str(row.get('caster_id') or '') != str(attacker_id)
                    or row.get('target_id') is not None and row.get('target_id') != str(target_id)
                    or _spell(row) != spell):
                continue
            instance = row.get('condition_instance_id')
            if instance is not None and (not isinstance(instance, str) or not instance.strip()
                    or sum(other.get('condition_instance_id') == instance for other in rows) != 1):
                continue
            if 'condition_clock' in row:
                if not has_clock(row) or type(row['condition_clock']['version']) is not int:
                    continue
                value = row['condition_clock']['duration']
                if _duration_expired(value):
                    continue
                if isinstance(value, dict) and (_spell(value) != spell or not _belongs(value, [row])):
                    continue
            else:
                visible = [value for key, value in durations.items() if normalize_condition(key) == condition]
                if any(_belongs(value, [row]) and _duration_expired(value) for value in visible):
                    continue
            matching.append(row)
        if keys:
            # Never borrow a loose public duration when a ledger is present.
            if len(matching) != 1:
                continue
            owner = matching[0]
            context['marks'][condition]['owned'] = True
            if len(keys) == 1:
                current = durations.get(keys[0])
                try:
                    context['marks'][condition]['projected'] = bool(isinstance(current, dict)
                        and _spell(current) == spell and not _duration_expired(current)
                        and projected_source(rows, current) is owner)
                except (HTTPException, TypeError, ValueError):
                    pass
        else:
            # An old, explicitly owned duration can establish the relation;
            # a bare condition/int timer cannot identify its caster.
            values = [value for key, value in durations.items() if normalize_condition(key) == condition]
            if len(values) != 1 or not isinstance(values[0], dict):
                continue
            value = values[0]
            if (value.get('source_type') not in {None, 'concentration'}
                    or value.get('target_id') is not None and value.get('target_id') != str(target_id)
                    or str(value.get('source_id') or value.get('caster_id') or '') != str(attacker_id)
                    or _spell(value) != spell or _duration_expired(value)):
                continue
            context['marks'][condition] = {'owned': True, 'projected': True}
    return context


async def capture_sustained_damage_context(db, *, attacker, attacker_id, target_id, target_is_enemy, enemies):
    target = (next((enemy for enemy in enemies if str(enemy.get('id')) == str(target_id)), None)
              if target_is_enemy else await db.get(Character, target_id))
    return capture_sustained_damage_context_from_target(attacker=attacker, attacker_id=attacker_id,
        target=target, target_id=target_id)


def read_sustained_damage_context(context, *, attacker_id, target_id):
    fields = {'version', 'attacker_id', 'target_id', 'attacker_concentration', 'spell_name', 'marks'}
    if (not isinstance(context, dict) or set(context) != fields
            or type(context['version']) is not int or context['version'] != 1
            or not attacker_id or not target_id
            or context['attacker_id'] != str(attacker_id) or context['target_id'] != str(target_id)
            or any(value is not None and not isinstance(value, str)
                   for value in (context['attacker_concentration'], context['spell_name']))
            or not isinstance(context['marks'], dict) or set(context['marks']) != set(MARKS)):
        return None
    for condition, value in context['marks'].items():
        if (not isinstance(value, dict) or set(value) != {'owned', 'projected'}
                or any(type(flag) is not bool for flag in value.values())
                or value['projected'] and not value['owned']
                or value['owned'] and context['spell_name'] != MARKS[condition]):
            return None
    return deepcopy(context)


def context_allows_mark(context, *, attacker_id, target_id, spell_name):
    context = read_sustained_damage_context(context, attacker_id=attacker_id, target_id=target_id)
    condition = next((key for key, name in MARKS.items() if name == spell_name), None)
    # Project ruling: different casters may each use their own mark on the same
    # target. A newer caster's visible projection does not suppress ownership.
    return bool(context and condition and context['marks'][condition]['owned'])
