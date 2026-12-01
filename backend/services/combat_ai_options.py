"""Bounded executable choices shared by model selection and local fallback.

These are plans, never adjudication. Existing executors still own rolls,
reactions, resources and persistence. No model-supplied coordinates are used.
"""
from types import SimpleNamespace
from copy import deepcopy

from schemas.enemy_behavior import behavior_profile
from services.combat_ai_attack_service import infer_ai_is_ranged
from services.combat_ai_movement_service import choose_skirmisher_reposition
from services.combat_ai_perception import isolated_target, visible_targets
from services.combat_ai_role_decision_service import (
    _available_spell_level, _resolve_spell_name, _recharge_range_tiles,
    _offensive_control_condition,
)
from services.combat_grid_service import ai_move_toward, check_attack_range, chebyshev_distance
from services.combat_movement_rules_service import (
    MovementRuleError, apply_stand_up_from_prone, validate_displacement_allowed,
    validate_frightened_movement,
)
from services.combat_recharge_service import (
    is_executable_recharge, normalize_recharge_abilities, recharge_displacement_target_allowed,
)
from services.combat_spell_target_service import parse_spell_range_tiles
from services.combat_tactical_service import get_cover_analysis
from services.dnd_rules import can_receive_ordinary_healing, _normalize_class
from services.combat_ai_area_targets import planned_area_targets


def usable_spell_names(actor):
    mode = actor.get('spell_preparation_type')
    if mode is None and _normalize_class(actor.get('char_class') or '') in {'Cleric', 'Druid', 'Paladin', 'Wizard'}:
        mode = 'prepared'
    learned = actor.get('prepared_spells') if mode in {'prepared', 'spellbook'} else (
        list(actor.get('known_spells') or []) + list(actor.get('prepared_spells') or []))
    from services.spell_reference_service import character_spell_names
    return sorted(set(character_spell_names(actor, ['cantrips']) + list(learned or []))
        | set(actor.get('_illusion_sources') or {}))


