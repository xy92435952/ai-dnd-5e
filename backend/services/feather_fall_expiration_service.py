"""Apply an expired descent's saved author consequence, never height-derived damage.

The clock/command caller owns the lock, transaction and command receipts. This
queue only owns landing, the already-rolled injury and sequential CON aftermath.
"""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services.combat_command_service import combat_command_fingerprint as fingerprint
from services.exploration_reaction_service import (
    pending_exploration_reaction, persist_pending_exploration_reaction,
    project_exploration_reaction_prompt,
)
from services.gameplay_domain import read_gameplay_state, write_gameplay_state

KEY = '_feather_fall_expirations'
PARENT = '_feather_fall_expiration'


def _ledger(session):
    return deepcopy((session.game_state or {}).get(KEY) or {'version': 1, 'batches': {}})


def _save(session, ledger):
    session.game_state = {**(session.game_state or {}), KEY: deepcopy(ledger)}
    flag_modified(session, 'game_state')


def _empty():
    return {'target_results': [], 'exploration_reaction_prompt': None,
        'pending_concentration': False, 'pending_damage': False}


def _original_rows(cast):
    return [{key: deepcopy(row[key]) for key in
        ('target_id', 'name', 'origin', 'landing_z_ft', 'original_trap_resolution') if key in row}
        for row in cast['targets']]


def _original_valid(session, cast_id, cast):
    from services.exploration_fall_group_service import KEY as GROUPS, _stamp
    if not isinstance(cast_id, str) or cast.get('cast_id') != cast_id:
        return False
    group_id, _, choice_id = cast_id.partition(':')
    frame = ((session.game_state or {}).get(GROUPS) or {}).get(group_id)
    if (not isinstance(frame, dict) or frame.get('id') != group_id
            or frame.get('session_id') != str(session.id) or frame.get('phase') != 'completed'
            or frame.get('stamp') != _stamp(frame)
            or (frame.get('snapshot') or {}).get('fall_id') != cast.get('fall_id')):
        return False
    rows = _original_rows(cast)
    if choice_id:
        effect = (frame.get('cast_effects') or {}).get(choice_id) or {}
        protected = {identity for identity, chosen_by in (frame.get('protections') or {}).items()
            if chosen_by == choice_id}
        if (effect.get('caster_id') != cast['caster_id'] or not effect.get('reaction_spent')
                or not protected or protected != set(effect.get('target_ids') or [])
                or protected != {row['target_id'] for row in rows}):
            return False
        by_target = {row['target_id']: row for row in frame['snapshot']['targets']}
        resolutions = dict(zip(frame['target_ids'], frame['resolutions']))
        for row in rows:
            identity = row['target_id']
            if row != {**by_target.get(identity, {}), 'original_trap_resolution': resolutions.get(identity)}:
                return False
    return cast.get('stamp') == fingerprint({'caster_id': cast['caster_id'],
        'snapshot': frame['snapshot'], 'targets': rows})


def has_saved_trap_expiration(session, cast_id, cast, row):
    """Check elapsed protection and the previously paid, source-bound trap facts."""
    from services import feather_fall_motion_service as motion
    from services.long_casting_clock_service import world_tick

    if row.get('expiry_event_id') or cast.get('scope') != motion._scope(session):
        return False
    if (row.get('protected') is not False or row.get('landed')
            or row.get('status') != 'needs_fall_resolution'
            or not all(type(row.get(key)) is int for key in ('cast_tick', 'last_tick', 'deadline_tick'))
            or row['deadline_tick'] != row['cast_tick'] + 10
            or row['last_tick'] < row['deadline_tick'] or world_tick(session) < row['deadline_tick']
            or row['current_z'] != row['origin']['z'] - 600
            or row['current_z'] <= row['landing_z_ft'] or not _original_valid(session, cast_id, cast)):
        return False
    resolution = row.get('original_trap_resolution')
    return (isinstance(resolution, dict) and resolution.get('target_id') == row['target_id']
        and isinstance(resolution.get('save'), dict) and isinstance(resolution.get('damage_roll'), dict)
        and type(resolution.get('final_damage')) is int and resolution['final_damage'] >= 0)


