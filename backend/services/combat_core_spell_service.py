"""2014 low-level spell mechanics shared by human and AI casters.

Positions use the game's five-foot square grid. Spell area membership is
computed on the server, including allies, rather than trusted from the client.
"""
from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from services.combat_grid_service import chebyshev_distance
from services.combat_spell_cover_service import parse_grid_position
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind, WALL_TERRAIN, TOTAL_COVER_TERRAIN

CORE_NAMES = {
    'stoneskin': 'stoneskin', '石皮': 'stoneskin', '石皮术': 'stoneskin',
    'banishment': 'banishment', '驱逐术': 'banishment', '放逐术': 'banishment',
    'dispel magic': 'dispel', '消除魔法': 'dispel', '驱散魔法': 'dispel',
    'mage armor': 'mage_armor', '魔法护甲': 'mage_armor', '法师护甲': 'mage_armor',
    'sleep': 'sleep', '睡眠': 'sleep', '睡眠术': 'sleep',
    'misty step': 'teleport', '冥界步伐': 'teleport', '迷踪步': 'teleport',
    'spare the dying': 'stabilize', '救死扶伤': 'stabilize',
}


def core_spell_kind(name, spell=None):
    return CORE_NAMES.get(str((spell or {}).get('name_en') or name).strip().casefold())


def is_sleep(spell):
    return (isinstance(spell, dict) and core_spell_kind(spell.get('name'), spell) == 'sleep'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def field(entity, key, default=None):
    return entity.get(key, default) if isinstance(entity, dict) else getattr(entity, key, default)


def put(entity, key, value):
    if isinstance(entity, dict):
        entity[key] = value
    else:
        setattr(entity, key, value)


async def resolve_target(db, enemies, target_id):
    return next((e for e in enemies if str(e.get('id')) == str(target_id)), None) or await db.get(Character, target_id)


def valid_point(value):
    point = parse_grid_position(value)
    if not point or not (0 <= point['x'] < 20 and 0 <= point['y'] < 12):
        raise HTTPException(400, '请选择战场内的有效落点。')
    return point


def sight_blocked(grid, origin, point):
    # Half cover does not prevent sight; solid/opaque tiles do.
    opaque = {'wall', 'blocking', 'blocker', 'opaque', 'total_cover'}
    for cell in build_movement_path_cells(origin, point):
        value = (grid or {}).get(cell['cell'])
        if terrain_kind(value) in opaque or isinstance(value, dict) and value.get('blocks_sight'):
            return True
    return False


def validate_teleport(*, caster, caster_id, positions, grid, destination):
    point = valid_point(destination)
    origin = positions.get(str(caster_id))
    if not origin or chebyshev_distance(origin, point) > 6:
        raise HTTPException(400, '瞬移落点必须在自身 30 尺内。')
    if any(parse_grid_position(pos) == point for pos in positions.values()):
        raise HTTPException(400, '瞬移落点已被占据，请选择空格。')
    if 'blinded' in (field(caster, 'conditions', []) or []) or sight_blocked(grid, origin, point):
        raise HTTPException(400, '施法者必须能够看见瞬移落点。')
    if terrain_kind((grid or {}).get(f"{point['x']}_{point['y']}")) in WALL_TERRAIN | TOTAL_COVER_TERRAIN:
        raise HTTPException(400, '不能瞬移进入实体障碍。')
    return point


def is_cure_wounds(spell):
    return spell.get('name_en') == 'Cure Wounds' and spell.get('rules_version', '5e_2014') == '5e_2014'


async def validate_core_spell(db, *, name, spell, caster, caster_id, positions, grid,
                              enemies, target_ids, aoe_center=None, destination=None, session=None, spell_level=None,
                              check_casting=True, omit_verbal_somatic=False):
    from services.combat_temporary_hp_service import is_armor_of_agathys
    if is_armor_of_agathys(name, spell):
        if target_ids and target_ids != [str(caster_id)]:
            raise HTTPException(400, '寒冰护甲只能以施法者自身为目标。')
        return [str(caster_id)]
    if is_cure_wounds(spell):
        from services.combat_grid_service import distance_with_elevation
        from services.combat_spell_target_service import (
            parse_spell_range_tiles, validate_creature_spell_targets, validate_ordinary_healing_targets,
        )
        from services.metamagic_service import TWINNED_CURE_WOUNDS

        twinned = bool(spell.get(TWINNED_CURE_WOUNDS))
        if twinned and len(target_ids or ()) != 2:
            raise HTTPException(400, '孪生治愈创伤需要两个不同的生物目标。')
        radius = parse_spell_range_tiles(spell.get('range')) or 1
        ids = await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=target_ids, enemies=enemies, positions=positions, grid=grid, spell_range=radius,
            max_targets=2 if twinned else 1)
        origin = positions[str(caster_id)]
        for target in ids:
            point = positions[str(target)]
            if distance_with_elevation(chebyshev_distance(origin, point), origin, point) > radius:
                reason = '治愈创伤需要实际触及目标（5 尺内）。' if radius == 1 else f'目标超出治愈创伤的射程（{radius * 5} 尺）。'
                raise HTTPException(400, reason)
        await validate_ordinary_healing_targets(db, ids, enemies, session=session)
        return ids
    kind = core_spell_kind(name, spell)
    if check_casting and kind and not omit_verbal_somatic:
        from services.spell_component_service import validate_verbal_component
        validate_verbal_component(caster, spell, unknown_requires_verbal=True)
    if kind == 'banishment':
        from services.combat_banishment_cast_service import validate_banishment_targets
        return await validate_banishment_targets(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=target_ids, spell_level=spell_level, enemies=enemies, positions=positions, grid=grid)
    if kind == 'dispel':
        from services.dispel_magic_service import validate_dispel_target
        return await validate_dispel_target(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=target_ids, enemies=enemies, positions=positions, grid=grid)
    if kind == 'stoneskin':
        from services.stoneskin_service import validate_stoneskin
        return await validate_stoneskin(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=target_ids, positions=positions, grid=grid, enemies=enemies)
    if kind == 'mage_armor':
        from services.mage_armor_service import validate_mage_armor
        return await validate_mage_armor(db, session=session, caster=caster, caster_id=caster_id,
            target_ids=target_ids, positions=positions, grid=grid)
    if kind == 'teleport':
        validate_teleport(caster=caster, caster_id=caster_id, positions=positions, grid=grid, destination=destination)
        return [str(caster_id)]
    if kind == 'sleep':
        from services.combat_area_target_service import spell_sphere_center, sphere_affects
        from services.combat_banishment_service import is_banished
        from services.session_access_service import assert_character_in_session
        from services.weapon_bond_service import plane_of

        center = spell_sphere_center(positions.get(str(caster_id)), aoe_center, grid, '睡眠术')
        plane = plane_of(caster, session)
        ids = []
        for target_id, position in positions.items():
            if not sphere_affects(center, position, grid, 20):
                continue
            target = await resolve_target(db, enemies, target_id)
            if (target is None or is_banished(target) or field(target, 'present', True) is False
                    or plane_of(target, session) != plane):
                continue
            if session is not None and isinstance(target, Character):
                await assert_character_in_session(target, session, db)
            ids.append(str(target_id))
        return ids
    if kind == 'stabilize':
        from services.dnd_rules import can_receive_ordinary_healing
        if len(target_ids) != 1:
            raise HTTPException(400, '救死扶伤需要选择一名濒死目标。')
        target = await resolve_target(db, enemies, target_ids[0])
        if (target is None or int(field(target, 'hp_current', 1)) != 0
                or not can_receive_ordinary_healing(target)
                or 'dead' in (field(target, 'conditions', []) or [])):
            raise HTTPException(400, '救死扶伤仅能稳定仍活着的 0 HP 生物；对亡灵和构装体无效。')
        if chebyshev_distance(positions.get(str(caster_id)), positions.get(str(target_ids[0]))) > 1:
            raise HTTPException(400, '救死扶伤需要触及目标（5 尺内）。')
    return target_ids


