"""Saved one-hit spell injury, independent rider, concentration and aftermath.

Only new explicitly marked casts use this adapter. A single_attack owns one
target and receipt history; it is neither a ray allocation nor an Acid sequence.
"""
from copy import deepcopy
from uuid import uuid4
from fastapi import HTTPException


def is_single_spell(spell):
    return spell.get('rules_version', '5e_2014') == '5e_2014' and spell.get('name_en') in {'Chromatic Orb', 'Ray of Sickness', 'Fire Bolt'}


def _fire_bolt_dice(character_level):
    return f'{1 + sum(character_level >= threshold for threshold in (5, 11, 17))}d10'


def bind_fire_bolt_damage(spell, character_level):
    """Freeze a new creature cast's total-level growth; never repair paid facts."""
    if (spell.get('name_en') != 'Fire Bolt' or spell.get('level') != 0
            or spell.get('rules_version', '5e_2014') != '5e_2014'
            or type(character_level) is not int or character_level < 1):
        raise HTTPException(409, '火焰射线的施法等级事实不完整，请核实存档。')
    bound = deepcopy(spell)
    dice = _fire_bolt_dice(character_level)
    bound.update(damage_dice=dice, damage_type='fire', fire_bolt_damage_snapshot={
        'version': 1, 'character_level': character_level, 'damage_dice': dice, 'damage_type': 'fire'})
    return bound


def require_fire_bolt_damage(spell):
    """Validate the original saved cantrip facts without consulting live state."""
    saved = spell.get('fire_bolt_damage_snapshot')
    level = saved.get('character_level') if isinstance(saved, dict) else None
    if (spell.get('name_en') != 'Fire Bolt' or spell.get('level') != 0
            or spell.get('rules_version', '5e_2014') != '5e_2014'
            or not isinstance(saved, dict) or type(saved.get('version')) is not int
            or saved['version'] != 1 or type(level) is not int or level < 1
            or saved.get('damage_dice') != _fire_bolt_dice(level)
            or spell.get('damage_dice') != saved['damage_dice']
            or saved.get('damage_type') != 'fire' or spell.get('damage_type') != 'fire'):
        raise HTTPException(409, '原火焰射线伤害事实不完整，请核实存档。')
    return deepcopy(saved)


def _ai_d8_cantrip_dice(character_level):
    from services.cantrip_scaling_service import cantrip_damage_dice
    return cantrip_damage_dice({'type': 'damage', 'level': 0,
        'cantrip_scale': {'1': '1d8', '5': '2d8', '11': '3d8', '17': '4d8'}}, character_level)


def bind_ai_frost_damage(spell, character_level):
    """Freeze a newly selected Ray of Frost cast's damage and total level."""
    if (spell.get('name_en') != 'Ray of Frost' or type(spell.get('level')) is not int
            or spell['level'] != 0 or spell.get('type') != 'damage'
            or spell.get('rules_version', '5e_2014') != '5e_2014'
            or type(character_level) is not int or character_level < 1):
        raise HTTPException(409, '霜能射线的施法等级事实不完整，请核实存档。')
    bound = deepcopy(spell)
    dice = _ai_d8_cantrip_dice(character_level)
    bound.update(damage_dice=dice, damage_type='cold', ray_of_frost_damage_snapshot={
        'version': 1, 'character_level': character_level, 'damage_dice': dice, 'damage_type': 'cold'})
    return bound


def require_ai_frost_damage(spell):
    """Reject missing or inconsistent paid facts; never recover them from live level."""
    saved = spell.get('ray_of_frost_damage_snapshot')
    level = saved.get('character_level') if isinstance(saved, dict) else None
    if (spell.get('name_en') != 'Ray of Frost' or type(spell.get('level')) is not int
            or spell['level'] != 0 or spell.get('type') != 'damage'
            or spell.get('rules_version', '5e_2014') != '5e_2014'
            or not isinstance(saved, dict) or type(saved.get('version')) is not int
            or saved['version'] != 1 or type(level) is not int or level < 1
            or saved.get('damage_dice') != _ai_d8_cantrip_dice(level)
            or spell.get('damage_dice') != saved['damage_dice']
            or saved.get('damage_type') != 'cold' or spell.get('damage_type') != 'cold'):
        raise HTTPException(409, '原霜能射线伤害事实不完整，请核实存档。')
    return deepcopy(saved)


