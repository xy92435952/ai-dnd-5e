"""Live target selection for a paid, unresolved AI spell delayed by Slow."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_charmed_service import charmed_harmful_spell_target_id
from services.combat_core_spell_service import core_spell_kind, field
from services.combat_spell_target_service import validate_creature_spell_targets


def retargets_hostiles(name, spell):
    kind = core_spell_kind(name, spell)
    return (not spell.get('aoe') and (kind == 'banishment'
        or kind is None and spell.get('type') in {'damage', 'control'}))


def live_hostile_ids(hostiles):
    return [str(actor['id']) for actor in hostiles
        if actor.get('hp_current', 0) > 0 and actor.get('present', True) is not False]


def declared_ai_area_center(cast):
    from services.combat_slow_ai_area_aim_service import area_cell_choice

    context = cast['ai_context']
    declared = cast['ai_intent']['decision']
    center = context.get('_slow_area_aim', declared.get('aoe_center'))
    if center is not None:
        return center
    area = context.get('area_plan') or {}
    return area_cell_choice(area.get('requested_center') or area.get('center'), area)


def manual_ai_spell_proposal(frame):
    cast = frame['cast']
    context = cast['ai_context']
    return {**context, **frame['pending'],
        'is_aoe': bool(context['spell_data'].get('aoe')),
        'target_ids': context.get('target_ids') or ([context['spell_target']] if context.get('spell_target') else []),
        'aoe_center': declared_ai_area_center(cast),
        'destination': cast['ai_intent']['decision'].get('_spell_destination')}


async def rebuild_manual_ai_spell(db, session, combat, caster, frame, **aim):
    from services.combat_slow_spell_delay_service import rebuild_delayed_spell_aim
    from services.combat_spell_target_service import validate_ordinary_healing_targets

    stored = manual_ai_spell_proposal(frame)
    rebuilt = await rebuild_delayed_spell_aim(db, session, combat, caster,
        {**frame, 'pending': stored}, **aim)

    aimed = deepcopy(frame['cast']['ai_context'])
    rays = rebuilt.get('ray_sequence')
    missiles = rebuilt.get('magic_missile_plan')
    target_ids = (missiles or {}).get('target_ids') or list(dict.fromkeys(
        rays['targets'] if rays else rebuilt['target_ids']))
    spell = aimed['spell_data']
    enemies = list((session.game_state or {}).get('enemies', []))
    if aimed.get('metamagic') == 'twinned':
        from services.combat_ai_cure_wounds_service import validate_twinned_ai_targets

        await validate_twinned_ai_targets(db, session, combat, caster, spell, target_ids, enemies, paid=True)
    elif spell.get('type') == 'heal':
        await validate_ordinary_healing_targets(db, target_ids, enemies, session=session)
    aimed.update(spell_target=target_ids[0] if target_ids else None, target_ids=target_ids)
    for field in ('area_plan', 'magic_missile_plan', 'ray_sequence', 'fire_bolt_object_plan', 'blight_plant_snapshot'):
        if field in rebuilt:
            aimed[field] = rebuilt[field]
    if stored['is_aoe']:
        aimed['planned_area'] = target_ids
    if 'fire_bolt_object_plan' in rebuilt or 'blight_plant_snapshot' in rebuilt:
        aimed.pop('single_attack', None)
        aimed['_slow_scene_application_id'] = frame['completion_id']
    elif aimed.get('single_attack') and target_ids:
        aimed['single_attack']['target_id'] = target_ids[0]
    return aimed, rebuilt.get('destination')


async def choose_ai_delayed_aim(db, session, combat, caster, cast, enemies, hostiles, allies):
    context = cast['ai_context']
    spell = context['spell_data']
    area = context.get('area_plan')
    kind = core_spell_kind(context['spell_name'], spell)
    if kind == 'stoneskin':
        from services.stoneskin_service import validate_stoneskin

        targets = context.get('target_ids') or ([context['spell_target']] if context.get('spell_target') else [])
        try:
            await validate_stoneskin(db, session=session, caster=caster, caster_id=str(field(caster, 'id')),
                target_ids=targets, positions=combat.entity_positions or {}, grid=combat.grid_data or {}, enemies=enemies)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
            return None
        return context
    from services.combat_ai_cure_wounds_service import AI_DISTANT_CURE, paid_distant_target_valid, paid_twinned_targets_valid
    if context.get('metamagic') == 'twinned':
        return context if await paid_twinned_targets_valid(db, session, combat, caster, context, enemies) else None
    if context.get(AI_DISTANT_CURE):
        return context if await paid_distant_target_valid(db, session, combat, caster, context, enemies) else None
    if area is None and kind != 'sleep':
        return await choose_ai_creature_aim(db, session, combat, caster, context, enemies, hostiles)

    from services.combat_slow_ai_area_aim_service import choose_live_area_aim

    choice = await choose_live_area_aim(db, session=session, combat=combat, caster=caster,
        spell=spell, spell_level=context['spell_level'], area=area or {},
        requested_center=declared_ai_area_center(cast), primary=context.get('spell_target'),
        enemies=enemies, hostiles=hostiles, allies=allies)
    if choice is None:
        return None
    plan, focus, _ = choice
    aimed = deepcopy(context)
    aimed.update(spell_target=focus, target_ids=plan['creature_ids'], planned_area=plan['creature_ids'])
    if area is not None:
        aimed['area_plan'] = plan
    return aimed


async def choose_ai_creature_aim(db, session, combat, caster, context, enemies, hostiles):
    """Keep legal allocations and redirect only the darts or rays whose aim became illegal."""
    spell, name = context['spell_data'], context['spell_name']
    if not retargets_hostiles(name, spell):
        return context
    from services.combat_acid_splash_service import is_acid_splash, validate_first_cantrip_targets
    from services.combat_banishment_cast_service import validate_banishment_targets
    from services.combat_magic_missile_service import is_magic_missile, prepare_magic_missile_plan
    from services.combat_ray_spell_service import validate_ray_targets

    missiles = context.get('magic_missile_plan')
    rays = context.get('ray_sequence')
    original = ((missiles or {}).get('dart_target_ids') or (rays or {}).get('targets')
        or context.get('target_ids') or ([context['spell_target']] if context.get('spell_target') else []))
    scope = dict(session=session, caster=caster, caster_id=str(field(caster, 'id')), enemies=enemies)
    grid = dict(combat.grid_data or {})
    positions = dict(combat.entity_positions or {})
    level = context['spell_level']
    banishment = core_spell_kind(name, spell) == 'banishment'
    missile_spell = is_magic_missile(name, spell)
    require_visible = missile_spell or spell.get('name_en') in {'Chromatic Orb', 'Poison Spray', 'Toll the Dead', 'Blight'}
    available = live_hostile_ids(hostiles)
    legal = []

    for target in dict.fromkeys([*original, *available]):
        if legal and target not in original:
            break
        if target not in available or charmed_harmful_spell_target_id(field(caster, 'conditions'), field(caster, 'condition_durations'),
                spell_name=name, spell=spell, target_ids=[target]):
            continue
        try:
            if rays:
                await validate_ray_targets(db, **scope, combat=combat, targets=[target], check_casting=False)
            elif banishment:
                await validate_banishment_targets(db, **scope, target_ids=[target], spell_level=level,
                    positions=positions, grid=grid)
            else:
                await validate_creature_spell_targets(db, **scope, target_ids=[target], positions=positions,
                    grid=grid, spell_range=24 if missile_spell else spell.get('range'),
                    require_visible=require_visible)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
        else:
            legal.append(target)
    if not legal:
        return None
    focus = legal[0]
    if missiles or rays:
        targets = [target if target in legal else focus for target in original] or [focus]
    else:
        targets = [target for target in original if target in legal] or [focus]
        if is_acid_splash(spell):
            try:
                await validate_first_cantrip_targets(db, **scope, spell=spell, target_ids=targets,
                    positions=positions, grid=grid)
            except HTTPException as exc:
                if exc.status_code != 400:
                    raise
                targets = [focus]

    aimed = deepcopy(context)
    aimed.update(spell_target=targets[0], target_ids=list(dict.fromkeys(targets)))
    if missiles:
        aimed['magic_missile_plan'] = await prepare_magic_missile_plan(db, **scope, spell_level=level,
            target_ids=targets, positions=positions, grid=grid)
    if rays:
        aimed['ray_sequence']['targets'] = targets
    if aimed.get('single_attack'):
        aimed['single_attack']['target_id'] = targets[0]
    return aimed


async def choose_player_cast_aim_for_ai(db, session, combat, caster, frame, enemies, hostiles, allies):
    """Select a valid aim through the original player command after a controller handoff."""
    from services.combat_slow_spell_delay_service import rebuild_delayed_spell_aim

    stored = frame['pending']
    spell = frame['cast']['spell']
    area = stored.get('area_plan')
    if area is not None or core_spell_kind(stored['spell_name'], spell) == 'sleep':
        from services.combat_slow_ai_area_aim_service import choose_live_area_aim

        choice = await choose_live_area_aim(db, session=session, combat=combat, caster=caster,
            spell=spell, spell_level=stored['spell_level'], area=area or {}, requested_center=stored.get('aoe_center'),
            primary=next(iter(stored.get('target_ids') or ()), None), enemies=enemies, hostiles=hostiles, allies=allies)
        if choice is None:
            return None
        _, _, confirmation = choice
        return confirmation
    allow_alternatives = retargets_hostiles(stored['spell_name'], spell)
    options = [None, *([target] for target in live_hostile_ids(hostiles))] if allow_alternatives else [None]
    for targets in options:
        try:
            await rebuild_delayed_spell_aim(db, session, combat, caster, frame, targets=targets,
                center=None, destination=None)
        except HTTPException as exc:
            if exc.status_code != 400:
                raise
        else:
            return {'completion_target_ids': targets} if targets else {}
    return None
