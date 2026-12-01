"""Target-local 2014 Dispel Magic; never infer a cast level from a spell's base level."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.combat_core_spell_service import field, put, resolve_target
from services.spell_effect_identity_service import effect_spell_key, effect_spell_name
from services.combat_concentration_effect_service import (
    _source_map, _set_source_map, clear_concentration_sources_from_target,
)


def canonical_spell(name):
    return effect_spell_name({'spell_name': name})


def _identity(metadata):
    if not isinstance(metadata, dict) or not metadata.get('spell_name'):
        return None
    if metadata.get('source_type') not in {None, 'concentration', 'spell'}:
        return None
    return (str(metadata.get('source_id') or metadata.get('caster_id') or ''),
            effect_spell_key(metadata))


def spell_sources(target, *, session=None, combat=None, disguise_subject=None):
    """Internal groups contain cleanup references, not client-controlled instructions."""
    groups = {}

    def add(name, caster, level, ref, instance='', metadata=None, condition_instance=None):
        metadata = metadata or {'spell_name': name}
        name = effect_spell_name(metadata)
        key = (str(caster or ''), effect_spell_key(metadata), str(instance), str(condition_instance or ''))
        group = groups.setdefault(key, {'spell_name': name, 'source_id': key[0],
            'instance_id': key[2], 'levels': [], 'refs': []})
        group['levels'].append(level if type(level) is int and 0 <= level <= 9 else None)
        group['refs'].append(ref)

    durations = field(target, 'condition_durations', {}) or {}
    conditions = set(field(target, 'conditions', []) or [])
    sources = _source_map(target)
    from services.ray_of_frost_service import instantaneous_consequence as frost_consequence
    from services.combat_shocking_grasp_service import instantaneous_consequence as grasp_consequence
    from services.combat_ray_sickness_service import instantaneous_consequence as sickness_consequence
    from services.combat_caster_end_condition_service import caster_end_clock, public_duration
    from services.condition_source_clock_service import projected_source
    def instantaneous_consequence(row):
        return frost_consequence(row) or grasp_consequence(row) or sickness_consequence(row)
    for condition, records in sources.items():
        if condition not in conditions:
            continue
        for record in records:
            if instantaneous_consequence(record):
                continue
            if record.get('source_type') in {'concentration', 'spell'} and record.get('spell_name'):
                add(record['spell_name'], record.get('caster_id'), record.get('spell_level'),
                    ('source', condition, deepcopy(record)), metadata=record,
                    # Ordinary executors currently track one condition per cast.
                    # Keep recasts separate without exposing their private IDs;
                    # concentration still shares one check across its conditions.
                    condition_instance=record.get('condition_instance_id')
                    if record.get('source_type') == 'spell' else None)
    for condition, value in durations.items():
        if any(instantaneous_consequence(row) for row in sources.get(condition, [])):
            continue
        if condition not in conditions and condition != 'magical_sleep':
            continue
        projected = projected_source(sources.get(condition, []), value)
        if projected and caster_end_clock(projected) and value == public_duration(projected):
            continue  # The public timer omits the private source and level.
        if _identity(value):
            # The source ledger owns this state, including a deliberately unknown legacy level.
            identity = _identity(value)
            if any(_identity(r) == identity and r.get('source_type') in {'concentration', 'spell'}
                   for r in sources.get(condition, [])):
                continue
            add(value['spell_name'], identity[0], value.get('spell_level'), ('duration', condition, None), metadata=value)
    if 'shield_spell' in conditions and not _identity(durations.get('shield_spell')):
        value = durations.get('shield_spell')
        add('Shield', field(target, 'id'), value.get('spell_level') if isinstance(value, dict) else None,
            ('duration', 'shield_spell', None))
    resources = field(target, 'class_resources', {}) or {}
    if resources.get('armor_of_agathys_active') or 'armor_of_agathys' in conditions:
        add('Armor of Agathys', field(target, 'id'), resources.get('armor_of_agathys_spell_level'),
            ('agathys', None, None))
    from services.combat_absorb_elements_service import _instances
    for instance in _instances(target):
        add('Absorb Elements', field(target, 'id'), instance.get('slot_level'),
            ('absorb', None, instance), instance.get('cast_id', 'legacy'))
    if session is not None and (disguise_subject is not None
            or combat is not None and str(combat.session_id) == str(session.id)):
        from services.exploration_disguise_service import subject_disguise_entry
        from services.gameplay_domain import read_gameplay_state
        subject = target if disguise_subject is None else disguise_subject
        owner, disguise = subject_disguise_entry(session, read_gameplay_state(session), subject, combat)
        if disguise:
            add('Disguise Self', field(target, 'id'), disguise.spell_level, ('disguise', None, (owner, disguise.cast_id)))
    for group in groups.values():
        levels = set(group.pop('levels'))
        group['spell_level'] = next(iter(levels)) if len(levels) == 1 else None
    return list(groups.values())


def dispel_path_blocked(grid, origin, point):
    from services.combat_movement_cost_service import build_movement_path_cells
    from services.combat_tactical_service import terrain_kind
    return any(terrain_kind((grid or {}).get(cell['cell'])) in {'wall', 'blocking', 'blocker', 'total_cover'}
        for cell in build_movement_path_cells(origin, point))


async def validate_dispel_target(db, *, session, caster, caster_id, target_ids, enemies, positions, grid):
    from services.combat_grid_service import chebyshev_distance
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of
    if len(target_ids) != 1:
        raise HTTPException(400, '消除魔法需要选择一名战场生物；物体与独立场景魔法暂未接入。')
    target = await resolve_target(db, enemies, target_ids[0])
    if target is None:
        raise HTTPException(400, '请选择当前战场上的角色或怪物。')
    if not isinstance(target, dict) and session is not None:
        await assert_character_in_session(target, session, db)
    origin, point = positions.get(str(caster_id)), positions.get(str(target_ids[0]))
    if not origin or not point or chebyshev_distance(origin, point) > 24:
        raise HTTPException(400, '消除魔法目标必须位于战场上、120 尺以内。')
    # Obscurement alone is not total cover; Dispel Magic does not require sight.
    if dispel_path_blocked(grid, origin, point):
        raise HTTPException(400, '实体障碍阻断了消除魔法的施法路径。')
    if plane_of(caster, session) != plane_of(target, session):
        raise HTTPException(400, '消除魔法目标必须位于同一位面。')
    return [str(target_ids[0])]


def _end_source(target, record):
    """Remove one source without leaving an ended spell in another source's restoration chain."""
    instances = [record.get('condition_instance_id')]
    if instances == [None]:
        # A legacy group must not broadly clear newer, already-bound recasts.
        # Adopt only its unbound records here, inside the successful mutation;
        # spell_sources also serves read-only AI candidate generation.
        from uuid import uuid4
        sources = _source_map(target)
        instances = []
        for records in sources.values():
            for current in records:
                if (current.get('condition_instance_id') is None
                        and current.get('source_type') == record['source_type']
                        and _identity(current) == _identity(record)):
                    current['condition_instance_id'] = str(uuid4())
                    instances.append(current['condition_instance_id'])
        if instances:
            _set_source_map(target, sources)
    for instance in instances:
        clear_concentration_sources_from_target(target, caster_id=record['caster_id'],
            spell_name=record['spell_name'], source_type=record['source_type'],
            spell_identity=record.get('spell_identity'), condition_instance_id=instance)


