"""Resolve source-bound landings when a protected descent expires in combat."""
from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy.orm.attributes import flag_modified

from models import Character, GameLog
from services import feather_fall_motion_service as motion
from services.combat_banishment_service import is_banished
from services.combat_command_service import combat_command_fingerprint as fingerprint
from services.combat_concentration_absence_service import finish_saved_damage_concentration
from services.combat_control_damage_choice_service import KEYS
from services.combat_control_damage_save_service import settle_control_damage_save
from services.combat_death_save_service import turn_token
from services.combat_hazard_concentration_service import (
    apply_hazard_with_concentration, finish_hazard_concentration, finish_paid_hazard,
)
from services.combat_hazard_control_save_service import bind_fall_save, hazard_fall_save_key, is_hazard_control_prompt
from services.combat_hazard_decision_service import public_hazard_choices
from services.combat_fall_move_service import land_fall
from services.combat_hazard_service import hazard_result_to_log_text
from services.combat_movement_actor_service import load_movement_actor
from services.combat_turn_state_service import get_turn_state
from services.feather_fall_combat_motion_service import _binding, _point, _valid_cell
from services.feather_fall_expiration_service import (
    _event_stamp, _original_valid, apply_saved_trap_landing, expired_descent_due,
    has_saved_trap_expiration, mapped_fall_damage_distance,
)
from services.feather_fall_service import FeatherFallError
from services.indomitable_service import PENDING_INDOMITABLE
from services.long_casting_clock_service import world_tick
from services.mending_contact_events_service import forget_displaced_contacts

SOURCE = 'feather_fall_expiration'
KEY = '_combat_feather_fall_expiration'
STALE = '原羽落到期的目标、位置或回合已经改变，请刷新。'
# Await the existing project ruling before enabling either mapped damage rule.
MAPPED_EXPIRATION_DISTANCE_RULE = None


def _save_batch(session, batch):
    state = dict(session.game_state or {})
    if batch is None:
        state.pop(KEY, None)
    else:
        state[KEY] = deepcopy(batch)
    session.game_state = state
    flag_modified(session, 'game_state')


def _position(combat, binding, identity):
    positions = combat.entity_positions or {}
    try:
        point = _point(positions.get(identity))
    except FeatherFallError:
        return None
    if not _valid_cell(point, combat.grid_data or {}, binding['width'], binding['height']):
        return None
    if any(str(other_id) != identity and isinstance(other, dict)
            and (other.get('x'), other.get('y')) == (point['x'], point['y'])
            for other_id, other in positions.items()):
        return None
    return point


def _mapped_resolution(session, combat, ledger, cast_id, cast, row, rule):
    if rule not in ('remaining', 'entire'):
        return None
    from services.feather_fall_combat_motion_service import mapped_fall_origin

    origin = mapped_fall_origin(session, combat, ledger, cast_id, cast, row)
    if origin is None:
        return None
    return {'mapped_fall_origin': origin, 'distance_rule': rule}


def _make_event(session, combat, ledger, binding, cast_id, cast, row, *, rule):
    if has_saved_trap_expiration(session, cast_id, cast, row):
        resolution = deepcopy(row['original_trap_resolution'])
    else:
        if rule is None or not expired_descent_due(session, cast, row):
            return None
        resolution = _mapped_resolution(session, combat, ledger, cast_id, cast, row, rule)
        if not resolution:
            return None
    identity = row['target_id']
    point = _position(combat, binding, identity)
    expected = {**row['origin'], 'z': row['current_z']}
    if identity not in binding['actor_ids'] or point != expected or row.get('current_position') != expected:
        return None
    event = {'id': f'{cast_id}:{identity}:{row["deadline_tick"]}', 'cast_id': cast_id,
        'target_id': identity, 'scope': deepcopy(cast['scope']), 'cast_stamp': cast['stamp'],
        'position': point, 'landing_z_ft': row['landing_z_ft'], 'deadline_tick': row['deadline_tick'],
        'resolution': resolution}
    event['stamp'] = _event_stamp(event)
    return event


def _find_row(ledger, event):
    cast = ledger['casts'].get(event['cast_id'])
    row = next((item for item in (cast or {}).get('targets', []) if item['target_id'] == event['target_id']), None)
    return cast, row


def _batch_id(batch):
    return fingerprint([batch['combat_id'], batch['turn_token'], batch['tick'], batch['entity_id'],
        batch['after'], [event['stamp'] for event in batch['events']]])


def _require_batch(session, combat):
    batch = deepcopy((session.game_state or {}).get(KEY))
    if (not batch or not session.combat_active or batch['combat_id'] != str(combat.id)
            or batch['turn_token'] != turn_token(combat) or batch['tick'] != world_tick(session)
            or not 0 <= batch['index'] < len(batch['events']) or batch['id'] != _batch_id(batch)):
        raise HTTPException(409, STALE)
    return batch


def _marker(batch, event):
    return {'batch_id': batch['id'], 'event_id': event['id']}


