"""2014 Stoneskin execution; admission remains gated until all paths are audited.

Each cast owns one clock on the caster's concentration instance. The target's
duration is a display projection, never a second clock or a restoration stack.
"""
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field, put
from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, track_concentration_condition,
)
from services.concentration_identity_service import INSTANCE_KEY
from services.spell_effect_identity_service import same_effect_spell

SPELL = {'spell_name': 'Stoneskin'}


def _save_resources(entity, resources):
    put(entity, 'class_resources', resources)
    if hasattr(entity, '_sa_instance_state'):
        flag_modified(entity, 'class_resources')


def project_stoneskin(target):
    """Same spell never stacks; each remaining source keeps its own paid clock."""
    records = [r for r in _source_map(target).get('stoneskin', [])
               if r.get('clock') == 'caster_turn' and r.get('duration_rounds', 0) > 0]
    conditions = [c for c in field(target, 'conditions', []) or [] if c != 'stoneskin']
    durations = dict(field(target, 'condition_durations', {}) or {})
    if records:
        record = records[-1]
        conditions.append('stoneskin')
        durations['stoneskin'] = {key: record[key] for key in
            ('spell_name', 'spell_identity', 'spell_level', 'duration_rounds', 'clock')}
        durations['stoneskin']['source_id'] = record['caster_id']
    else:
        durations.pop('stoneskin', None)
    put(target, 'conditions', conditions)
    put(target, 'condition_durations', durations)


async def stoneskin_target(db, *, session, caster, caster_id, target_ids, enemies=None):
    from services.character_roster import CharacterRoster
    if session is None:
        raise HTTPException(400, '石皮术的非队伍生物自愿目标流程尚未接入。')
    ids = list(dict.fromkeys(str(i) for i in (target_ids or [caster_id])))
    if len(ids) != 1:
        raise HTTPException(400, '石皮术需要选择一名自愿目标。')
    enemies = (session.game_state or {}).get('enemies', []) if enemies is None else enemies
    entities = {str(c.id): c for c in await CharacterRoster(db, session).party()}
    entities.update({str(e['id']): e for e in enemies if e.get('id')})
    if str(caster_id) not in entities or str(field(caster, 'id')) != str(caster_id):
        raise HTTPException(400, '石皮术施法者不在当前战役或遭遇中。')
    target = caster if ids[0] == str(caster_id) else entities.get(ids[0])
    if target is None:
        raise HTTPException(400, '请选择当前战役或遭遇内的生物作为石皮术目标。')
    if ('dead' in (field(target, 'conditions', []) or [])
            or int((field(target, 'death_saves', {}) or {}).get('failures', 0)) >= 3
            or isinstance(target, dict) and (target.get('dead') or target.get('hp_current', 0) <= 0)):
        raise HTTPException(400, '石皮术不能施放于已经死亡的目标。')
    return ids, target


async def validate_stoneskin_willingness(db, *, session, caster, caster_id, target_ids, grid, enemies=None):
    ids, target = await stoneskin_target(db, session=session, caster=caster, caster_id=caster_id,
        target_ids=target_ids, enemies=enemies)
    from services.spell_consent_service import require_spell_consent
    await require_spell_consent(db, session, grid, caster, target)
    return ids, target


async def validate_stoneskin(db, *, session, caster, caster_id, target_ids, positions, grid, enemies=None,
                            check_willingness=True):
    from services.combat_grid_service import chebyshev_distance
    from services.dispel_magic_service import dispel_path_blocked
    from services.weapon_bond_service import plane_of
    ids, target = await stoneskin_target(db, session=session, caster=caster,
        caster_id=caster_id, target_ids=target_ids, enemies=enemies)
    if check_willingness:
        from services.spell_consent_service import require_spell_consent
        await require_spell_consent(db, session, grid, caster, target)
    origin, point = positions.get(str(caster_id)), positions.get(ids[0])
    if (not origin or not point or chebyshev_distance(origin, point) > 1
            or abs((origin.get('z') or 0) - (point.get('z') or 0)) > 5
            or dispel_path_blocked(grid, origin, point)):
        raise HTTPException(400, '石皮术需要触及目标（5尺内且没有实体阻隔）。')
    if plane_of(caster, session) != plane_of(target, session):
        raise HTTPException(400, '石皮术目标必须位于同一位面。')
    return ids


