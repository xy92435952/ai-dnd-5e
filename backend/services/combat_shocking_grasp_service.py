"""2014 Shocking Grasp's instantaneous hit consequence and target-start clock.

The confirmed-hit caller owns the saved attack, transaction and receipt. This
clock never consumes a reaction; it prevents any new reaction until expiry.
"""
from copy import deepcopy

from sqlalchemy.orm.attributes import flag_modified

from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, _conditions, _durations, _set_conditions,
    _set_durations, track_concentration_condition, clear_concentration_sources_from_target,
)
from services.spell_effect_identity_service import same_effect_spell

CONDITION = 'shocking_grasp'
SPELL = {'spell_name': 'Shocking Grasp'}


def wearing_metal_armor(target):
    """Use worn armor identity or explicit saved material, never AC or shields.

    Basic Rules 2014 Equipment describes these metal suits (Ring Mail's rings
    use the standard metal-ring reading). SAC 2.7 p4 treats studded leather as
    nonmetal armor and explicitly allows nonmetal versions of normally metal
    armor: an item's supplied material therefore overrides its standard name.
    """
    from services.combat_core_spell_service import field
    from services.dnd_data import ARMOR
    from services.wild_shape_service import active_form
    if active_form(target):
        return False  # Supported forms merge the saved equipment, as the AC executor does.
    names = {'Chain Shirt', 'Scale Mail', 'Breastplate', 'Half Plate',
             'Ring Mail', 'Chain Mail', 'Splint', 'Plate'}
    aliases = {alias.casefold() for name in names for alias in (name, ARMOR[name]['zh'])}
    metal = {'metal', 'iron', 'steel', 'mithral', 'mithril', 'adamantine',
             '金属', '铁', '钢', '秘银', '精金'}
    equipment = field(target, 'equipment', {}) or {}
    if not isinstance(equipment, dict):
        return False
    armor = equipment.get('armor') or []
    for item in armor if isinstance(armor, list) else [armor]:
        if not item or isinstance(item, dict) and item.get('equipped') is False:
            continue
        if isinstance(item, dict) and item.get('material') is not None:
            if str(item['material']).strip().casefold() in metal:
                return True
            continue  # Unknown or explicitly nonmetal never inherits a guess.
        name = str(item.get('name', '') if isinstance(item, dict) else item).strip().casefold()
        if name in aliases:
            return True
    return False


def instantaneous_consequence(row):
    return row.get('spell_duration') == 'instantaneous' and same_effect_spell(row, SPELL)


def sources(target):
    return [row for row in _source_map(target).get(CONDITION, [])
        if row.get('source_type') == 'spell' and row.get('clock') == 'caster_turn'
        and row.get('condition_instance_id') and row.get('caster_id')
        and instantaneous_consequence(row)
        and isinstance(row.get('shocking_grasp_clock'), dict)
        and type(row['shocking_grasp_clock'].get('version')) is int
        and row['shocking_grasp_clock']['version'] == 1
        and row['shocking_grasp_clock'].get('mode') in {'combat', 'world'}
        and row['shocking_grasp_clock'].get('combat_id')
        and row['shocking_grasp_clock'].get('target_id')
        and row['shocking_grasp_clock'].get('applied_turn_token')]


def reactions_blocked(target):
    return CONDITION in _conditions(target) and bool(sources(target))


def project_shocking_grasp(target):
    records = sources(target)
    if not records:
        return  # Exact-source cleanup preserves an unowned legacy baseline.
    source_map = _source_map(target)
    known = {row['condition_instance_id'] for row in records}
    for row in source_map[CONDITION]:
        if row.get('condition_instance_id') in known:
            row['condition_projection'] = row['condition_instance_id'] == records[-1]['condition_instance_id']
    _set_source_map(target, source_map)
    _set_conditions(target, list(dict.fromkeys([*_conditions(target), CONDITION])))
    # caster_turn is the generic clock's exclusion sentinel, not this deadline.
    duration = {'spell_name': 'Shocking Grasp', 'clock': 'caster_turn',
                'expires_on': 'target_turn_start', 'prevents_reactions': True}
    if _world_deadline(records[-1]) is not None:
        duration.update(expires_on='world_time', remaining_seconds=6)
    _set_durations(target, {**_durations(target), CONDITION: duration})


