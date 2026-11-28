"""Feather Fall and the actual landing of an authored world return."""

from copy import deepcopy
from uuid import uuid4

from fastapi import HTTPException

from models import GameLog
from services.banishment_continuation_service import _save, _world_actors, records, same_scope, scope
from services.banishment_world_service import present_in_scene
from services.combat_command_service import combat_command_fingerprint
from services.combat_core_spell_service import field
from services.exploration_feather_fall_counterspell import MARKER as COUNTER
from services.exploration_reaction_service import (
    clear_pending_exploration_reaction, feather_fall_choice_rows, pending_exploration_reaction,
    persist_pending_exploration_reaction,
)
from services.feather_fall_service import FeatherFallError
from services.gameplay_domain import read_gameplay_state
from services.long_casting_clock_service import world_tick
from services.world_banishment_return_service import journal, save_event

FALL_PARENT = '_world_return_feather_fall'
PARENT = '_world_banishment_return'
FALL_EVENT = {'is_fall': True}
STALE = '原返场坠落、位置或羽落术选择已改变，请刷新。'


def _return_record(event, ledger):
    from services.banishment_return_geometry_service import authored_return_drop

    row = ledger['casts'].get(event['key'])
    record = (row or {}).get('cast', {}).get('targets', {}).get(event['target_id'])
    fall = event.get('fall') or {}
    position = event['position']
    if (not record or record['status'] != 'returned' or record.get('returned_position') != position
            or fall != authored_return_drop(row['arena']['grid_data'], position)):
        raise HTTPException(409, STALE)
    return row


def _physical_scene(session, row, event):
    from services.banishment_return_geometry_service import authored_return_drop, blocked_cell

    physical = read_gameplay_state(session).world.physical_scene
    if not physical or not same_scope(row['scope'], scope(session)) or not same_scope(
            row['scope'], {'scene': physical.scene, 'location_id': physical.location_id, 'plane': physical.plane}):
        return None
    position = event['position']
    cell = f'{position["x"]}_{position["y"]}'
    authored = physical.grid_data.get('_authored_fall_cells') or {}
    if (blocked_cell(physical.grid_data.get(cell)) or cell in authored
            and authored_return_drop(physical.grid_data, position) != event['fall']):
        raise HTTPException(409, STALE)
    return physical


def _require_choice(session, pending):
    identity = pending.get(FALL_PARENT)
    saved = journal(session)
    event = saved['events'].get(identity)
    request = saved['requests'].get((event or {}).get('request_id')) or {}
    if (not identity or pending.get(PARENT) != identity or not event
            or request.get('return_id') != identity or request.get('character_id') != event.get('actor_id')
            or event.get('phase') != 'awaiting_choice' or event.get('waiting_prompt_id') != pending.get('id')
            or event.get('fall_tick') != world_tick(session) or pending_exploration_reaction(session) != pending
            or (not pending.get(COUNTER) and (pending.get('type') != 'feather_fall'
                or pending.get('target_character_id') != event.get('target_id')))):
        raise HTTPException(409, STALE)
    return event


async def load_world_return_fall_target(db, session, pending):
    """Resolve the original victim even when the prompt names a countered caster."""
    event = _require_choice(session, pending)
    ledger = records(session)
    row = _return_record(event, ledger)
    snapshot = event['fall_snapshot']['targets'][0]
    physical = _physical_scene(session, row, event)
    position = physical and physical.positions.get(snapshot['target_id'])
    if not position or position.model_dump() != snapshot['origin']:
        raise HTTPException(409, STALE)
    actors, _ = await _world_actors(db, session, ledger)
    actor = actors.get(event['target_id'])
    if actor is None or not present_in_scene(actor, session):
        raise HTTPException(409, STALE)
    if isinstance(actor, dict):
        from services.world_banishment_return_service import _visible_npc

        if not _visible_npc(session, ledger, event['target_id'], event['trigger_user_id'], row):
            raise HTTPException(409, STALE)
    return actor


def _motion_actor(target, position_id):
    if not isinstance(target, dict):
        return target
    return {**target, 'id': position_id}


def _snapshot(session, event, target):
    from services.feather_fall_motion_service import prepare_fall_targets

    ledger = records(session)
    row = _return_record(event, ledger)
    if _physical_scene(session, row, event) is None:
        return None
    identity = event['target_id']
    position_id = (ledger['actors'].get(identity) or {}).get('world_entity_id') or identity
    motion_actor = _motion_actor(target, position_id)
    try:
        snapshot = prepare_fall_targets(session, event['fall'], [motion_actor])
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    origin = snapshot['targets'][0]['origin']
    if origin != event['position']:
        raise HTTPException(409, STALE)
    return snapshot