def movement_budget(actor):
    state = dict(actor.get('turn_state') or {})
    state.setdefault('movement_max', max(0, int(actor.get('speed', 30) or 0)) // 5)
    state.setdefault('movement_used', 0)
    try:
        stand = apply_stand_up_from_prone(state, actor.get('conditions') or [], actor.get('condition_durations'))
        validate_displacement_allowed(stand.conditions, 1, actor.get('condition_durations'))
        return max(0, stand.turn_state['movement_max'] - stand.turn_state['movement_used'])
    except MovementRuleError:
        return 0


def _movement_allowed(actor, origin, destination, positions):
    from services.combat_movement_cost_service import build_movement_path_cells
    occupied = {f"{p['x']}_{p['y']}" for key, p in positions.items() if str(key) != str(actor['id'])}
    if any(cell['cell'] in occupied for cell in build_movement_path_cells(origin, destination)):
        return False
    try:
        validate_displacement_allowed(actor.get('conditions') or [], chebyshev_distance(origin, destination), actor.get('condition_durations'))
        validate_frightened_movement(actor.get('conditions') or [], actor.get('condition_durations') or {},
                                    origin, destination, positions)
        return True
    except MovementRuleError:
        return False


def build_decision_options(*, actor, actor_is_enemy, all_characters, all_enemies,
                           positions, battlefield=None, grid_data=None, difficulty='normal'):
    hostiles = all_characters if actor_is_enemy else all_enemies
    targets = visible_targets(actor, hostiles, positions, grid_data)
    friends = all_enemies if actor_is_enemy else all_characters
    profile = behavior_profile(actor)
    origin = positions.get(str(actor.get('id')))
    hp_max = actor.get('hp_max') or (actor.get('derived') or {}).get('hp_max') or 1
    retreating = actor.get('hp_current', hp_max) / hp_max <= profile['retreat_threshold']
    budget = movement_budget(actor)
    options = []
    def add(action, target=None, name=None, score=0, reason='', **extra):
        options.append(dict(action_type=action, target_id=str(target['id']) if target else None,
            action_name=name, spell_level=None, move_first=False, reason=reason,
            _score=score, **extra))
    add('dodge', score=0, reason='保持警戒，等待可行的行动机会')
    if origin and (cast_id := actor.get('_dismiss_disguise_id')):
        add('dismiss_disguise', score=-10, reason='花一个动作解消自己的现有易容术', _dismiss_disguise_id=cast_id)
    from services.combat_sleep_wake_service import can_touch_sleeper, has_magical_sleep
    for friend in friends:
        if (friend.get('hp_current', 0) > 0 and friend.get('in_combat', True)
                and 'unconscious' in (friend.get('conditions') or ()) and has_magical_sleep(friend)
                and can_touch_sleeper(actor, friend, positions, grid_data)):
            add('wake', friend, score=85, reason='花一个动作唤醒可触及的友方')
    ranged = infer_ai_is_ranged(archer=None if actor_is_enemy else SimpleNamespace(equipment=actor.get('equipment') or {}),
                               enemies=[actor], actor_id=str(actor.get('id')))
    from services.combat_ammunition_service import character_melee_reach
    reach = character_melee_reach(actor) if not actor_is_enemy else 5
    exits = (battlefield or {}).get('exit_cells') or []
    role = actor.get('tactical_role', 'striker')
    for target in targets:
        pos = positions[str(target['id'])]
        distance = chebyshev_distance(origin, pos)
        score = 40 - min(distance, 20)
        cover = get_cover_analysis(grid_data or {}, origin, pos)
        score -= cover['bonus']
        isolated = isolated_target(target, targets, positions)
        if profile['archetype'] == 'beast' and isolated:
            score += 12
        if exits and actor_is_enemy:
            score += 35 - min(chebyshev_distance(pos, cell) for cell in exits)
        if profile['archetype'] == 'guard':
            anchor = actor.get('guard_position') or origin
            if chebyshev_distance(anchor, pos) > profile['guard_radius'] and not exits:
                continue
        weapon_plan = None
        if not actor_is_enemy:
            from services.combat_ai_weapon_range_service import character_attack_range
            weapon_plan = character_attack_range(actor, distance)
            ranged = weapon_plan['is_ranged']
        in_range = weapon_plan['in_range'] if weapon_plan else check_attack_range(origin, pos, ranged, melee_reach=reach)[0]
        moved = None if in_range else ai_move_toward(origin, pos, budget, positions, str(actor['id']), grid_data)
        can_approach = moved and _movement_allowed(actor, origin, moved, positions)
        approach_in_range = False
        if can_approach:
            if not actor_is_enemy:
                weapon_plan = character_attack_range(actor, chebyshev_distance(moved, pos))
                ranged = weapon_plan['is_ranged']
                approach_in_range = weapon_plan['in_range']
            else:
                approach_in_range = check_attack_range(moved, pos, ranged, melee_reach=reach)[0]
        can_weapon_attack = True
        if not actor_is_enemy:
            from services.combat_ammunition_service import consume_attack_weapon_resource
            from services.combat_attack_roll_service import CombatAttackRollError
            preview = SimpleNamespace(equipment=deepcopy(actor.get('equipment') or {}),
                class_resources=deepcopy(actor.get('class_resources') or {}))
            try:
                consume_attack_weapon_resource(preview, is_ranged=ranged)
            except CombatAttackRollError:
                can_weapon_attack = False
            if weapon_plan['long_range_disadvantage']:
                score -= 8
        if can_weapon_attack and (in_range or approach_in_range):
            add('attack', target, score=score, reason='拦截接近出口的对手' if exits and actor_is_enemy else
                '攻击可见的落单目标' if profile['archetype'] == 'beast' and isolated else '攻击当前可接战目标',
                _approach=bool(can_approach))
            if not actor_is_enemy:
                from services.combat_ai_maneuver_service import attack_plan_options
                from services.combat_ai_sweeping_service import sweeping_plans
                maneuvers = attack_plan_options(actor, target, is_ranged=ranged,
                    distance=chebyshev_distance(moved, pos) if can_approach else distance)
                maneuvers.extend(sweeping_plans(actor, target, candidates=targets, positions=positions,
                    origin=moved if can_approach else origin, grid_data=grid_data, is_ranged=ranged))
                from services.combat_ai_pushing_service import pushing_plans
                maneuvers.extend(pushing_plans(actor, target, positions=positions,
                    origin=moved if can_approach else origin, grid_data=grid_data))
                from services.combat_ai_maneuvering_service import maneuvering_plans
                maneuvers.extend(maneuvering_plans(actor, target, friends=friends, positions=positions,
                    origin=moved if can_approach else origin, grid_data=grid_data))
                for maneuver in maneuvers:
                    add('attack', target, score=score + maneuver['bonus'], reason=maneuver['reason'],
                        **{key: value for key, value in maneuver.items() if key not in {'bonus', 'reason'}},
                        _approach=bool(can_approach))
        elif can_approach:
            # Disengage + move is a complete conservative approach turn; no
            # phantom attack after an unreachable target or free extra action.
            add('disengage', score=score-12, reason='谨慎接近可见对手',
                _destination={'x': moved['x'], 'y': moved['y']})
        if not actor_is_enemy and not ranged and not cover['blocks_target'] and reach < distance * 5 <= reach + 5:
            from services.combat_ai_maneuver_service import available_maneuvers
            if 'lunging' in available_maneuvers(actor):
                add('attack', target, score=score + 5, attack_maneuver='lunging',
                    reason='原地突刺一次：消耗1枚优势骰，使这一击触及增加5尺；命中附伤，未中也消耗')

    if targets and budget and profile['archetype'] != 'mindless' and (retreating or profile['archetype'] != 'guard'):
        retreat = choose_skirmisher_reposition(actor={**actor, 'tactical_role': 'skirmisher'}, party=targets,
            positions=positions, turn_state={'movement_max': budget, 'movement_used': 0, 'disengaged': True},
            grid_data=grid_data)
        if retreat and _movement_allowed(actor, origin, retreat, positions):
            add('disengage', score=100 if retreating else 15,
                reason='负伤后脱离接战，向安全位置退却' if retreating else '脱离接战，拉开距离',
                _destination={'x': retreat['x'], 'y': retreat['y']})

    from services.dnd_rules import normalize_conditions
    silenced = 'silenced' in normalize_conditions(actor.get('conditions') or [])
    sensory_spells = set()
    for name in usable_spell_names(actor):
        resolved = _resolve_spell_name(name)
        if not resolved:
            continue
        name, spell = resolved
        from services.spell_component_service import component_definition
        # Keep the old conservative fallback only for unreviewed definitions.
        if silenced and component_definition(spell) is None:
            continue
        from services.combat_disguise_service import is_disguise_self
        from services.combat_minor_illusion_service import is_minor_illusion
        if is_minor_illusion(spell) or is_disguise_self(spell):
            if name in sensory_spells:
                continue
            sensory_spells.add(name)
            from services.combat_ai_illusion_service import METAMAGIC_CHOICE, illusion_options
            for choice in illusion_options(spell, actor.get('_illusion_sources') or {}, origin,
                    targets, positions, grid_data, actor=actor):
                options.append({'action_type':'spell','action_name':name,'move_first':False,
                    'target_id':str(actor['id']) if is_disguise_self(spell) else None,**choice})
                triggers = actor.get('_illusion_ready_triggers')
                if triggers and choice.get(METAMAGIC_CHOICE) != 'quickened':
                    options.append({**choice, 'action_type':'ready_spell', 'action_name':name,
                        'target_id':triggers[0]['target_id'], '_score':choice['_score'] - 2,
                        '_ready_spell_triggers':triggers,
                        'reason':choice['reason'] + '，等待所选生物满足准备条件'})
            continue
        from services.rule_support_service import spell_admission_error
        from services.combat_ray_spell_service import is_ray_spell
        if spell_admission_error(name, spell):
            continue
        from services.spell_material_service import material_error
        if material_error(actor, spell, others=[*all_characters, *all_enemies]):
            continue
        level = _available_spell_level(actor, spell)
        kind = spell.get('type')
        if level is None or spell.get('casting_time', 'action') not in {'action', 'bonus_action'}:
            continue
        from services.combat_core_spell_service import core_spell_kind, validate_teleport, sleep_immunity
        core = core_spell_kind(name, spell)
        if core == 'dispel':
            from services.dispel_magic_service import spell_sources, dispel_path_blocked
            from services.weapon_bond_service import plane_of
            harmful = {'blinded', 'restrained', 'paralyzed', 'frightened', 'unconscious', 'magical_sleep',
                'silenced', 'baned', 'hexed', 'commanded', 'faerie_fire', 'hunters_marked'}
            for target in [*friends, *targets]:
                point = positions.get(str(target['id']))
                if not origin or not point or chebyshev_distance(origin, point) > 24:
                    continue
                groups = [g for g in spell_sources(target) if g['spell_level'] is not None]
                friend = target in friends
                useful = any(any(ref[1] in harmful for ref in group['refs']) == friend for group in groups)
                if (useful and not dispel_path_blocked(grid_data, origin, point)
                        and plane_of(actor) == plane_of(target)):
                    add('spell', target, name, 75 if friend else 45,
                        '解除目标上的持续法术；同时会结束该目标上的有益法术')
                    options[-1]['spell_level'] = level
            continue
        if core == 'teleport':
            if not origin or not targets:
                continue
            from fastapi import HTTPException
            destinations = []
            for x in range(max(0, origin['x']-6), min(20, origin['x']+7)):
                for y in range(max(0, origin['y']-6), min(12, origin['y']+7)):
                    point = {'x': x, 'y': y}
                    try:
                        validate_teleport(caster=actor, caster_id=actor['id'], positions=positions,
                            grid=grid_data or {}, destination=point)
                    except HTTPException:
                        continue
                    from services.combat_tactical_service import terrain_kind
                    if terrain_kind((grid_data or {}).get(f'{x}_{y}')) != 'hazard':
                        destinations.append(point)
            if destinations:
                destination = max(destinations, key=lambda p: min(chebyshev_distance(p, positions[str(t['id'])]) for t in targets))
                add('spell', actor, name, 115 if retreating else 12, '瞬移离开威胁范围', _spell_destination=destination)
                options[-1]['spell_level'] = level
            continue
        if core == 'mage_armor':
            from services.mage_armor_service import active_mage_armor, wearing_armor, mage_armor_derived, apply_mage_armor
            from services.weapon_bond_service import plane_of
            if not actor_is_enemy:
                for target in friends:
                    point = positions.get(str(target['id']))
                    if (target.get('hp_current', 0) <= 0 or wearing_armor(target) or active_mage_armor(target)
                            or not origin or not point or chebyshev_distance(origin, point) > 1
                            or get_cover_analysis(grid_data or {}, origin, point)['blocks_target']
                            or (actor.get('current_plane') or plane_of(actor)) != (target.get('current_plane') or plane_of(target))):
                        continue
                    preview = deepcopy(target)
                    apply_mage_armor(preview, actor['id'])
                    before = (target.get('derived') or {}).get('ac', 10)
                    gain = mage_armor_derived(preview, target.get('derived') or {}).get('ac', before) - before
                    if gain > 0:
                        add('spell', target, name, 25 + gain * 5, '用魔法护甲保护未穿甲同伴，持续八小时')
                        options[-1]['spell_level'] = level
            continue
        if core == 'stabilize':
            for target in friends:
                if (target.get('hp_current') == 0 and can_receive_ordinary_healing(target)
                        and not (target.get('death_saves') or {}).get('stable')
                        and chebyshev_distance(origin, positions.get(str(target['id']))) <= 1):
                    add('spell', target, name, 110, '先稳定倒地同伴，阻止继续濒死')
                    options[-1]['spell_level'] = 0
            continue
        from services.combat_color_spray_service import ai_color_spray_options, is_color_spray
        if is_color_spray(spell):
            for target, direction, covered in ai_color_spray_options(actor, targets, friends, positions, grid_data, level):
                add('spell', target, name, 40 + 10 * covered, '用七彩喷射压制范围内的敌人，按当前生命值预计不会影响友军', aoe_direction=direction)
                options[-1]['spell_level'] = level
            continue
        if kind == 'utility' and _offensive_control_condition(name, spell):
            kind = 'control'
        if kind not in {'damage', 'heal', 'control'}:
            continue
        # Do not spend concentration just to reapply the same effect.
        if spell.get('concentration') and actor.get('concentration'):
            continue
        condition = _offensive_control_condition(name, spell) if kind == 'control' else None
        if kind == 'control' and not condition:
            continue
        for target in friends if kind == 'heal' else targets:
            if is_ray_spell(spell) or spell.get('name_en') in {'Acid Splash', 'Fire Bolt'}:
                from services.combat_charmed_service import is_charmed_by_target
                from services.weapon_bond_service import plane_of
                from services.combat_banishment_service import is_banished
                if (plane_of(actor) != plane_of(target) or is_charmed_by_target(
                        actor.get('conditions'), actor.get('condition_durations'), str(target['id']))
                        or (spell.get('name_en') in {'Acid Splash', 'Fire Bolt'} and is_banished(target))):
                    continue
            pos = positions.get(str(target.get('id')))
            if not origin or not pos or chebyshev_distance(origin, pos) > parse_spell_range_tiles(spell.get('range')):
                continue
            if get_cover_analysis(grid_data or {}, origin, pos)['blocks_target']:
                continue
            if core == 'sleep' and (sleep_immunity(target) or any(
                    friend.get('hp_current', 0) > 0 and not sleep_immunity(friend)
                    and chebyshev_distance(pos, positions.get(str(friend['id']))) <= 4 for friend in friends)):
                continue
            if spell.get('aoe') and (kind == 'damage' or spell.get('name_en') in {'Confusion', 'Slow'}) and not planned_area_targets(
                    spell, actor['id'], target['id'], targets, friends, positions, grid_data, spell_level=level):
                continue
            if kind == 'heal':
                maximum = target.get('hp_max') or (target.get('derived') or {}).get('hp_max') or 1
                if not can_receive_ordinary_healing(target) or target.get('hp_current', 0) >= maximum:
                    continue
                score = 120 if target.get('hp_current', 0) <= 0 else 65 if target.get('hp_current', 0)/maximum < .5 else 10
                reason = '救起倒地同伴' if target.get('hp_current', 0) <= 0 else '治疗负伤同伴'
            else:
                if condition and condition in (target.get('conditions') or []):
                    continue
                score = 55 if (role == 'controller' or profile.get('phase') == 'bloodied') and kind == 'control' else 42
                if int(spell.get('level') or 0) > 0:
                    score -= 4  # Conserve finite resources when a cantrip suffices.
                if exits and actor_is_enemy:
                    score += 35 - min(chebyshev_distance(pos, c) for c in exits)
                reason = '使用当前可用的控制法术' if kind == 'control' else '使用当前可用的伤害法术'
            add('spell', target, name, score, reason)
            options[-1]['spell_level'] = level

            if spell.get('name_en') == 'Chromatic Orb':
                from services.combat_chromatic_orb_service import DAMAGE_TYPES
                original = options.pop()
                for damage_type in DAMAGE_TYPES:
                    options.append({**original, 'spell_damage_type': damage_type,
                        'reason': f'选择{damage_type}元素施放繁彩球'})
            elif is_ray_spell(spell):
                options[-1]['_ray_targets'] = [str(target['id'])] * (level + 1)
                options[-1]['reason'] = f'按顺序向目标释放{level + 1}束射线，每束独立攻击'
            elif spell.get('name_en') == 'Acid Splash':
                from services.combat_charmed_service import is_charmed_by_target
                from services.weapon_bond_service import plane_of
                pair = next((other for other in targets if other['id'] != target['id']
                    and positions.get(str(other['id']))
                    and not is_banished(other)
                    and plane_of(actor) == plane_of(other)
                    and not is_charmed_by_target(actor.get('conditions'), actor.get('condition_durations'), str(other['id']))
                    and chebyshev_distance(pos, positions[str(other['id'])]) <= 1
                    and chebyshev_distance(origin, positions[str(other['id'])]) <= 12), None)
                options[-1]['_acid_targets'] = [str(target['id']), *([str(pair['id'])] if pair else [])]
                if pair:
                    options[-1]['reason'] = '对两个相邻可见目标施放酸液飞溅，各自进行敏捷豁免'

    if actor_is_enemy:
        from services.combat_banishment_service import is_banished

        for ability in normalize_recharge_abilities(actor):
            if not ability.get('available', True) or not is_executable_recharge(ability):
                continue
            displacement_only = not ability.get('damage_dice')
            for target in targets:
                position = positions[str(target['id'])]
                if displacement_only:
                    if is_banished(target) or not recharge_displacement_target_allowed(
                        ability, origin, position, grid_data,
                    ):
                        continue
                elif chebyshev_distance(origin, position) > _recharge_range_tiles(ability):
                    continue
                add('special', target, ability['name'], (68 if profile['archetype'] == 'leader' else 58) if difficulty != 'easy' else 35,
                    '使用已经充能的推拉能力' if displacement_only else '使用已经充能的特殊能力')

    if actor_is_enemy:
        from services.combat_ai_ready_control_service import MENU
        options.extend(deepcopy(actor.get(MENU) or []))
    else:
        options.extend(deepcopy(actor.get('_cure_wounds_options') or []))
        from services.eldritch_knight_ai_service import add_war_magic_options
        add_war_magic_options(options, actor, targets)
        from services.combat_ai_commanders_service import commanded_options
        options.extend(commanded_options(actor, friends, hostiles, positions, grid_data))
        from services.combat_ai_bonus_maneuver_service import add_rally_options
        add_rally_options(options, actor=actor, friends=friends, positions=positions, grid_data=grid_data)

    from services.combat_ai_budget_service import decision_allowed
    options = [option for option in options if decision_allowed(actor.get('turn_state') or {}, option, actor=actor)]
    if not options:
        add('end_turn', reason='本回合已无可用行动，结束回合')

    # Survival and urgent rescue are priorities, not requests to make the model
    # role-play ignoring information it was given. Everyone uses the same pool.
    urgent = [o for o in options if o['_score'] >= 100]
    if urgent:
        options = urgent
    options.sort(key=lambda o: (-o['_score'], o['action_type'], o.get('action_name') or '', o.get('target_id') or ''))
    # Keep a small diverse choice set, even for spellcasters with large lists.
    best_by_action = {}
    for option in options:
        # A Fighter can always conserve resources by choosing a plain attack.
        category = (option['action_type'], bool(option.get('attack_maneuver')), bool(option.get('bonus_maneuver')),
            option.get('action_name') if option.get('presentation') else None, option.get('_disguise_metamagic'))
        best_by_action.setdefault(category, option)
    chosen = list(best_by_action.values())
    seen = set()
    for option in options:
        key = (option['action_type'], option.get('action_name'), option.get('target_id'),
            option.get('attack_maneuver'), option.get('maneuver_target_id'), option.get('bonus_maneuver'), option.get('bonus_target_id'),
            option.get('commanders_is_ranged'),
            option.get('spell_damage_type'),
            option.get('presentation'), option.get('payment'), option.get('_monster_spell_grant_id'),
            tuple(option.get('target_ids') or ()), str(option.get('_destination')))
        if key not in seen and option not in chosen:
            chosen.append(option)
        seen.add(key)
        if len(chosen) >= 12:
            break
    chosen.sort(key=lambda o: (-o['_score'], o['action_type'], o.get('action_name') or '', o.get('target_id') or ''))
    for i, option in enumerate(chosen):
        option['option_id'] = f'c{i+1}'
        option['move_first'] = option.pop('_approach', False)
    return chosen


def public_options(options):
    public = []
    for option in options:
        description = {key: value for key, value in option.items() if not key.startswith('_')}
        if '_destination' in option:
            description['destination'] = option['_destination']
        if triggers := option.get('_ready_spell_triggers'):
            description['ready_triggers'] = [{'id': row['id'], 'label': row['label']} for row in triggers]
        public.append(description)
    return public


def select_decision(options, response=None, *, fallback=False):
    choice = next((o for o in options if o['option_id'] == (response or {}).get('option_id')), None)
    if choice is None:
        choice = options[0]
        fallback = True
    # Trust only the server candidate and its permitted trigger IDs.
    decision = {**choice, '_planned': True, '_fallback': fallback, '_tactical_role_override': 'planner'}
    if triggers := decision.pop('_ready_spell_triggers', None):
        requested = (response or {}).get('trigger_id') if not fallback else None
        matched = next((row for row in triggers if row['id'] == requested), None)
        selected = matched or triggers[0]
        decision['_ready_spell_trigger'] = {key: selected[key] for key in ('id', 'target_id', 'trigger_square') if key in selected}
        if requested is not None and matched is None:
            decision['_fallback'] = True
    return decision
