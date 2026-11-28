"""Bind the execution frames behind movement summaries, including re-entry."""
from copy import deepcopy

from fastapi import HTTPException

from services.combat_death_save_service import turn_token
from services.combat_movement_frame_service import movement_frame
from services.combat_turn_state_service import get_turn_state
from services.ready_spell_defense_counterspell_service import movement_identity


def chain(combat, owner, depth=None, *, validate_root=True):
    frames = []
    while True:
        frame = movement_frame(combat, owner, depth)
        if not frame or frame.get('turn_token') != turn_token(combat):
            raise HTTPException(409, '原移动层级或回合已经改变，请刷新。')
        frames.append((owner, frame))
        source = frame.get('source') or {}
        if source.get('kind') not in {'ready', 'movement_hit'}:
            break
        depth = source.get('parent_depth', -1)
        if not 0 <= depth < frame.get('depth', 0):
            raise HTTPException(409, '原移动父层级无效，请刷新。')
        owner = source['parent_owner_id']
    root = frames[-1][1]
    if validate_root and not (root.get('kind') is None and not root.get('source') or
            root.get('kind') == 'reaction' and root.get('source', {}).get('kind') == 'maneuver' or
            root.get('kind') == 'pushing' and root.get('source', {}).get('kind') == 'pushing' or
            root.get('kind') == 'shove' and root.get('source', {}).get('kind') == 'shove' or
            root.get('kind') == 'area_push' and root.get('source', {}).get('kind') == 'area_push' or
            root.get('kind') == 'banishment_return' and not root.get('source')):
        raise HTTPException(409, '本次反制尚不能恢复该移动来源。')
    return frames


def frame_identity(frame, child=None):
    saved = movement_identity(frame)
    if child:
        owner, inner = child
        pointer = {'owner_id': owner, 'depth': inner.get('depth', 0)}
        source = inner['source']
        if source['kind'] == 'ready':
            entries = saved.get('ready_actions') or []
            if not entries or entries[-1].get('actor_id') != owner or entries[-1].get('action_type') != 'move':
                raise HTTPException(409, '准备移动与父触发不匹配，请刷新。')
            # This is a rendered copy of the child's result. Its complete
            # source, plan, original rolls and progress are bound separately.
            entries[-1] = {'ready_child': pointer}
        else:
            entries = (saved.get('ready_actions', []) if saved['phase'] == 'ready'
                else [row['result'] for row in saved.get('opportunities', [])])
            actor = ((inner.get('pending') or {}).get('maneuver') or {}).get('source_id') if inner['kind'] == 'pushing' else source['prompt']['source_id']
            matches = [row for row in entries if str(row.get('actor_id')) == str(actor)]
            if len(matches) != 1:
                raise HTTPException(409, '移动战技与原命中不匹配，请刷新。')
            matches[0]['maneuver_effect'] = {'movement_child': pointer}
            if inner['kind'] == 'pushing':
                for key in ('target_state', 'target_new_hp'):
                    matches[0].pop(key, None)
    # Executors mirror these lists in their accumulated result. Use the
    # authoritative lists so refreshing a child summary does not change identity.
    for result in (saved.get('result'), (saved.get('progress') or {}).get('result')):
        if isinstance(result, dict):
            if 'ready_action_results' in result:
                result['ready_action_results'] = deepcopy(saved.get('ready_actions', []))
            if 'opportunity_results' in result:
                result['opportunity_results'] = deepcopy(saved.get('opportunities', []))
    return saved


def snapshot(combat, owner, depth=None):
    frames = chain(combat, owner, depth)
    result = {'frames': [{'owner_id': identity, 'depth': frame.get('depth', 0),
        'position': deepcopy((combat.entity_positions or {}).get(identity)),
        'frame': frame_identity(frame, frames[index - 1] if index else None)}
        for index, (identity, frame) in enumerate(frames)]}
    root_owner, root = frames[-1]
    if root.get('kind') == 'banishment_return':
        from services.return_rebuke_parent_service import snapshot as return_snapshot
        result['arrival'] = return_snapshot(combat, root_owner, root, result['frames'][-1]['frame'])
    if root.get('kind') == 'pushing':
        from services.combat_active_aftermath_service import FRAME
        source = root['source']
        aftermath = deepcopy(get_turn_state(combat, source['owner_id']).get(FRAME) or {})
        pending = aftermath.get('pending') or {}
        if (aftermath.get('combat_id') != str(combat.id) or aftermath.get('turn_token') != turn_token(combat)
                or pending.get('pending_attack_id') != source['pending_attack_id']
                or str(pending.get('target_id')) != str(root_owner)):
            raise HTTPException(409, '推离所属原攻击已改变，请刷新。')
        aftermath.pop('receipts', None)
        aftermath['pushing'] = {'owner_id': root_owner, 'depth': root.get('depth', 0)}
        result['attack'] = {'owner_id': source['owner_id'], 'frame': aftermath}
    if root.get('kind') == 'area_push':
        result['area_spell'] = area_spell_snapshot(combat, root_owner, root)
    return result


def area_spell_snapshot(combat, owner, frame):
    """Bind the actual saved spell, not merely an equal movement event ID."""
    source = frame.get('source') or {}
    pending = frame.get('pending') or {}
    sequence = pending.get('area_sequence') or {}
    state = sequence.get('push_state') or {}
    family, caster_id = source.get('family'), source.get('caster_id')
    ts = get_turn_state(combat, caster_id)
    parent = ts.get('ai_spell_continuation' if family == 'area_ai' else
        'pending_ready_spell_hit' if family in {'area_ready', 'area_ready_ai'} else 'pending_spell_hit') or {}
    if family == 'area_ai':
        saved = parent.get('hit_resolution') or {}
    elif family in {'area_ready', 'area_ready_ai'}:
        saved = (parent.get('context') or {}).get('pending') or parent.get('context') or {}
    else:
        saved = ts.get('pending_spell') or {}
    keys = ('area_plan', 'area_cast_snapshot', 'area_sequence', 'area_roll_origin',
        'target_ids', 'resolved_saves', 'spell_level')
    from services.combat_area_push_continuation_service import validate_area_push_cast_state
    validate_area_push_cast_state(frame, parent, saved)
    if (family not in {'area', 'area_ai', 'area_ready', 'area_ready_ai'}
            or frame.get('turn_token') != turn_token(combat) or parent.get('turn_token') != turn_token(combat)
            or sequence.get('phase') != 'displacements' or sequence.get('event_id') != source.get('event_id')
            or state.get('caster_id') != caster_id or state.get('family') != family
            or not 0 <= state.get('index', -1) < len(state.get('targets', []))
            or state['targets'][state['index']] != owner
            or any(saved.get(key) != pending.get(key) for key in keys)):
        raise HTTPException(409, '雷鸣波推离所属的原施法或保存结算已改变，请刷新。')
    return {'caster_id': caster_id, 'family': family,
        'saved': {key: deepcopy(saved.get(key)) for key in (*keys, 'area_cast_state')}}
