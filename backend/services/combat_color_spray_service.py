"""2014 Color Spray: visible cone, current-HP pool and original caster deadline."""
from fastapi import HTTPException

from services.combat_area_target_service import shatter_path_blocked, sphere_board_position
from services.combat_banishment_service import is_banished
from services.combat_burning_hands_target_service import burning_direction, burning_member, direction_from_point
from services.combat_core_spell_service import field, resolve_target
from services.combat_fear_service import can_see_fear_source
from services.combat_hp_pool_service import allocate_hp_pool
from services.dnd_rules import get_life_state, normalize_conditions


NAME = '七彩喷射'
CONDITION = 'blinded'
PLAN = 'color_spray'


def is_color_spray(spell):
    return (isinstance(spell, dict) and spell.get('name_en') == 'Color Spray'
        and spell.get('rules_version', '5e_2014') == '5e_2014')


def validate_color_spray_aim(ready):
    try:
        if type(ready.get('area_include_origin')) is not bool:
            raise HTTPException(400)
        return burning_direction(ready.get('aoe_direction'), name=NAME)
    except HTTPException:
        raise HTTPException(409, '原准备七彩喷射缺少有效的朝向或原点选择。') from None


def require_color_spray_plan(plan, snapshot):
    from services.combat_area_cast_service import require_area_cast
    snapshot = require_area_cast(snapshot)
    direction = plan.get('direction')
    if (not is_color_spray(snapshot['spell']) or plan.get('version') != 9 or plan.get('kind') != PLAN
            or not sphere_board_position(plan.get('center')) or not isinstance(direction, dict)
            or type(plan.get('include_origin')) is not bool or plan.get('objects') or plan.get('inorganic_ids')):
        raise HTTPException(409, '原七彩喷射缺少一致的范围计划，请刷新。')
    try:
        burning_direction(direction, name=NAME)
    except HTTPException:
        raise HTTPException(409, '原七彩喷射的朝向无效，请刷新。') from None


def color_spray_in_cone(origin, direction, point, grid, include_origin, *, bounds=(20, 12)):
    return (sphere_board_position(point, bounds=bounds)
        and burning_member(origin, direction, point, include_origin=include_origin, use_elevation=True)
        and not shatter_path_blocked(grid, origin, point))


def sees_color_spray_flash(actor, point, origin, grid):
    if (not actor or is_banished(actor) or field(actor, 'present', True) is False
            or get_life_state(actor) == 'dead'):
        return False
    conditions = normalize_conditions(field(actor, 'conditions', []))
    derived = field(actor, 'derived', {}) or {}
    senses = field(actor, 'senses', {}) or derived.get('senses') or {}
    cannot_see = (field(actor, 'blind_beyond_blindsight', False) or derived.get('blind_beyond_blindsight')
        or isinstance(senses, dict) and senses.get('blind_beyond_blindsight'))
    if cannot_see or {'unconscious', 'blinded', 'petrified'}.intersection(conditions):
        return False
    from services.combat_condition_immunity_service import is_condition_immune
    return (not is_condition_immune(actor, CONDITION)
        and can_see_fear_source(actor, {}, point, origin, grid, optical_only=True, luminous=True))


def ai_color_spray_options(caster, opponents, allies, positions, grid, spell_level):
    from services.weapon_bond_service import plane_of
    origin = positions.get(str(field(caster, 'id')))
    if not sphere_board_position(origin):
        return
    seen = set()
    plane = plane_of(caster)
    hostile_ids = {str(field(target, 'id')) for target in opponents}
    for target in opponents:
        point = positions.get(str(field(target, 'id')))
        if not sphere_board_position(point) or (point['x'], point['y']) == (origin['x'], origin['y']):
            continue
        direction = direction_from_point(origin, point, name=NAME)
        heading = (direction['x'], direction['y'])
        if heading in seen:
            continue
        seen.add(heading)
        valid = []
        for creature in [*opponents, *allies]:
            position = positions.get(str(field(creature, 'id')))
            if (color_spray_in_cone(origin, direction, position, grid, False) and plane_of(creature) == plane
                    and sees_color_spray_flash(creature, position, origin, grid)):
                valid.append(creature)
        expected = [actor for actor, reason, _ in allocate_hp_pool(valid, 11 * (spell_level + 2),
            lambda _, hp: None if hp > 0 else 'already_unconscious') if reason is None]
        if expected and all(str(field(creature, 'id')) in hostile_ids for creature in expected):
            yield expected[0], direction, len(expected)


