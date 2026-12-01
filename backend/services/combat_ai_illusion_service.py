"""Generate and execute bounded sensory choices for automated combatants."""
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from schemas.narrative_cantrip import BattleDisguiseCast, IllusionPlacement
from services.cantrip_source_service import bound_source, source_options
from services.combat_ai_spell_models import AiSpellResolution, SLOT_KEYS
from services.combat_disguise_service import (
    apply_battle_disguise, disguise_save_dc, is_disguise_self, require_disguise_cast,
    validate_disguise_battle, validate_disguise_resource,
)
from services.combat_fear_service import can_see_fear_source
from services.combat_minor_illusion_service import (
    apply_minor_illusion, is_minor_illusion, require_illusion_placement, validate_illusion_aim, validate_illusion_placement,
)
from services.dnd_subclass_progression import has_improved_minor_illusion
from services.eldritch_invocation_service import MASK_OF_MANY_FACES
from services.exploration_disguise_service import (
    OUTFITS, battle_disguise_owner, end_disguise, subject_disguise, subject_disguise_entry,
)
from services.exploration_illusion_service import battle_position, live_illusions
from services.gameplay_domain import read_gameplay_state, write_gameplay_state
from services.metamagic_service import tune_spell
from services.monster_spellcasting_service import available_monster_spell_grants
from services.spell_component_service import field
from services.spell_material_service import material_error
from services.spell_reference_service import character_reaction_spell_names, character_spell_names
from services.spell_service import spell_service


MINOR_ILLUSION = '次级幻象'
METAMAGIC_CHOICE = '_disguise_metamagic'
METAMAGIC_PAYMENT = {'extended': '延时法术 1 点', 'subtle': '精妙法术 1 点', 'quickened': '瞬发法术 2 点'}


def ai_disguise_metamagic(spell, decision):
    option = decision.get(METAMAGIC_CHOICE)
    if option is not None and (not is_disguise_self(spell) or option not in METAMAGIC_PAYMENT
            or (option == 'quickened' and decision.get('action_type') == 'ready_spell')):
        raise HTTPException(400, '原托管法术不支持所选超魔。')
    return option


def planned_illusion_triggers(session, combat, caster, participants):
    """Offer a bounded set of perceivable triggers for the first eligible future actor."""
    state = read_gameplay_state(session)
    origin = battle_position(session, state, caster, combat)
    if origin is None:
        return []
    by_id = {str(field(actor, 'id')): actor for actor in participants}
    order = list(combat.turn_order or ())
    index = combat.current_turn_index
    for row in [*order[index + 1:], *order[:index]]:
        identity = str(row.get('character_id'))
        other = by_id.get(identity)
        if not other or field(other, 'hp_current', 0) <= 0:
            continue
        point = battle_position(session, state, other, combat)
        if point and can_see_fear_source(caster, other, origin.model_dump(), point.model_dump(), combat.grid_data):
            return _illusion_movement_choices(combat, caster, other, origin.model_dump(), point.model_dump(), participants)
    return []


def _illusion_movement_choices(combat, caster, mover, origin, point, participants):
    from services.combat_area_target_service import sphere_board_position
    from services.combat_movement_cost_service import movement_blocked_cells
    from services.combat_action_rules_service import action_blocking_reasons
    from services.combat_ready_action_service import READY_TRIGGER_TARGET_DODGES, ready_grid_distance
    from services.dnd_rules import has_speed_zero_condition

    target_id = str(field(mover, 'id'))
    choices = [{'id': 'any_movement', 'target_id': target_id, 'label': '指定生物发生可察觉移动'}]
    if not action_blocking_reasons(mover):
        choices.append({'id': READY_TRIGGER_TARGET_DODGES, 'target_id': target_id, 'label': '指定生物完成可察觉的闪避'})
    if has_speed_zero_condition(mover):
        return choices
    near = ready_grid_distance(origin, point, include_elevation=True) <= 1
    choices.append({'id': 'leaves_reach' if near else 'enters_reach', 'target_id': target_id,
        'label': '指定生物离开施法者周围5尺' if near else '指定生物进入施法者周围5尺'})

    positions = combat.entity_positions or {}
    visible_occupied = {(origin['x'], origin['y'])}
    for actor in participants:
        occupied = positions.get(str(field(actor, 'id')))
        if sphere_board_position(occupied) and field(actor, 'hp_current', 0) > 0 and can_see_fear_source(
                caster, actor, origin, occupied, combat.grid_data):
            visible_occupied.add((occupied['x'], occupied['y']))
    adjacent = [{**point, 'x': point['x'] + dx, 'y': point['y'] + dy}
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))]
    next_square = next((square for square in adjacent if sphere_board_position(square)
        and (square['x'], square['y']) not in visible_occupied
        and not movement_blocked_cells(combat.grid_data, point, square)
        and can_see_fear_source(caster, mover, origin, square, combat.grid_data)), None)
    if next_square:
        choices.append({'id': 'enters_square', 'target_id': target_id, 'trigger_square': next_square,
            'label': f"指定生物进入 ({next_square['x']}, {next_square['y']}) 高度 {next_square['z']:g} 尺"})
    return choices


