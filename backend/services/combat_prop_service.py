"""Server-owned interactions and damage for the five battlefield prop templates."""
from copy import deepcopy
from math import copysign

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character
from schemas.battlefield import InteractiveProp, InteractivePropView
from services.combat_ammunition_service import choose_attack_weapon, consume_attack_weapon_resource, melee_weapon_reach
from services.combat_attack_damage_service import apply_attack_damage_to_target
from services.combat_attack_roll_service import CombatAttackRollError
from services.combat_damage_service import normalize_damage_type
from services.combat_banishment_service import is_banished
from services.combat_core_spell_service import sight_blocked
from services.combat_grid_service import chebyshev_distance, distance_with_elevation
from services.combat_resistance_service import resolve_typed_damage_resistance
from services.combat_tactical_service import terrain_kind
from services.combat_weapon_range_service import weapon_range_details, weapon_ranges
from services.dnd_rules import get_effective_derived, roll_attack, roll_dice, roll_saving_throw, roll_skill_check
from services.weapon_grip_service import attack_hand_extras
from services.combat_weapon_profile_service import with_weapon_profile
from services.world_entity_reconciliation import enemy_is_combatant, enemy_life_state

PROP_KEY = 'interactive_props'
DIRECTIONS = dict(zip(('n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'),
    ((0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1))))
THEMES = {
    'dungeon': ('brazier', 'chandelier'), 'mine': ('oil_barrel', 'barricade'),
    'forest': ('barricade', 'brazier'), 'ruins': ('chandelier', 'barricade'),
}
BLOCKED = {'wall', 'total_cover', 'blocking', 'blocker', 'opaque', 'drop', 'objective'}


def _coordinate(point):
    return point['x'], point['y']


def _key(point):
    return f"{point[0]}_{point[1]}"


def initialize_combat_props(grid, positions, *, reserved_cells=()):
    """Place defaults after the spawn, return-site and objective geometry is known."""
    grid = dict(grid)
    authored = grid.get(PROP_KEY)
    if authored is None:
        occupied = {*reserved_cells, *(_coordinate(pos) for pos in positions.values())}
        primary = next(iter(positions.values()), {'x': 2, 'y': 4})
        available = [(x, y) for x in range(20) for y in range(12)
                     if (x, y) not in occupied and _key((x, y)) not in grid]
        authored = []
        templates = THEMES.get(grid.get('_battlefield_theme'), THEMES['dungeon'])
        for kind, offset in zip(templates, ((2, 0), (5, 1))):
            preferred = primary['x'] + offset[0], primary['y'] + offset[1]
            if not available:
                break
            x, y = min(available, key=lambda p: (max(abs(p[0] - preferred[0]), abs(p[1] - preferred[1])), p))
            available.remove((x, y))
            authored.append({'kind': kind, 'x': x, 'y': y})
    grid[PROP_KEY] = []
    for item in authored:
        prop = InteractiveProp.model_validate(item).model_dump()
        key = _key(_coordinate(prop))
        if terrain_kind(grid.get(key)) in BLOCKED:
            raise HTTPException(400, '互动环境物件与障碍、断崖或目标格冲突。')
        row = {**prop, 'state': 'intact', 'hp_current': prop['hp_max']}
        grid[PROP_KEY].append(row)
        if prop['kind'] == 'barricade':
            _set_terrain(grid, _coordinate(prop), 'half_cover', prop['label'])
    return grid


def _interactions(prop):
    if prop['state'] == 'spilled':
        return ['trigger']
    if prop['state'] != 'intact':
        return []
    return ['trigger', 'attack', 'sabotage'] if prop['kind'] == 'alarm_bell' else ['trigger', 'attack']


def public_combat_props(grid):
    return [InteractivePropView.model_validate({**prop, 'available_interactions': _interactions(prop)}).model_dump()
            for prop in (grid or {}).get(PROP_KEY, [])]


