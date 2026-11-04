"""Durable host occupancy attestation for an original pending return site."""
from copy import deepcopy
from fastapi import HTTPException

from services.banishment_continuation_service import records, _save, same_scope
from services.banishment_site_roster_service import host_allowed, site_snapshot, opaque
from services.world_banishment_return_service import journal, save_journal


async def review_site(db, session, request, *, user_id):
    if not host_allowed(session, user_id):
        raise HTTPException(403, '只有当前主持者可以复核返场现场。')
    saved = journal(session)
    body = request.model_dump()
    if not body['allow_private_ruling']:
        body.pop('allow_private_ruling')  # Preserve fingerprints of old receipts.
    if not body['allow_legacy_repair']:
        body.pop('allow_legacy_repair')  # Existing request fingerprints remain valid.
    if body['frame_translation'] is None:
        body.pop('frame_translation')
    previous = saved.get('site_reviews', {}).get(request.request_id)
    if previous:
        if previous['body'] != body:
            raise HTTPException(409, '同一个现场复核请求不能改变记录或占位，请先取回原结果。')
        return deepcopy(previous['result'])
    view, internal = await site_snapshot(db, session, request.return_id, user_id=user_id, frame_translation=request.frame_translation)
    if view['token'] != request.token:
        raise HTTPException(409, '场景或站位已更新，请重新打开现场复核；原返场记录已保留。')
    if internal['deferred_private']:
        raise HTTPException(422, '当前图与原战场需要明确对齐。请确认地图横纵偏移；已有站位不能重新裁定。')
    if internal['legacy_unknown'] and not request.allow_legacy_repair:
        raise HTTPException(422, '旧占位身份无法核实。请明确确认一次旧档修复，或等待可靠的身份记录；原记录已保留。')
    if internal['unplaced_private'] and not request.allow_private_ruling:
        raise HTTPException(422, '现场信息不足。可明确勾选一次私有站位裁定，或等待可靠的场景位置；原记录已保留。')
    names = internal['names']
    identities = {opaque(actor_id): actor_id for actor_id in names}
    if len(request.occupants) != len(identities) or {item.id for item in request.occupants} != set(identities):
        raise HTTPException(422, '必须逐一复核当前已知生物，不可增加、遗漏或重复。')
    blocked = {(point['x'], point['y']) for point in view['blocked']}
    private_cells = {(point['x'], point['y']) for point in internal['private'].values()}
    occupied, positions, outside = set(), deepcopy({**internal['fixed'], **internal['private']}), []
    outside.extend(sorted(internal['translated_outside'] - set(names)))
    for item in request.occupants:
        point = item.position
        if point is None:
            outside.append(identities[item.id])
            continue  # Host explicitly confirms outside this old battlefield, not dead/departed.
        xy = (point.x, point.y)
        if xy in private_cells:
            raise HTTPException(409, '站位与当前场地信息冲突，请核对后重试；原返场记录已保留。')
        if point.x >= view['width'] or point.y >= view['height'] or xy in blocked or xy in occupied:
            raise HTTPException(422, '站位必须在原场地可用格内，生物之间不能重叠。')
        occupied.add(xy)
        positions[identities[item.id]] = point.model_dump()
        if height := internal['heights'].get(identities[item.id]):
            positions[identities[item.id]]['z'] = height
    from services.banishment_private_ruling_service import assign_private_positions
    assigned = assign_private_positions(session, internal, positions, blocked)
    positions.update(assigned)
    geometry = {**deepcopy(internal['geometry']), 'valid': True, 'positions': positions, 'outside': outside}
    # This is limited return-site evidence, not a movement or general touch grant.
    # Discard superseded global touch proofs, then install the reviewed geometry.
    from services.gameplay_domain import invalidate_physical_scene
    invalidate_physical_scene(session)
    ledger = records(session)
    from services.combat_banishment_service import nearest_return_position
    from services.combat_hazard_service import describe_movement_hazard
    for key, row in ledger['casts'].items():
        if not same_scope(row['scope'], internal['row']['scope']) or row['phase'] not in {'active', 'return_pending'}:
            continue
        # Different original grids are not silently replaced by this review.
        old = row['arena']
        if key != internal['key'] and any(old.get(name) != geometry.get(name) for name in ('width', 'height', 'grid_data')):
            continue
        from services.banishment_legacy_site_repair_service import unidentified_positions
        if key != internal['key'] and unidentified_positions(row, internal['known_identities']):
            continue  # Each anonymous original cast requires its own explicit repair.
        row['arena'] = deepcopy(geometry)
        for target in row['cast']['targets'].values():
            if target['status'] != 'return_pending':
                continue
            point = nearest_return_position(target['origin'], positions, geometry['grid_data'], width=view['width'], height=view['height'])
            target['world_return_reason'] = ('no_space' if point is None else 'return_consequences'
                if describe_movement_hazard(geometry['grid_data'], point) else 'reviewed_geometry')
    _save(session, ledger)
    from services.world_banishment_return_service import locate
    _, _, _, target = locate(session, request.return_id)
    active = target['status'] == 'active'
    no_space = (nearest_return_position(target['origin'], positions, geometry['grid_data'],
        width=view['width'], height=view['height']) is None) if active else target['world_return_reason'] == 'no_space'
    result = {'return_id': request.return_id, 'status': 'no_space' if no_space else 'reviewed',
        'message': ('现场已复核，但当前仍没有空格。原专注继续，法术结束时再检查返场。' if no_space else
            '现场占位已复核。原专注和剩余时间不变，法术结束时再结算返场与危险。') if active else
            '这次现场复核时仍没有空格。请查看最新返场状态；在现场腾出位置后可再次复核。' if no_space else
            '现场占位已复核。请由返场角色的当前控制者确认返场；危险和豁免仍会结算。'}
    saved = journal(session)
    from services.banishment_private_ruling_service import append_private_rulings
    append_private_rulings(saved, internal, assigned, user_id=user_id, request_id=request.request_id)
    from services.banishment_legacy_site_repair_service import append_repair
    append_repair(saved, internal, user_id=user_id, request_id=request.request_id)
    saved.setdefault('site_reviews', {})[request.request_id] = {
        'body': body, 'result': result, 'host_user_id': user_id,
        'source_key': internal['key'], 'scope': internal['row']['scope'],
        'before_geometry': internal['geometry'], 'after_geometry': geometry}
    if evidence := internal['translation_evidence']:
        audit = {**deepcopy(evidence), 'host_user_id': user_id, 'request_id': request.request_id}
        saved.setdefault('frame_translations', {}).setdefault(evidence['fingerprint'], audit)
        saved['site_reviews'][request.request_id]['frame_translation_evidence'] = audit
    save_journal(session, saved)
    return result