def _enemy_spell_dc(caster):
    dc = (caster.get('derived') or {}).get('spell_save_dc', caster.get('spell_save_dc'))
    return dc if type(dc) is int and dc > 0 else None


def _enemy_can_cast(caster, name, level):
    if _enemy_spell_dc(caster) is None:
        return False
    if level == 0:
        return name in character_spell_names(caster, ('cantrips',))
    return (1 <= level <= len(SLOT_KEYS)
        and name in character_reaction_spell_names(caster)
        and (caster.get('spell_slots') or {}).get(SLOT_KEYS[level - 1], 0) > 0)


def _monster_grant_choices(session, caster, spell, participants):
    return [(grant.level, 'spell_grant', grant) for grant in available_monster_spell_grants(session, caster, spell)
        if not material_error(caster, spell, others=participants, waived_components=grant.waived_components)]


def illusion_sources(session, combat, caster, *, participants=()):
    state = read_gameplay_state(session)
    if battle_position(session, state, caster, combat) is None:
        return {}
    sources = {}
    caster_id = str(field(caster, 'id'))
    enemy = isinstance(caster, dict)
    slots = field(caster, 'spell_slots', {}) or {}
    try:
        if not any(effect.caster_id == caster_id for effect in live_illusions(session, state, combat)):
            spell = spell_service.get(MINOR_ILLUSION)
            payments = _monster_grant_choices(session,caster,spell,participants)
            known = _enemy_can_cast(caster, MINOR_ILLUSION, 0) if enemy else source_options(caster, MINOR_ILLUSION)
            if known and not material_error(caster, spell, others=participants):
                payments.append((0, None, None))
            if payments:
                sources[MINOR_ILLUSION] = payments
        if subject_disguise(session, state, caster, combat) is None:
            spell = spell_service.get('易容术')
            payments = [(grant.level, 'spell_grant', grant)
                for grant in available_monster_spell_grants(session, caster, spell)]
            if enemy:
                for level, key in enumerate(SLOT_KEYS, 1):
                    if slots.get(key, 0) > 0 and _enemy_can_cast(caster, '易容术', level):
                        payments.append((level, 'slot', None))
                        break
            else:
                from services.exploration_disguise_service import disguise_slot_options
                lowest_by_resource = {}
                for option in disguise_slot_options(caster):
                    lowest_by_resource.setdefault(option.resource, option.level)
                payments.extend((level, resource, None) for resource, level in lowest_by_resource.items())
            if payments:
                choices = []
                for option in (None, *METAMAGIC_PAYMENT):
                    try:
                        if option:
                            tune_spell(caster, spell, option)
                    except HTTPException:
                        continue
                    choices.extend((level, resource, grant, option) for level, resource, grant in payments
                        if not material_error(caster, spell, others=participants,
                            omit_verbal_somatic=option == 'subtle', waived_components=grant.waived_components if grant else (),
                            spell_resource='monster_grant' if grant else resource))
                if choices:
                    sources['易容术'] = choices
    except (HTTPException, ValueError):
        return sources  # Invalid spell access does not suppress other combat options.
    return sources