def _landing(event):
    return {**event['position'], 'z': float(event['landing_z_ft'])}


def _results(batch):
    return [deepcopy(event['result']) for event in batch['events'] if event.get('result')]


def _log_landing(db, session, result):
    db.add(GameLog(session_id=session.id, role='system', log_type='combat',
        content=hazard_result_to_log_text(result), dice_result={'hazard': deepcopy(result)}))


async def _apply_trap_landing(db, session, combat, event, target, landing, continuation):
    positions = {**combat.entity_positions, event['target_id']: landing}
    forget_displaced_contacts(session, combat.entity_positions, positions)
    combat.entity_positions = positions
    flag_modified(combat, 'entity_positions')
    raw = apply_saved_trap_landing(target, event['resolution'])
    actual_damage = raw['damage_application']['damage']
    save = raw['save']
    result = {**raw, 'trigger': SOURCE, 'position': landing,
        'label': raw.get('name') or '羽落术到期坠落', 'target_type': 'character',
        'damage': actual_damage, 'applied': True, 'conditions': list(target.conditions or []),
        'saving_throw': {'ability': raw.get('save_ability'), 'dc': raw.get('save_dc'), **save}}
    checkpoint = {}
    damage_save = await settle_control_damage_save(db, session, target, actual_damage, combat=combat,
        choice_checkpoint=checkpoint)
    if damage_save:
        result['condition_damage_save'] = damage_save
        result['conditions'] = list(target.conditions or [])
    return await finish_paid_hazard(db, session, combat, target, continuation, result, checkpoint)


async def _apply_mapped_landing(db, session, combat, event, target, landing, continuation):
    from services.combat_forced_fall_service import _release_grapples
    from services.combat_rescue_service import release_separated_rescues

    resolution = event['resolution']
    origin = resolution['mapped_fall_origin']
    fall = {**origin, 'position': event['position'], 'landing_z_ft': landing['z']}
    result, prompt = await land_fall(db, session, combat, target, fall, continuation=continuation,
        damage_distance_ft=mapped_fall_damage_distance(event))
    result.update(trigger=SOURCE, position=landing)
    updates = {}
    await _release_grapples(db, session, combat, event['target_id'], updates, result)
    await release_separated_rescues(db, session, combat, {event['target_id']})
    return {**result, **updates}, prompt


def _store_landing_wait(db, session, combat, batch, event, result, prompt):
    event['result'] = result
    if not prompt:
        _log_landing(db, session, result)
        return None
    control = is_hazard_control_prompt(prompt)
    if control:
        bind_fall_save(combat, event['target_id'], prompt, {}, result=result)
    pending = get_turn_state(combat, event['target_id'])[hazard_fall_save_key(prompt)]
    event.update(wait_id=pending['pending_reaction_id'], wait_kind='control' if control else 'concentration')
    if not control:
        event['check_stamp'] = fingerprint(pending['continuation']['check'])
    _save_batch(session, batch)
    return pending if control else public_hazard_choices(pending)


async def _apply_landing(db, session, combat, batch, event, target, ledger, row):
    landing = _landing(event)
    row.update(current_z=landing['z'], current_position=deepcopy(landing), landed=True, protected=False,
        status='landed', expiry_event_id=event['id'])
    motion._save(session, ledger)

    continuation = {'source': SOURCE, 'hazard_concentration': True, SOURCE: _marker(batch, event),
        'after': deepcopy(batch['after']), 'position': deepcopy(landing), 'hazard': {'trigger': SOURCE}}
    apply = _apply_mapped_landing if 'mapped_fall_origin' in event['resolution'] else _apply_trap_landing
    result, prompt = await apply(db, session, combat, event, target, landing, continuation)
    return _store_landing_wait(db, session, combat, batch, event, result, prompt)


async def _drain(db, session, combat, batch):
    for index in range(batch['index'], len(batch['events'])):
        batch['index'] = index
        event = batch['events'][index]
        if event['stamp'] != _event_stamp(event):
            raise HTTPException(409, STALE)
        ledger = motion._ledger(session)
        binding = _binding(session, combat, ledger)
        cast, row = _find_row(ledger, event)
        mapped = 'mapped_fall_origin' in event['resolution']
        target = (await load_movement_actor(db, session, event['target_id']) if mapped
            else await db.get(Character, event['target_id']))
        if (not binding or target is None or is_banished(target)
                or (not isinstance(target, dict) and str(target.session_id) != str(session.id))
                or event['cast_id'] not in binding['cast_ids'] or not row):
            continue
        current = _make_event(session, combat, ledger, binding, event['cast_id'], cast, row,
            rule=event['resolution'].get('distance_rule') if mapped else None)
        if not current or current['stamp'] != event['stamp']:
            continue
        state = get_turn_state(combat, event['target_id'])
        if any(state.get(key) for key in KEYS.values()):
            raise HTTPException(409, '请先处理当前已保存的豁免选择。')
        prompt = await _apply_landing(db, session, combat, batch, event, target, ledger, row)
        if prompt:
            return _results(batch), prompt
    if (session.game_state or {}).get(KEY):
        _save_batch(session, None)
    return _results(batch), None


