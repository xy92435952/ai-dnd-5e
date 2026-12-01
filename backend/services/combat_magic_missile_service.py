"""Magic Missile target plans and explicit Shield immunity, without an attack roll."""
from uuid import uuid4
from copy import deepcopy

from fastapi import HTTPException

from services.combat_spell_roll_service import AUTO_HIT_DAMAGE_SPELLS


_ABSENT_TARGET = {'cancelled': True, 'cancellation_reason': 'participant_absent', 'damage_applied': False}


def is_magic_missile(name, spell=None):
    names = [name, (spell or {}).get('name'), (spell or {}).get('name_en')]
    return any(str(value or '').strip().lower().replace('_', ' ') in AUTO_HIT_DAMAGE_SPELLS for value in names)


def normalize_magic_missile_targets(spell_level, target_ids):
    """Expand one focus target or retain every explicitly allocated dart in order."""
    if type(spell_level) is not int or not 1 <= spell_level <= 9:
        raise HTTPException(400, '魔法飞弹需要 1–9 环法术位。')
    if (not isinstance(target_ids, (list, tuple)) or not target_ids
            or any(not isinstance(identity, str) or not identity.strip() for identity in target_ids)):
        raise HTTPException(400, '请为魔法飞弹选择明确的生物目标。')
    count = spell_level + 2
    if len(target_ids) == 1:
        return list(target_ids) * count
    if len(target_ids) != count:
        raise HTTPException(400, f'请为全部 {count} 枚飞弹分配目标，或选择一个集火目标。')
    return list(target_ids)


async def prepare_magic_missile_plan(db, *, session, caster, caster_id, spell_level,
        target_ids, enemies, positions, grid):
    """Freeze a newly validated allocation; never upgrade a paid legacy cast here.

    The caller owns costs and persistence. Version 2 identifies the current
    shared-roll/per-dart policy; existing paid frames lacking it stay legacy.
    """
    from services.combat_spell_target_service import validate_creature_spell_targets
    darts = normalize_magic_missile_targets(spell_level, target_ids)
    unique = list(dict.fromkeys(darts))
    await validate_creature_spell_targets(db, session=session, caster=caster, caster_id=caster_id,
        target_ids=unique, enemies=enemies, positions=positions, grid=grid,
        spell_range=24, max_targets=len(darts), require_visible=True)
    return {'version': 2, 'spell_level': spell_level, 'dart_count': len(darts),
        'dart_target_ids': darts, 'target_ids': unique}


def shield_blocks_magic_missile(name, spell, target):
    conditions = target.get('conditions') if isinstance(target, dict) else getattr(target, 'conditions', None)
    return is_magic_missile(name, spell) and 'shield_spell' in (conditions or [])


def magic_missile_trigger(caster, target, *, spell_name):
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    return {'pending_reaction_id': str(uuid4()), 'trigger': 'magic_missile',
        'is_attack': False, 'damage_source': 'magic_missile', 'spell_name': spell_name,
        'attacker_id': str(caster.id), 'attacker_name': caster.name, 'target_id': str(target.id),
        'resolution_stage': 'before_hit_confirmation', 'incoming_damage': 0,
        'events': [{}], 'target_hp_before_damage': target.hp_current,
        'target_conditions_before_damage': list(target.conditions or []),
        'target_temporary_hp_before_damage': get_temporary_hp(target),
        'target_wild_shape_hp_before_damage': get_wild_shape_hp(target)}


def blocked_missile_result(target):
    """Report unchanged life state; never apply zero damage to a dying target."""
    from services.combat_temporary_hp_service import build_character_target_state
    from services.dnd_rules import get_temporary_hp, get_wild_shape_hp
    if isinstance(target, dict):
        state = {'target_id': str(target['id']), 'target_name': target.get('name', ''),
            'is_enemy': True, 'hp_current': target.get('hp_current', 0),
            'new_hp': target.get('hp_current', 0), 'conditions': list(target.get('conditions') or []),
            'concentration': target.get('concentration')}
    else:
        state = {**build_character_target_state(target), 'target_name': target.name,
            'is_enemy': False, 'spell_slots': dict(target.spell_slots or {}),
            'class_resources': dict(target.class_resources or {}),
            'condition_durations': dict(target.condition_durations or {}),
            'temporary_hp': get_temporary_hp(target), 'wild_shape_hp': get_wild_shape_hp(target)}
    state.update(damage=0, spell_blocked=True, blocked_by='shield', hp_after=state['hp_current'])
    return state, {'total': 0, 'spell_blocked': True, 'blocked_by': 'shield',
        'mechanical_summary': '护盾术抵消了本次魔法飞弹，未受到伤害。'}