def sleep_immunity(entity):
    from services.combat_condition_immunity_service import is_condition_immune
    from services.dnd_character_rules import _character_creature_type
    creature_type = _character_creature_type(entity).casefold()
    race = str(field(entity, 'race', '')).casefold()
    derived = field(entity, 'derived', {}) or {}
    if any(t in creature_type for t in ('undead', '亡灵', '不死')):
        return 'undead'
    if is_condition_immune(entity, 'charmed') or is_condition_immune(entity, 'unconscious'):
        return 'condition_immunity'
    if ('elf' in race or '精灵' in race or derived.get('magic_sleep_immune')
            or (field(entity, 'class_resources', {}) or {}).get('magic_sleep_immune')):
        return 'magic_sleep_immunity'
    return None


def clear_sleep_clock_bookmark(entity):
    from services.condition_period_service import KEY, remember_period
    if (field(entity, 'class_resources', {}) or {}).get(KEY, {}).get('unconscious'):
        remember_period(entity, 'unconscious', None, None)


def wake_magical_sleep(entity, damage=1):
    """Remove only our sleep source, preserving independent unconsciousness."""
    durations = dict(field(entity, 'condition_durations', {}) or {})
    if damage <= 0 or not durations.get('magical_sleep'):
        return False
    from services.combat_concentration_effect_service import _source_map, _set_source_map

    sources = _source_map(entity)
    other_sources = sources.get('unconscious', [])
    alive = int(field(entity, 'hp_current', 0) or 0) > 0
    durations.pop('magical_sleep', None)
    if other_sources:
        # Another clock can restore the original numeric Sleep timer when it ends.
        for source in other_sources:
            if (not source.get('previous_condition_instance_id') and source.get('had_previous_duration')
                    and type(source.get('previous_duration')) is int):
                source.update(had_previous_duration=False, previous_duration=None, previous_clock_period=None)
                if alive:
                    source['added_condition'] = True
        _set_source_map(entity, sources)
    else:
        durations.pop('unconscious', None)
        clear_sleep_clock_bookmark(entity)
    put(entity, 'condition_durations', durations)
    if not other_sources and alive:
        from services.dnd_rules import normalize_condition
        put(entity, 'conditions', [c for c in field(entity, 'conditions', []) or []
            if normalize_condition(c) != 'unconscious'])
    return True