AI_HIT_CANTRIP_DAMAGE_TYPES = {'Chill Touch': 'necrotic', 'Shocking Grasp': 'lightning'}
AI_HIT_CANTRIP_DAMAGE = 'ai_hit_cantrip_damage_snapshot'


def bind_ai_hit_cantrip_damage(spell, character_level):
    damage_type = AI_HIT_CANTRIP_DAMAGE_TYPES[spell['name_en']]
    dice = _ai_d8_cantrip_dice(character_level)
    return {**spell, 'damage_dice': dice, 'damage_type': damage_type, AI_HIT_CANTRIP_DAMAGE: {
        'version': 1, 'character_level': character_level, 'damage_dice': dice, 'damage_type': damage_type}}


def require_ai_hit_cantrip_damage(spell):
    saved = spell.get(AI_HIT_CANTRIP_DAMAGE)
    level = saved.get('character_level') if isinstance(saved, dict) else None
    damage_type = AI_HIT_CANTRIP_DAMAGE_TYPES.get(spell.get('name_en'))
    if (not damage_type or spell.get('level') != 0 or spell.get('type') != 'damage'
            or spell.get('rules_version', '5e_2014') != '5e_2014'
            or not isinstance(saved, dict) or saved.get('version') != 1
            or type(level) is not int or level < 1
            or saved.get('damage_dice') != _ai_d8_cantrip_dice(level)
            or spell.get('damage_dice') != saved['damage_dice']
            or saved.get('damage_type') != damage_type or spell.get('damage_type') != damage_type):
        raise HTTPException(409, '原戏法的等级或伤害记录已改变，请刷新。')
    return saved


def single_target(pending):
    return str((pending.get('single_attack') or {}).get('target_id') or pending.get('spell_target') or (pending.get('target_ids') or [''])[0])


def new_single_attack(target_id):
    return {'version': 1, 'hit_id': str(uuid4()), 'target_id': str(target_id), 'reactions': []}


async def populate_single_miss_target(db, *, application, target_id, enemies):
    """Publish a blocked hit's current defender state without creating an injury."""
    if application.target_state is not None:
        return
    from services.combat_core_spell_service import resolve_target
    from services.combat_enemy_damage_service import enemy_target_state
    from services.combat_temporary_hp_service import build_character_target_state
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    target = await resolve_target(db, enemies, target_id)
    if target is None:
        return
    if isinstance(target, dict):
        state = enemy_target_state(target)
    else:
        state = {**build_character_target_state(target), 'target_name': target.name,
            'spell_slots': dict(target.spell_slots or {}),
            'condition_durations': deepcopy(target.condition_durations or {}),
            'temporary_hp': get_temporary_hp(target), 'wild_shape_hp': get_wild_shape_hp(target)}
    application.target_state = {**state, 'damage': 0}
    application.target_new_hp = state['new_hp']