def apply_stoneskin(caster, target, *, spell_level):
    resources = dict(field(caster, 'class_resources', {}) or {})
    instance = dict(resources.get(INSTANCE_KEY) or {})
    if (not instance.get('id') or instance.get('spell_name') != field(caster, 'concentration')
            or not same_effect_spell(instance, SPELL)):
        raise HTTPException(409, '石皮术缺少已建立的专注实例。')
    effect_id = uuid4().hex
    instance['timed_effect'] = {'condition': 'stoneskin', 'effect_id': effect_id,
        'target_id': str(field(target, 'id')), 'duration_rounds': 600}
    resources[INSTANCE_KEY] = instance
    _save_resources(caster, resources)
    track_concentration_condition(target, 'stoneskin', caster_id=str(field(caster, 'id')),
        spell_name='Stoneskin', condition_preexisting='stoneskin' in (field(target, 'conditions', []) or []),
        spell_level=spell_level)
    sources = _source_map(target)
    record = next(r for r in sources['stoneskin'] if r['caster_id'] == str(field(caster, 'id')))
    record.update(clock='caster_turn', duration_rounds=600, effect_id=effect_id)
    _set_source_map(target, sources)
    project_stoneskin(target)
    return {'target_id': str(field(target, 'id')), 'target_name': field(target, 'name'),
        'hp_current': field(target, 'hp_current'), 'new_hp': field(target, 'hp_current'),
        'conditions': field(target, 'conditions'), 'condition_durations': field(target, 'condition_durations')}


async def advance_stoneskin_clock(db, session, caster, *, elapsed_rounds=1, enemies=None):
    """Called once per caster turn or elapsed world interval, in its transaction.

    Ready concentration has no timed_effect until release. Replaced casts cannot be
    ended by an old target clock, even when the new spell has the same name.
    """
    resources = dict(field(caster, 'class_resources', {}) or {})
    instance = dict(resources.get(INSTANCE_KEY) or {})
    timer = dict(instance.get('timed_effect') or {})
    if (session is None or timer.get('condition') != 'stoneskin'
            or instance.get('spell_name') != field(caster, 'concentration')
            or not same_effect_spell(instance, SPELL)):
        return []
    # Use the caller's live encounter objects: spell application / dispelling can
    # have changed a copied enemy list before Session.game_state is reassigned.
    enemies = list((session.game_state or {}).get('enemies') or []) if enemies is None else enemies
    from services.stoneskin_presence_service import resolve_stoneskin_entity
    target = caster if str(timer['target_id']) == str(field(caster, 'id')) else await resolve_stoneskin_entity(db, session, enemies, timer['target_id'])
    sources = _source_map(target) if target is not None else {}
    record = next((r for r in sources.get('stoneskin', [])
                   if r.get('effect_id') == timer['effect_id']), None)
    remaining = max(0, timer['duration_rounds'] - max(0, int(elapsed_rounds)))
    from services.dnd_rules import get_incapacitating_reasons
    if record is None or remaining == 0 or get_incapacitating_reasons(caster) or field(caster, 'dead', False):
        from services.combat_concentration_effect_service import set_concentration_with_cleanup
        changes = await set_concentration_with_cleanup(db, session, caster, None, enemies=enemies)
        _persist_clock_enemies(session, enemies, caster, target)
        return changes
    timer['duration_rounds'] = remaining
    instance['timed_effect'] = timer
    resources[INSTANCE_KEY] = instance
    _save_resources(caster, resources)
    record['duration_rounds'] = remaining
    # Caster can also be the target: reload the ledger after updating its clock.
    _set_source_map(target, sources)
    project_stoneskin(target)
    _persist_clock_enemies(session, enemies, caster, target)
    return []


def _persist_clock_enemies(session, enemies, caster, target):
    if not any(isinstance(entity, dict) for entity in (caster, target)):
        return
    session.game_state = {**(session.game_state or {}), 'enemies': enemies}
    flag_modified(session, 'game_state')
    from services.stoneskin_presence_service import save_retained
    save_retained(session)


async def advance_encounter_stoneskin_time(db, session, *, elapsed_rounds):
    """Advance non-party sources once per world interval, not once per member.

    The retained encounter also exists after combat ends. Party clocks are still
    advanced by advance_character_time_in_session; never tick them again here.
    """
    changes = []
    from services.stoneskin_presence_service import retained_entities, reconcile_retained_stoneskin, prune_retained
    await reconcile_retained_stoneskin(db, session)
    enemies = list((session.game_state or {}).get('enemies') or [])
    for enemy in [*enemies, *retained_entities(session, enemies)]:
        changes.extend(await advance_stoneskin_clock(db, session, enemy,
            elapsed_rounds=elapsed_rounds, enemies=enemies))
    await prune_retained(db, session)
    return changes