def _teleport_grapple_in_reach(source, target, *, include_altitude):
    return (chebyshev_distance(source, target) <= 1
        and (not include_altitude or abs(source.get('z', 0) - target.get('z', 0)) <= 5))


async def apply_combat_teleport(db, *, caster_id, point, enemies, session, combat, include_altitude=False):
    """Place the already validated destination and update affected grapple sources."""
    from services.combat_spell_application_service import SpellApplicationResult

    caster_id = str(caster_id)
    result = SpellApplicationResult()
    positions = dict(combat.entity_positions or {})
    before = positions[str(caster_id)]
    positions[str(caster_id)] = point
    from services.mending_contact_events_service import forget_displaced_contacts
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    flag_modified(combat, 'entity_positions')
    # Teleporting out of reach ends grapples, without movement/OA costs.
    from services.combat_grapple_rules_service import grapple_sources, with_grapple_sources
    for target_id in positions:
        target = await resolve_target(db, enemies, target_id)
        if target is None:
            continue
        durations = field(target, 'condition_durations', {}) or {}
        sources = grapple_sources(durations)
        remaining = [s for s in sources if _teleport_grapple_in_reach(positions.get(str(s)),
            positions[target_id], include_altitude=include_altitude and (str(s) == caster_id or target_id == caster_id))]
        if remaining != sources:
            put(target, 'condition_durations', with_grapple_sources(durations, remaining))
            if not remaining:
                put(target, 'conditions', [c for c in field(target, 'conditions', []) or [] if c != 'grappled'])
            result.enemies_changed |= isinstance(target, dict)
    result.target_state = {'target_id': caster_id, 'position': point}
    result.dice_detail = {'teleport': {'from': before, 'to': point}, 'mechanical_summary': '瞬移完成；不消耗移动力，不触发借机攻击。'}
    return result