def prop_by_id(grid, prop_id):
    return next((prop for prop in (grid or {}).get(PROP_KEY, []) if prop['id'] == prop_id), None)


def character_roll_view(actor):
    return {'id': str(actor.id), 'name': actor.name, 'derived': get_effective_derived(actor),
        'ability_scores': actor.ability_scores or {}, 'conditions': actor.conditions or [],
        'condition_durations': actor.condition_durations or {}, 'class_resources': actor.class_resources or {},
        'proficient_skills': actor.proficient_skills or [], 'char_class': actor.char_class, 'level': actor.level}


def _set_terrain(grid, point, kind, label):
    old = grid.get(_key(point))
    height = {k: old[k] for k in ('z', 'z_ft', 'elevation_ft', 'height_ft') if isinstance(old, dict) and k in old}
    data = {**height, 'terrain': kind, 'label': label}
    if kind == 'hazard':
        data.update(damage_dice='1d4', damage_type='fire', magical=False, prop_fire=True, name=label)
        barricade = next((prop for prop in grid.get(PROP_KEY, []) if prop['kind'] == 'barricade'
            and prop['state'] == 'intact' and _coordinate(prop) == point), None)
        if barricade:
            data.update(terrain='half_cover', label=label)
    elif isinstance(old, dict) and old.get('prop_fire'):
        data.update(damage_dice=old['damage_dice'], damage_type='fire', magical=False, prop_fire=True,
                    label=old.get('name') or old.get('label'), name=old.get('name'))
    grid[_key(point)] = data


def _open_cell(grid, origin, point):
    x, y = point
    return (0 <= x < 20 and 0 <= y < 12 and terrain_kind(grid.get(_key(point))) not in BLOCKED
        and not sight_blocked(grid, origin, {'x': x, 'y': y}))


def _square(point, radius):
    x, y = _coordinate(point)
    return {(x + dx, y + dy) for dx in range(-radius, radius + 1) for dy in range(-radius, radius + 1)}


def _fan(origin, prop, direction):
    x, y = _coordinate(prop)
    dx, dy = x - origin['x'], y - origin['y']
    sign = lambda number: int(copysign(1, number)) if number else 0
    steps = list(DIRECTIONS.values())
    vector = DIRECTIONS[direction] if direction else (sign(dx), sign(dy))
    index = steps.index(vector) if vector in steps else 0
    return [(x + sx, y + sy) for sx, sy in (steps[index], steps[index-1], steps[(index+1) % len(steps)])]


def prop_attack_ranges(actor):
    """Project the automatic weapon choice without spending ammo or changing equipment."""
    from services.wild_shape_service import natural_weapon

    melee = choose_attack_weapon(actor.equipment, is_ranged=False)
    ranged = choose_attack_weapon(actor.equipment, is_ranged=True, require_available=True)
    return {
        'melee_reach_ft': melee_weapon_reach(melee),
        'ranged_max_ft': weapon_ranges(ranged)[1] if ranged and not natural_weapon(actor) else None,
    }


