"""A saved area spell: all defenses, all simultaneous injuries, then consequences.

The caller owns costs, initial saves, area membership and the outer transaction.
This service never reselects targets or reconstructs an old paid area from live data.
"""
from copy import deepcopy
from math import isfinite
from uuid import uuid4
from fastapi import HTTPException


def is_area_spell(spell):
    return ((spell or {}).get('rules_version', '5e_2014') == '5e_2014'
        and ((spell or {}).get('name_en') in {'Shatter', 'Burning Hands', 'Thunderwave', 'Lightning Bolt'}
            or (spell or {}).get('name') in {'Shatter', '碎裂术', 'Burning Hands', '灼热之手', 'Thunderwave', '雷鸣波', 'Lightning Bolt', '闪电箭'}))


def require_area_plan(pending):
    plan = pending.get('area_plan') or {}
    if not isinstance(plan, dict):
        raise HTTPException(409, '区域法术缺少原范围计划，请刷新。')
    ids = plan.get('creature_ids')
    objects = plan.get('objects')
    inorganic = plan.get('inorganic_ids')
    center = plan.get('center')
    burning = plan.get('version') == 2 and plan.get('kind') == 'burning_hands'
    thunderwave = plan.get('version') == 3 and plan.get('kind') == 'thunderwave'
    lightning = plan.get('version') == 5 and plan.get('kind') == 'lightning_bolt'
    ice_storm = plan.get('version') == 6 and plan.get('kind') == 'ice_storm'
    fireball = plan.get('version') == 4 and plan.get('kind') == 'fireball'
    confusion = plan.get('version') == 7 and plan.get('kind') == 'confusion'
    slow = plan.get('version') == 8 and plan.get('kind') == 'slow'
    color_spray = plan.get('version') == 9 and plan.get('kind') == 'color_spray'
    direction = plan.get('direction')
    if ((plan.get('version') != 1 and not any((burning, thunderwave, fireball, lightning, ice_storm, confusion, slow, color_spray)))
            or plan.get('version') == 1 and plan.get('kind') not in (None, 'shatter')
            or not isinstance(ids, list)
            or any(not isinstance(key, str) or not key for key in ids)
            or len(ids) != len(set(ids)) or not isinstance(objects, list)
            or any(not isinstance(row, dict) for row in objects)
            or not isinstance(inorganic, list)
            or any(not isinstance(key, str) or key not in ids for key in inorganic)
            or len(inorganic) != len(set(inorganic))
            or not isinstance(center, dict)
            or any(type(center.get(axis)) is not int for axis in ('x', 'y'))):
        raise HTTPException(409, '区域法术缺少原范围计划，请刷新。')
    from services.combat_confusion_cast_service import is_confusion, require_confusion_area
    snapshot = pending.get('area_cast_snapshot')
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    from services.combat_slow_cast_service import is_slow, require_slow_area
    if confusion or is_confusion(snapshot.get('spell')):
        require_confusion_area(plan, snapshot)
    if slow or is_slow(snapshot.get('spell')):
        require_slow_area(plan, snapshot)
    from services.combat_color_spray_service import is_color_spray, require_color_spray_plan
    if color_spray or is_color_spray(snapshot.get('spell')):
        require_color_spray_plan(plan, snapshot)
    if (confusion or slow or color_spray) and 'target_ids' in pending and pending['target_ids'] != ids:
        raise HTTPException(409, '区域控制法术的原受术者记录已改变，请刷新。')
    if fireball and (inorganic or not (0 <= center['x'] < 20 and 0 <= center['y'] < 12)):
        raise HTTPException(409, '火球术缺少合法的原爆点或目标记录，请刷新。')
    if (burning or thunderwave or lightning) and (inorganic or not isinstance(direction, dict)
            or any(type(direction.get(axis)) is not int or direction[axis] not in {-1, 0, 1} for axis in ('x', 'y'))
            or not (direction['x'] or direction['y']) or type(plan.get('include_origin')) is not bool):
        raise HTTPException(409, '区域法术缺少原方向或范围选择，请刷新。')
    if lightning and not (0 <= center['x'] < 20 and 0 <= center['y'] < 12):
        raise HTTPException(409, '闪电箭缺少有效的原施法起点，请刷新。')
    if ice_storm:
        from services.combat_ice_storm_target_service import validate_saved_ice_storm_plan
        validate_saved_ice_storm_plan(plan)
    if thunderwave:
        from services.combat_thunderwave_target_service import valid_thunderwave_position
        origins, offset = plan.get('push_origins'), plan.get('face_offset_ft')
        if (type(offset) not in (int, float) or not isfinite(offset) or not -7.5 <= offset <= 7.5
                or not valid_thunderwave_position(center)
                or not isinstance(origins, dict) or set(origins) != set(ids)
                or any(not valid_thunderwave_position(point)
                    or point.get('z', 0) != center.get('z', 0)
                    for point in origins.values())):
            raise HTTPException(409, '雷鸣波缺少原范围偏移或推离起点，请刷新。')
    cover = plan.get('save_cover')
    if (burning or fireball or lightning or ice_storm) and (not isinstance(cover, dict) or set(cover) != set(ids)
            or any(value is not None and (not isinstance(value, dict)
                or type(value.get('bonus')) is not int or value['bonus'] not in {0, 2, 5})
                for value in cover.values())):
        raise HTTPException(409, '区域法术缺少原目标的掩护记录，请刷新。')
    return plan