async def apply_core_spell(db, *, kind, caster_id, spell_level, enemies, target_ids,
                           session=None, combat=None, destination=None, roller=None, caster=None, spell_mod=0, spell_save_dc=13, resolved_saves=None,
                           use_bardic_inspiration=False, bardic_inspiration_roll=None, bardic_target_id=None,
                           exploration_sleep_positions=None, exploration_sleep_npcs=None):
    from services.combat_spell_application_service import SpellApplicationResult
    from services.dnd_rules import roll_dice, default_death_saves
    if kind == 'teleport':
        return await apply_combat_teleport(db, caster_id=caster_id, point=valid_point(destination),
            enemies=enemies, session=session, combat=combat)
    result = SpellApplicationResult()
    if kind == 'banishment':
        from services.combat_banishment_cast_service import apply_banishment_cast
        return await apply_banishment_cast(db, session=session, combat=combat, caster_id=caster_id,
            spell_level=spell_level, enemies=enemies, target_ids=target_ids, spell_save_dc=spell_save_dc,
            resolved_saves=resolved_saves, roller=roller, use_bardic_inspiration=use_bardic_inspiration,
            bardic_inspiration_roll=bardic_inspiration_roll, bardic_target_id=bardic_target_id)
    if kind == 'dispel':
        from services.dispel_magic_service import apply_dispel_magic
        return await apply_dispel_magic(db, caster=caster or await resolve_target(db, enemies, caster_id),
            target=await resolve_target(db, enemies, target_ids[0]), spell_level=spell_level,
            spell_mod=spell_mod, roller=roller or roll_dice, session=session, combat=combat, enemies=enemies)
    if kind == 'stoneskin':
        from services.stoneskin_service import apply_stoneskin
        target = await resolve_target(db, enemies, target_ids[0])
        source = caster or await resolve_target(db, enemies, caster_id)
        result.target_state = apply_stoneskin(source, target, spell_level=spell_level)
        result.enemies_changed = isinstance(source, dict) or isinstance(target, dict)
        result.target_new_hp = field(target, 'hp_current')
        result.condition_name = 'stoneskin'
        result.dice_detail = {'mechanical_summary': f"{field(target, 'name')}获得石皮术：非魔法钝击、穿刺、斩击抗性；专注至多1小时，已消耗100金币钻石粉。"}
        return result
    if kind == 'mage_armor':
        from services.mage_armor_service import apply_mage_armor
        target = await resolve_target(db, enemies, target_ids[0])
        result.target_state = apply_mage_armor(target, caster_id, spell_level=spell_level)
        result.target_new_hp = field(target, 'hp_current')
        result.condition_name = 'mage_armor'
        result.dice_detail = {'mechanical_summary': f"{field(target, 'name')}获得魔法护甲，当前 AC {result.target_state['ac']}；持续 8 小时，穿甲时结束。"}
        return result
    if kind == 'stabilize':
        target = await resolve_target(db, enemies, target_ids[0])
        put(target, 'death_saves', default_death_saves(stable=True))
        conditions = list(field(target, 'conditions', []) or [])
        if 'unconscious' not in conditions:
            conditions.append('unconscious')
        put(target, 'conditions', conditions)
        result.target_new_hp = 0
        result.target_state = {'target_id': target_ids[0], 'target_name': field(target, 'name'),
            'hp_current': 0, 'new_hp': 0, 'conditions': conditions,
            'death_saves': field(target, 'death_saves'), 'life_state': 'stable'}
        result.enemies_changed = isinstance(target, dict)
        result.dice_detail = {'stabilized': target_ids[0], 'mechanical_summary': f"{field(target, 'name')}的伤势已稳定，仍为 0 HP 且昏迷。"}
        return result
    if kind != 'sleep':
        return None
    dice = (roller or roll_dice)(f'{5 + 2 * max(0, spell_level - 1)}d8')
    remaining = int(dice['total'])
    offboard = exploration_sleep_npcs or {}
    targets = [offboard.get(tid) or await resolve_target(db, enemies, tid) for tid in dict.fromkeys(target_ids)]
    from services.combat_held_item_service import drop_unconscious_held_items, held_items
    from services.combat_hp_pool_service import allocate_hp_pool
    from services.dnd_rules import get_wild_shape_hp, normalize_conditions
    from services.wild_shape_service import active_form, end_form

    def exclusion(target, hp):
        if hp <= 0 or 'unconscious' in normalize_conditions(field(target, 'conditions', []) or []):
            return 'already_unconscious'
        return sleep_immunity(target)

    affected = []
    for target, reason, remaining in allocate_hp_pool(targets, remaining, exclusion):
        conditions = list(field(target, 'conditions', []) or [])
        normalized = normalize_conditions(conditions)
        applied = reason is None
        if applied:
            conditions.append('unconscious')
            if 'prone' not in normalized:
                conditions.append('prone')
            put(target, 'conditions', conditions)
            if session is not None and not active_form(target) and held_items(target):
                if combat is not None:
                    drop_unconscious_held_items(session=session, combat=combat, entity=target)
                elif exploration_sleep_positions is not None:
                    from services.combat_held_item_service import drop_exploration_unconscious_items
                    drop_exploration_unconscious_items(session, target,
                        exploration_sleep_positions[str(field(target, 'id'))])
            if get_wild_shape_hp(target): end_form(target)
            durations = dict(field(target, 'condition_durations', {}) or {})
            clear_sleep_clock_bookmark(target)
            durations.update({'unconscious': 10, 'magical_sleep': {'source_id': str(caster_id),
                'spell_name': 'Sleep', 'spell_level': spell_level}})
            put(target, 'condition_durations', durations)
            from services.combat_concentration_effect_service import set_concentration_with_cleanup
            if session is not None and field(target, 'concentration'):
                await set_concentration_with_cleanup(db, session, target, None, caster_id=str(field(target, 'id')),
                    **({'enemies': enemies} if exploration_sleep_positions is not None else {}))
            affected.append(str(field(target, 'name', '?')))
        result.aoe_results.append({'target_id': str(field(target, 'id')), 'target_name': field(target, 'name'),
            'hp_current': field(target,'hp_current'), 'new_hp': field(target,'hp_current'), 'wild_shape_hp': get_wild_shape_hp(target), 'class_resources': field(target,'class_resources',{}), 'applied': applied, 'sleep_applied': applied,
            'reason': reason, 'conditions': field(target, 'conditions', []) or [],
            'condition_durations': field(target, 'condition_durations', {}) or {}, 'pool_remaining': remaining})
    result.enemies_changed = True
    result.condition_name = 'unconscious'
    result.dice_detail = {'base_roll': dice, 'sleep_pool': dice['total'], 'pool_remaining': remaining,
        'mechanical_summary': f"睡眠生命池 {dice['total']}，剩余 {remaining}；昏睡：{'、'.join(affected) if affected else '无'}。"}
    return result