def end_spell_source(target, group, *, session=None):
    for kind, condition, record in group['refs']:
        if kind == 'source':
            _end_source(target, record)
        elif kind == 'disguise' and session is not None:
            from services.gameplay_domain import read_gameplay_state, write_gameplay_state
            from services.state_revision_service import mark_session_revision_changed
            owner, cast_id = record
            state = read_gameplay_state(session)
            effect = state.adjudication.disguises.get(owner)
            if effect and effect.cast_id == cast_id:
                del state.adjudication.disguises[owner]
                write_gameplay_state(session, state)
                mark_session_revision_changed(session)
        elif kind == 'agathys':
            from services.dnd_character_rules import _clear_armor_of_agathys_state, set_temporary_hp
            resources = dict(field(target, 'class_resources', {}) or {})
            if resources.get('temporary_hp_source') == 'armor_of_agathys':
                set_temporary_hp(target, 0)
            else:
                _clear_armor_of_agathys_state(target, resources)
                put(target, 'class_resources', resources)
        elif kind == 'absorb':
            from services.combat_absorb_elements_service import _instances, _save, _clear_resistance
            _clear_resistance(target, record)
            _save(target, [r for r in _instances(target) if r.get('cast_id') != record.get('cast_id')])
        elif condition == 'magical_sleep':
            from services.combat_core_spell_service import wake_magical_sleep
            wake_magical_sleep(target)
        elif kind == 'duration':
            durations = dict(field(target, 'condition_durations', {}) or {})
            durations.pop(condition, None)
            put(target, 'condition_durations', durations)
            # A separate maneuver/concentration may own the same visible condition.
            if not _source_map(target).get(condition):
                put(target, 'conditions', [c for c in field(target, 'conditions', []) or [] if c != condition])

    if any(ref[1] == 'stoneskin' for ref in group['refs']):
        from services.stoneskin_service import project_stoneskin
        project_stoneskin(target)


