"""Explicit zero-time world return commands and their durable root receipts."""
from copy import deepcopy
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from services.banishment_continuation_service import (
    LIVE, records, scope, same_scope, _world_actors, _save, _source, _geometry, _finish_world_target,
)
from services.combat_core_spell_service import field

LEDGER = '_world_banishment_returns'
REASONS = {
    'no_space': '原位置附近没有可用空格。腾出位置后可重新检查。',
    'unknown_geometry': '原地点的站位尚未确认。取得可靠的场景位置后可重新检查。',
    'return_consequences': '返场落点存在危险，确认后结算原落点的后果。',
    'reviewed_geometry': '主持者已复核原地点的占位，可以检查并确认返场。',
}


def return_id(key, target_id):
    return 'world-return:' + sha256(json.dumps([key, target_id], separators=(',', ':')).encode()).hexdigest()


def journal(session):
    return deepcopy((session.game_state or {}).get(LEDGER) or {'version': 1, 'events': {}, 'requests': {}})


def save_journal(session, value):
    session.game_state = {**(session.game_state or {}), LEDGER: deepcopy(value)}
    flag_modified(session, 'game_state')
    from services.state_revision_service import mark_session_revision_changed
    mark_session_revision_changed(session)


def save_event(session, event):
    saved = journal(session)
    saved['events'][event['id']] = deepcopy(event)
    save_journal(session, saved)
    ledger = records(session)
    row = ledger['casts'][event['key']]
    if any(item['key'] == event['key'] and item['phase'] != 'completed' for item in saved['events'].values()):
        row['phase'] = 'return_consequences'
    else:
        statuses = {target['status'] for target in row['cast']['targets'].values()}
        row['phase'] = 'active' if 'active' in statuses else 'return_pending' if 'return_pending' in statuses else 'finished'
    _save(session, ledger)


def assert_no_world_return_choices(session):
    if any(event['phase'] != 'completed' for event in journal(session)['events'].values()):
        raise HTTPException(409, '请先完成探索返场的原选择，再进入新遭遇。')


async def _can_resolve(db, session, actor, row, target_id, user_id):
    from services.character_control_service import character_operator
    if not isinstance(actor, dict):
        return await character_operator(db, session, actor) == user_id
    from services.combat_ai_control_service import ai_combat_driver_user_id
    return same_scope(row['scope'], scope(session)) and await ai_combat_driver_user_id(db, session) == user_id


def _visible_npc(session, ledger, target_id, user_id, row):
    from services.gameplay_domain import read_gameplay_state
    if not same_scope(row['scope'], scope(session)):
        return False
    world_id = (ledger['actors'].get(target_id) or {}).get('world_entity_id')
    npc = read_gameplay_state(session).world.entities.get(world_id)
    # Anonymous encounter opponents are already known from that battlefield.
    return npc is None or (npc.visibility.scope == 'party' and npc.state.get('hidden') is not True)


async def return_view(db, session, user_id, *, character_id=None):
    from services.adjudication_service import assert_no_pending_adjudication
    blocked_reason = None
    try:
        assert_no_pending_adjudication(session)
    except HTTPException as exc:
        blocked_reason = str(exc.detail)
    ledger = records(session)
    actors, _ = await _world_actors(db, session, ledger, readonly=True)
    saved = journal(session)
    entries = []
    concentrations = []
    for key, row in ledger['casts'].items():
        if row['phase'] in {'finished', 'combat_owned'}:
            continue
        from services.world_banishment_concentration_service import concentration_entry
        concentration = await concentration_entry(db, session, key, row, actors,
            user_id=user_id, character_id=character_id, blocked_reason=blocked_reason)
        if concentration:
            concentrations.append(concentration)
        from services.banishment_site_roster_service import review_geometry
        geometry, _ = review_geometry(session, row, ledger, actors)
        for target_id, target in row['cast']['targets'].items():
            identity = return_id(key, target_id)
            event = saved['events'].get(identity)
            pending = bool(event and event['phase'] != 'completed')
            if target['status'] not in LIVE and not pending:
                continue
            actor = actors.get(target_id)
            if actor is None or isinstance(actor, dict) and not _visible_npc(session, ledger, target_id, user_id, row):
                continue
            allowed = await _can_resolve(db, session, actor, row, target_id, user_id)
            status = 'resolving' if pending else 'active' if target['status'] == 'active' else 'waiting'
            from services.banishment_site_roster_service import reviewable
            entries.append({'id': identity, 'name': field(actor, 'name', '待返场者'),
                'kind': 'npc' if isinstance(actor, dict) else 'character', 'status': status,
                'description': ('法术仍在持续，结束后才会尝试返回。' if status == 'active' else
                    '原返场后果已保存，请完成当前探索选择。' if pending else
                    REASONS.get(target.get('world_return_reason'), '法术已结束，可以重新检查返场条件。')),
                'can_resolve': allowed and status == 'waiting' and not session.combat_active and not blocked_reason,
                'can_review_site': not blocked_reason and reviewable(session, row, target, user_id, geometry=geometry),
                'disabled_reason': ('战斗中请先处理战场返场。' if session.combat_active else
                    blocked_reason if allowed else '由该角色当前控制者处理；NPC由当前队伍主持者处理。')})
    return {'entries': entries, 'concentrations': concentrations, 'session_revision': int(session.session_revision or 0)}


