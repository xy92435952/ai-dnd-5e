"""Feather Fall for server-captured, already-entered battle drops.

The caller owns the drop event, authorization, transaction and original command
receipt. This adapter never moves a falling target or applies its injury.
"""
from copy import deepcopy
from uuid import uuid4

from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint
from services.combat_core_spell_service import field
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_reaction_spell_timing_service import reaction_spell_error, record_reaction_spell
from services.combat_tactical_service import terrain_kind
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import (
    FeatherFallError, build_feather_fall_reaction_options, resolve_feather_fall_reaction,
)
from services import feather_fall_motion_service as motion
from services.feather_fall_combat_motion_service import (
    _point, _valid_cell, prepare_battle_feather_binding, register_battle_feather_motion,
)


def _turn_token(combat):
    index = combat.current_turn_index or 0
    order = combat.turn_order or []
    current = order[index] if 0 <= index < len(order) else {}
    identity = current.get('character_id') or current.get('id') or ''
    return f'{combat.round_number or 1}:{index}:{identity}'


def _battle(session, combat):
    if (not session.combat_active or combat is None or not combat.id
            or str(combat.session_id) != str(session.id)):
        raise FeatherFallError('原坠落不属于当前有效战斗。')


def _event(session, combat, event):
    _battle(session, combat)
    if (not isinstance(event, dict) or not isinstance(event.get('id'), str) or not event['id']
            or event.get('combat_id') != str(combat.id) or event.get('turn_token') != _turn_token(combat)
            or not isinstance(event.get('target_id'), str) or not event['target_id']
            or not isinstance(event.get('position'), dict) or 'z' not in event['position']
            or not motion._number(event.get('landing_z_ft'))):
        raise FeatherFallError('缺少原坠落事件、回合、目标位置或明确着地高度。')
    point = _point(event['position'])
    raw = (combat.entity_positions or {}).get(event['target_id'])
    if (not isinstance(raw, dict) or 'z' not in raw or _point(raw) != point
            or point['z'] <= event['landing_z_ft']):
        raise FeatherFallError('原坠落位置或着地高度已改变；未消耗法术费用。')
    return point


def _stamp(snapshot):
    return combat_command_fingerprint({key: value for key, value in snapshot.items() if key != 'stamp'})


def prepare_combat_feather_fall(session, combat, event, targets):
    point = _event(session, combat, event)
    targets = list(targets)
    if (len(targets) != 1 or str(field(targets[0], 'id')) != event['target_id']
            or not present_in_scene(targets[0], session)):
        raise FeatherFallError('本次地图坠落只包含原事件中的一个生物。')
    if any(cast['scope'] == motion._scope(session) and row['target_id'] == event['target_id']
           and row['protected'] and row['status'] == 'descending'
           for cast in motion._ledger(session)['casts'].values() for row in cast['targets']):
        raise FeatherFallError('目标仍在原坠落保护中，不能重启同一目标的下降期限。')
    snapshot = {'version': 1, 'session_id': str(session.id), 'scope': motion._scope(session),
        'event': deepcopy(event), 'fall_id': event['id'], 'targets': [{
            'target_id': event['target_id'], 'name': field(targets[0], 'name', '坠落者'),
            'origin': point, 'landing_z_ft': event['landing_z_ft']}]}
    snapshot['stamp'] = _stamp(snapshot)
    return snapshot


def prepare_combat_feather_fall_group(session, combat, events, targets, *, group_id, cast_id):
    """Capture the members of one already-entered step supplied by its paid parent."""
    if (not isinstance(group_id, str) or not group_id or not isinstance(cast_id, str)
            or not cast_id.startswith(f'{group_id}:') or not events):
        raise FeatherFallError('缺少原同一步坠落组或施法身份。')
    actors = {str(field(actor, 'id')): actor for actor in targets}
    seen_events, seen_targets = set(), set()
    rows = []
    for event in events:
        point = _event(session, combat, event)
        identity = event['target_id']
        actor = actors.get(identity)
        if event['id'] in seen_events or identity in seen_targets or actor is None:
            raise FeatherFallError('同一步坠落组缺少独立的原事件或目标。')
        seen_events.add(event['id'])
        seen_targets.add(identity)
        rows.append({'target_id': identity, 'event_id': event['id'],
            'name': field(actor, 'name', '坠落者'), 'origin': point,
            'landing_z_ft': event['landing_z_ft']})
    snapshot = {'version': 2, 'session_id': str(session.id), 'scope': motion._scope(session),
        'event': deepcopy(events[0]), 'events': deepcopy(events), 'fall_id': group_id,
        'cast_id': cast_id, 'targets': rows}
    snapshot['stamp'] = _stamp(snapshot)
    return snapshot