def dismiss_ai_disguise(session, combat, actor, decision):
    from services.combat_ai_budget_service import action_allowed
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.state_revision_service import mark_session_revision_changed

    if actor is None or not decision or not decision.get('_planned'):
        return False
    actor_id = str(field(actor, 'id'))
    state = read_gameplay_state(session)
    owner, effect = subject_disguise_entry(session, state, actor, combat)
    turn = get_turn_state(combat, actor_id)
    if (effect is None or effect.cast_id != decision.get('_dismiss_disguise_id')
            or not action_allowed(turn, 'dismiss_disguise', actor=actor)
            or battle_position(session, state, actor, combat) is None):
        return False
    if not end_disguise(state, owner, effect.cast_id):
        return False
    turn['action_used'] = True
    save_turn_state(combat, actor_id, turn)
    write_gameplay_state(session, state)
    mark_session_revision_changed(session)
    return True


def _minor_illusion_point(origin, targets, positions, grid):
    # A single validated floor/elevation point serves both sensory presets.
    # Start beside creatures the caster can perceive, then try their own vicinity.
    neighbors = ((1,0), (-1,0), (0,1), (0,-1), (1,1), (-1,-1), (1,-1), (-1,1))
    centers = [*(positions[str(target['id'])] for target in targets), origin]
    occupied = {(point['x'],point['y']) for point in centers}
    for center in centers:
        for dx, dy in neighbors:
            point = {'x':center['x']+dx,'y':center['y']+dy,'z':center.get('z',0)}
            if (point['x'],point['y']) in occupied:
                continue
            try:
                placement = IllusionPlacement(mode='image',option_id='chair',point=point)
                validate_illusion_aim(origin,grid,placement)
            except (HTTPException, ValidationError):
                continue
            return placement.point
    return None


def _grant_payment(grant):
    return {'_monster_spell_grant_id':grant.id, 'payment':'天生施法次数' if grant.uses_per_day is not None else '随意施放'}


def illusion_options(spell, sources, origin, targets, positions, grid, *, actor):
    if is_minor_illusion(spell):
        if not sources.get(MINOR_ILLUSION) or not origin:
            return []
        point = _minor_illusion_point(origin,targets,positions,grid)
        if point is None:
            return []
        presentations = [('image', 'chair', '木椅图像', None), ('sound', 'footsteps', '脚步声', None)]
        if has_improved_minor_illusion(actor):
            presentations.append(('image', 'chair', '木椅图像与脚步声', {'description': '一串脚步声'}))
        return [
            {'spell_level':0, '_illusion_placement':IllusionPlacement(
                mode=mode, option_id=option, point=point, accompanying_sound=sound).model_dump(mode='json'),
                'presentation':label, '_score':-3,
                'reason':f'在格点 ({point.x}, {point.y})、高度 {point.z:g} 尺制造{label}',
                **(_grant_payment(grant) if grant else {})}
            for _, _, grant in sources[MINOR_ILLUSION]
            for mode, option, label, sound in presentations
        ]
    presentations = (
        ('traveler', OUTFITS['traveler'], []),
        ('plain', OUTFITS['plain'], []),
        ('plain', '朴素便装与一顶窄檐软帽', ['窄檐软帽']),
    )
    return [
        {'spell_level':level, '_disguise_cast':BattleDisguiseCast(
            appearance={'height_inches':0,'build':'same','outfit':outfit,'illusory_accessories':accessories},
            resource='slot' if grant else resource).model_dump(mode='json'),
            'presentation':label,
            'payment': _disguise_payment(resource, grant, level, metamagic),
            **({METAMAGIC_CHOICE: metamagic} if metamagic else {}),
            'reason':f'只改变自己的外观，显现为{label}',
            '_score':_disguise_score(resource, grant) - (1 if metamagic else 0),
            **({'_monster_spell_grant_id': grant.id} if grant else {})}
        for level, resource, grant, metamagic in sources.get('易容术', []) for outfit, label, accessories in presentations
    ]


def _disguise_payment(resource, grant, level, metamagic):
    if grant:
        amount = _grant_payment(grant)['payment']
    else:
        amount = {MASK_OF_MANY_FACES: '万面大师 · 随意施法', 'magic_initiate': '魔法学徒次数',
            'artificer_initiate': '奇械师入门免费次数', 'artificer_initiate_slot': f'奇械师入门 · {level}环法术位'}.get(
            resource, f'{level}环法术位')
    return f'{amount} · {METAMAGIC_PAYMENT[metamagic]}' if metamagic else amount