def public_area_objects(pending):
    return [{key: deepcopy(value) for key, value in row.items()
        if key not in {'public_visible', '_object_visibility'}}
        for row in (pending.get('area_sequence') or {}).get('object_results') or []
        if row.get('public_visible') is True]


def area_target(pending):
    sequence = pending.get('area_sequence') or {}
    ids, index = sequence.get('targets') or [], sequence.get('index', 0)
    return ids[index] if 0 <= index < len(ids) else None


def area_results(pending):
    sequence = pending.get('area_sequence') or {}
    by_id = {row['target_id']: deepcopy(row) for row in sequence.get('results') or []}
    for target_id, checkpoint in (sequence.get('checkpoints') or {}).items():
        if checkpoint.get('application'):
            by_id[target_id] = deepcopy(checkpoint['application']['target_state'])
    applied = (pending.get('area_damage') or {}).get('application')
    if applied and area_target(pending):
        by_id[area_target(pending)] = deepcopy(applied['target_state'])
    return [by_id[target_id] for target_id in sequence.get('targets') or [] if target_id in by_id]


async def apply_area_targets(db, *, pending, cast_state, caster,
        before_damage_hook=None, after_damage_hook=None, persist_progress_hook=None, apply_objects_hook=None,
        shared_damage_hook=None, displacement_hook=None, sound_hook=None, family=None, **kwargs):
    """One shared damage roll, frozen saves, and one durable injury per target."""
    from services.combat_spell_application_service import apply_confirmed_spell_effects, SpellApplicationResult
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    session, combat = kwargs['session'], kwargs['combat']
    caller_enemies = kwargs['enemies']
    plan = require_area_plan(pending)
    from services.combat_area_cast_service import is_burning_hands, is_thunderwave, is_fireball, is_lightning_bolt
    from services.combat_ice_storm_cast_service import is_ice_storm
    burning = plan.get('kind') == 'burning_hands'
    thunderwave = plan.get('kind') == 'thunderwave'
    lightning = plan.get('kind') == 'lightning_bolt'
    ice_storm = plan.get('kind') == 'ice_storm'
    fireball = plan.get('kind') == 'fireball'
    if (burning != is_burning_hands(kwargs['spell']) or thunderwave != is_thunderwave(kwargs['spell'])
            or fireball != is_fireball(kwargs['spell']) or lightning != is_lightning_bolt(kwargs['spell']) or ice_storm != is_ice_storm(kwargs['spell'])):
        raise HTTPException(409, '原区域法术与范围计划不一致，请刷新。')
    if list(kwargs['target_ids']) != plan['creature_ids']:
        raise HTTPException(409, '区域法术的原生物目标已改变，请刷新。')
    if set(kwargs.get('resolved_saves') or {}) != set(plan['creature_ids']):
        raise HTTPException(409, '区域法术缺少完整原豁免结果，请刷新。')
    kwargs['is_aoe'] = False  # Each saved target uses the shared single-injury primitive.
    sequence = pending.setdefault('area_sequence', {
        'version': 1, 'event_id': str(uuid4()),
        'targets': list(kwargs['target_ids']), 'index': 0, 'results': [],
        'phase': 'defenses', 'checkpoints': {},
        'reactions': deepcopy(pending.get('area_save_choices') or [])})
    if sequence['targets'] != kwargs['target_ids']:
        raise HTTPException(409, '区域法术的原目标已改变，请刷新。')
    if ice_storm:
        order = sequence.setdefault('cutting_words_damage_order', plan['cutting_words_damage_order'])
        if order != plan['cutting_words_damage_order']:
            raise HTTPException(409, '原冰风暴的伤害分配规则已改变，请刷新。')
    if thunderwave and 'sound_effect' not in sequence:
        if sound_hook:
            sequence['sound_effect'] = deepcopy(await sound_hook())
        else:
            from services.combat_thunderwave_sound_service import apply_thunderwave_sound
            sequence['sound_effect'] = await apply_thunderwave_sound(db, session=session,
                combat=combat, caster=caster, pending=pending)
    if 'shared_damage' not in sequence:
        if (burning or thunderwave or fireball or lightning or ice_storm) and not sequence['targets']:
            # Object, terrain and sound effects have no damage roll of their own.
            sequence['shared_damage'] = {'raw': 0, 'dice': {}, 'damage_event': False}
        else:
            raw, dice = kwargs['resolve_damage'](kwargs['spell_name'], kwargs['spell_level'], kwargs['spell_mod'])
            sequence['shared_damage'] = {'raw': raw, 'dice': deepcopy(dice)}
    pending['area_cast_state'] = deepcopy(cast_state)
    if pending.get('area_damage'):
        # JSON persistence separates the current checkpoint from its slot in the
        # sequence. The current checkpoint owns the just-settled defense.
        sequence['checkpoints'][area_target(pending)] = pending['area_damage']
    if sequence.get('phase') == 'defenses':
        from services.combat_area_cutting_words_service import advance_area_shared_damage
        if sequence['shared_damage'].get('damage_event') is False:
            pass
        elif shared_damage_hook:
            await shared_damage_hook()
        else:
            prompt = await advance_area_shared_damage(db, session=session, combat=combat,
                caster=caster, pending=pending, cast_state=cast_state, family=family)
            if prompt:
                from services.combat_spell_hit_reaction_service import stage_spell_hit
                await stage_spell_hit(db, session=session, combat=combat, caster=caster,
                    pending=pending, spell=kwargs['spell'], cast_state=cast_state, after_prompt=prompt)
        while sequence['index'] < len(sequence['targets']):
            target_id = area_target(pending)
            checkpoint = sequence['checkpoints'].setdefault(target_id, {})
            pending['area_damage'] = checkpoint
            await refresh_area_checkpoint(db, sequence, checkpoint, target_id, kwargs)
            if not checkpoint.get('defense_offered'):
                if sequence['shared_damage']['raw'] > 0:
                    if before_damage_hook:
                        await before_damage_hook(checkpoint)
                    else:
                        from services.combat_spell_hit_reaction_service import stage_spell_hit
                        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
                            pending=pending, spell=kwargs['spell'], cast_state=cast_state, damage_checkpoint=checkpoint)
                checkpoint['defense_offered'] = True
            sequence['index'] += 1
            pending.pop('area_damage', None)
        # Cutting Words changes the one shared roll. Complete every eligible
        # defense before any target HP, then derive each save/resistance result.
        sequence.update(phase='injuries', index=0)
        for target_id, checkpoint in sequence['checkpoints'].items():
            await refresh_area_checkpoint(db, sequence, checkpoint, target_id, kwargs)
    if sequence.get('phase') == 'injuries':
        # These are simultaneous injuries. No concentration, retaliation, or
        # arrival may change another target's defenses or HP pools beforehand.
        if ice_storm and 'terrain_effect' not in sequence:
            from services.combat_core_spell_service import field
            from services.combat_ice_storm_terrain_service import apply_ice_storm_terrain
            from services.weapon_bond_service import plane_of
            from services.world_state_service import current_location_id
            if plan['location_id'] != current_location_id(session) or plan['plane'].casefold() != plane_of(None, session).casefold():
                raise HTTPException(409, '原冰风暴已离开当前场景或位面。')
            sequence['terrain_effect'] = apply_ice_storm_terrain(session, combat,
                caster_id=str(field(caster, 'id')), cells=plan['terrain_cells'], application_id=sequence['event_id'])
        for target_id in sequence['targets']:
            checkpoint = sequence['checkpoints'][target_id]
            if checkpoint.get('enemy_absorb_target_absent'):
                continue
            kwargs['enemies'] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
            application = await apply_confirmed_spell_effects(db, **{**kwargs,
                'target_ids': [target_id], 'damage_checkpoint': checkpoint,
                'resolve_damage': lambda *_: (sequence['shared_damage']['raw'], deepcopy(sequence['shared_damage']['dice'])),
                'before_damage': None, 'after_damage': None,
                'defer_concentration': True, 'defer_enemy_concentration': True,
                'use_bardic_inspiration': False})
            checkpoint['application'] = {key: deepcopy(getattr(application, key)) for key in (
                'result_damage', 'dice_detail', 'target_state', 'target_new_hp', 'enemies_changed')}
        if not thunderwave and not ice_storm and 'object_results' not in sequence:
            amount = max(0, sequence['shared_damage']['raw'] - sequence['shared_damage'].get('reduction', 0))
            if apply_objects_hook:
                sequence['object_results'] = deepcopy(await apply_objects_hook(amount))
            elif fireball:
                from services.combat_fireball_object_service import apply_fireball_ignition
                sequence['object_results'] = [apply_fireball_ignition(session, combat, snapshot,
                    application_id=f"area:{sequence['event_id']}:{snapshot['id']}")
                    for snapshot in plan['objects']]
            elif burning:
                from services.combat_burning_hands_object_service import apply_burning_hands_ignition
                sequence['object_results'] = [apply_burning_hands_ignition(session, combat, snapshot,
                    application_id=f"area:{sequence['event_id']}:{snapshot['id']}")
                    for snapshot in plan['objects']]
            elif lightning:
                from services.combat_lightning_bolt_object_service import apply_lightning_bolt_ignition
                sequence['object_results'] = [apply_lightning_bolt_ignition(session, combat, snapshot,
                    application_id=f"area:{sequence['event_id']}:{snapshot['id']}")
                    for snapshot in plan['objects']]
            else:
                from services.combat_area_object_service import apply_shatter_object_damage
                sequence['object_results'] = [apply_shatter_object_damage(session, combat, snapshot,
                    damage=amount, application_id=f"area:{sequence['event_id']}:{snapshot['id']}")
                    for snapshot in plan['objects']]
        sequence.update(phase='aftermath', index=0)
    while sequence['index'] < len(sequence['targets']):
        target_id = area_target(pending)
        checkpoint = sequence['checkpoints'][target_id]
        pending['area_damage'] = checkpoint
        if not checkpoint.get('enemy_absorb_target_absent'):
            application = SpellApplicationResult(**deepcopy(checkpoint['application']))
            if after_damage_hook:
                await after_damage_hook(checkpoint, application)
            else:
                await after_area_damage(db, session=session, combat=combat, caster=caster,
                    pending=pending, spell=kwargs['spell'], cast_state=cast_state,
                    checkpoint=checkpoint, application=application)
            sequence['results'].append(deepcopy(checkpoint['application']['target_state']))
        sequence['index'] += 1
        pending.pop('area_damage', None)
        pending.pop('hit_resolution', None)
        for key in ('pending_defense', 'pending_concentration', 'pending_after_damage'):
            pending.pop(key, None)
        if persist_progress_hook:
            await persist_progress_hook(pending)
        elif cast_state['origin']['source'] in {'spell_confirm', 'ready_wild_magic'}:
            state = get_turn_state(combat, caster.id)
            state['pending_spell'] = deepcopy(pending)
            save_turn_state(combat, caster.id, state)
    if thunderwave and not sequence.get('displacements_complete'):
        sequence['phase'] = 'displacements'
        if displacement_hook:
            sequence['object_results'] = deepcopy(await displacement_hook())
        else:
            from services.combat_area_push_service import advance_area_pushes
            await advance_area_pushes(db, session=session, combat=combat, caster=caster,
                pending=pending, cast_state=cast_state, family=family)
        sequence['displacements_complete'] = True
        sequence['phase'] = 'complete'
        pending.pop('pending_movement', None)
    rows = area_results(pending) if thunderwave else deepcopy(sequence['results'])
    caller_enemies[:] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
    return summarize_area_application(pending, rows)