def _casting_context(session, combat, caster, snapshot, entities):
    if isinstance(caster, dict):
        from services.enemy_shield_service import _saved_enemy
        caster = _saved_enemy(session, combat, str(caster.get('id') or ''))
    if (caster is None or snapshot.get('version') not in {1, 2} or snapshot.get('stamp') != _stamp(snapshot)
            or snapshot.get('session_id') != str(session.id) or snapshot.get('scope') != motion._scope(session)
            or not present_in_scene(caster, session)):
        raise FeatherFallError('原羽落事件快照已改变。')
    identity = str(field(caster, 'id') or '')
    origin = _point((combat.entity_positions or {}).get(identity))
    binding = prepare_battle_feather_binding(session, combat)
    actors = {str(field(actor, 'id')): actor for actor in entities}
    events = snapshot['events'] if snapshot['version'] == 2 else [snapshot['event']]
    return origin, binding, actors, {event['target_id']: event for event in events}


def _available_target(session, combat, identity, snapshot, origin, binding, actors, events):
    event, target = events.get(identity), actors.get(identity)
    if event is None or target is None or not present_in_scene(target, session):
        raise FeatherFallError('请选择仍在原坠落位置的目标。')
    point = _event(session, combat, event)
    grid = combat.grid_data or {}
    if (not _valid_cell(origin, grid, binding['width'], binding['height'])
            or not _valid_cell(point, grid, binding['width'], binding['height'])
            or any(str(other_id) != identity
                   and (other.get('x'), other.get('y')) == (point['x'], point['y'])
                   for other_id, other in (combat.entity_positions or {}).items())
            or max(abs(origin['x'] - point['x']) * 5, abs(origin['y'] - point['y']) * 5,
                   abs(origin['z'] - point['z'])) > 60
            or any(terrain_kind(grid.get(cell['cell'])) in motion.SOLID
                   for cell in build_movement_path_cells(origin, point))):
        raise FeatherFallError('原坠落目标超出羽落术60尺范围或被实体障碍阻挡。')
    if any(cast['scope'] == snapshot['scope'] and row['target_id'] == identity
           and row['protected'] and row['status'] == 'descending'
           for cast in motion._ledger(session)['casts'].values() for row in cast['targets']):
        raise FeatherFallError('目标已有正在下降的羽落保护，不能重启期限。')
    return target


def _validate(session, combat, caster, snapshot, selected_ids, target_entities):
    selected = list(selected_ids or [])
    if (not 1 <= len(selected) <= 5 or len(set(selected)) != len(selected)
            or snapshot.get('version') == 1 and selected != [snapshot['event']['target_id']]):
        raise FeatherFallError('请选择一至五名不同的原坠落目标。')
    origin, binding, actors, events = _casting_context(session, combat, caster, snapshot, target_entities)
    targets = [_available_target(session, combat, identity, snapshot, origin, binding, actors, events)
        for identity in selected]
    return targets, binding


def _enemy_feather_fall_cost(session, combat, caster, reaction, component_others):
    from services.combat_action_rules_service import can_take_reaction
    from services.combat_reaction_service import SLOT_LEVELS
    from services.dnd_rules import SPELL_PREPARATION_TYPE, _normalize_class
    from services.enemy_shield_service import _saved_enemy
    from services.feather_fall_service import _material_plan, character_knows_feather_fall

    identity = str(caster.get('id') or '')
    enemy = _saved_enemy(session, combat, identity)
    if (enemy is None or not can_take_reaction(enemy) or reaction.get('reaction_used')
            or reaction_spell_error(combat, identity, reaction)):
        return None
    preparation = SPELL_PREPARATION_TYPE.get(_normalize_class(enemy.get('char_class') or ''))
    spell_source = ({**enemy, 'known_spells': [], 'spellbook': [], 'spells': []}
        if preparation in {'prepared', 'spellbook'} else enemy)
    if not character_knows_feather_fall(spell_source):
        return None
    slots = enemy.get('spell_slots')
    if not isinstance(slots, dict):
        return None
    choice = next(((key, level) for key, level in SLOT_LEVELS.items()
        if type(slots.get(key)) is int and slots[key] > 0), None)
    if choice is None:
        return None
    try:
        return enemy, choice, _material_plan(enemy, component_others)
    except FeatherFallError:
        return None