def resolve_single_damage(pending, spell, *, resolved_saves=None):
    """Use the paid declaration's facts even before its first damage roll."""
    if pending.get('blight_spell_policy') == 1:
        from services.combat_blight_cast_service import saved_blight_cast
        from services.combat_blight_service import resolve_blight_damage
        return resolve_blight_damage(saved_blight_cast(pending), pending.get('blight_target_facts'))
    if pending.get('toll_spell_policy') == 1:
        from services.combat_toll_cast_service import saved_toll_cast
        from services.combat_toll_the_dead_service import resolve_toll_damage
        save = (resolved_saves or {}).get(single_target(pending))
        if not isinstance(save, dict) or type(save.get('success')) is not bool:
            raise HTTPException(409, '原亡者丧钟缺少已结算的感知豁免。')
        if save['success']:
            return 0, {'spell_name': 'Toll the Dead', 'total': 0, 'damage_roll_available': False}
        damage, detail = resolve_toll_damage(saved_toll_cast(pending), pending.get('toll_target_facts'))
        return damage, {**detail, 'spell_name': 'Toll the Dead'}
    if spell.get('name_en') == 'Chromatic Orb':
        from services.combat_chromatic_orb_service import resolve_chromatic_orb_damage
        return resolve_chromatic_orb_damage(pending.get('chromatic_orb_plan'))
    if spell.get('name_en') == 'Fire Bolt':
        saved = require_fire_bolt_damage(spell)
        from services.dnd_rules import roll_dice
        base = roll_dice(saved['damage_dice'])
        amount = base['total']
        return amount, {'base_roll': base, 'extra_rolls': [], 'total': amount,
            'damage_components': [{'damage': amount, 'damage_type': 'fire', 'magical': True}]}
    if spell.get('name_en') == 'Ray of Frost':
        saved = require_ai_frost_damage(spell)
        from services.dnd_rules import roll_dice
        base = roll_dice(saved['damage_dice'])
        amount = base['total']
        return amount, {'base_roll': base, 'extra_rolls': [], 'total': amount,
            'damage_components': [{'damage': amount, 'damage_type': 'cold', 'magical': True}]}
    if spell.get('name_en') in AI_HIT_CANTRIP_DAMAGE_TYPES:
        saved = require_ai_hit_cantrip_damage(spell)
        from services.dnd_rules import roll_dice
        base = roll_dice(saved['damage_dice'])
        amount = base['total']
        return amount, {'base_roll': base, 'extra_rolls': [], 'total': amount,
            'damage_components': [{'damage': amount, 'damage_type': saved['damage_type'], 'magical': True}]}
    if (spell.get('name_en') != 'Ray of Sickness' or spell.get('level') != 1
            or not spell.get('damage_dice') or not spell.get('upcast_dice')):
        raise HTTPException(409, '原单次法术伤害事实不完整，请核实存档。')
    from services.dnd_rules import roll_dice
    base = roll_dice(spell['damage_dice'])
    extra = [roll_dice(spell['upcast_dice']) for _ in range(max(0, pending['spell_level'] - spell['level']))]
    amount = base['total'] + sum(row['total'] for row in extra)
    return amount, {'base_roll': base, 'extra_rolls': extra, 'total': amount,
        'damage_components': [{'damage': amount, 'damage_type': spell['damage_type'], 'magical': True}]}


async def refresh_single_results(db, *, session, pending, enemies):
    checkpoint = pending.get('single_damage') or {}
    application = checkpoint.get('application') or {}
    state = application.get('target_state')
    if not state:
        return
    from services.combat_core_spell_service import resolve_target
    target = await resolve_target(db, enemies, single_target(pending))
    if target is not None:
        from services.combat_temporary_hp_service import build_character_target_state
        if not isinstance(target, dict):
            state.update(build_character_target_state(target), condition_durations=deepcopy(target.condition_durations or {}))
        else:
            state.update(new_hp=target.get('hp_current'), conditions=deepcopy(target.get('conditions') or []),
                condition_durations=deepcopy(target.get('condition_durations') or {}))
        application['target_new_hp'] = state.get('new_hp')