def missile_target(pending):
    sequence = pending.get('missile_sequence') or {}
    targets = sequence.get('targets' if sequence.get('phase') in {'shields', 'defenses'} else 'darts') or []
    index = sequence.get('index', 0)
    return targets[index] if 0 <= index < len(targets) else None


def missile_shield_offered(pending, target_id):
    sequence = pending.get('missile_sequence') or {}
    checkpoint = pending.get('missile_damage') or {}
    return (sequence.get('phase') == 'shields' and checkpoint.get('target_id') == target_id
        and bool(checkpoint.get('offered')))


def missile_results(pending):
    """Current public target state, summed from immutable individual HP receipts."""
    sequence = pending.get('missile_sequence') or {}
    states = deepcopy(sequence.get('target_states') or {})
    result = []
    for target_id in sequence.get('targets') or []:
        if target_id not in states:
            continue
        damage = sum(checkpoint.get('application', {}).get('target_state', {}).get('damage', 0)
            for checkpoint in sequence.get('dart_checkpoints') or [] if checkpoint.get('target_id') == target_id)
        result.append({**states[target_id], 'damage': damage})
    return result


async def refresh_missile_results(db, *, session, pending, enemies):
    from services.combat_ai_ray_service import target_snapshot
    sequence = pending['missile_sequence']
    sequence['target_states'] = {target_id: await target_snapshot(db, session, target_id, enemies)
        for target_id in sequence['targets']}
    for target_id in sequence.get('blocked') or {}:
        sequence['target_states'][target_id].update(spell_blocked=True, blocked_by='shield')
    for target_id in sequence.get('cancelled_targets') or {}:
        sequence['target_states'][target_id].update(_ABSENT_TARGET)


def _missile_damage_checkpoint(sequence, checkpoint):
    shared = sequence['shared_damage']
    reduction = max((int(row.get('reaction_effect', {}).get('cutting_words', {}).get('roll', 0))
        for row in sequence['defense_checkpoints'].values()), default=0)
    shared['reduction'] = min(shared['raw'], reduction)
    effective = max(0, shared['raw'] - reduction)
    components = [{'damage': effective, 'damage_type': 'force', 'magical': True}]
    checkpoint.update(rolled=True, raw_damage=shared['raw'], raw_damage_effective=effective,
        shared_damage_roll=True, dice_detail=deepcopy(shared['dice']),
        save_damage={'damage': effective, 'evasion_applied': False, 'evasion_failed_half': False},
        save_result=None, save_ability=None, half_on_save=False,
        components=deepcopy(components), raw_components=deepcopy(components))
    return checkpoint


