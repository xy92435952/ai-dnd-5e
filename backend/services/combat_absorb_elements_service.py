"""Separate Absorb Elements' resistance clock from its next-own-turn hit clock."""
from copy import deepcopy
from uuid import uuid4

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    clear_concentration_sources_from_target, track_concentration_condition,
)
from services.combat_core_spell_service import field, put
from services.combat_damage_service import normalize_damage_type

KEY = 'absorb_elements'
SOURCE = 'absorb_elements'


def _token(combat):
    if combat is None or not getattr(combat, 'turn_order', None):
        return None
    from services.combat_death_save_service import turn_token
    return turn_token(combat)


def _instances(character):
    stored = (field(character, 'class_resources') or {}).get(KEY)
    if not isinstance(stored, dict):
        return []
    prior = stored.get('prior_casts')
    return [dict(value) for value in [*(prior if isinstance(prior, list) else []),
        {k: v for k, v in stored.items() if k != 'prior_casts'}] if isinstance(value, dict)]


def _save(character, instances):
    resources = dict(field(character, 'class_resources') or {})
    if instances:
        resources[KEY] = deepcopy(instances[-1])
        if len(instances) > 1:
            resources[KEY]['prior_casts'] = deepcopy(instances[:-1])
    else:
        resources.pop(KEY, None)
    put(character, 'class_resources', resources)
    if isinstance(character, dict):
        return
    for key in ('class_resources', 'conditions', 'condition_durations'):
        try:
            flag_modified(character, key)
        except (AttributeError, KeyError):
            pass


def _clear_resistance(character, instance):
    if not instance.get('cast_id'):
        return  # Untimed legacy records cannot establish ownership of a condition.
    clear_concentration_sources_from_target(character, caster_id=str(field(character, 'id')),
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
    conditions = list(field(character, 'conditions') or [])
    track_concentration_condition(character, condition, caster_id=str(field(character, 'id')),
        spell_name=instance['cast_id'], source_type=SOURCE,
        condition_preexisting=condition in conditions)
    if condition not in conditions:
        conditions.append(condition)
    put(character, 'conditions', conditions)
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
    if token is None or str(combat.turn_order[combat.current_turn_index or 0]['character_id']) != str(field(character, 'id')):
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


def advance_enemy_absorb_elements(session, combat, enemy_id, *, phase):
    """Advance the saved enemy's real turn, sharing the rider and source clocks."""
    from services.combat_reaction_spell_timing_service import is_own_turn
    from services.enemy_shield_service import _saved_enemy

    if not is_own_turn(combat, enemy_id):
        return
    enemy = _saved_enemy(session, combat, str(enemy_id))
    if enemy is not None and _instances(enemy):
        before = deepcopy(enemy)
        advance_absorb_elements(enemy, combat, phase=phase)
        if enemy != before:
            _mark_enemy_absorb_changed(session)


def consume_enemy_absorb_rider(session, combat, enemy, expected):
    """Commit the exact rolled enemy rider only while its own turn is live."""
    if expected and eligible_absorb_rider(enemy, combat) == expected:
        consume_absorb_rider(enemy, expected)
        _mark_enemy_absorb_changed(session)


def _mark_enemy_absorb_changed(session):
    from services.state_revision_service import mark_session_revision_changed

    flag_modified(session, 'game_state')
    mark_session_revision_changed(session)


async def clear_combat_absorb_elements(db, session):
    from services.character_roster import CharacterRoster
    for character in await CharacterRoster(db, session).party():
        advance_absorb_elements(character, phase='clear')
    restored = [enemy for enemy in (session.game_state or {}).get('enemies') or [] if _instances(enemy)]
    for enemy in restored:
        advance_absorb_elements(enemy, phase='clear')
    if restored:
        _mark_enemy_absorb_changed(session)

# World casts retain an absolute deadline until a real own turn takes ownership.
WORLD_ORIGIN = '_world_absorb_origin'


def _live_world_instance(instance, session):
    from services.long_casting_clock_service import world_tick
    origin = instance.get(WORLD_ORIGIN)
    return (isinstance(origin, dict) and origin.get('session_id') == str(session.id)
        and instance.get('cast_id') and instance.get('combat_id') is None
        and type(origin.get('cast_tick')) is int and type(origin.get('expires_tick')) is int
        and origin['expires_tick'] == origin['cast_tick'] + 1
        and origin['cast_tick'] <= world_tick(session) < origin['expires_tick'])


def advance_world_absorb_character(character, session):
    instances = _instances(character)
    if not instances:
        return
    kept=[]
    for row in instances:
        if row.get(WORLD_ORIGIN) and row.get('combat_id') is None and not _live_world_instance(row,session):
            _clear_resistance(character,row)
        else:
            kept.append(row)
    _save(character,kept)


async def advance_world_absorb_elements(db, session):
    from services.character_roster import CharacterRoster
    for character in await CharacterRoster(db,session).party():
        advance_world_absorb_character(character,session)


def apply_world_absorb_elements_state(character, damage_type, slot_level, *, session):
    from services.long_casting_clock_service import world_tick
    if session.combat_active:
        raise ValueError('World Absorb Elements requires exploration')
    advance_world_absorb_character(character,session)
    kind=normalize_damage_type(damage_type)
    if kind not in {'acid','cold','fire','lightning','thunder'} or type(slot_level) is not int or not 1<=slot_level<=9:
        raise ValueError('Invalid Absorb Elements type or slot')
    tick=world_tick(session)
    instance={'damage_type':kind,'damage_dice':f'{slot_level}d6','slot_level':slot_level,
        'cast_id':str(uuid4()),'combat_id':None,'cast_turn_token':None,'eligible_turn_token':None,
        WORLD_ORIGIN:{'session_id':str(session.id),'cast_tick':tick,'expires_tick':tick+1}}
    condition=f'{kind}_resistance'
    conditions=list(character.conditions or [])
    track_concentration_condition(character,condition,caster_id=str(character.id),
        spell_name=instance['cast_id'],source_type=SOURCE,condition_preexisting=condition in conditions)
    if condition not in conditions: conditions.append(condition)
    character.conditions=conditions
    _save(character,[*_instances(character),instance])
    return {'damage_type':kind,'damage_dice':f'{slot_level}d6','slot_level':slot_level,
        'resistance_condition':condition,'expires_on':'world_time','remaining_seconds':6}


def prepare_absorb_elements_combat(character, session):
    """Clear prior battle records, preserving only live, identified world casts."""
    instances = _instances(character)
    if not instances:
        return
    kept=[]
    for row in instances:
        if _live_world_instance(row,session): kept.append(row)
        else: _clear_resistance(character,row)
    _save(character,kept)


def bind_world_absorb_elements(character, session, combat):
    """Bind before the first real turn-start hook; never reset a world deadline."""
    instances = _instances(character)
    if not instances:
        return
    if not getattr(combat,'id',None):
        raise ValueError('World Absorb entry requires the real combat identity')
    participant = str(character.id) in {str(row['character_id']) for row in combat.turn_order or []}
    kept=[]
    for row in instances:
        if _live_world_instance(row,session):
            if participant:
                row['combat_id']=str(combat.id)
                row['cast_turn_token']='world:'+str(row[WORLD_ORIGIN]['cast_tick'])
            kept.append(row)
        elif row.get('combat_id')==str(combat.id):
            kept.append(row)
        else:
            _clear_resistance(character,row)
    _save(character,kept)
