"""A finished ordinary spell and its once-rolled Wild Magic Fireball child.

The child uses the original command identity, never a second paid spell command.
Area membership is supplied by the Fireball coordinator, not inferred here.
"""
from copy import deepcopy
from dataclasses import asdict
from uuid import uuid4

from fastapi import HTTPException


def is_fireball_surge(surge):
    mechanical = (surge or {}).get('mechanical') or {}
    return (mechanical.get('type') == 'damage' and mechanical.get('range') == 'self_aoe_20ft'
        and mechanical.get('damage') == '8d6' and mechanical.get('damage_type') in {'fire', '火焰'})


async def prepare_surge_area(db, *, session, combat, caster, center, enemies, spell):
    # No alternate geometry: until the separately approved coordinator exists,
    # the outer transaction rolls back instead of inventing spread facts.
    from services.combat_area_target_service import prepare_area_spell
    return await prepare_area_spell(db, spell=spell, session=session, combat=combat,
        caster=caster, caster_id=str(caster.id), center=center, enemies=enemies)


def _parent_fingerprint(parent, plan, snapshot):
    from services.combat_command_service import combat_command_fingerprint
    return combat_command_fingerprint({'parent': {key: value for key, value in parent.items()
        if key != 'fingerprint'}, 'area_plan': plan, 'area_cast_snapshot': snapshot})


def _save_application(application):
    values = {name: deepcopy(getattr(application, name)) for name in application.__dataclass_fields__
        if name != 'concentration_logs'}
    values['concentration_logs'] = [{key: deepcopy(getattr(log, key, None)) for key in (
        'id', 'session_id', 'role', 'content', 'log_type', 'dice_result')}
        for log in application.concentration_logs]
    for log in values['concentration_logs']:
        log['id'] = log['id'] or str(uuid4())
    return values


def _load_application(saved):
    from models import GameLog
    from services.combat_spell_application_service import SpellApplicationResult
    values = deepcopy(saved)
    values['concentration_logs'] = [GameLog(**log) for log in values['concentration_logs']]
    return SpellApplicationResult(**values)


async def finish_unavailable_child(db, *, session, combat, caster, pending, spell, application,
        wild_magic, spell_resource, concentration_effect_updates, detail, check_combat_outcome_func,
        status='not_cast', reason='components_unavailable', counterspell_events=None):
    from services.combat_spell_confirm_service import finish_pending_spell
    failure = {'spell_name': '火球术', 'spell_level': 3, 'status': status,
        'reason': reason, 'detail': detail, 'damage': 0, 'target_results': [],
        **({'counterspell_events': deepcopy(counterspell_events)} if counterspell_events is not None else {})}
    wild_magic = deepcopy(wild_magic)
    wild_magic.surge = {**wild_magic.surge, 'fireball_result': failure}
    message = f'涌动火球术未产生效果：{detail}'
    wild_magic.narration_append = f'{wild_magic.narration_append or ""}\n{message}'.strip()
    wild_magic.log_content = f'{wild_magic.log_content or ""}\n{message}'.strip()
    wild_magic.log_dice_result = {**(wild_magic.log_dice_result or {}),
        'type': 'wild_magic_surge', 'fireball_result': deepcopy(failure)}
    application.dice_detail['wild_magic_fireball'] = deepcopy(failure)
    if pending.get('wild_magic_ready_parent'):
        from services.combat_wild_magic_ready_service import finish_ready_wild_magic
        return await finish_ready_wild_magic(db, session=session, combat=combat, caster=caster,
            pending=pending, wild_magic=wild_magic, application=application,
            concentration_effect_updates=concentration_effect_updates,
            check_combat_outcome_func=check_combat_outcome_func)
    return await finish_pending_spell(db, session_id=str(session.id), session=session, combat_obj=combat,
        caster=caster, caster_entity_id=str(caster.id), pending=pending, spell=spell,
        spell_application=application, enemies=list((session.game_state or {}).get('enemies', [])),
        new_slots=dict(caster.spell_slots or {}), spell_resource=spell_resource,
        concentration_effect_updates=concentration_effect_updates,
        wild_magic_resolution=wild_magic, check_combat_outcome_func=check_combat_outcome_func)