def _eligible(session, cast_id, cast, row):
    from services import feather_fall_motion_service as motion

    if session.combat_active or not has_saved_trap_expiration(session, cast_id, cast, row):
        return False
    try:
        scene = motion._scene(session)
    except ValueError:
        return False
    point = scene.positions.get(row['target_id'])
    return point is not None and point.model_dump() == {**row['origin'], 'z': row['current_z']}


def _event_stamp(event):
    return fingerprint({key: event[key] for key in ('id', 'cast_id', 'target_id', 'scope',
        'cast_stamp', 'position', 'landing_z_ft', 'deadline_tick', 'resolution')})


def _result(session, batch):
    pending = pending_exploration_reaction(session)
    own = pending if pending and pending.get(PARENT) == batch['id'] else None
    projected = project_exploration_reaction_prompt(
        {key: value for key, value in own.items() if key != PARENT},
        viewer_character_id=own['reactor_character_id'], viewer_user_id=own.get('reactor_user_id')) if own else None
    return {'target_results': [deepcopy(event['result']) for event in batch['events'] if event.get('result')],
        'exploration_reaction_prompt': projected, 'pending_concentration': bool(own), 'pending_damage': False}


def apply_saved_trap_landing(target, resolution):
    """Apply the original trap and the ordinary consequences of an injured landing."""
    from services.combat_core_spell_service import wake_magical_sleep
    from services.dnd_rules import normalize_conditions
    from services.exploration_rules_service import apply_trap_resolution_to_target

    result = apply_trap_resolution_to_target(deepcopy(resolution), target)
    injury = result['damage_application']
    wake_magical_sleep(target, injury['damage'])
    if injury['damage'] > 0 and not injury['dead']:
        conditions = list(target.conditions or [])
        if 'prone' not in normalize_conditions(conditions):
            target.conditions = [*conditions, 'prone']
            result['conditions_added'].append('prone')
    return result


async def _drain(db, session, ledger, batch):
    from services import feather_fall_motion_service as motion
    from services.banishment_world_service import present_in_scene
    from services.exploration_concentration_service import check_exploration_damage
    from services.combat_temporary_hp_service import build_character_target_state
    from services.character_control_service import character_operator
    for index in range(batch['index'], len(batch['events'])):
        event = batch['events'][index]
        if event.get('stamp') != _event_stamp(event):
            raise HTTPException(409, '原羽落到期后果已改变，请保留原请求。')
        if event['phase'] == 'completed':
            batch['index'] = index + 1
            continue
        if event['phase'] == 'awaiting_concentration':
            return _result(session, batch)
        target = await db.get(Character, event['target_id'])
        motions = motion._ledger(session)
        cast = motions['casts'].get(event['cast_id'])
        row = next((row for row in (cast or {}).get('targets', []) if row['target_id'] == event['target_id']), None)
        if (target is None or str(target.session_id) != str(session.id) or not present_in_scene(target, session)
                or not cast or row is None or cast.get('stamp') != event['cast_stamp']
                or not _eligible(session, event['cast_id'], cast, row)):
            event['phase'] = 'unavailable'
            batch['index'] = index + 1
            continue
        state = read_gameplay_state(session)
        state.world.physical_scene.positions[target.id].z = float(event['landing_z_ft'])
        write_gameplay_state(session, state)
        result = apply_saved_trap_landing(target, event['resolution'])
        result['position'] = {**event['position'], 'z': float(event['landing_z_ft'])}
        row.update(current_z=event['landing_z_ft'], landed=True, protected=False, status='landed',
            current_position={**event['position'], 'z': float(event['landing_z_ft'])}, expiry_event_id=event['id'])
        motion._save(session, motions)
        event.update(phase='injured', result=deepcopy(result))
        _save(session, ledger)  # Injury and landing precede the optional CON choice.
        actor_user_id = batch.get('actor_user_id') or await character_operator(db, session, target)
        prompt, log = await check_exploration_damage(db, session, target,
            result['damage_application']['damage'], actor_user_id=actor_user_id)
        if log:
            db.add(log)
            event['result']['concentration_check'] = deepcopy(log.dice_result)
        event['result']['target_state'] = build_character_target_state(target)
        db.add(GameLog(session_id=session.id, role='system', log_type='narrative',
            content=f'{target.name}的羽落保护到期，沿原坠落后果着地，受到{result["final_damage"]}点伤害。',
            dice_result={'type': 'feather_fall_expiration', 'target_results': [deepcopy(event['result'])]}))
        if prompt:
            raw = pending_exploration_reaction(session)
            if (not raw or raw.get('id') != prompt['id']
                    or raw.get('target_character_id') != target.id):
                raise HTTPException(409, '原到期伤害的专注选择缺失。')
            raw = {**raw, PARENT: batch['id']}
            persist_pending_exploration_reaction(session, raw)
            event.update(phase='awaiting_concentration', waiting_prompt_id=raw['id'],
                concentration_stamp=fingerprint(raw.get('_concentration_check')))
            batch['index'] = index
            _save(session, ledger)
            return _result(session, batch)
        event['phase'] = 'completed'
        batch['index'] = index + 1
        _save(session, ledger)
    batch['phase'] = 'completed'
    ledger.pop('active_id', None)
    _save(session, ledger)
    return _result(session, batch)