async def _attack_prop(db, session, combat, actor, prop, origin, *, is_ranged):
    weapon = choose_attack_weapon(actor.equipment, is_ranged=is_ranged)
    if is_ranged and weapon is None:
        raise HTTPException(400, '需要可用的远程武器。')
    tile = (combat.grid_data or {}).get(_key(_coordinate(prop)))
    anchor_height = next((tile[key] for key in ('z', 'z_ft', 'elevation_ft', 'height_ft')
                         if isinstance(tile, dict) and type(tile.get(key)) in (int, float)), 0)
    height = anchor_height if prop['kind'] == 'chandelier' and not is_ranged else prop['z_ft']
    point = {'x': prop['x'], 'y': prop['y'], 'z': height}
    distance = distance_with_elevation(chebyshev_distance(origin, point), origin, point)
    ranges = weapon_ranges(weapon)
    reach = ranges[1] if is_ranged else melee_weapon_reach(weapon)
    if distance * 5 > reach or sight_blocked(combat.grid_data, origin, point):
        raise HTTPException(400, '环境物件超出攻击范围，或被实体障碍阻挡。')
    view = character_roll_view(actor)
    try:
        hands = await attack_hand_extras(db, session, combat, actor)
        view['derived'] = with_weapon_profile({**view['derived'], '_attack_extra_hands': hands}, weapon,
            is_ranged=is_ranged, equipment=actor.equipment or {}, actor=actor)
        resource = consume_attack_weapon_resource(actor, is_ranged=is_ranged, session=session)
    except CombatAttackRollError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    if resource.recoverable:
        from services.combat_thrown_recovery_service import record_recoverable_thrown_weapon
        recovery = record_recoverable_thrown_weapon(session.game_state, character_id=str(actor.id),
            character_name=actor.name, weapon_resource=resource.to_dict(), source='attack')
        if recovery is not None:
            session.game_state = recovery
            flag_modified(session, 'game_state')
    from services.combat_condition_service import get_attack_modifiers
    advantage, disadvantage = get_attack_modifiers(actor.conditions or [], view)
    profile = view['derived']['_weapon_profile']
    from services.armor_proficiency_service import armor_roll_disadvantage
    disadvantage = disadvantage or armor_roll_disadvantage(actor, profile['ability']) or (
        is_ranged and weapon_range_details(actor, *ranges, distance)['disadvantage'])
    attack = roll_attack(view, {'derived': {'ac': prop['ac']}}, is_ranged=is_ranged,
        advantage=advantage, disadvantage=disadvantage)
    damage_type = normalize_damage_type(profile.get('damage_type')) or 'bludgeoning'
    damage_roll = None
    if attack['hit']:
        base = profile['base_dice']
        dice = roll_dice(base) if base else {'rolls': [], 'total': 0}
        critical = roll_dice(base) if base and attack['is_crit'] else {'rolls': [], 'total': 0}
        amount = max(0, dice['total'] + critical['total'] + profile['modifier'] + profile.get('dueling_bonus', 0))
        damage_roll = {'rolls': dice['rolls'], 'critical_rolls': critical['rolls'], 'damage': amount}
        prop['hp_current'] = max(0, prop['hp_current'] - amount)
    return {**attack, 'damage_roll': damage_roll, 'damage_type': damage_type,
        'weapon_name': resource.weapon_name, 'grip': profile.get('grip')}


async def _effect_targets(db, session, combat, actor, cells, *, enemies_only=False):
    positions = combat.entity_positions or {}
    enemies = list((session.game_state or {}).get('enemies') or [])
    enemy_map = {str(e['id']): e for e in enemies}
    for turn in combat.turn_order or []:
        identity = str(turn['character_id'])
        point = positions.get(identity)
        if point is None or _coordinate(point) not in cells:
            continue
        enemy = enemy_map.get(identity)
        if enemy:
            if enemy_life_state(enemy) == 'dead' or is_banished(enemy) or (enemies_only and not enemy_is_combatant(enemy)):
                continue
            yield identity, enemy, enemy, enemies
        elif not enemies_only:
            target = actor if actor is not None and identity == str(actor.id) else await db.get(Character, identity)
            if target is not None and not is_banished(target):
                from services.dnd_rules import get_life_state
                if get_life_state(target) != 'dead':
                    yield identity, target, character_roll_view(target), enemies