async def begin_wild_magic_fireball(db, *, session, combat, caster, pending, spell,
        application, wild_magic, spell_resource, concentration_effect_updates,
        check_combat_outcome_func):
    from services.combat_area_cast_service import capture_area_cast
    from services.combat_area_spell_service import require_area_plan
    from services.combat_death_save_service import turn_token
    from services.combat_pending_spell_service import build_pending_spell, store_pending_spell
    from services.combat_turn_state_service import get_turn_state

    cast_state = deepcopy(pending.get('wild_magic_cast_state') or {})
    origin = cast_state.get('origin') or {}
    if origin.get('source') not in {'spell_confirm', 'ready_wild_magic'} or origin.get('pending_spell_id') != pending.get('pending_spell_id'):
        raise HTTPException(409, '狂野魔法缺少原施法命令，不能重新支付或猜测母术。')
    position = (combat.entity_positions or {}).get(str(caster.id))
    if not isinstance(position, dict):
        raise HTTPException(409, '狂野魔法火球术缺少原施法者位置。')
    from services.combat_fireball_target_service import fireball_point
    center = fireball_point(position)
    # Table 07–08 fixes this child at third level. It is not an upcast or
    # a new choice from the caster's current learned/prepared spell list.
    child_spell = {'name': '火球术', 'name_en': 'Fireball', 'rules_version': '5e_2014',
        'level': 3, 'type': 'damage', 'aoe': True, 'range': 30, 'save': 'dex',
        'half_on_save': True, 'damage_type': 'fire', 'damage_dice': '8d6', 'upcast_dice': '1d6',
        'concentration': False}
    from services.spell_material_service import plan_session_spell_material, pay_spell_material, material_receipt
    try:
        material = await plan_session_spell_material(db, session, caster, child_spell,
            enemies=list((session.game_state or {}).get('enemies', [])))
        pay_spell_material(caster, material, session=session)
    except HTTPException as exc:
        if exc.status_code not in {400, 409}:
            raise
        return await finish_unavailable_child(db, session=session, combat=combat, caster=caster,
            pending=pending, spell=spell, application=application, wild_magic=wild_magic,
            spell_resource=spell_resource, concentration_effect_updates=concentration_effect_updates,
            detail=str(exc.detail), check_combat_outcome_func=check_combat_outcome_func)
    plan = await prepare_surge_area(db, session=session, combat=combat, caster=caster,
        center=center, enemies=list((session.game_state or {}).get('enemies', [])), spell=child_spell)
    require_area_plan({'area_plan': plan})
    if plan.get('kind') != 'fireball' or plan['center'] != center:
        raise HTTPException(409, '狂野魔法火球术的原爆点已改变。')
    child_snapshot = capture_area_cast(caster, child_spell, 3, derived=cast_state['derived'])
    parent = {'version': 1, 'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'caster_id': str(caster.id), 'pending': deepcopy(pending), 'spell': deepcopy(spell),
        'application': _save_application(application), 'cast_state': cast_state,
        'wild_magic': asdict(wild_magic), 'spell_resource': deepcopy(spell_resource),
        'child_material_cost': material_receipt(material),
        'concentration_effect_updates': deepcopy(concentration_effect_updates)}
    parent['fingerprint'] = _parent_fingerprint(parent, plan, child_snapshot)
    references = []
    for key in ('area_sequence', 'ray_sequence', 'missile_sequence', 'acid_sequence', 'single_attack'):
        references.extend(deepcopy((pending.get(key) or {}).get('reactions') or []))
    child = build_pending_spell(caster_id=str(caster.id), spell_name='火球术', spell_level=3,
        target_ids=list(plan['creature_ids']), is_cantrip=False, is_aoe=True,
        aoe_center=f"{center['x']}_{center['y']}", spell_type='damage', action_cost='none')
    child.update(pending_spell_id=pending['pending_spell_id'], combat_id=str(combat.id),
        turn_token=turn_token(combat), slot_already_consumed=True, cast_costs_paid=True,
        area_spell_policy=1, area_plan=deepcopy(plan), area_cast_snapshot=child_snapshot,
        material_cost=deepcopy(parent['child_material_cost']),
        wild_magic_parent=parent, area_save_choices=references,
        save_resolution={'origin': deepcopy(origin), 'phase': None, 'spell': child_spell,
            'spell_context': deepcopy(child_snapshot['spell_context']), 'spell_resource': None,
            'concentration_effect_updates': [], 'bardic': {'use': False, 'roll': None, 'target': None}})
    # The original action is now spent even while a defender's child save is
    # awaiting a choice. No outcome cleanup happens until the child finishes.
    state = get_turn_state(combat, caster.id)
    action_cost = pending.get('action_cost', 'action')
    if action_cost == 'action':
        state.update(action_used=True, leveled_action_spell_cast=not pending['is_cantrip'])
    elif action_cost == 'bonus':
        state.update(bonus_action_used=True, bonus_spell_cast=True)
    pending.clear()
    pending.update(child)
    store_pending_spell(combat, str(caster.id), state, deepcopy(pending))
    return await resume_wild_magic_fireball(db, session=session, combat=combat, caster=caster,
        pending=pending, check_combat_outcome_func=check_combat_outcome_func)