def locate(session, identity):
    for key, row in records(session)['casts'].items():
        for target_id, target in row['cast']['targets'].items():
            if return_id(key, target_id) == identity:
                return key, row, target_id, target
    raise HTTPException(404, '这条返场记录不存在。')


def result_for(session, identity):
    _, _, _, target = locate(session, identity)
    event = journal(session)['events'].get(identity)
    if event and event['phase'] != 'completed':
        return {'return_id': identity, 'status': 'awaiting_choice', 'message': '返场后果已保存，请完成当前探索选择。'}
    if target['status'] == 'return_pending':
        return {'return_id': identity, 'status': 'waiting', 'message': REASONS.get(target.get('world_return_reason'), '仍在等待返场。')}
    return {'return_id': identity, 'status': 'completed', 'message': '原返场结果已确认，不会重复结算。',
        'damage': (event or {}).get('result', {}).get('final_damage')}


def save_target(session, key, target_id, actor):
    """Re-read after concentration cleanup; never overwrite another effect's changes."""
    ledger = records(session)
    row = ledger['casts'][key]
    if isinstance(actor, dict):
        ledger['actors'][target_id]['actor'] = deepcopy(actor)
        from services.stoneskin_presence_service import LEDGER as ACTORS, save_retained
        retained = deepcopy((session.game_state or {}).get(ACTORS) or {})
        retained[target_id] = {**ledger['actors'][target_id], 'actor': actor}
        save_retained(session, retained)
        state = dict(session.game_state or {})
        state['enemies'] = [actor if str(enemy['id']) == target_id else enemy for enemy in state.get('enemies') or []]
        session.game_state = state
        flag_modified(session, 'game_state')
    source, cast_id = _source(row)
    from services.banishment_world_service import sync_presence
    sync_presence(session, source, cast_id, actor, row['cast']['targets'][target_id], restore_origin=True)
    _save(session, ledger)


async def execute_return(db, session, request, *, user_id):
    if request.operation == 'end_concentration':
        from services.world_banishment_concentration_service import end_world_concentration
        return await end_world_concentration(db, session, request, user_id=user_id)
    key, row, target_id, target = locate(session, request.return_id)
    ledger = records(session)
    actors, _ = await _world_actors(db, session, ledger, readonly=True)
    actor = actors.get(target_id)
    if actor is None or not await _can_resolve(db, session, actor, row, target_id, user_id):
        raise HTTPException(403, '只能由当前控制者处理这次返场。')
    if isinstance(actor, dict) and not _visible_npc(session, ledger, target_id, user_id, row):
        raise HTTPException(403, '当前没有这名NPC的可见返场信息。')
    saved = journal(session)
    # A new optional operation must not change old saved request fingerprints.
    body = request.model_dump(exclude={'operation'})
    previous = saved['requests'].get(request.request_id)
    if previous:
        if previous != body:
            raise HTTPException(409, '同一个返场请求不能更改角色或目标。')
        return result_for(session, request.return_id)
    if session.combat_active or row['phase'] == 'combat_owned':
        raise HTTPException(409, '请在当前战场处理返场。')
    if target['status'] == 'active':
        raise HTTPException(409, '原法术仍在持续，不能提前确认返场。')
    from services.adjudication_service import assert_no_pending_adjudication
    assert_no_pending_adjudication(session)
    saved['requests'][request.request_id] = body
    save_journal(session, saved)
    if target['status'] != 'return_pending':
        return result_for(session, request.return_id)
    ledger = records(session)
    actors, _ = await _world_actors(db, session, ledger)
    actor = actors[target_id]
    row = ledger['casts'][key]
    target = row['cast']['targets'][target_id]
    geometry, _ = _geometry(session, row, ledger=ledger, actors=actors)
    _finish_world_target(session, ledger, row, actors, target_id, target, mature=False, allow_hazard=True)
    _save(session, ledger)
    save_target(session, key, target_id, actor)
    if target['status'] != 'returned':
        return result_for(session, request.return_id)
    from services.banishment_return_geometry_service import authored_return_drop
    from services.combat_hazard_service import describe_movement_hazard, resolve_described_hazard

    position = deepcopy(target['returned_position'])
    fall = authored_return_drop(geometry['grid_data'], position)
    if fall and not same_scope(row['scope'], scope(session)):
        raise HTTPException(409, '请先到原场景，再确认高处返场。')
    event = {'id': request.return_id, 'key': key, 'target_id': target_id, 'phase': 'applying',
        'actor_id': request.character_id, 'trigger_user_id': user_id,
        'position': position, 'hazard': None, 'result': {}}
    if fall:
        from services.world_banishment_return_fall import start_world_return_fall as start_consequence

        event.update(fall=fall, request_id=request.request_id)
    else:
        from services.world_banishment_return_reaction import start_return_hazard as start_consequence

        event['hazard'] = resolve_described_hazard(describe_movement_hazard(geometry['grid_data'], position))
    save_event(session, event)
    await start_consequence(db, session, event, actor)
    return result_for(session, request.return_id)