async def apply_shocking_grasp_hit(db, *, session, combat, target_id, enemies,
                                  caster_id, spell_name, spell, hit_instance_id=None):
    from services.spell_effect_identity_service import effect_identity_fields
    identity = {'spell_name': spell_name, **effect_identity_fields(spell_name, spell=spell)}
    if not same_effect_spell(identity, SPELL):
        return None
    if combat is None or not caster_id:
        raise ValueError('Shocking Grasp requires an identified attack turn')
    from services.combat_core_spell_service import resolve_target
    from services.combat_death_save_service import turn_token
    target = await resolve_target(db, enemies, target_id)
    if target is None:
        return None
    if hit_instance_id is not None:
        if not isinstance(hit_instance_id, str) or not hit_instance_id:
            raise ValueError('Shocking Grasp hit identity must be a saved nonempty token')
        if any(str(row['caster_id']) == str(caster_id)
                and row['shocking_grasp_clock']['combat_id'] == str(combat.id)
                and row['shocking_grasp_clock']['target_id'] == str(target_id)
                and row['shocking_grasp_clock'].get('hit_instance_id') == hit_instance_id
                for row in sources(target)):
            return {'conditions': _conditions(target), 'condition_durations': _durations(target)}
    durations = _durations(target)
    track_concentration_condition(target, CONDITION, caster_id=str(caster_id),
        spell_name=spell_name, spell_identity=identity.get('spell_identity'),
        spell_level=0, source_type='spell', condition_preexisting=CONDITION in _conditions(target),
        had_previous_duration=CONDITION in durations, previous_duration=durations.get(CONDITION))
    source_map = _source_map(target)
    source_map[CONDITION][-1].update(clock='caster_turn', spell_duration='instantaneous',
        shocking_grasp_clock={'version': 1, 'mode': 'combat', 'combat_id': str(combat.id),
            'target_id': str(target_id), 'applied_turn_token': turn_token(combat)})
    if hit_instance_id is not None:
        source_map[CONDITION][-1]['shocking_grasp_clock']['hit_instance_id'] = hit_instance_id
    _set_source_map(target, source_map)
    project_shocking_grasp(target)
    return {'conditions': _conditions(target), 'condition_durations': _durations(target)}


def needed_shocking_grasp_entities(actors):
    return {row['shocking_grasp_clock']['target_id'] for target in actors for row in sources(target)}


def _clear(target, row):
    return clear_concentration_sources_from_target(target, caster_id=row['caster_id'],
        spell_name=row['spell_name'], source_type='spell',
        spell_identity=row.get('spell_identity'), condition_instance_id=row['condition_instance_id'])


def _world_deadline(row):
    clock = row['shocking_grasp_clock']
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


async def advance_shocking_grasp_target_start(db, session, combat, *, target_id):
    if combat is None or target_id is None:
        return []
    from services.combat_death_save_service import turn_token
    from services.combat_core_spell_service import field
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        if str(field(target, 'id')) != str(target_id):
            continue
        expired = [row for row in sources(target)
            if row['shocking_grasp_clock']['mode'] == 'combat'
            and row['shocking_grasp_clock']['combat_id'] == str(combat.id)
            and row['shocking_grasp_clock']['target_id'] == str(target_id)
            and row['shocking_grasp_clock']['applied_turn_token'] != turn_token(combat)]
        for row in expired:
            _clear(target, row)
        if expired:
            project_shocking_grasp(target)
            changed.append({'target_id': str(target_id), 'conditions': _conditions(target),
                            'condition_durations': _durations(target)})
    if changed:
        await _save_changed(db, session, enemies)
    return changed


async def handoff_shocking_grasp_sources(db, session, combat, *, final_elapsed_rounds):
    """143 explicit user policy: zero elapsed retains, one interval expires."""
    if type(final_elapsed_rounds) is not int or final_elapsed_rounds not in (0, 1):
        raise ValueError('Shocking Grasp handoff requires the actual final zero/one interval')
    if combat is None:
        return []
    from services.long_casting_clock_service import world_tick
    from services.combat_core_spell_service import field
    now = world_tick(session)
    actors, enemies = await _actors(db, session)
    changed = []
    for target in actors:
        matching = {row['condition_instance_id'] for row in sources(target)
            if row['shocking_grasp_clock']['mode'] == 'combat'
            and row['shocking_grasp_clock']['combat_id'] == str(combat.id)}
        if not matching:
            continue
        source_map = _source_map(target)
        for row in source_map[CONDITION]:
            if row.get('condition_instance_id') in matching:
                row['shocking_grasp_clock'].update(mode='world', world_handoff_tick=now,
                    world_expires_at_tick=now + 1 - final_elapsed_rounds)
        _set_source_map(target, source_map)
        project_shocking_grasp(target)
        changed.append({'target_id': str(field(target, 'id')), 'world_timed_conditions': [CONDITION]})
    if changed:
        await _save_changed(db, session, enemies)
    return [*changed, *await advance_world_shocking_grasp(db, session, combat=combat)]


async def advance_world_shocking_grasp(db, session, *, combat=None):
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
            project_shocking_grasp(target)
            changed.append({'target_id': str(field(target, 'id')), 'conditions': _conditions(target),
                            'condition_durations': _durations(target)})
    if changed:
        await _save_changed(db, session, enemies)
    return changed