async def advance_feather_fall_expirations(db, session, *, actor_user_id=None, exit_origin=None, narrative_exit=None):
    """Called after the actual world descent tick, within its existing transaction."""
    if session.combat_active:
        return _empty()
    ledger = _ledger(session)
    batch = ledger['batches'].get(ledger.get('active_id'))
    if batch and ((exit_origin is not None and batch.get('exit_origin') != exit_origin)
                  or (narrative_exit is not None and batch.get('narrative_exit') != narrative_exit)):
        return _empty()
    if pending_exploration_reaction(session):
        return _result(session, batch) if batch else _empty()
    if batch:
        return await _drain(db, session, ledger, batch)
    from services import feather_fall_motion_service as motion
    motions = motion._ledger(session)
    bound = set((motions.get('combat_binding') or {}).get('cast_ids') or [])
    events = []
    for cast_id, cast in motions['casts'].items():
        if cast_id in bound:
            continue
        for row in cast['targets']:
            if not _eligible(session, cast_id, cast, row):
                continue
            event = {'id': f'{cast_id}:{row["target_id"]}:{row["deadline_tick"]}',
                'cast_id': cast_id, 'target_id': row['target_id'], 'scope': deepcopy(cast['scope']),
                'cast_stamp': cast['stamp'], 'position': {**row['origin'], 'z': row['current_z']},
                'landing_z_ft': row['landing_z_ft'], 'deadline_tick': row['deadline_tick'],
                'resolution': deepcopy(row['original_trap_resolution']), 'phase': 'unapplied'}
            event['stamp'] = _event_stamp(event)
            events.append(event)
    if not events:
        return _empty()
    identity = 'expiry:' + fingerprint([event['id'] for event in events])
    batch = {'id': identity, 'session_id': str(session.id), 'phase': 'applying',
        'actor_user_id': actor_user_id, 'events': events, 'index': 0}
    if exit_origin is not None:
        batch['exit_origin'] = deepcopy(exit_origin)
        batch['exit_origin_stamp'] = fingerprint(exit_origin)
    if narrative_exit is not None:
        batch['narrative_exit'] = deepcopy(narrative_exit)
        batch['narrative_exit_stamp'] = fingerprint(narrative_exit)
    ledger['batches'][identity] = batch
    ledger['active_id'] = identity
    _save(session, ledger)
    return await _drain(db, session, ledger, batch)