def summarize_area_application(pending, rows, *, mechanical_summary=None):
    """Project already applied results and their original shared damage roll."""
    from services.combat_spell_application_service import SpellApplicationResult

    plan, sequence = pending['area_plan'], pending['area_sequence']
    kind = plan.get('kind')
    thunderwave, lightning = kind == 'thunderwave', kind == 'lightning_bolt'
    fireball, ice_storm = kind == 'fireball', kind == 'ice_storm'
    damage = sum(row.get('damage', 0) for row in rows)
    objects = public_area_objects(pending)
    from services.combat_area_cutting_words_service import public_area_cutting_words
    words = public_area_cutting_words(sequence)
    result = SpellApplicationResult(result_damage=damage + sum(row.get('damage', 0) for row in objects),
        target_state=rows[0] if rows else None,
        target_new_hp=rows[0].get('new_hp') if rows else None, aoe_results=rows,
        dice_detail={**deepcopy(sequence['shared_damage']['dice']), 'target_results': rows, 'object_results': objects,
            **({'area_origin': deepcopy(plan['center']), 'area_direction': deepcopy(plan['direction'])} if lightning else {}),
            **({'area_center': deepcopy(plan['center'])} if fireball else {}),
            **({'sound_effect': deepcopy(sequence['sound_effect'])} if thunderwave else {}),
            **({'area_origin': deepcopy(plan['center']), 'terrain_effect': deepcopy(sequence['terrain_effect'])}
                if ice_storm else {}),
            **({'shared_damage_reduction': sequence['shared_damage']['reduction']}
                if sequence['shared_damage'].get('reduction') else {}),
            **({'cutting_words_choices': words, 'cutting_words_aggregation': 'max',
                'shared_damage_reduction': sequence['shared_damage'].get('reduction', 0)} if words else {}),
            'mechanical_summary': (mechanical_summary or ('区域雷鸣波已结算，产生300尺内可闻的雷鸣声。' if thunderwave else
                '冰雹形成困难地形，持续至原施法者下回合结束。' if ice_storm else
                '区域点燃已结算。' if sequence['shared_damage'].get('damage_event') is False
                else '区域伤害已结算。'))},
        enemies_changed=any(row.get('is_enemy') for row in rows))
    result.object_results = objects
    return result