def _pay_enemy_feather_fall(session, combat, caster, targets, reaction, component_others):
    from services.combat_ai_spell_service import consume_named_spell_slot
    from services.enemy_shield_service import _persist_enemy_fields
    from services.spell_material_service import pay_spell_material

    cost = _enemy_feather_fall_cost(session, combat, caster, reaction, component_others)
    if cost is None:
        raise FeatherFallError('原施法者的羽落反应、材料或法术位已不可用。')
    enemy, (slot, level), material = cost
    paid = deepcopy(enemy)
    pay_spell_material(paid, material, session=session)
    consume_named_spell_slot(paid, slot)
    updates = {'spell_slots': paid['spell_slots']}
    if paid.get('equipment') != enemy.get('equipment'):
        updates['equipment'] = paid['equipment']
    _persist_enemy_fields(session, caster, updates, paid_slot=slot)
    caster_id = str(enemy['id'])
    record_reaction_spell(combat, caster_id, reaction)
    return {'type': 'feather_fall', 'trigger': 'fall_damage', 'spell_name': 'Feather Fall',
        'caster_id': caster_id, 'caster_name': enemy.get('name'), 'slot_level': slot, 'slot_level_number': level,
        'reaction_spent': True, 'target_ids': [str(field(target, 'id')) for target in targets],
        'target_names': [field(target, 'name', '坠落者') for target in targets]}


def combat_feather_fall_options(session, combat, caster, snapshot, *, target_entities, component_others=()):
    try:
        origin, binding, actors, events = _casting_context(session, combat, caster, snapshot, target_entities)
    except FeatherFallError:
        return []
    targets = []
    for identity in events:
        try:
            targets.append(_available_target(session, combat, identity, snapshot, origin, binding, actors, events))
        except FeatherFallError:
            continue
    if not targets:
        return []
    reaction = get_turn_state(combat, str(field(caster, 'id')))
    if isinstance(caster, dict):
        cost = _enemy_feather_fall_cost(session, combat, caster, reaction, component_others)
        if cost is None:
            return []
        _, (slot, level), _ = cost
        return [{'id': 'feather_fall', 'name': 'Feather Fall', 'type': 'feather_fall',
            'trigger': 'fall_damage', 'cost': f'{slot} spell slot + reaction', 'slot_level': slot,
            'slot_level_number': level, 'max_targets': 5,
            'target_ids': [str(field(target, 'id')) for target in targets]}]
    options = build_feather_fall_reaction_options(caster, {'is_fall': True}, targets=targets,
        reaction_state=reaction, component_others=component_others, session=session)
    return [{key: value for key, value in option.items()
        if key not in {'damage_before', 'damage_after', 'damage_prevented'}} for option in options]


def combat_feather_fall_option(session, combat, caster, snapshot, *, target_entities, component_others=()):
    """Return the ordinary option expected by the automatic enemy and legacy callers."""
    options = combat_feather_fall_options(session, combat, caster, snapshot,
        target_entities=target_entities, component_others=component_others)
    return next((option for option in options if option.get('metamagic') is None), None)