def _disguise_score(resource, grant):
    if resource == MASK_OF_MANY_FACES or (grant and grant.uses_per_day is None):
        return -4
    return -5 if resource in {'magic_initiate', 'artificer_initiate'} else -8


def capture_ai_illusion(session, combat, caster, spell, level, decision, target_id, dc):
    if not decision.get('_planned') or combat is None:
        raise HTTPException(400, '需要从当前托管角色的合法表现候选中选择。')
    enemy = isinstance(caster, dict)
    facts = {}
    grant_id = decision.get('_monster_spell_grant_id')
    if grant_id:
        grant = next((entry for entry in available_monster_spell_grants(session,caster,spell)
            if entry.id == grant_id and entry.level == level), None)
        if grant is None:
            raise HTTPException(409, '原怪物施法来源已不可用。')
        facts['_monster_spell_grant'] = grant.model_dump(mode='json')
        dc = grant.save_dc
    if is_minor_illusion(spell):
        known = _enemy_can_cast(caster, MINOR_ILLUSION, 0) if enemy else bound_source(spell) is not None
        if level != 0 or not (known or grant_id):
            raise HTTPException(400, '当前角色缺少可施放次级幻象的戏法来源。')
        choice = IllusionPlacement.model_validate(decision.get('_illusion_placement'))
        validate_illusion_placement(session,combat,caster,choice,target_ids=[target_id] if target_id else [])
        return ({**facts, 'illusion_placement':choice.model_dump(mode='json'),'ai_illusion_effect_id':str(uuid4())},
            _enemy_spell_dc(caster) if enemy and not grant_id else dc)
    choice = BattleDisguiseCast.model_validate(decision.get('_disguise_cast'))
    if not 1 <= level <= 9:
        raise HTTPException(400, '易容术的环级必须在1至9之间。')
    validate_disguise_battle(session,combat,caster,target_ids=[target_id] if target_id else [])
    if enemy and not grant_id:
        if choice.resource != 'slot' or not _enemy_can_cast(caster, '易容术', level):
            raise HTTPException(400, '当前角色缺少可用的易容术来源或法术位。')
        dc = _enemy_spell_dc(caster)
    elif not enemy:
        validate_disguise_resource(caster,level,choice.resource)
        dc = disguise_save_dc(caster,spell,choice.resource)
    metamagic = ai_disguise_metamagic(spell, decision)
    if metamagic:
        facts['metamagic'] = metamagic
    return {**facts, 'disguise_cast':choice.model_dump(mode='json'), 'disguise_save_dc':dc}, dc


def apply_ai_illusion(session, combat, caster, *, name, level, spell, dc, facts, target_id):
    caster_id = str(field(caster, 'id'))
    caster_name = field(caster, 'name') or '施法者'
    result = AiSpellResolution(spell_name=name,spell_level=level,spell_target=None,spell_data=spell,
        is_cantrip=level==0,mechanical_narration=f'{caster_name}施放{name}。',dice_detail={'illusion_applied':True})
    try:
        if is_minor_illusion(spell):
            placement = require_illusion_placement({**facts,'spell_level':level})
            validate_illusion_placement(session,combat,caster,placement,target_ids=[target_id] if target_id else [])
            identity = facts.get('ai_illusion_effect_id')
            if not isinstance(identity,str) or not identity or type(dc) is not int:
                raise HTTPException(409, '原次级幻象缺少施法难度或效果编号。')
            apply_minor_illusion(session,combat,caster_id,{'pending_spell_id':identity},placement,dc)
        else:
            disguise = require_disguise_cast(facts)
            validate_disguise_battle(session,combat,caster,target_ids=[target_id] if target_id else [])
            saved_dc = facts.get('disguise_save_dc')
            if type(saved_dc) is not int or saved_dc != dc:
                raise HTTPException(409, '原易容术缺少施法难度。')
            apply_battle_disguise(session,battle_disguise_owner(session, caster, combat),
                {'spell_level':level, 'disguise_save_dc':saved_dc, 'metamagic':facts.get('metamagic')}, disguise)
            result.spell_target = caster_id
            result.target_name = caster_name
    except HTTPException as exc:
        result.mechanical_narration = f'{caster_name}的{name}未生效。{exc.detail}'
        result.dice_detail = {'cancelled':True,'spell_blocked':True}
    return result