def require_wild_magic_parent(combat, caster, pending):
    from services.combat_area_cast_service import require_area_cast
    from services.combat_area_spell_service import require_area_plan
    from services.combat_death_save_service import turn_token
    parent = pending.get('wild_magic_parent') or {}
    original = parent.get('pending') or {}
    origin = (parent.get('cast_state') or {}).get('origin') or {}
    if (parent.get('version') != 1 or parent.get('combat_id') != str(combat.id)
            or parent.get('turn_token') != turn_token(combat) or parent.get('caster_id') != str(caster.id)
            or original.get('pending_spell_id') != pending.get('pending_spell_id')
            or origin.get('pending_spell_id') != pending.get('pending_spell_id')
            or origin.get('source') not in {'spell_confirm', 'ready_wild_magic'} or not origin.get('receipt_key')
            or not isinstance(origin.get('payload'), dict)
            or not isinstance(parent.get('application'), dict)
            or not is_fireball_surge((parent.get('wild_magic') or {}).get('surge'))):
        raise HTTPException(409, '狂野魔法的原母术命令已经改变，请刷新。')
    plan = require_area_plan(pending)
    snapshot = require_area_cast(pending.get('area_cast_snapshot'))
    if (plan.get('kind') != 'fireball' or snapshot['spell']['name_en'] != 'Fireball'
            or snapshot['spell_level'] != 3 or pending.get('target_ids') != plan['creature_ids']
            or (pending.get('save_resolution') or {}).get('origin') != origin):
        raise HTTPException(409, '狂野魔法的原子法术快照已经改变，请刷新。')
    if parent.get('fingerprint') != _parent_fingerprint(parent, plan, snapshot):
        raise HTTPException(409, '狂野魔法的原母术结算或子法术范围已经改变，请刷新。')
    return parent, plan, snapshot


def counter_root(combat, window):
    from types import SimpleNamespace
    from services.combat_turn_state_service import get_turn_state
    pending = get_turn_state(combat, window.caster_id).get('pending_spell') or {}
    if (pending.get('pending_spell_id') != window.pending_spell_id
            or pending.get('wild_magic_parent') != window.pending_snapshot.get('wild_magic_parent')):
        return None
    try:
        require_wild_magic_parent(combat, SimpleNamespace(id=window.caster_id), pending)
    except HTTPException:
        return None
    return pending


async def finish_countered_child(db, *, session, combat, caster, pending, window):
    from services.combat_outcome_service import check_and_cleanup_combat_outcome
    from services.combat_wild_magic_service import WildMagicResolution
    original = counter_root(combat, window)
    if original is None:
        raise HTTPException(409, '狂野魔法的原子反制窗口已经改变，请刷新。')
    parent, _, _ = require_wild_magic_parent(combat, caster, original)
    updates = deepcopy(parent['concentration_effect_updates'])
    ready_parent = parent['pending'].get('wild_magic_ready_parent')
    if ready_parent and window.cast_state.get('closing_combat'):
        from services.combat_wild_magic_ready_service import close_ready_wild_hold
        updates.extend(await close_ready_wild_hold(db, session, combat, caster, ready_parent))
    return await finish_unavailable_child(db, session=session, combat=combat, caster=caster,
        pending=deepcopy(parent['pending']), spell=deepcopy(parent['spell']),
        application=_load_application(parent['application']),
        wild_magic=WildMagicResolution(**deepcopy(parent['wild_magic'])),
        spell_resource=deepcopy(parent['spell_resource']),
        concentration_effect_updates=updates,
        status='countered' if window.outcome == 'countered' else 'cancelled',
        reason='counterspell' if window.outcome == 'countered' else 'casting_interrupted',
        detail='子火球术被反制或施法中断，母术已经产生的效果及原费用保留。',
        counterspell_events=window.events, check_combat_outcome_func=check_and_cleanup_combat_outcome)