async def apply_single_rider(db, *, session, combat, caster, pending, spell, cast_state, checkpoint, application,
        family=None, stage_hook=None):
    if spell.get('name_en') != 'Ray of Sickness' or checkpoint.get('rider_applied'):
        return
    from services.combat_ray_sickness_service import apply_ray_sickness_poison, advance_ray_sickness_save
    from services.combat_core_spell_service import field
    origin = {**deepcopy(cast_state['origin']), 'single_rider': True,
        'single_family': family or ('single_ready' if cast_state['origin'].get('ready_action') else 'single'),
        'caster_id': str(field(caster, 'id')), 'hit_id': pending['single_attack']['hit_id']}
    dc = (cast_state.get('spell_context') or {}).get('spell_save_dc', pending.get('spell_save_dc'))
    phase, prompt = await advance_ray_sickness_save(db, session=session, combat=combat,
        caster_id=str(field(caster, 'id')), target_id=single_target(pending),
        enemies=list((session.game_state or {}).get('enemies') or []), spell_name=pending['spell_name'],
        spell=spell, spell_save_dc=dc, origin=origin, phase=checkpoint.get('rider_save_phase'))
    checkpoint['rider_save_phase'] = phase
    checkpoint['rider_save_origin'] = origin
    if prompt:
        prompt.update(damage_applied=True, applied_damage=application.target_state['damage'])
        if stage_hook:
            await stage_hook(prompt)
        else:
            from services.combat_spell_hit_reaction_service import stage_spell_hit
            await stage_spell_hit(db, session=session, combat=combat, caster=caster,
                pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)
        raise HTTPException(409, '未能保存原法术的豁免选择。')
    save = phase['results'][single_target(pending)]
    state = await apply_ray_sickness_poison(db, session=session, combat=combat,
        target_id=single_target(pending), enemies=list((session.game_state or {}).get('enemies') or []),
        caster_id=str(field(caster, 'id')), spell_name=pending['spell_name'], spell=spell,
        spell_level=pending['spell_level'], save_result=save, hit_instance_id=pending['single_attack']['hit_id'])
    checkpoint['rider_applied'] = True
    application.dice_detail['condition_save'] = deepcopy(save)
    if state:
        application.target_state.update(state)
    checkpoint['application']['dice_detail'] = deepcopy(application.dice_detail)
    checkpoint['application']['target_state'] = deepcopy(application.target_state)


async def apply_character_single(db, *, pending, cast_state, caster, **kwargs):
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    from services.combat_spell_application_service import apply_confirmed_spell_effects
    session, combat, spell = kwargs['session'], kwargs['combat'], kwargs['spell']
    if (pending.get('blight_target_facts') or {}).get('branch') == 'unaffected':
        return await apply_unaffected_blight(db, pending=pending, spell=spell, enemies=kwargs['enemies'])
    pending['single_cast_state'] = deepcopy(cast_state)
    checkpoint = pending.setdefault('single_damage', {})
    async def defense(saved):
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, damage_checkpoint=saved)
    async def aftermath(saved, application):
        await after_single_damage(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, checkpoint=saved, application=application)
    kwargs.update(damage_checkpoint=checkpoint, before_damage=defense, after_damage=aftermath,
        defer_concentration=True, defer_enemy_concentration=True, defer_control_damage_save=True)
    kwargs['resolve_damage'] = lambda *_args: resolve_single_damage(
        pending, spell, resolved_saves=kwargs.get('resolved_saves'))
    result = await apply_confirmed_spell_effects(db, **kwargs)
    if kwargs.get('attack_hit') is False:
        await populate_single_miss_target(db, application=result,
            target_id=single_target(pending), enemies=kwargs['enemies'])
    if checkpoint.get('application'):
        for key, value in checkpoint['application'].items():
            setattr(result, key, deepcopy(value))
    return result


async def apply_unaffected_blight(db, *, pending, spell, enemies):
    from services.combat_spell_application_service import SpellApplicationResult
    _, detail = resolve_single_damage(pending, spell)
    detail['mechanical_summary'] = '目标不受枯萎术影响。'
    application = SpellApplicationResult(dice_detail=detail)
    await populate_single_miss_target(db, application=application, target_id=single_target(pending), enemies=enemies)
    return application