def _guidance_source(caster):
    """Resolve one effective source; an unidentified ledger is not legacy free use."""
    from services.dnd_character_rules import normalize_condition
    from services.condition_source_clock_service import projected_source
    from services.combat_condition_duration_service import _duration_expired
    if not any(normalize_condition(value) == 'guided' for value in field(caster, 'conditions', []) or []):
        return None
    sources = _source_map(caster)
    groups = [(condition, rows) for condition, rows in sources.items() if normalize_condition(condition) == 'guided']
    if not groups:
        return sources, None  # Preserve the existing untracked single-use behavior.
    if len(groups) != 1:
        return None
    condition, rows = groups[0]
    duration = (field(caster, 'condition_durations', {}) or {}).get(condition)
    row = projected_source(rows, duration)
    if (row is None or not str(row.get('caster_id') or '').strip()
            or effect_spell_name(row) != 'Guidance' or _duration_expired(duration)):
        return None
    instance = row.get('condition_instance_id')
    if instance is not None:
        if not isinstance(instance, str) or not instance.strip():
            return None
        if sum(other.get('condition_instance_id') == instance for records in sources.values() for other in records) != 1:
            return None
    return sources, row


def _consume_guidance(caster, reference):
    from services.dnd_character_rules import normalize_condition
    sources, row = reference
    if row is None:
        durations = dict(field(caster, 'condition_durations', {}) or {})
        put(caster, 'condition_durations', {key: value for key, value in durations.items()
            if normalize_condition(key) != 'guided'})
        put(caster, 'conditions', [value for value in field(caster, 'conditions', []) or []
            if normalize_condition(value) != 'guided'])
        return
    if row.get('condition_instance_id') is None:
        # Only this uniquely identified old row acquires identity, inside the
        # successful consumption mutation. Never pass None to broad cleanup.
        from uuid import uuid4
        row['condition_instance_id'] = str(uuid4())
        _set_source_map(caster, sources)
    clear_concentration_sources_from_target(caster, caster_id=row['caster_id'],
        spell_name=row['spell_name'], source_type=row['source_type'],
        spell_identity=row.get('spell_identity'), condition_instance_id=row['condition_instance_id'])