def _selected(session, event, caster, target):
    from services.feather_fall_motion_service import validate_feather_fall_targets

    snapshot = event['fall_snapshot']
    if not snapshot:
        raise FeatherFallError(STALE)
    position_id = snapshot['targets'][0]['target_id']
    return validate_feather_fall_targets(session, caster, snapshot, [position_id],
        target_entities=[_motion_actor(target, position_id)])


async def _options(db, session, event, caster, target):
    from services.feather_fall_service import build_feather_fall_reaction_options
    from services.spell_component_service import session_component_others

    if str(caster.id) in event['fall_answered']:
        return []
    try:
        _selected(session, event, caster, target)
    except FeatherFallError:
        return []
    options = build_feather_fall_reaction_options(caster, FALL_EVENT, targets=[target], session=session,
        component_others=await session_component_others(db, session))
    return [{key: value for key, value in option.items()
        if key not in {'damage_before', 'damage_after', 'damage_prevented'}} for option in options]


async def project_world_return_fall(db, session, actor, pending):
    try:
        event = _require_choice(session, pending)
        target = await load_world_return_fall_target(db, session, pending)
    except HTTPException:
        return {'options': [], 'available_reactions': []}
    options = await _options(db, session, event, actor, target)
    return {'options': feather_fall_choice_rows(options, group=True), 'available_reactions': options}


def _bind(session, event, prompt):
    from services.world_banishment_return_reaction import _bind_prompt

    persist_pending_exploration_reaction(session, {**prompt, FALL_PARENT: event['id'], PARENT: event['id']})
    _bind_prompt(session, event)


async def _offer(db, session, event, target):
    from services.character_control_service import character_operator
    from services.character_roster import CharacterRoster

    if event['fall_snapshot'] is None:
        return False
    for actor in await CharacterRoster(db, session).party():
        operator = await character_operator(db, session, actor)
        if not operator:
            continue
        options = await _options(db, session, event, actor, target)
        if not options:
            continue
        target_name = field(target, 'name', '坠落者')
        _bind(session, event, {'id': f'explore:world-return-fall:{uuid4()}', 'type': 'feather_fall',
            'trigger': 'fall_damage', 'context': f'{target_name}返回后开始坠落，可在落地前施放羽落术。',
            'reactor_character_id': str(actor.id), 'reactor_character_name': actor.name,
            'reactor_user_id': operator, 'trigger_actor_user_id': event['trigger_user_id'],
            'target_character_id': event['target_id'], 'target_character_name': target_name,
            'falling_targets': [{'id': event['target_id'], 'name': target_name}], 'max_targets': 1,
            'can_decline': True, 'options': feather_fall_choice_rows(options, group=True), 'available_reactions': options})
        return True
    return False