async def after_single_damage(db, *, session, combat, caster, pending, spell, cast_state, checkpoint, application,
        family=None, stage_hook=None, returns_hook=None):
    from models import Character
    from services.combat_concentration_service import do_concentration_check
    from services.combat_ray_concentration_service import finish_ray_concentration
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.combat_spell_hit_reaction_service import stage_spell_hit
    sequence = pending['single_attack']
    target_id = single_target(pending)
    target = await db.get(Character, target_id)
    from services.combat_core_spell_service import field
    caster_id, caster_name = str(field(caster, 'id')), field(caster, 'name')
    ready = cast_state['origin'].get('ready_action')
    origin = {'family': family or ('single_ready' if ready else 'single'), 'source': 'single_spell_damage', 'caster_id': caster_id,
        'target_id': target_id, 'hit_id': sequence['hit_id'], 'target_index': 0, 'target_total': 1}
    if ready:
        origin['movement_owner_id'] = str(ready.get('_movement_owner_id') or ready['target_id'])

    async def suspend(prompt):
        await refresh_single_results(db, session=session, pending=pending,
            enemies=list((session.game_state or {}).get('enemies') or []))
        if stage_hook:
            return await stage_hook(prompt)
        await stage_spell_hit(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, cast_state=cast_state, after_prompt=prompt)

    if target is not None:
        from services.combat_control_damage_choice_service import advance_control_damage_choice
        saved_target = checkpoint['application']['target_state']
        control_prompt = await advance_control_damage_choice(db, session=session, combat=combat,
            character=target, checkpoint=checkpoint, origin=origin, target_state=saved_target)
        if control_prompt:
            return await suspend(control_prompt)
        application.target_state.update(saved_target)
    await apply_single_rider(db, session=session, combat=combat, caster=caster, pending=pending, spell=spell,
        cast_state=cast_state, checkpoint=checkpoint, application=application, family=family, stage_hook=stage_hook)

    if target is None:
        enemies = list((session.game_state or {}).get('enemies') or [])
        enemy = next((row for row in enemies if str(row.get('id')) == target_id), None)
        if enemy is None:
            raise HTTPException(409, '单次法术攻击原伤害目标已丢失，请刷新。')
        if not checkpoint.get('concentration_started'):
            from services.combat_enemy_damage_service import apply_enemy_injury
            checkpoint['concentration_started'] = True
            settled = await apply_enemy_injury(db, session=session, combat=combat,
                enemy=enemy, enemies=enemies, damage=application.target_state['damage'],
                injury=application.target_state['damage_result'])
            checkpoint['application']['target_state'].update(deepcopy(settled['target_state']))
            if settled['concentration_check']:
                checkpoint['application']['dice_detail']['concentration_check'] = deepcopy(settled['concentration_check'])
        await refresh_single_results(db, session=session, pending=pending, enemies=enemies)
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
            session=session, combat=combat, continuation=origin, context='单次法术攻击伤害后的专注豁免')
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
    await refresh_single_results(db, session=session, pending=pending,
        enemies=list((session.game_state or {}).get('enemies') or []))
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
            caster_name=caster_name, spell_name=pending['spell_name'], spell=spell,
            attack_roll=pending.get('attack_roll'))
        if not prompt:
            if returns_hook:
                await returns_hook()
            else:
                await stage_ray_returns(db, session=session, combat=combat, caster=caster,
                    pending=pending, spell=spell, origin=cast_state['origin'])
    if prompt:
        await suspend(prompt)


def _require_single_damage_choice(combat, character, req, continuation):
    from services.combat_ray_concentration_service import load_ray_frame
    from services.combat_death_save_service import turn_token
    frame, context, pending = load_ray_frame(combat, continuation)
    ai = continuation['family'] == 'single_ai'
    identity = pending if ai else frame
    sequence = pending.get('single_attack') or {}
    checkpoint = pending.get('single_damage') or {}
    if (req.pending_spell_id or req.target_id not in {None, str(character.id)}
            or req.combat_id != str(combat.id) or identity.get('combat_id') != str(combat.id)
            or frame.get('turn_token') != turn_token(combat)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or sequence.get('target_id') != str(character.id)
            or sequence.get('hit_id') != continuation.get('hit_id')
            or continuation['target_index'] != 0 or not checkpoint.get('application')):
        raise HTTPException(409, '原单目标法术伤害事件已改变，请刷新。')
    return frame, context, pending, checkpoint


def require_single_concentration(combat, character, req, continuation):
    frame, _, pending, checkpoint = _require_single_damage_choice(combat, character, req, continuation)
    if not checkpoint.get('concentration_started'):
        raise HTTPException(409, '原单目标法术的专注选择已改变，请刷新。')
    return frame, pending, checkpoint