async def _apply_effect(db, session, combat, actor, prop, cells, *, dc, components=(), prone=False, alarm=False, half=True):
    rolled = [{'formula': formula, 'damage_type': kind, **roll_dice(formula)} for formula, kind in components]
    results = []
    async for identity, target, view, enemies in _effect_targets(db, session, combat, actor, cells, enemies_only=alarm):
        enemy = isinstance(target, dict)
        save = roll_saving_throw(view, 'wis' if alarm else 'dex', dc)
        if enemy:
            from services.combat_legendary_resistance_service import maybe_use_legendary_resistance
            save = maybe_use_legendary_resistance(target, save, reason='battlefield_prop')
        if alarm and not save['success']:
            target['alarm_distraction'] = True
        if prone and not save['success']:
            if enemy:
                target['conditions'] = list(dict.fromkeys([*(target.get('conditions') or []), 'prone']))
            else:
                target.conditions = list(dict.fromkeys([*(target.conditions or []), 'prone']))
                flag_modified(target, 'conditions')
        damage = resolve_typed_damage_resistance(target, [
            {'damage_type': component['damage_type'], 'magical': False,
             'damage': component['total'] if not save['success'] else component['total'] // 2 if half else 0}
            for component in rolled])['damage'] if rolled else 0
        target_state = None
        if damage:
            _, _, target_state = await apply_attack_damage_to_target(db, session=session, session_id=str(session.id),
                combat=combat, enemies=enemies, target_id=identity, target_is_enemy=enemy, damage=damage, is_melee=False)
        public_state = {key: target_state[key] for key in ('target_id', 'target_name', 'hp_current',
            'new_hp', 'life_state', 'conditions') if target_state is not None and key in target_state}
        results.append({'target_id': identity, 'target_name': view.get('name'), 'saving_throw': save,
            'damage': damage, 'prone': prone and not save['success'], 'distracted': alarm and not save['success'],
            'target_state': public_state or None})
    if alarm:
        session.game_state = {**(session.game_state or {}), 'alarm_rung': True}
        flag_modified(session, 'game_state')
    return {'prop_id': prop['id'], 'shared_damage_rolls': rolled, 'targets': results}


async def _activate(db, session, combat, actor, origin, grid, prop, *, attack=False, direction=None, fire=False):
    kind = prop['kind']
    point = _coordinate(prop)
    options = {}
    if kind == 'brazier':
        cells = _square(prop, 1) if attack else set(_fan(origin, prop, direction))
        ground = {point} if attack else cells
        options = {'dc': 12, 'components': [('1d6' if attack else '2d6', 'fire')]}
        terrain = ('hazard', '炭火')
    elif kind == 'chandelier':
        cells = _square(prop, 1)
        ground = {point}
        options = {'dc': 13, 'components': [('2d8', 'bludgeoning'), ('1d6', 'fire')], 'prone': True}
        terrain = ('difficult', '吊灯碎片')
    elif kind == 'oil_barrel':
        cells, ground = _square(prop, 2), _square(prop, 1)
        options = {'dc': 13, 'components': [('3d6', 'fire')]}
        terrain = ('hazard', '燃油火焰')
        if attack and not fire:
            prop['state'] = 'spilled'
            for tile in sorted(ground):
                if _open_cell(grid, prop, tile):
                    _set_terrain(grid, tile, 'difficult', '油渍')
            return {'prop_id': prop['id'], 'targets': [], 'shared_damage_rolls': []}
    elif kind == 'barricade':
        cells, ground = set() if attack else {_fan(origin, prop, direction)[0]}, {point}
        options = {'dc': 12, 'components': [('1d8', 'bludgeoning')], 'half': False, 'prone': True}
        terrain = ('difficult', '碎木')
    else:
        cells, ground = _square(prop, 2), set()
        options = {'dc': 12, 'alarm': True}
        terrain = (None, None)
    prop['state'] = 'destroyed' if kind == 'barricade' or (attack and kind != 'alarm_bell') else 'triggered'
    if kind != 'alarm_bell':
        prop['hp_current'] = 0
    for tile in sorted(ground):
        if _open_cell(grid, prop, tile):
            _set_terrain(grid, tile, *terrain)
    cells = {tile for tile in cells if _open_cell(grid, prop, tile)}
    if not cells and kind != 'alarm_bell':
        return {'prop_id': prop['id'], 'targets': [], 'shared_damage_rolls': []}
    return await _apply_effect(db, session, combat, actor, prop, cells, **options)


def _save_grid(combat, grid):
    combat.grid_data = grid
    flag_modified(combat, 'grid_data')


async def resolve_prop_interaction(db, session, combat, actor, req):
    grid = deepcopy(combat.grid_data or {})
    prop = prop_by_id(grid, req.prop_id)
    if prop is None:
        raise HTTPException(404, '战场上没有这个环境物件。')
    if req.interaction not in _interactions(prop):
        raise HTTPException(400, '该物件当前无法执行所选交互。')
    if req.is_ranged and req.interaction != 'attack':
        raise HTTPException(400, '只有武器攻击可以使用远程交互。')
    origin = (combat.entity_positions or {}).get(str(actor.id))
    if not origin or is_banished(actor):
        raise HTTPException(400, '行动者不在这个战场。')
    dice = {'kind': 'prop', 'prop_id': prop['id'], 'interaction': req.interaction, 'prop_activated': False}
    if req.interaction == 'attack':
        attack = await _attack_prop(db, session, combat, actor, prop, origin, is_ranged=req.is_ranged)
        dice['attack'] = attack
        fire = attack['damage_type'] in {'fire', '火焰'} and bool((attack.get('damage_roll') or {}).get('damage'))
        activated = attack['hit'] and (prop['hp_current'] == 0 or prop['kind'] == 'alarm_bell'
            or (prop['kind'] == 'oil_barrel' and fire))
        if activated:
            dice['prop_activated'] = True
            dice.update(await _activate(db, session, combat, actor, origin, grid, prop, attack=True, fire=fire))
        narration = '击中' if attack['hit'] else '未击中'
    else:
        if chebyshev_distance(origin, prop) > 1 or sight_blocked(grid, origin, prop):
            raise HTTPException(400, '请先移动到物件相邻的 5 尺格。')
        skill = 'athletics'
        from services.skill_names import normalize_skill_name
        if req.interaction == 'sabotage' and any(normalize_skill_name(skill) == 'sleight_of_hand' for skill in (actor.proficient_skills or [])):
            skill = 'sleight_of_hand'
        check = roll_skill_check(character_roll_view(actor), skill, prop['check_dc'])
        dice['check'] = check
        if check['success']:
            dice['prop_activated'] = True
            if req.interaction == 'sabotage':
                prop['state'] = 'disabled'
            else:
                dice.update(await _activate(db, session, combat, actor, origin, grid, prop, direction=req.direction))
        narration = ('禁用' if req.interaction == 'sabotage' else '触发') if check['success'] else '未能操作'
    _save_grid(combat, grid)
    return {'narration': f"{actor.name}{narration}【{prop['label']}】。", 'dice_result': dice,
        'prop': next(row for row in public_combat_props(grid) if row['id'] == req.prop_id)}


def consume_alarm_distraction(session, enemy):
    if enemy.pop('alarm_distraction', False):
        flag_modified(session, 'game_state')
        return True
    return False


def combustible_props(grid, cells):
    return [prop for prop in public_combat_props(grid) if prop['kind'] == 'oil_barrel'
            and prop['state'] in {'intact', 'spilled'} and _coordinate(prop) in cells]


async def ignite_fire_props(db, session, combat, points, *, actor=None):
    """Consume already adjudicated fire contact with a rigid template once per barrel."""
    grid = deepcopy(combat.grid_data or {})
    locations = {_coordinate(point) for point in points}
    results = []
    for prop in grid.get(PROP_KEY, []):
        if prop['kind'] == 'oil_barrel' and prop['state'] in {'intact', 'spilled'} and _coordinate(prop) in locations:
            effects = await _activate(db, session, combat, actor, prop, grid, prop, fire=True)
            results.append({**effects, 'id': prop['id'], 'name': prop['label'], 'target_kind': 'object',
                'public_visible': True, 'ignited': True, 'destroyed': True, 'hp_current': 0})
    if results:
        _save_grid(combat, grid)
    return results
