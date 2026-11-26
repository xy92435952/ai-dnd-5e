"""Feather Fall for one server-captured, already-entered battle drop.

The caller owns the drop event, authorization, transaction and original command
receipt. This adapter never moves a falling target or applies its injury.
"""
from copy import deepcopy
from uuid import uuid4

from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint
from services.combat_core_spell_service import field
from services.combat_movement_cost_service import build_movement_path_cells
from services.combat_tactical_service import terrain_kind
from services.combat_turn_state_service import get_turn_state, save_turn_state
from services.feather_fall_service import (
    FeatherFallError, build_feather_fall_reaction_option, resolve_feather_fall_reaction,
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


def _validate(session, combat, caster, snapshot, selected_ids, target_entities):
    if (snapshot.get('version') != 1 or snapshot.get('stamp') != _stamp(snapshot)
            or snapshot.get('session_id') != str(session.id) or snapshot.get('scope') != motion._scope(session)):
        raise FeatherFallError('原羽落事件快照已改变。')
    point = _event(session, combat, snapshot['event'])
    identity = str(field(caster, 'id') or '')
    actor_id = snapshot['event']['target_id']
    actors = {str(field(actor, 'id')): actor for actor in target_entities}
    target = actors.get(actor_id)
    if (list(selected_ids or []) != [actor_id] or target is None
            or not present_in_scene(target, session) or not present_in_scene(caster, session)):
        raise FeatherFallError('请选择仍在原坠落位置的目标。')
    origin = _point((combat.entity_positions or {}).get(identity))
    binding = prepare_battle_feather_binding(session, combat)
    if (not _valid_cell(origin, combat.grid_data or {}, binding['width'], binding['height'])
            or not _valid_cell(point, combat.grid_data or {}, binding['width'], binding['height'])
            or any(str(other_id) != actor_id
                   and (other.get('x'), other.get('y')) == (point['x'], point['y'])
                   for other_id, other in (combat.entity_positions or {}).items())
            or max(abs(origin['x'] - point['x']) * 5, abs(origin['y'] - point['y']) * 5,
                   abs(origin['z'] - point['z'])) > 60
            or any(terrain_kind((combat.grid_data or {}).get(cell['cell'])) in motion.SOLID
                   for cell in build_movement_path_cells(origin, point))):
        raise FeatherFallError('原坠落目标超出羽落术60尺范围或被实体障碍阻挡。')
    if any(cast['scope'] == snapshot['scope'] and row['target_id'] == actor_id
           and row['protected'] and row['status'] == 'descending'
           for cast in motion._ledger(session)['casts'].values() for row in cast['targets']):
        raise FeatherFallError('目标已有正在下降的羽落保护，不能重启期限。')
    return target, binding


def combat_feather_fall_option(session, combat, caster, snapshot, *, target_entities, component_others=()):
    try:
        target, _ = _validate(session, combat, caster, snapshot,
            [snapshot['event']['target_id']], target_entities)
        option = build_feather_fall_reaction_option(caster, {'is_fall': True}, targets=[target],
            reaction_state=get_turn_state(combat, str(field(caster, 'id'))),
            component_others=component_others, session=session)
        return ({key: value for key, value in option.items()
                 if key not in {'damage_before', 'damage_after', 'damage_prevented'}} if option else None)
    except FeatherFallError:
        return None


def _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids):
    event = snapshot.get('event') if isinstance(snapshot, dict) else None
    if (not isinstance(event, dict) or not isinstance(cast_id, str) or not cast_id
            or cast_id != event.get('id') or cast_id != snapshot.get('fall_id') or not caster_id
            or combat is None or event.get('combat_id') != str(combat.id)
            or str(combat.session_id) != str(session.id) or snapshot.get('session_id') != str(session.id)):
        raise FeatherFallError('施法身份与原坠落事件不符。')
    return combat_command_fingerprint({'caster_id': caster_id, 'snapshot': snapshot,
                                       'target_ids': list(selected_ids or [])})


def _require_payment(ledger, cast_id, caster_id, stamp, payment):
    saved = ledger.get('combat_payments', {}).get(cast_id, {}).get(caster_id)
    if (not saved or saved['stamp'] != stamp or not isinstance(payment, dict)
            or combat_command_fingerprint(payment) != combat_command_fingerprint(saved['payment'])):
        raise FeatherFallError('原羽落付款已缺失或与本次坠落不符。')
    return saved


def require_combat_feather_fall_payment(session, combat, cast_id, caster_id, snapshot, selected_ids, payment):
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids)
    return _require_payment(motion._ledger(session), cast_id, caster_id, stamp, payment)


def begin_combat_feather_fall(session, combat, caster, snapshot, selected_ids, *, cast_id,
                             target_entities, component_others=()):
    """Pay the original spell once and keep its protection pending."""
    _battle(session, combat)
    caster_id = str(field(caster, 'id') or '')
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids)
    ledger = motion._ledger(session)
    payments = ledger.setdefault('combat_payments', {}).setdefault(cast_id, {})
    if saved := payments.get(caster_id):
        if saved['stamp'] != stamp:
            raise FeatherFallError('原羽落施法不能更换事件、施法者或目标。')
        return saved['payment']
    if cast_id in ledger['casts'] or any(item['outcome'] != 'countered' for item in payments.values()):
        raise FeatherFallError('原坠落已有施法等待结算或已经结束。')

    target, _ = _validate(session, combat, caster, snapshot, selected_ids, target_entities)
    reaction = get_turn_state(combat, caster_id)
    effect = resolve_feather_fall_reaction(caster=caster, fall_event={'is_fall': True}, targets=[target],
        reaction_state=reaction, component_others=component_others, session=session)
    reaction.pop('feather_fall', None)
    save_turn_state(combat, caster_id, reaction)
    # No falling injury has been rolled by this adapter; avoid invented zero-damage facts.
    payment = {key: value for key, value in effect.items()
               if key not in {'damage_before', 'damage_after', 'damage_prevented'}}
    payment['payment_id'] = str(uuid4())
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
    effect = {key: value for key, value in record['payment'].items() if key != 'payment_id'}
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
            session, combat, cast_id, caster_id, snapshot, binding)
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
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids)
    ledger = motion._ledger(session)
    record = _require_payment(ledger, cast_id, caster_id, stamp, payment)
    if record['outcome'] == 'cancelled':
        return
    if record['outcome'] is not None:
        raise FeatherFallError('原羽落施法已经结算，无法取消。')
    record['outcome'] = 'cancelled'
    motion._save(session, ledger)


def resolve_combat_feather_fall(session, combat, caster, snapshot, selected_ids, *, cast_id,
                              target_entities, component_others=()):
    _battle(session, combat)
    caster_id = str(field(caster, 'id') or '')
    stamp = _cast_stamp(session, combat, cast_id, caster_id, snapshot, selected_ids)
    ledger = motion._ledger(session)
    saved = ledger['casts'].get(cast_id)
    if saved:
        if saved.get('combat_spell_stamp') != stamp:
            raise FeatherFallError('原羽落施法不能更换事件、施法者或目标。')
        return saved['combat_spell_result']
    if caster_id in ledger.get('combat_payments', {}).get(cast_id, {}):
        raise FeatherFallError('原羽落施法已付款，请沿原反应结算。')
    payment = begin_combat_feather_fall(session, combat, caster, snapshot, selected_ids,
        cast_id=cast_id, target_entities=target_entities, component_others=component_others)
    return finish_combat_feather_fall(session, combat, caster, snapshot, selected_ids,
        cast_id=cast_id, target_entities=target_entities, payment=payment)