async def resolve_single_control_save(db, *, session, combat, character, req, prompt, user_id):
    from api.combat._shared import _project_combat_event_for_user
    from services.combat_control_damage_choice_service import accept_control_damage_choice
    from services.combat_ray_concentration_service import continue_ray_frame
    origin = prompt['continuation']
    frame, context, pending, checkpoint = _require_single_damage_choice(combat, character, req, origin)
    save = accept_control_damage_choice(combat, character, req, checkpoint, prompt)
    response = await continue_ray_frame(db, session=session, combat=combat, character=character,
        req=req, origin=origin, frame=frame, context=context, pending=pending, save=save,
        effect={'type': 'condition_damage_save_choice', 'save': deepcopy(save)}, user_id=user_id)
    return await _project_combat_event_for_user(db, session, user_id, response)


def require_single_rider(combat, character, req, continuation):
    from services.combat_ray_concentration_service import load_ray_frame
    from services.combat_death_save_service import turn_token
    saved_origin = continuation['origin']
    origin = {'family': saved_origin['single_family'], 'caster_id': saved_origin['caster_id'], 'target_id': str(character.id)}
    frame, context, pending = load_ray_frame(combat, origin)
    checkpoint = pending.get('single_damage') or {}
    identity = pending if origin['family'] == 'single_ai' else frame
    if (identity.get('combat_id') != str(combat.id) or frame.get('turn_token') != turn_token(combat)
            or identity.get('pending_reaction_id') != req.pending_reaction_id
            or (pending.get('single_attack') or {}).get('hit_id') != saved_origin.get('hit_id')
            or single_target(pending) != str(character.id)
            or checkpoint.get('rider_save_phase') != continuation['phase']
            or checkpoint.get('rider_save_origin') != saved_origin or not checkpoint.get('application')):
        raise HTTPException(409, '原命中附效的豁免选择已改变，请刷新。')
    return origin, frame, context, pending, checkpoint


async def resume_single_rider(db, *, session, combat, character, req, continuation, save, user_id=None, bardic_choice=False):
    from services.combat_ray_concentration_service import continue_ray_frame
    from services.combat_spell_save_phase_service import accept_spell_save_choice
    origin, frame, context, pending, checkpoint = require_single_rider(combat, character, req, continuation)
    phase = accept_spell_save_choice(continuation, save)
    if bardic_choice:
        phase.setdefault('bardic_choices', {})[str(character.id)] = True
        phase['pending_target'] = str(character.id)
    checkpoint['rider_save_phase'] = phase
    if origin['family'] == 'single_ai':
        frame['hit_resolution'] = pending
    elif origin['family'] == 'single_ready':
        context['pending'] = pending
    elif origin['family'] == 'single_ready_ai':
        context = pending
    effect = {'hit_blocked': False, 'condition_save': deepcopy(save)}
    response = await continue_ray_frame(db, session=session, combat=combat, character=character,
        req=req, origin=origin, frame=frame, context=context, pending=pending, effect=effect,
        user_id=user_id, save=save)
    from api.combat._shared import _project_combat_event_for_user
    return await _project_combat_event_for_user(db, session, user_id, response)


async def resume_single_concentration(db, *, session, combat, character, req, continuation, save, user_id=None):
    from models import Character
    from services.combat_concentration_absence_service import finish_saved_damage_concentration
    from services.combat_ray_concentration_service import finish_ray_concentration
    from api.combat._shared import _project_combat_event_for_user
    frame, pending, checkpoint = require_single_concentration(combat, character, req, continuation)
    _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
    await finish_ray_concentration(db, session, combat, character, checkpoint, log, continuation['caster_id'])
    caster = await db.get(Character, continuation['caster_id'])
    if continuation.get('family') == 'single_ai':
        from services.combat_ai_spell_save_decision_service import resume_paid_ai_cast
        frame['hit_resolution'] = pending
        response = await resume_paid_ai_cast(db, session=session, combat=combat, character=character,
            req=req, saved=frame, caster_id=continuation['caster_id'], user_id=user_id,
            effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)}, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    if continuation.get('family') in {'single_ready', 'single_ready_ai'}:
        from services.combat_ray_concentration_service import continue_ray_frame
        context = deepcopy(frame['context'])
        if continuation.get('family') == 'single_ready':
            context['pending'] = pending
        else:
            context = pending
        # Use the saved movement-parent boundary: consume this old Ready frame
        # before resuming, so completion cannot carry it back in turn_state.
        # Any subsequent target choice installs its own fresh frame normally.
        response = await continue_ray_frame(db, session=session, combat=combat, character=character,
            req=req, effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)},
            frame=frame, context=context, pending=pending, origin=continuation,
            user_id=user_id, save=save)
        return await _project_combat_event_for_user(db, session, user_id, response)
    response = await resume_single_reaction(db, session=session, combat=combat, caster=caster,
        character=character, pending=pending, req=req, cast_state=frame['cast_state'],
        effect={'save': deepcopy(save), 'concentration_check': deepcopy(log.dice_result)})
    return await _project_combat_event_for_user(db, session, user_id, response)