async def resume_wild_magic_fireball(db, *, session, combat, caster, pending, check_combat_outcome_func):
    from services.combat_area_cast_service import resolve_area_damage
    from services.combat_area_spell_service import apply_area_targets
    from services.combat_spell_save_phase_service import advance_spell_save_phase, SpellSavePending
    from services.combat_pending_spell_service import store_pending_spell
    from services.combat_turn_state_service import get_turn_state
    parent, plan, snapshot = require_wild_magic_parent(combat, caster, pending)
    resolution = pending['save_resolution']
    if not pending.get('counterspell_checked'):
        from services.instant_counterspell_service import stage
        cancelled = await stage(db, session=session, combat=combat, caster=caster, pending=pending,
            cast_state={**deepcopy(resolution), 'parent_kind': 'wild_magic_fireball'})
        if cancelled is not None:
            return cancelled
    phase, prompt = await advance_spell_save_phase(db, session=session, combat=combat,
        caster_id=str(caster.id), spell_name='火球术', spell=snapshot['spell'],
        target_ids=plan['creature_ids'], spell_save_dc=snapshot['spell_context']['spell_save_dc'],
        origin=resolution['origin'], phase=resolution.get('phase'),
        enemies=list((session.game_state or {}).get('enemies', [])),
        shatter_inorganic_ids=[], area_save_cover=plan['save_cover'])
    resolution['phase'] = phase
    if prompt:
        store_pending_spell(combat, str(caster.id), get_turn_state(combat, caster.id), deepcopy(pending))
        raise SpellSavePending(prompt)
    application = await apply_area_targets(db, pending=pending, cast_state=resolution, caster=caster,
        session=session, combat=combat, session_id=str(session.id), caster_id=str(caster.id),
        enemies=list((session.game_state or {}).get('enemies', [])), target_ids=plan['creature_ids'],
        is_aoe=True, spell_type='damage', spell_name='火球术', spell_level=3,
        spell_mod=snapshot['spell_context']['spell_mod'], bonus_healing=False, spell=snapshot['spell'],
        damage_values=None, spell_save_dc=snapshot['spell_context']['spell_save_dc'],
        resolved_saves=phase['results'], resolve_damage=lambda *_: resolve_area_damage(snapshot), resolve_heal=None)
    # Re-enter only the original finisher. Its damage application and Wild
    # Magic roll are saved values, never another invocation of either engine.
    from services.combat_spell_confirm_service import finish_pending_spell
    from services.combat_wild_magic_service import WildMagicResolution
    parent_application = _load_application(parent['application'])
    if parent['pending'].get('wild_magic_ready_parent'):
        from services.combat_wild_magic_ready_service import finish_ready_wild_magic
        wild = WildMagicResolution(**deepcopy(parent['wild_magic']))
        child_result = {'spell_name': '火球术', 'spell_level': 3, 'damage': application.result_damage,
            'target_results': deepcopy(application.aoe_results), 'dice': deepcopy(application.dice_detail)}
        application.dice_detail['wild_magic_fireball'] = deepcopy(child_result)
        wild.surge = {**wild.surge, 'fireball_result': deepcopy(child_result)}
        return await finish_ready_wild_magic(db, session=session, combat=combat, caster=caster,
            pending=deepcopy(parent['pending']), wild_magic=wild, application=application,
            concentration_effect_updates=deepcopy(parent['concentration_effect_updates']),
            check_combat_outcome_func=check_combat_outcome_func)
    latest = {row['target_id']: row for row in application.aoe_results}
    # Keep each parent's original damage event, but do not publish stale HP
    # over the child's later authoritative injury on the same creature.
    for row in [parent_application.target_state, *parent_application.aoe_results]:
        if row and row.get('target_id') in latest:
            row.update({key: deepcopy(value) for key, value in latest[row['target_id']].items()
                if key in {'new_hp', 'hp_current', 'conditions', 'condition_durations', 'temporary_hp',
                    'concentration', 'life_state', 'death_saves', 'class_resources', 'spell_slots', 'wild_shape_hp'}})
    if parent_application.target_state:
        parent_application.target_new_hp = parent_application.target_state.get('new_hp')
    return await finish_pending_spell(db, session_id=str(session.id), session=session, combat_obj=combat,
        caster=caster, caster_entity_id=str(caster.id), pending=deepcopy(parent['pending']),
        spell=deepcopy(parent['spell']), spell_application=parent_application,
        enemies=list((session.game_state or {}).get('enemies', [])), new_slots=dict(caster.spell_slots or {}),
        spell_resource=deepcopy(parent['spell_resource']),
        concentration_effect_updates=deepcopy(parent['concentration_effect_updates']),
        wild_magic_resolution=WildMagicResolution(**deepcopy(parent['wild_magic'])),
        wild_magic_child=application, check_combat_outcome_func=check_combat_outcome_func)