async def _land(db, session, event, target):
    from services.combat_hazard_service import resolve_described_hazard
    from services.feather_fall_motion_service import land_unprotected_fall_target
    from services.world_banishment_return_reaction import _apply

    original = event['position']
    landing = {**original, 'z': event['fall']['landing_z_ft']}
    snapshot = event['fall_snapshot']
    if snapshot:
        try:
            land_unprotected_fall_target(session, snapshot, snapshot['targets'][0]['target_id'])
        except FeatherFallError as exc:
            raise HTTPException(409, str(exc)) from exc
    ledger = records(session)
    row = _return_record(event, ledger)
    for other in ledger['casts'].values():
        arena = other.get('arena') or {}
        if same_scope(row['scope'], other['scope']) and event['target_id'] in (arena.get('positions') or {}):
            arena['positions'][event['target_id']] = deepcopy(landing)
    _save(session, ledger)
    distance = original['z'] - landing['z']
    dice = min(20, int(distance // 10))
    hazard = {'trigger': 'fall_damage', 'label': event['fall']['label'], 'damage_type': 'bludgeoning',
        'magical': False, 'fall_distance_ft': distance, 'position': landing,
        'cell': f'{landing["x"]}_{landing["y"]}'}
    event.update(phase='applying', landed_position=landing,
        hazard=resolve_described_hazard({**hazard, 'damage_dice': f'{dice}d6'}) if dice else
            {**hazard, 'rolled_damage': 0, 'damage': 0, 'final_damage': 0})
    event.pop('waiting_prompt_id', None)
    save_event(session, event)
    await _apply(db, session, event, target)


async def start_world_return_fall(db, session, event, target):
    event.update(fall_snapshot=_snapshot(session, event, target), fall_tick=world_tick(session),
                 fall_answered=[], fall_effects={})
    if not await _offer(db, session, event, target):
        await _land(db, session, event, target)


async def _settle(db, session, event, target, original, payment, outcome):
    from services.feather_fall_motion_service import apply_feather_fall_motion

    origin_id = original['id']
    if (original.get(FALL_PARENT) != event['id'] or original.get(PARENT) != event['id']
            or payment.get('target_ids') != [event['target_id']]
            or event.get('fall_payment') != combat_command_fingerprint([original, payment])):
        raise HTTPException(409, STALE)
    effect = event['fall_effects'][origin_id]
    effect.update(outcome=outcome, counterspelled=outcome == 'countered', cancelled=outcome == 'cancelled')
    event.pop('fall_payment')
    clear_pending_exploration_reaction(session)
    if outcome != 'resolved':
        if not await _offer(db, session, event, target):
            await _land(db, session, event, target)
        return
    snapshot = event['fall_snapshot']
    try:
        apply_feather_fall_motion(session, f'{event["id"]}:feather-fall', payment['caster_id'],
            snapshot['targets'], snapshot=snapshot)
    except FeatherFallError as exc:
        raise HTTPException(409, str(exc)) from exc
    event.update(phase='completed', result={'trigger': 'fall_damage', 'target_id': event['target_id'],
        'protected': True, 'final_damage': 0, 'feather_fall': deepcopy(effect)})
    event.pop('waiting_prompt_id', None)
    save_event(session, event)
    db.add(GameLog(session_id=session.id, role='system', log_type='narrative',
        content=f'{field(target, "name", "坠落者")}受到羽落术保护，开始缓慢下降。'))


async def advance_world_return_fall_choice(db, session, target, reactor, pending, req, *, automatic=False):
    from services.exploration_feather_fall_counterspell import begin_feather_counterspell, resolve_feather_counterspell
    from services.feather_fall_service import resolve_feather_fall_reaction
    from services.spell_component_service import session_component_others

    event = _require_choice(session, pending)
    if (str(field(target, 'id')) != event['target_id'] or req.prompt_id != pending['id']
            or str(reactor.id) != pending['reactor_character_id']):
        raise HTTPException(409, STALE)
    kind = pending['type']
    if pending.get(COUNTER):
        if req.target_ids is not None or not event.get('fall_payment'):
            raise HTTPException(409, STALE)
        outcome, prompt, original, payment = await resolve_feather_counterspell(
            db, session, reactor, pending, req, automatic=automatic)
    else:
        if (req.reaction_type not in {'feather_fall', 'decline'}
                or req.target_ids is not None and (req.reaction_type != 'feather_fall'
                    or req.target_ids != [event['target_id']])
                or str(reactor.id) in event['fall_answered']):
            raise HTTPException(409, STALE)
        event['fall_answered'].append(str(reactor.id))
        if req.reaction_type == 'decline':
            clear_pending_exploration_reaction(session)
            if not await _offer(db, session, event, target):
                await _land(db, session, event, target)
            return event, kind
        try:
            _selected(session, event, reactor, target)
            payment = resolve_feather_fall_reaction(caster=reactor, fall_event=FALL_EVENT, targets=[target],
                component_others=await session_component_others(db, session), session=session,
                metamagic=req.metamagic, feather_fall_source=req.feather_fall_source,
                spell_slot_level=req.spell_slot_level)
        except FeatherFallError as exc:
            raise HTTPException(409, str(exc)) from exc
        original = pending
        event['fall_effects'][original['id']] = {key: deepcopy(value) for key, value in payment.items()
            if key not in {'material_cost', 'spell_slots', 'damage_before', 'damage_after', 'damage_prevented'}}
        event['fall_payment'] = combat_command_fingerprint([original, payment])
        save_event(session, event)
        outcome, prompt = await begin_feather_counterspell(db, session, reactor, pending, req, payment)
    if prompt:
        _bind(session, event, prompt)
    else:
        await _settle(db, session, event, target, original, payment, outcome)
    return event, kind