def dispel_check(caster, dc, spell_mod, roller, *, use_guidance=True):
    from services.dnd_character_rules import get_ability_check_disadvantage_reasons, get_effective_derived
    derived = get_effective_derived(caster)
    ability = derived.get('spell_ability')
    disadvantage = get_ability_check_disadvantage_reasons(caster)
    rolls = [roller('1d20')['rolls'][0] for _ in range(2 if disadvantage else 1)]
    bonus = 0
    cls, level = str(field(caster, 'char_class', '')), int(field(caster, 'level', 1) or 1)
    prof = int(derived.get('proficiency_bonus', 2))
    if cls == 'Bard' and level >= 2:
        bonus = prof // 2
    if cls == 'Wizard' and level >= 10 and ('abjuration' in str(field(caster, 'subclass', '')).lower()
                                           or '防护' in str(field(caster, 'subclass', ''))):
        bonus = prof
    # Existing Guidance policy: use it on the first eligible check, then consume it.
    guidance = 0
    source = _guidance_source(caster) if use_guidance else None
    if source is not None:
        guidance = int(roller('1d4')['total'])
        _consume_guidance(caster, source)
    total = min(rolls) + spell_mod + bonus + guidance
    return {'ability': ability, 'rolls': rolls, 'd20': min(rolls), 'modifier': spell_mod,
        'feature_bonus': bonus, 'guidance': guidance, 'disadvantage_reasons': disadvantage,
        'dc': dc, 'total': total, 'success': total >= dc}


async def apply_dispel_magic(db, *, caster, target, spell_level, spell_mod, roller, session=None, combat=None,
        enemies=None, disguise_subject=None):
    from services.combat_spell_application_service import SpellApplicationResult
    from services.dnd_rules import get_effective_derived, get_temporary_hp
    outcomes, summaries = [], []
    guidance_available = True
    for group in spell_sources(target, session=session, combat=combat, disguise_subject=disguise_subject):
        level = group['spell_level']
        outcome = {k: v for k, v in group.items() if k != 'refs'}
        label = '持续法术' if any(ref[0] == 'disguise' for ref in group['refs']) else group['spell_name']
        outcome['spell_name'] = label
        if level is None:
            outcome['status'] = 'unknown_level'
            summaries.append(f'{label}：来源环级未知，保留效果')
        else:
            check = None
            if level > spell_level:
                check = dispel_check(caster, 10 + level, spell_mod, roller, use_guidance=guidance_available)
                # A covered source restored by consumption belongs to a later
                # independent check, never another source in this same Dispel.
                guidance_available = False
            outcome['check'] = check
            success = check is None or check['success']
            outcome['status'] = 'ended' if success else 'failed'
            if success:
                end_spell_source(target, group, session=session)
            detail = '自动解除' if check is None else f"检定 {check['total']} / DC {check['dc']}，{'解除' if success else '未解除'}"
            summaries.append(f'{label}（{level}环）：{detail}')
        outcomes.append(outcome)
    if session is not None:
        from services.stoneskin_presence_service import resolve_stoneskin_entity
        from services.stoneskin_service import advance_stoneskin_clock
        enemies = list((session.game_state or {}).get('enemies') or []) if enemies is None else enemies
        for source_id in {o['source_id'] for o in outcomes if o['spell_name'] == 'Stoneskin' and o['status'] == 'ended'}:
            owner = await resolve_stoneskin_entity(db, session, enemies, source_id)
            if owner is not None:
                await advance_stoneskin_clock(db, session, owner, elapsed_rounds=0, enemies=enemies)
    for entity in (target, caster):
        if hasattr(entity, '_sa_instance_state'):
            for key in ('conditions', 'condition_durations', 'class_resources'):
                flag_modified(entity, key)
    result = SpellApplicationResult()
    result.enemies_changed = isinstance(target, dict) or isinstance(caster, dict)
    derived = get_effective_derived(target)
    result.target_new_hp = field(target, 'hp_current')
    result.target_state = {'target_id': str(field(target, 'id')), 'target_name': field(target, 'name'),
        'hp_current': result.target_new_hp, 'new_hp': result.target_new_hp,
        'conditions': field(target, 'conditions', []), 'condition_durations': field(target, 'condition_durations', {}),
        'class_resources': field(target, 'class_resources', {}), 'temporary_hp': get_temporary_hp(target),
        'concentration': field(target, 'concentration'), 'derived': derived, 'ac': derived.get('ac')}
    result.dice_detail = {'dispel_results': outcomes,
        'mechanical_summary': '；'.join(summaries) if summaries else '目标上没有已记录来源的持续法术；动作与法术位已消耗。'}
    return result