def area_damage_checkpoint_matches(pending, checkpoint, target_id, *, save_ability, saves):
    """Identify the target's current defense against the saved area roll."""
    plan, sequence = pending.get('area_plan') or {}, pending.get('area_sequence') or {}
    targets, index = sequence.get('targets') or [], sequence.get('index')
    shared = sequence.get('shared_damage') or {}
    checkpoints = sequence.get('checkpoints') or {}
    return (sequence.get('phase') == 'defenses' and type(index) is int and 0 <= index < len(targets)
        and targets[index] == target_id and targets == plan.get('creature_ids') == pending.get('target_ids')
        and checkpoints.get(target_id) == checkpoint and not checkpoint.get('defense_offered')
        and not sequence.get('results') and checkpoint.get('shared_damage_roll') is True
        and bool(sequence.get('event_id')) and type(shared.get('raw')) is int and shared['raw'] > 0
        and checkpoint.get('raw_damage') == shared['raw'] and checkpoint.get('dice_detail') == shared.get('dice')
        and checkpoint.get('save_ability') == save_ability
        and isinstance(checkpoint.get('save_result'), dict) and checkpoint['save_result'] == saves.get(target_id)
        and isinstance(checkpoint.get('save_damage'), dict) and bool(checkpoint.get('components')))