def _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids, *,
                metamagic=None, feather_fall_source=None, spell_slot_level=None):
    event = snapshot.get('event') if isinstance(snapshot, dict) else None
    if (not isinstance(event, dict) or not isinstance(cast_id, str) or not cast_id or not caster_id
            or combat is None or event.get('combat_id') != str(combat.id)
            or str(combat.session_id) != str(session.id) or snapshot.get('session_id') != str(session.id)):
        raise FeatherFallError('施法身份与原坠落事件不符。')
    if snapshot.get('version') == 2:
        if snapshot.get('cast_id') != cast_id or not cast_id.startswith(f"{snapshot.get('fall_id')}:"):
            raise FeatherFallError('施法身份与原坠落组或反应不符。')
    elif cast_id != event.get('id') or cast_id != snapshot.get('fall_id'):
        raise FeatherFallError('施法身份与原坠落事件不符。')
    payload = {'caster_id': caster_id, 'snapshot': snapshot, 'target_ids': list(selected_ids or [])}
    if metamagic is not None:
        payload['metamagic'] = metamagic
    if feather_fall_source is not None:
        payload['feather_fall_source'] = feather_fall_source
    if spell_slot_level is not None:
        payload['spell_slot_level'] = spell_slot_level
    return combat_command_fingerprint(payload)


def _require_payment(ledger, cast_id, caster_id, stamp, payment):
    saved = ledger.get('combat_payments', {}).get(cast_id, {}).get(caster_id)
    if (not saved or saved['stamp'] != stamp or not isinstance(payment, dict)
            or combat_command_fingerprint(payment) != combat_command_fingerprint(saved['payment'])):
        raise FeatherFallError('原羽落付款已缺失或与本次坠落不符。')
    return saved


def require_combat_feather_fall_payment(session, combat, cast_id, caster_id, snapshot, selected_ids, payment):
    paid = payment if isinstance(payment, dict) else {}
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids,
        metamagic=paid.get('metamagic'), feather_fall_source=paid.get('feather_fall_source'),
        spell_slot_level=paid.get('_spell_slot_choice'))
    return _require_payment(motion._ledger(session), cast_id, caster_id, stamp, payment)


def begin_combat_feather_fall(session, combat, caster, snapshot, selected_ids, *, cast_id,
                             target_entities, component_others=(), metamagic=None, feather_fall_source=None, spell_slot_level=None):
    """Pay the original spell once and keep its protection pending."""
    _battle(session, combat)
    caster_id = str(field(caster, 'id') or '')
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids,
        metamagic=metamagic, feather_fall_source=feather_fall_source, spell_slot_level=spell_slot_level)
    ledger = motion._ledger(session)
    payments = ledger.setdefault('combat_payments', {}).setdefault(cast_id, {})
    if saved := payments.get(caster_id):
        if saved['stamp'] != stamp:
            raise FeatherFallError('原羽落施法不能更换事件、施法者、目标或环级。')
        return saved['payment']
    if cast_id in ledger['casts'] or any(item['outcome'] != 'countered' for item in payments.values()):
        raise FeatherFallError('原坠落已有施法等待结算或已经结束。')

    targets, _ = _validate(session, combat, caster, snapshot, selected_ids, target_entities)
    reaction = get_turn_state(combat, caster_id)
    if isinstance(caster, dict):
        if metamagic is not None or feather_fall_source is not None or spell_slot_level is not None:
            raise FeatherFallError('托管敌方的自动羽落只能使用原法术位。')
        effect = _pay_enemy_feather_fall(session, combat, caster, targets, reaction, component_others)
    else:
        effect = resolve_feather_fall_reaction(caster=caster, fall_event={'is_fall': True}, targets=targets,
            reaction_state=reaction, component_others=component_others, session=session,
            metamagic=metamagic, feather_fall_source=feather_fall_source, spell_slot_level=spell_slot_level)
    reaction.pop('feather_fall', None)
    save_turn_state(combat, caster_id, reaction)
    # No falling injury has been rolled by this adapter; avoid invented zero-damage facts.
    payment = {key: value for key, value in effect.items()
               if key not in {'damage_before', 'damage_after', 'damage_prevented'}}
    payment['payment_id'] = str(uuid4())
    if spell_slot_level is not None:
        payment['_spell_slot_choice'] = spell_slot_level
    payments[caster_id] = {'stamp': stamp, 'payment': payment, 'outcome': None}
    motion._save(session, ledger)
    return payment


