"""Separate Absorb Elements' resistance clock from its next-own-turn hit clock."""
from copy import deepcopy
from uuid import uuid4

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    clear_concentration_sources_from_target, track_concentration_condition,
)
from services.combat_damage_service import normalize_damage_type

KEY = 'absorb_elements'
SOURCE = 'absorb_elements'


def _token(combat):
    if combat is None or not getattr(combat, 'turn_order', None):
        return None
    from services.combat_death_save_service import turn_token
    return turn_token(combat)


def _instances(character):
    stored = (getattr(character, 'class_resources', None) or {}).get(KEY)
    if not isinstance(stored, dict):
        return []
    prior = stored.get('prior_casts')
    return [dict(value) for value in [*(prior if isinstance(prior, list) else []),
        {k: v for k, v in stored.items() if k != 'prior_casts'}] if isinstance(value, dict)]


def _save(character, instances):
    resources = dict(getattr(character, 'class_resources', None) or {})
    if instances:
        resources[KEY] = deepcopy(instances[-1])
        if len(instances) > 1:
            resources[KEY]['prior_casts'] = deepcopy(instances[:-1])
    else:
        resources.pop(KEY, None)
    character.class_resources = resources
    for field in ('class_resources', 'conditions', 'condition_durations'):
        try:
            flag_modified(character, field)
        except (AttributeError, KeyError):
            pass


def _clear_resistance(character, instance):
    if not instance.get('cast_id'):
        return  # Untimed legacy records cannot establish ownership of a condition.
    clear_concentration_sources_from_target(character, caster_id=str(character.id),
        spell_name=instance['cast_id'], source_type=SOURCE)


def apply_absorb_elements_state(character, damage_type, slot_level, *, combat):
    token = _token(combat)
    if token is None or not getattr(combat, 'id', None):
        raise ValueError('Absorb Elements requires an active combat turn')
    normalized_type = normalize_damage_type(damage_type)
    level = max(1, int(slot_level or 1))
    # Keep an earlier cast's eligible rider when a reaction on this own turn
    # creates a new rider for the following turn. Never add the two dice pools.
    instances = []
    for old in _instances(character):
        if old.get('combat_id') == str(combat.id) and old.get('cast_id'):
            instances.append(old)
        else:
            _clear_resistance(character, old)
    instance = {'damage_type': normalized_type, 'damage_dice': f'{level}d6',
        'slot_level': level, 'combat_id': str(combat.id), 'cast_id': str(uuid4()),
        'cast_turn_token': token, 'eligible_turn_token': None}
    condition = f'{normalized_type}_resistance'
    conditions = list(getattr(character, 'conditions', None) or [])
    track_concentration_condition(character, condition, caster_id=str(character.id),
        spell_name=instance['cast_id'], source_type=SOURCE,
        condition_preexisting=condition in conditions)
    if condition not in conditions:
        conditions.append(condition)
    character.conditions = conditions
    _save(character, [*instances, instance])
    return {'damage_type': normalized_type, 'damage_dice': f'{level}d6',
        'slot_level': level, 'resistance_condition': condition}


def advance_absorb_elements(character, combat=None, *, phase):
    instances = _instances(character)
    if not instances:
        return
    token = _token(combat)
    kept = []
    for instance in instances:
        valid = instance.get('cast_id') and combat is not None and instance.get('combat_id') == str(combat.id)
        eligible = instance.get('eligible_turn_token')
        if phase == 'clear' or not valid:
            _clear_resistance(character, instance)
            continue
        if phase == 'start' and instance.get('cast_turn_token') != token:
            _clear_resistance(character, instance)
            if eligible and eligible != token:
                continue
            instance['eligible_turn_token'] = token
        elif phase == 'end' and eligible == token:
            _clear_resistance(character, instance)
            continue
        kept.append(instance)
    _save(character, kept)


def eligible_absorb_rider(character, combat):
    token = _token(combat)
    if token is None or str(combat.turn_order[combat.current_turn_index or 0]['character_id']) != str(getattr(character, 'id', None)):
        return None
    eligible = [value for value in _instances(character)
        if value.get('cast_id') and value.get('combat_id') == str(combat.id)
        and value.get('eligible_turn_token') == token]
    # Same-spell riders do not stack; ties use the most recent cast.
    return max(enumerate(eligible), key=lambda item: (item[1]['slot_level'], item[0]))[1] if eligible else None


def consume_absorb_rider(character, expected):
    """Only consume the saved hit's eligible window, preserving a newer cast.

    A Shield-cancelled hit never calls this. Deferred damage keeps the exact
    cast identity rather than consuming whatever resource happens to be latest.
    """
    instances = _instances(character)
    if not expected or expected not in instances:
        return
    token = expected.get('eligible_turn_token')
    if not token:
        return
    _save(character, [value for value in instances if value.get('eligible_turn_token') != token
        or value.get('combat_id') != expected.get('combat_id')])


async def clear_combat_absorb_elements(db, session):
    from services.character_roster import CharacterRoster
    for character in await CharacterRoster(db, session).party():
        advance_absorb_elements(character, phase='clear')