async def refresh_area_checkpoint(db, sequence, checkpoint, target_id, arguments):
    from services.combat_core_spell_service import resolve_target
    from services.combat_evasion_service import resolve_save_damage
    from services.combat_spell_damage_component_service import resolve_spell_damage_components, apply_save_to_damage_components
    if checkpoint.get('reaction_type') == 'cutting_words_damage':
        checkpoint['defense_offered'] = True
        checkpoint['shared_cutting_words'] = int(checkpoint['reaction_effect'].get('cutting_words', {}).get('roll', 0))
    elif checkpoint.get('resolved'):
        checkpoint['defense_offered'] = True
    shared = sequence['shared_damage']
    # D2: keep each paid Bard roll, but only the greatest reduces this shared roll.
    reduction = max([int(c.get('shared_cutting_words', 0))
        for c in sequence.get('checkpoints', {}).values()] +
        [int(c.get('roll', 0)) for c in (sequence.get('cutting_words') or {}).get('choices', [])] + [0])
    shared['reduction'] = min(shared['raw'], reduction)
    amount = max(0, shared['raw'] - reduction)
    if checkpoint.get('enemy_absorb_effect'):
        # Keep the precise post-save components offered to the paid NPC reaction.
        # At injury time the shared primitive applies resistance to those components.
        if checkpoint.get('raw_damage_effective') != amount:
            raise HTTPException(409, '原区域法术的共享伤害已改变，请刷新。')
        checkpoint['defense_offered'] = True
        return
    target = await resolve_target(db, arguments['enemies'], target_id)
    save = deepcopy(arguments['resolved_saves'][target_id])
    components = resolve_spell_damage_components(arguments['spell_name'], arguments['spell'],
        dice_detail=shared['dice'], total_damage=shared['raw'])
    ice_storm = 'cutting_words_damage_order' in sequence
    if ice_storm and reduction:
        order = sequence['cutting_words_damage_order']
        if order not in ('bludgeoning', 'cold'):
            raise HTTPException(409, '原冰风暴缺少已确定的伤害分配规则。')
        components.sort(key=lambda component: component['damage_type'] != order)
    remaining = reduction
    for component in components:
        removed = min(component['damage'], remaining)
        component['damage'] -= removed
        remaining -= removed
    save_ability = arguments['spell']['save']
    half_on_save = bool(arguments['spell'].get('half_on_save'))
    saved_components = apply_save_to_damage_components(components, save_result=save,
        save_ability=save_ability, half_on_save=half_on_save, target=target)
    save_damage = resolve_save_damage(amount, save_result=save, save_ability=save_ability,
        half_on_save=half_on_save, target=target)
    if ice_storm:
        save_damage['damage'] = sum(component['damage'] for component in saved_components)
    checkpoint.update(rolled=True, shared_damage_roll=True, area_shared_cutting_words_complete=True,
        raw_damage=shared['raw'], raw_damage_effective=amount,
        dice_detail=deepcopy(shared['dice']), save_result=save, save_ability=save_ability, half_on_save=half_on_save,
        raw_components=deepcopy(components), components=deepcopy(saved_components),
        save_damage=save_damage)
    if checkpoint.get('reaction_type') == 'cutting_words_damage':
        checkpoint['reduced_components'] = deepcopy(saved_components)
    if checkpoint.get('incoming'):
        checkpoint['incoming']['incoming_damage'] = checkpoint['save_damage']['damage']
        event = checkpoint['incoming']['events'][0]
        event.update(damage=checkpoint['save_damage']['damage'], damage_components=deepcopy(saved_components))