async def apply_magic_missile_targets(db, *, pending, cast_state, caster,
        before_shield_hook, before_damage_hook, after_damage_hook,
        persist_progress_hook=None, **kwargs):
    """Resolve the saved v2 cast without making its simultaneous darts into rays.

    Project rulings: one shared 1d4+1 for this cast; each dart is an independent
    damage event. All Shield/damage defenses precede every HP application; all
    HP applications precede concentration/retaliation/arrival consequences.
    Callbacks stage parent-specific durable choices in the caller's transaction.
    """
    from services.combat_spell_application_service import apply_confirmed_spell_effects, SpellApplicationResult
    from services.combat_core_spell_service import resolve_target
    from services.combat_banishment_service import is_banished
    from services.dnd_rules import roll_dice
    plan = pending.get('magic_missile_plan') or {}
    if plan.get('version') != 2:
        raise HTTPException(409, '此保存施法没有逐弹分配记录，不能改用新的飞弹结算。')
    session, combat = kwargs['session'], kwargs.get('combat')
    caller_enemies = kwargs['enemies']
    values = kwargs.get('damage_values')
    if not pending.get('missile_sequence') and values is not None:
        if (not isinstance(values, list) or len(values) != 1
                or type(values[0]) is not int or not 1 <= values[0] <= 4):
            raise HTTPException(400, '本次魔法飞弹只需要一颗 1–4 的 d4 点数。')
    sequence = pending.setdefault('missile_sequence', {
        'version': 2, 'spell_level': plan['spell_level'], 'targets': list(plan['target_ids']),
        'darts': list(plan['dart_target_ids']), 'phase': 'shields', 'index': 0,
        'damage_policy': 'shared_1d4_plus_1', 'event_policy': 'each_dart',
        'shield_checkpoints': {}, 'defense_checkpoints': {}, 'dart_checkpoints': [],
        'target_states': {}, 'reactions': [],
        'damage_values': deepcopy(values),
    })
    if (sequence['targets'] != plan['target_ids'] or sequence['darts'] != plan['dart_target_ids']
            or sequence['spell_level'] != plan['spell_level']):
        raise HTTPException(409, '魔法飞弹保存的原分配或环级已变化，请刷新。')
    pending['missile_cast_state'] = deepcopy(cast_state)
    if pending.get('missile_damage'):
        if sequence['phase'] == 'shields':
            sequence['shield_checkpoints'][missile_target(pending)] = pending['missile_damage']
        elif sequence['phase'] == 'defenses':
            sequence['defense_checkpoints'][missile_target(pending)] = pending['missile_damage']
        elif sequence['phase'] == 'aftermath':
            sequence['dart_checkpoints'][sequence['index']] = pending['missile_damage']
    if sequence['phase'] == 'shields':
        caster_absent = is_banished(caster)
        while sequence['index'] < len(sequence['targets']):
            target_id = missile_target(pending)
            checkpoint = sequence['shield_checkpoints'].setdefault(target_id, {'target_id': target_id})
            pending['missile_damage'] = checkpoint
            if not checkpoint.get('offered'):
                checkpoint['offered'] = True
                if not caster_absent:
                    await before_shield_hook(checkpoint)
            sequence['index'] += 1
        # Immunity is established for the whole simultaneous impact, before any
        # injury or aftermath can end concentration, move, or kill its source.
        # Each paid Shield can replace the enemy roster while the cast waits.
        kwargs['enemies'] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
        from services.enemy_spell_shield_counterspell_service import EFFECTS
        from services.combat_ai_ray_service import target_snapshot
        absent = {effect.get('caster_id') for effect in pending.get(EFFECTS, [])
            if effect.get('source') == 'ai_enemy_spell_shield' and effect.get('spell_family') == 'missile'
            and effect.get('cancelled_action') == 'magic_missile' and effect.get('cancelled') is True}
        sequence['blocked'] = {}
        cancelled = {}
        for target_id in sequence['targets']:
            target = await resolve_target(db, kwargs['enemies'], target_id)
            if caster_absent or target_id in absent or is_banished(target):
                state = await target_snapshot(db, session, target_id, kwargs['enemies'])
                cancelled[target_id] = {'target_state': {**state, 'damage': 0, **_ABSENT_TARGET},
                    'dice_detail': dict(_ABSENT_TARGET), 'result_damage': 0, 'target_new_hp': state['new_hp']}
                continue
            if shield_blocks_magic_missile(pending['spell_name'], kwargs['spell'], target):
                state, detail = blocked_missile_result(target)
                sequence['blocked'][target_id] = {'target_state': state, 'dice_detail': detail,
                    'result_damage': 0, 'target_new_hp': state['new_hp'], 'enemies_changed': False}
        if cancelled:
            sequence['cancelled_targets'] = cancelled
        count = len(sequence['targets'])
        if len(sequence['blocked']) + len(cancelled) == count:
            detail = {'total': 0}
            if len(cancelled) == count:
                detail.update(_ABSENT_TARGET)
            elif not cancelled:
                detail['spell_blocked'] = True
            sequence['shared_damage'] = {'raw': 0, 'dice': detail, 'reduction': 0}
        else:
            values = sequence.get('damage_values')
            if values is not None:
                if (not isinstance(values, list) or len(values) != 1
                        or type(values[0]) is not int or not 1 <= values[0] <= 4):
                    raise HTTPException(400, '本次魔法飞弹只需要一颗 1–4 的 d4 点数。')
                roll = {'notation': '1d4+1', 'rolls': list(values), 'bonus': 1, 'total': values[0] + 1}
            else:
                roll = roll_dice('1d4+1')
            sequence['shared_damage'] = {'raw': roll['total'], 'reduction': 0,
                'dice': {'base_roll': deepcopy(roll), 'extra_rolls': [], 'total': roll['total']}}
        sequence.update(phase='defenses', index=0)
    cancelled = sequence.get('cancelled_targets') or {}
    excluded = {**sequence['blocked'], **cancelled}
    if sequence['phase'] == 'defenses':
        while sequence['index'] < len(sequence['targets']):
            target_id = missile_target(pending)
            checkpoint = sequence['defense_checkpoints'].setdefault(target_id, {'target_id': target_id})
            pending['missile_damage'] = checkpoint
            _missile_damage_checkpoint(sequence, checkpoint)
            if not checkpoint.get('offered'):
                checkpoint['offered'] = True
                if target_id not in excluded and checkpoint['raw_damage_effective'] > 0:
                    await before_damage_hook(checkpoint)
            sequence['index'] += 1
        sequence['dart_checkpoints'] = [
            _missile_damage_checkpoint(sequence, {'index': index, 'target_id': target_id})
            for index, target_id in enumerate(sequence['darts'])]
        sequence.update(phase='injuries', index=0)
    if sequence['phase'] == 'injuries':
        kwargs['enemies'] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
        for checkpoint in sequence['dart_checkpoints']:
            target_id = checkpoint['target_id']
            if checkpoint.get('application'):
                continue
            if target_id in excluded:
                checkpoint['application'] = deepcopy(excluded[target_id])
                continue
            application = await apply_confirmed_spell_effects(db, **{**kwargs,
                'target_ids': [target_id], 'damage_checkpoint': checkpoint,
                'before_damage': None, 'after_damage': None,
                'defer_concentration': True, 'defer_enemy_concentration': True,
                'defer_control_damage_save': True, 'use_bardic_inspiration': False})
            checkpoint['application'] = {key: deepcopy(getattr(application, key)) for key in (
                'result_damage', 'dice_detail', 'target_state', 'target_new_hp', 'enemies_changed')}
        await refresh_missile_results(db, session=session, pending=pending, enemies=kwargs['enemies'])
        sequence.update(phase='aftermath', index=0)
    while sequence['index'] < len(sequence['darts']):
        checkpoint = sequence['dart_checkpoints'][sequence['index']]
        pending['missile_damage'] = checkpoint
        application = SpellApplicationResult(**deepcopy(checkpoint['application']))
        if not checkpoint.get('aftermath_complete'):
            if application.target_state.get('damage', 0) > 0:
                await after_damage_hook(checkpoint, application)
            checkpoint['aftermath_complete'] = True
        await refresh_missile_results(db, session=session, pending=pending,
            enemies=list((session.game_state or {}).get('enemies', kwargs['enemies'])))
        sequence['index'] += 1
        for key in ('missile_damage', 'hit_resolution', 'pending_defense', 'pending_concentration', 'pending_after_damage'):
            pending.pop(key, None)
        if persist_progress_hook:
            await persist_progress_hook(pending)
    sequence['phase'] = 'complete'
    rows = missile_results(pending)
    damage = sum(row['damage'] for row in rows)
    darts = [{'index': checkpoint['index'] + 1, 'target_id': checkpoint['target_id'],
        'damage': checkpoint['application']['target_state']['damage'],
        **({'condition_damage_save': deepcopy(checkpoint['application']['target_state']['condition_damage_save'])}
            if checkpoint['application']['target_state'].get('condition_damage_save') else {}),
        **({'spell_blocked': True, 'blocked_by': 'shield'} if checkpoint['target_id'] in sequence['blocked'] else {}),
        **(_ABSENT_TARGET if checkpoint['target_id'] in cancelled else {})}
        for checkpoint in sequence['dart_checkpoints']]
    detail = {**deepcopy(sequence['shared_damage']['dice']), 'missiles': darts,
        'target_results': rows, 'total': damage,
        'shared_damage_reduction': sequence['shared_damage']['reduction'],
        'mechanical_summary': '；'.join(
            f"{row['target_name']}：已离场，未受到飞弹伤害" if row.get('cancelled')
            else f"{row['target_name']}：护盾术抵消本次魔法飞弹，0 点伤害" if row.get('spell_blocked')
            else f"{row['target_name']}：{row['damage']} 点力场伤害" for row in rows)}
    caller_enemies[:] = list((session.game_state or {}).get('enemies', kwargs['enemies']))
    return SpellApplicationResult(result_damage=damage, target_state=rows[0], target_new_hp=rows[0].get('new_hp'),
        aoe_results=rows, dice_detail=detail, enemies_changed=any(row.get('is_enemy') for row in rows))