async def finish_battle_exit_feather_fall_expirations(db, session, combat, *, origin=None,
        narrative_action_id=None, narrative_origin=None, actor_user_id=None):
    """Settle due injuries in the handed-off scene without advancing a second clock."""
    clock = read_gameplay_state(session).adjudication.combat_clock
    if (combat is None or session.combat_active or str(getattr(combat, 'session_id', None)) != str(session.id)
            or not clock or not clock.closed or clock.combat_id != str(combat.id)):
        return {}
    if origin is not None and origin.get('combat_id') != clock.combat_id:
        raise HTTPException(409, '原离战指令与羽落到期记录不符。')
    narrative_exit = {'combat_id': clock.combat_id, 'action_id': narrative_action_id} if narrative_action_id else None
    if (narrative_exit and narrative_origin and narrative_origin.get('kind') == 'action'
            and narrative_origin.get('user_id') == actor_user_id
            and all(isinstance(narrative_origin.get(key), str) and narrative_origin[key]
                    for key in ('key', 'fingerprint', 'user_id'))):
        from services.game_action_idempotency_service import _get_record
        receipt = _get_record(session, narrative_origin['key']) or {}
        if (receipt.get('status') == 'pending' and receipt.get('user_id') == actor_user_id
                and receipt.get('fingerprint') == narrative_origin['fingerprint']):
            narrative_exit['receipt'] = {key: narrative_origin[key] for key in ('key', 'fingerprint', 'user_id')}
    result = await advance_feather_fall_expirations(db, session, actor_user_id=actor_user_id,
        exit_origin=origin, narrative_exit=narrative_exit)
    if not result['target_results']:
        return {}
    return {'feather_fall_expiration_results': result['target_results'],
        'exploration_reaction_prompt': result['exploration_reaction_prompt']}


def require_feather_fall_expiration(session, pending):
    """May be called before the shared CON resolver spends an optional reroll."""
    ledger = _ledger(session)
    batch = ledger['batches'].get(pending.get(PARENT))
    if (not batch or ledger.get('active_id') != batch['id']
            or batch.get('session_id') != str(session.id)
            or not 0 <= batch['index'] < len(batch['events'])):
        raise HTTPException(409, '原羽落到期选择已改变。')
    for origin_key in ('exit_origin', 'narrative_exit'):
        stamp_key = f'{origin_key}_stamp'
        if origin_key in batch or stamp_key in batch:
            origin = batch.get(origin_key)
            clock = read_gameplay_state(session).adjudication.combat_clock
            if (not isinstance(origin, dict) or session.combat_active or not clock or not clock.closed
                    or clock.combat_id != origin.get('combat_id') or batch.get(stamp_key) != fingerprint(origin)):
                raise HTTPException(409, '原离战指令与羽落到期记录不符。')
    event = batch['events'][batch['index']]
    if (event.get('stamp') != _event_stamp(event) or event['phase'] != 'awaiting_concentration'
            or event.get('waiting_prompt_id') != pending.get('id')
            or event['target_id'] != pending.get('target_character_id')
            or event['target_id'] != pending.get('reactor_character_id')
            or event['concentration_stamp'] != fingerprint(pending.get('_concentration_check'))):
        raise HTTPException(409, '原羽落伤后专注目标或骰点已改变。')
    if batch.get('narrative_exit'):
        from services.feather_fall_motion_service import _scope
        if event['scope'] != _scope(session):
            raise HTTPException(409, '原叙事停战的坠落场景已改变。')
    return ledger, batch, event


async def resume_feather_fall_expirations(db, session, pending, *, actor_user_id=None, concentration_check=None):
    """The caller has resolved and cleared this exact saved CON prompt already."""
    ledger, batch, event = require_feather_fall_expiration(session, pending)
    if pending_exploration_reaction(session):
        raise HTTPException(409, '请先完成当前原专注选择。')
    from services.combat_temporary_hp_service import build_character_target_state
    target = await db.get(Character, event['target_id'])
    if target is None or str(target.session_id) != str(session.id):
        raise HTTPException(409, '原羽落目标记录缺失。')
    event['result']['target_state'] = build_character_target_state(target)
    if concentration_check is not None:
        event['result']['concentration_check'] = deepcopy(concentration_check)
    event['phase'] = 'completed'
    event.pop('waiting_prompt_id', None)
    batch['index'] += 1
    _save(session, ledger)
    return await _drain(db, session, ledger, batch)