async def prepare_color_spray_area(db, *, session, combat, caster, caster_id, center, enemies,
        direction, include_origin=False):
    from services.combat_presence_service import require_present
    from services.session_access_service import assert_character_in_session
    from services.weapon_bond_service import plane_of

    require_present(caster, status_code=400)
    positions = (getattr(combat, 'entity_positions', None) or {})
    grid = (getattr(combat, 'grid_data', None) or {})
    origin = positions.get(str(caster_id))
    if not sphere_board_position(origin):
        raise HTTPException(400, '七彩喷射需要明确的战场位置。')
    aim = (burning_direction(direction, name=NAME) if direction is not None
        else direction_from_point(origin, center, name=NAME))
    targets = []
    plane = plane_of(caster, session)
    for identity, point in positions.items():
        if not color_spray_in_cone(origin, aim, point, grid, include_origin):
            continue
        actor = await resolve_target(db, enemies, str(identity))
        if not sees_color_spray_flash(actor, point, origin, grid) or plane_of(actor, session) != plane:
            continue
        if not isinstance(actor, dict):
            await assert_character_in_session(actor, session, db)
        targets.append(str(identity))
    return {'version': 9, 'kind': PLAN, 'center': {**origin}, 'direction': aim,
        'include_origin': include_origin, 'creature_ids': targets, 'objects': [], 'inorganic_ids': []}


def _blind(target, *, clock, caster_id, spell_level):
    from services.combat_concentration_effect_service import (
        _conditions, _durations, _set_conditions, _set_source_map, _source_map, track_concentration_condition,
    )
    from services.condition_source_clock_service import project_source_clock
    from services.spell_effect_identity_service import effect_identity_fields

    conditions, durations = _conditions(target), _durations(target)
    identity = effect_identity_fields('Color Spray')
    track_concentration_condition(target, CONDITION, caster_id=str(caster_id), spell_name='Color Spray',
        spell_identity=identity.get('spell_identity'), spell_level=spell_level, source_type='spell',
        condition_preexisting=CONDITION in conditions, had_previous_duration=CONDITION in durations,
        previous_duration=durations.get(CONDITION),
        duration_value={'spell_name': 'Color Spray', **identity, 'source_id': str(caster_id),
            'clock': 'caster_turn', 'expires_on': 'caster_turn_end'})
    ledger = _source_map(target)
    ledger[CONDITION][-1].update(clock='caster_turn', color_spray_clock={
        'version': 1, 'target_id': str(field(target, 'id')), **clock,
    })
    _set_source_map(target, ledger)
    _set_conditions(target, list(dict.fromkeys([*conditions, CONDITION])))
    project_source_clock(target, CONDITION)


async def apply_color_spray(db, *, session, combat, caster, caster_id, spell_level, plan, enemies, roller=None):
    from services.combat_death_save_service import turn_token

    current = await prepare_color_spray_area(db, session=session, combat=combat, caster=caster,
        caster_id=caster_id, center=None, enemies=enemies, direction=plan['direction'],
        include_origin=plan['include_origin'])
    targets = [await resolve_target(db, enemies, identity) for identity in current['creature_ids']]
    return resolve_color_spray(targets, caster_id=caster_id, spell_level=spell_level, roller=roller,
        clock={'mode': 'combat', 'combat_id': str(combat.id), 'applied_turn_token': turn_token(combat),
               'next_caster_turn_token': None})


def resolve_color_spray(targets, *, caster_id, spell_level, clock, roller=None):
    from services.combat_spell_application_service import SpellApplicationResult
    from services.dnd_rules import roll_dice

    dice = (roller or roll_dice)(f'{6 + 2 * (spell_level - 1)}d10')
    remaining = dice['total']
    result = SpellApplicationResult()
    result.condition_name = CONDITION
    for target, reason, remaining in allocate_hp_pool(targets, remaining,
            lambda _, hp: None if hp > 0 else 'already_unconscious'):
        if reason is None:
            _blind(target, clock=clock, caster_id=caster_id, spell_level=spell_level)
            result.enemies_changed |= isinstance(target, dict)
        result.aoe_results.append({'target_id': str(field(target, 'id')), 'target_name': field(target, 'name'),
            'hp_current': field(target, 'hp_current'), 'applied': reason is None, 'reason': reason,
            'conditions': field(target, 'conditions', []), 'condition_durations': field(target, 'condition_durations', {}),
            'pool_remaining': remaining})
    result.dice_detail = {'base_roll': dice, 'hp_pool': dice['total'], 'pool_remaining': remaining,
        'mechanical_summary': f"七彩喷射生命池 {dice['total']}，剩余 {remaining}。"}
    return result