async def begin_battle_feather_expirations(db, *, session, combat, entity_id, after):
    """Run after the next turn's state resets, within its original command."""
    if (session.game_state or {}).get(KEY):
        batch = _require_batch(session, combat)
        event = batch['events'][batch['index']]
        if batch['entity_id'] != str(entity_id) or batch['after'] != after or not event.get('wait_id'):
            raise HTTPException(409, STALE)
        state = get_turn_state(combat, event['target_id'])
        control = event.get('wait_kind') == 'control'
        keys = KEYS.values() if control else (PENDING_INDOMITABLE,)
        for key in keys:
            prompt = state.get(key) or {}
            if prompt.get('pending_reaction_id') == event['wait_id'] and is_hazard_control_prompt(prompt) == control:
                return _results(batch), prompt if control else public_hazard_choices(prompt)
        raise HTTPException(409, STALE)

    ledger = motion._ledger(session)
    binding = _binding(session, combat, ledger) if session.combat_active else None
    if not binding:
        return [], None
    events = []
    for cast_id in binding['cast_ids']:
        cast = ledger['casts'].get(cast_id)
        for row in (cast or {}).get('targets', []):
            if event := _make_event(session, combat, ledger, binding, cast_id, cast, row,
                    rule=MAPPED_EXPIRATION_DISTANCE_RULE):
                events.append(event)
    if not events:
        return [], None
    batch = {'combat_id': str(combat.id), 'turn_token': turn_token(combat),
        'tick': world_tick(session), 'entity_id': str(entity_id), 'after': deepcopy(after),
        'events': events, 'index': 0}
    batch['id'] = _batch_id(batch)
    return await _drain(db, session, combat, batch)


def require_combat_feather_fall_expiration(session, combat, character, req, continuation):
    """Validate the settled injury and its active decision before any reroll."""
    batch = _require_batch(session, combat)
    event = batch['events'][batch['index']]
    identity = str(character.id)
    landing = _landing(event)
    ledger = motion._ledger(session)
    binding = _binding(session, combat, ledger)
    cast, row = _find_row(ledger, event)
    point = _position(combat, binding, identity) if binding else None
    absent = identity not in (combat.entity_positions or {}) and is_banished(character)
    resolution = event['resolution']
    mapped = 'mapped_fall_origin' in resolution
    trusted_origin = False
    if binding and cast and row:
        trusted_origin = (_mapped_resolution(session, combat, ledger, event['cast_id'], cast, row,
            resolution.get('distance_rule')) == resolution if mapped else _original_valid(session, event['cast_id'], cast))
    control = event.get('wait_kind') == 'control'
    valid_check = ('hazard_control_checkpoint' in continuation if control else
        continuation.get('kind') == 'concentration' and event.get('check_stamp') == fingerprint(continuation.get('check')))
    if (continuation.get('source') != SOURCE or continuation.get(SOURCE) != _marker(batch, event)
            or not valid_check or continuation.get('turn_token') != batch['turn_token']
            or continuation.get('after') != batch['after'] or continuation.get('position') != landing
            or not event.get('wait_id') or event['wait_id'] != req.pending_reaction_id
            or event['stamp'] != _event_stamp(event) or not event.get('result')
            or req.combat_id != str(combat.id) or req.pending_spell_id or req.target_id not in {None, identity}
            or event['target_id'] != identity or str(character.session_id) != str(session.id)
            or not binding or event['cast_id'] not in binding['cast_ids'] or not row
            or cast['stamp'] != event['cast_stamp'] or not trusted_origin
            or row.get('expiry_event_id') != event['id'] or row['deadline_tick'] != event['deadline_tick']
            or not row['landed'] or row.get('current_position') != landing
            or (point != landing and not absent)):
        raise HTTPException(409, STALE)
    return batch, event


async def resume_battle_feather_expirations(db, *, session, combat, character, req, continuation, save):
    """Finish this injury's saved check, then continue the original target order."""
    batch, event = require_combat_feather_fall_expiration(session, combat, character, req, continuation)
    if 'hazard_control_checkpoint' in continuation:
        result, prompt = await apply_hazard_with_concentration(db, session=session, combat=combat,
            character=character, continuation=continuation, save=save, req=req)
    else:
        result, prompt = event['result'], None
        _, log = finish_saved_damage_concentration(character, continuation, save, str(session.id))
        log.dice_result = {**log.dice_result, 'damage_applied': result['damage']}
        await finish_hazard_concentration(db, session, character, result, log)
    if prompt := _store_landing_wait(db, session, combat, batch, event, result, prompt):
        return _results(batch), prompt, deepcopy(result)
    batch['index'] += 1
    results, prompt = await _drain(db, session, combat, batch)
    return results, prompt, deepcopy(result)