async def after_area_damage(db, *, session, combat, caster, pending, spell, cast_state, checkpoint, application,
        family=None, stage_hook=None, returns_hook=None):
    from models import Character
    from services.combat_concentration_service import do_concentration_check
    from services.combat_ray_concentration_service import finish_ray_concentration
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    sequence = pending['area_sequence']
    target_id = area_target(pending)
    target = await db.get(Character, target_id)
    from services.combat_core_spell_service import field
    caster_id, caster_name = str(field(caster, 'id')), field(caster, 'name')
    ready = cast_state['origin'].get('ready_action')
    origin = {'family': family or ('area_ready' if ready else 'area'), 'source': 'area_spell_damage', 'caster_id': caster_id,
        'target_id': target_id, 'target_index': sequence['index'], 'target_total': len(sequence['targets'])}
    if ready:
        origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or ready['target_id'])
    if target is None:
        enemies = list((session.game_state or {}).get('enemies') or [])
        enemy = next((row for row in enemies if str(row.get('id')) == target_id), None)
        if enemy is None:
            raise HTTPException(409, '区域法术原伤害目标已丢失，请刷新。')
        if not checkpoint.get('concentration_started'):
            from services.combat_enemy_damage_service import apply_enemy_injury
            checkpoint['concentration_started'] = True
            settled = await apply_enemy_injury(db, session=session, combat=combat,
                enemy=enemy, enemies=enemies, damage=application.target_state['damage'],
                injury=application.target_state['damage_result'])
            checkpoint['application']['target_state'].update(deepcopy(settled['target_state']))
            if settled['concentration_check']:
                checkpoint['application']['dice_detail']['concentration_check'] = deepcopy(settled['concentration_check'])
        if returns_hook:
            await returns_hook()
        else:
            from services.combat_banishment_return_ray_service import stage_ray_returns
            await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, origin=cast_state['origin'])
        return
    if not checkpoint.get('concentration_started'):
        checkpoint['concentration_started'] = True
        log = await do_concentration_check(target, application.target_state['damage'], str(session.id),
            session=session, combat=combat, continuation=origin, context='区域法术伤害后的专注豁免')
        await finish_ray_concentration(db, session, combat, target, checkpoint, log, caster_id)
    prompt = get_turn_state(combat, target_id).get('pending_indomitable') or {}
    saved = prompt.get('continuation') or {}
    if all(saved.get(key) == value for key, value in origin.items()):
        prompt.update(damage_applied=True, applied_damage=application.target_state['damage'])
        state = get_turn_state(combat, target_id)
        state['pending_indomitable'] = prompt
        save_turn_state(combat, target_id, state)
    else:
        prompt = None
    if not prompt:
        from services.combat_banishment_return_ray_service import stage_ray_returns
        if returns_hook:
            await returns_hook()
        else:
            await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, origin=cast_state['origin'])
        from services.combat_ray_aftermath_service import advance_ray_aftermath
        prompt = await advance_ray_aftermath(db, session=session, combat=combat,
            checkpoint=checkpoint, application=application, origin=origin,
            caster_name=caster_name, spell_name=pending['spell_name'], spell=spell)
        if not prompt:
            if returns_hook:
                await returns_hook()
            else:
                await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                    pending=pending, spell=spell, origin=cast_state['origin'])
    if prompt:
        if stage_hook:
            return await stage_hook(prompt)
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)