def finish_combat_feather_fall(session, combat, caster, snapshot, selected_ids, *, cast_id,
                              target_entities, payment, countered=False):
    """Settle a recorded payment after its counterspell chain closes."""
    _battle(session, combat)
    caster_id = str(field(caster, 'id') or '')
    record = require_combat_feather_fall_payment(session, combat, cast_id, caster_id, snapshot,
                                                selected_ids, payment)
    outcome = 'countered' if countered else 'resolved'
    if record['outcome'] is not None and record['outcome'] != outcome:
        raise FeatherFallError('原羽落施法已按另一结果结算。')
    effect = {key: value for key, value in record['payment'].items() if key not in {'payment_id', '_spell_slot_choice'}}
    if countered:
        effect.update(counterspelled=True, feather_fall_descents=[])
    if record['outcome'] == 'countered':
        return effect
    if record['outcome'] == 'resolved':
        saved = motion._ledger(session)['casts'].get(cast_id)
        if not saved or saved.get('combat_spell_stamp') != record['stamp']:
            raise FeatherFallError('原羽落保护记录已缺失或改变。')
        return saved['combat_spell_result']

    _, binding = _validate(session, combat, caster, snapshot, selected_ids, target_entities)
    if not countered:
        if cast_id in motion._ledger(session)['casts']:
            raise FeatherFallError('同一坠落已有羽落保护。')
        effect['feather_fall_descents'] = register_battle_feather_motion(
            session, combat, cast_id, caster_id, snapshot, binding, selected_ids=selected_ids)
        reaction = get_turn_state(combat, caster_id)
        reaction['feather_fall'] = {key: value for key, value in effect.items()
            if key not in {'spell_slots', 'material_cost', 'feather_fall_descents'}}
        save_turn_state(combat, caster_id, reaction)

    ledger = motion._ledger(session)
    ledger['combat_payments'][cast_id][caster_id]['outcome'] = outcome
    if not countered:
        ledger['casts'][cast_id].update(combat_spell_stamp=record['stamp'], combat_spell_result=effect)
    motion._save(session, ledger)
    return effect


def cancel_combat_feather_fall_payment(session, combat, cast_id, caster_id, snapshot, selected_ids, payment):
    """Close an abandoned paid window without restoring its spell resources."""
    paid = payment if isinstance(payment, dict) else {}
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids,
        metamagic=paid.get('metamagic'), feather_fall_source=paid.get('feather_fall_source'),
        spell_slot_level=paid.get('_spell_slot_choice'))
    ledger = motion._ledger(session)
    record = _require_payment(ledger, cast_id, caster_id, stamp, payment)
    if record['outcome'] == 'cancelled':
        return
    if record['outcome'] is not None:
        raise FeatherFallError('原羽落施法已经结算，无法取消。')
    record['outcome'] = 'cancelled'
    motion._save(session, ledger)


def feather_fall_payment_summary(payment, *extra_fields):
    fields = ('slot_level', 'slot_level_number', 'reaction_spent', *extra_fields)
    if payment.get('feather_fall_source'):
        fields += ('feather_fall_source', 'resource_source')
        if 'uses_remaining' in payment:
            fields += ('uses_remaining',)
    return {key: deepcopy(payment[key]) for key in fields}


def resolve_combat_feather_fall(session, combat, caster, snapshot, selected_ids, *, cast_id,
                              target_entities, component_others=(), metamagic=None, feather_fall_source=None, spell_slot_level=None):
    _battle(session, combat)
    caster_id = str(field(caster, 'id') or '')
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids,
        metamagic=metamagic, feather_fall_source=feather_fall_source, spell_slot_level=spell_slot_level)
    ledger = motion._ledger(session)
    saved = ledger['casts'].get(cast_id)
    if saved:
        if saved.get('combat_spell_stamp') != stamp:
            raise FeatherFallError('原羽落施法不能更换事件、施法者、目标或环级。')
        return saved['combat_spell_result']
    if caster_id in ledger.get('combat_payments', {}).get(cast_id, {}):
        raise FeatherFallError('原羽落施法已付款，请沿原反应结算。')
    payment = begin_combat_feather_fall(session, combat, caster, snapshot, selected_ids,
        cast_id=cast_id, target_entities=target_entities, component_others=component_others,
        metamagic=metamagic, feather_fall_source=feather_fall_source, spell_slot_level=spell_slot_level)
    return finish_combat_feather_fall(session, combat, caster, snapshot, selected_ids,
        cast_id=cast_id, target_entities=target_entities, payment=payment)