async def resume_single_reaction(db, *, session, combat, caster, character, pending, req, effect, cast_state):
    from services.combat_ray_spell_service import remember_ray_choice, sync_ray_choice_receipts
    from services.combat_reaction_command_service import reaction_command_payload
    from services.combat_spell_confirm_service import confirm_pending_spell
    from services.combat_spell_hit_reaction_service import SpellHitPending
    from services.combat_spell_save_phase_service import SpellSavePending
    from services.combat_confirmed_spell_response_service import build_confirmed_spell_response, build_waiting_spell_response
    from services.combat_banishment_return_ray_service import RayReturnPending, ray_return_event, decorate_ray_return
    from services.combat_command_service import remember_combat_response
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_turn_state_service import get_turn_state, save_turn_state
    from services.state_revision_service import commit_revisioned
    from api.combat._shared import _broadcast_combat
    origin, sequence = cast_state['origin'], pending['single_attack']
    remember_ray_choice(sequence, {'actor_id': str(character.id), 'key': f'reaction:{req.pending_reaction_id}',
        'payload': reaction_command_payload(req), 'pending_reaction_id': req.pending_reaction_id,
        'effect': deepcopy(effect), 'kind': req.reaction_type})
    state = get_turn_state(combat, caster.id)
    state.pop('pending_spell_hit', None)
    save_turn_state(combat, caster.id, state)
    pending['hit_resolution'] = deepcopy(cast_state)
    try:
        confirmed = await confirm_pending_spell(db, session_id=session.id, session=session, combat_obj=combat,
            caster=caster, caster_entity_id=str(caster.id), pending=pending, spell=cast_state['spell'],
            state=session.game_state or {}, enemies=list((session.game_state or {}).get('enemies', [])),
            damage_values=None, check_combat_outcome_func=check_and_cleanup_combat_outcome)
        response, event = build_confirmed_spell_response(db, session=session, combat=combat, caster=caster, confirmed=confirmed)
        response.update(pending_save=False, pending_defense=False, pending_concentration=False,
            pending_after_damage=False, reaction_prompt=None, pending_spell_id=pending['pending_spell_id'])
        from services.combat_banishment_return_spell_service import begin_spell_return
        response, event = await begin_spell_return(db, session=session, combat=combat, caster=caster,
            origin=origin, response=response, event=event)
    except (SpellHitPending, SpellSavePending) as waiting:
        response, event = build_waiting_spell_response(session=session, combat=combat, caster=caster,
            pending=pending, prompt=waiting.prompt)
    except RayReturnPending as waiting:
        response = waiting.response
        event = ray_return_event(caster, response)
    response = await decorate_ray_return(db, session, combat, pending, response, prompt=event.reaction_prompt)
    remember_combat_response(session, key=origin['receipt_key'], combat_id=str(combat.id),
        actor_id=str(caster.id), payload=origin['payload'], response=response)
    answers = await sync_ray_choice_receipts(db, session=session, combat=combat, caster=caster,
        sequence=sequence, response=response, prompt=event.reaction_prompt)
    await commit_revisioned(db, session, session_changed=bool(response.get('combat_over')), combat_changed=True)
    await _broadcast_combat(session, combat, event, db=db)
    return answers[f'reaction:{req.pending_reaction_id}']
